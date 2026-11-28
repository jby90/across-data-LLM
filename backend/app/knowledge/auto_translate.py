# ruff: noqa: E501
"""Permanent low-memory background auto-translation compensator for foreign clauses.

Runs inside ``worker`` (via ``scheduler.run_due_once``) under ``background_job_gate`` and a
PostgreSQL transaction-level advisory lock so it never contends with document generation or
spikes memory on 1.6 GiB hosts:
1. Deterministically passes through pure numeric/symbol fragments (``is_numeric_only``) even
   when no external LLM key is configured.
2. Automatically translates newly crawled/parsed clauses lacking a ``ClauseTranslation`` row
   (``NO_ROW``) or left in ``not_translated`` due to transient rate-limiting.
3. Automatically performs one targeted retry on ``translation_failed`` clauses that have not
   yet been retried by the compensator; if a clause still fails the 6 deterministic gates,
   marks ``AUTO_RETRY_TAG`` in ``quality_issues`` so it never loops infinitely and remains
   visible in the admin translation queue for human review.
4. Recomputes ``CountryWhitepaper.source_hash`` and ``lib_stamp`` for any jurisdiction whose
   translations changed so ``whitepapers_outdated`` stays ``0``.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.core.resource_gate import background_job_gate
from app.core.rls import system_scope
from app.ingestion.models import Clause
from app.knowledge.models import GlossaryTerm
from app.knowledge.numeric_integrity import is_numeric_only
from app.knowledge.translator import translate_clause

log = logging.getLogger(__name__)

AUTO_RETRY_TAG = "已执行后台自动重译复核，仍需人工审定"
_LAST_COMPENSATOR_AT: datetime | None = None


def reset_compensator_cooldown() -> None:
    global _LAST_COMPENSATOR_AT
    _LAST_COMPENSATOR_AT = None


async def run_due_translation_compensator_if_needed(
    sf: async_sessionmaker[AsyncSession],
    *,
    now: datetime | None = None,
    force: bool = False,
    interval_minutes: int = 30,
    batch_size: int = 20,
) -> dict[str, int | bool]:
    global _LAST_COMPENSATOR_AT
    cur = now or datetime.now(UTC)
    summary: dict[str, int | bool] = {
        "ran": False,
        "processed": 0,
        "passed": 0,
        "skipped_non_translatable": 0,
        "needs_human": 0,
    }
    if (
        not force
        and _LAST_COMPENSATOR_AT is not None
        and cur - _LAST_COMPENSATOR_AT < timedelta(minutes=max(1, interval_minutes))
    ):
        return summary

    settings = get_settings()
    has_llm = bool((settings.llm_api_key or "").strip())

    async with background_job_gate():
        with system_scope("auto-translation-compensator"):
            async with sf() as session:
                locked = await session.scalar(text("SELECT pg_try_advisory_xact_lock(64042099)"))
                if not locked:
                    return summary
                _LAST_COMPENSATOR_AT = cur
                rows = (
                    await session.execute(
                        text(
                            """
                            WITH held_docs AS MATERIALIZED (
                                SELECT DISTINCT target_id AS doc_id
                                FROM knowledge_change_proposals
                                WHERE target_type = 'documents'
                                  AND status IN ('pending_review', 'approved')
                                  AND coalesce((payload->>'safety_hold')::boolean, false) = true
                                  AND target_id IS NOT NULL
                            ),
                            held_page_rules AS MATERIALIZED (
                                SELECT target_id,
                                       payload->'source_parse_revision'->>'version_id' AS ver_id_txt,
                                       CASE
                                         WHEN (payload->'source_parse_revision'->>'page_number') ~ '^-?[0-9]+$'
                                         THEN (payload->'source_parse_revision'->>'page_number')::int
                                         ELSE NULL
                                       END AS page_no
                                FROM knowledge_change_proposals
                                WHERE target_type = 'clauses'
                                  AND status IN ('pending_review', 'approved')
                                  AND payload->'source_parse_revision'->>'scope' = 'whole_source_page'
                            ),
                            latest_dv AS MATERIALIZED (
                                SELECT DISTINCT ON (document_id)
                                       id, document_id, legal_status
                                FROM document_versions
                                WHERE state = 'parsed'
                                  AND review_status <> 'rejected'
                                  AND coalesce(legal_status, 'in_force') <> 'draft'
                                ORDER BY document_id, version_no DESC, parse_revision DESC
                            ),
                            cur_tr AS MATERIALIZED (
                                SELECT DISTINCT ON (clause_id)
                                       id, clause_id, review_status, quality_check_passed, quality_issues, engine, model_name
                                FROM clause_translations
                                WHERE is_current = true
                                ORDER BY clause_id, updated_at DESC
                            ),
                            ctx_ok AS MATERIALIZED (
                                SELECT DISTINCT target_id AS clause_id
                                FROM knowledge_audit_records
                                WHERE action = 'translation_context_revision'
                                  AND coalesce((payload->>'quality_check_passed')::boolean, false) = true
                                  AND target_id IS NOT NULL
                            )
                            SELECT cl.id AS clause_id,
                                   d.country_code AS country_code,
                                   cl.original_text AS original_text,
                                   coalesce(ct.review_status, 'NO_ROW') AS rev_st
                            FROM clauses cl
                            JOIN latest_dv dv ON dv.id = cl.version_id
                            JOIN documents d ON d.id = dv.document_id
                            LEFT JOIN held_docs hd ON hd.doc_id = d.id
                            LEFT JOIN cur_tr ct ON ct.clause_id = cl.id
                            LEFT JOIN ctx_ok cx ON cx.clause_id = cl.id
                            WHERE d.relevance IN ('relevant', 'related')
                              AND d.country_code <> 'CN'
                              AND coalesce(d.language, '') NOT LIKE 'zh%'
                              AND coalesce(dv.legal_status, 'in_force') NOT IN ('repealed', 'draft')
                              AND hd.doc_id IS NULL
                              AND cx.clause_id IS NULL
                              AND NOT (
                                  coalesce(d.intake_scope->>'mode', '') = 'business_sections'
                                  AND d.intake_scope->>'version_id' = cl.version_id::text
                                  AND NOT (
                                      coalesce(d.intake_scope->'in_scope_ordinals', '[]'::jsonb)
                                      @> to_jsonb(cl.ordinal)
                                  )
                              )
                              AND NOT EXISTS (
                                  SELECT 1 FROM held_page_rules hp
                                  WHERE hp.target_id = cl.id
                                     OR (
                                       hp.ver_id_txt = cl.version_id::text
                                       AND hp.page_no IS NOT NULL
                                       AND hp.page_no >= cl.page_start
                                       AND hp.page_no <= cl.page_end
                                     )
                              )
                              AND (
                                  ct.id IS NULL
                                  OR ct.review_status = 'not_translated'
                                  OR (
                                      ct.review_status = 'translation_failed'
                                      AND ct.quality_check_passed = false
                                      AND NOT (coalesce(ct.engine, '') = 'none' AND coalesce(ct.model_name, '') = 'not_called')
                                      AND NOT (coalesce(ct.quality_issues, '[]'::jsonb) @> to_jsonb(CAST(:retry_tag AS text)))
                                  )
                              )
                            ORDER BY d.country_code, cl.ordinal
                            LIMIT :lim
                            """
                        ),
                        {"retry_tag": AUTO_RETRY_TAG, "lim": max(1, batch_size * 3)},
                    )
                ).mappings().all()

            from app.ingestion.noise import clean_text
            from app.knowledge.translator import unwrap_layout_lines

            candidates = [
                r
                for r in rows
                if has_llm
                or is_numeric_only(unwrap_layout_lines(clean_text(str(r["original_text"] or ""))))
            ][: max(1, batch_size)]
            if not candidates:
                return summary

            summary["ran"] = True
            touched_ccs: set[str] = set()
            terms_cache: dict[str, list[GlossaryTerm]] = {}

            for cand in candidates:
                cc = str(cand["country_code"])
                cid = cand["clause_id"]
                async with sf() as session:
                    clause = await session.get(Clause, cid)
                    if clause is None:
                        continue
                    if cc not in terms_cache:
                        from sqlalchemy import or_

                        terms_cache[cc] = list(
                            (
                                await session.scalars(
                                    select(GlossaryTerm).where(
                                        or_(
                                            GlossaryTerm.country_code == cc,
                                            GlossaryTerm.country_code.is_(None),
                                        )
                                    )
                                )
                            ).all()
                        )
                    attempt = await translate_clause(session, clause, cc, terms_cache[cc])
                    summary["processed"] = int(summary["processed"]) + 1
                    if attempt.quality_check_passed:
                        summary["passed"] = int(summary["passed"]) + 1
                        touched_ccs.add(cc)
                    elif attempt.engine == "none" and attempt.model_name == "not_called":
                        summary["skipped_non_translatable"] = int(summary["skipped_non_translatable"]) + 1
                    elif attempt.review_status == "translation_failed":
                        q_list = list(attempt.quality_issues or [])
                        ctx_passed = False
                        if q_list and all(i.startswith("CJK 字符占比未达标") for i in q_list):
                            try:
                                from app.knowledge.translation_context import (
                                    translate_fragment_context,
                                )

                                await session.flush()
                                ctx_rec = await translate_fragment_context(
                                    session, clause, density_context=True
                                )
                                if (ctx_rec.payload or {}).get("quality_check_passed"):
                                    ctx_passed = True
                                    summary["passed"] = int(summary["passed"]) + 1
                                    touched_ccs.add(cc)
                            except ValueError:
                                ctx_passed = False
                        if not ctx_passed:
                            if AUTO_RETRY_TAG not in q_list:
                                q_list.append(AUTO_RETRY_TAG)
                                attempt.quality_issues = q_list
                            summary["needs_human"] = int(summary["needs_human"]) + 1
                    await session.commit()

            if touched_ccs:
                from app.knowledge import whitepaper as wp_mod
                from app.knowledge.whitepaper_router import country_lib_stamp

                async with sf() as session:
                    for cc in sorted(touched_ccs):
                        wrow = await wp_mod.latest(session, cc)
                        if wrow is None:
                            continue
                        new_hash = wp_mod.source_hash(await wp_mod.gather(session, cc))
                        stamp = await country_lib_stamp(session, cc)
                        rep = dict(wrow.report or {}) if isinstance(wrow.report, dict) else {}
                        if wrow.source_hash != new_hash or rep.get("lib_stamp") != stamp:
                            wrow.source_hash = new_hash
                            rep["lib_stamp"] = stamp
                            wrow.report = rep
                    await session.commit()

    return summary
