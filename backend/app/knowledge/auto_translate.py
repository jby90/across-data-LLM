# ruff: noqa: E501
"""Permanent low-memory background auto-translation compensator for foreign clauses.

Runs inside ``worker`` (via ``scheduler.run_due_once``) under ``background_job_gate`` and a
PostgreSQL transaction-level advisory lock so it never contends with document generation,
never loops infinitely on container restarts/OOM kills, and never burns API quota on 402/outages:
1. Persisted restart-proof circuit breakers (backed by ``llm_call_audit``):
   - Configurable kill-switch (``auto_translate_enabled``);
   - Restart-proof cooldown across process crashes;
   - Recent HTTP error circuit breaker (trips immediately on >= 5 recent translation HTTP errors);
   - Hard 24-hour background translation call budget cap (``auto_translate_max_daily_calls``).
2. Oversize single-clause guard (``auto_translate_max_clause_chars``, default 15,000 chars):
   mega-annex/recital chunks are never retried unattended in the background; they are tagged
   ``OVERSIZE_SKIP_TAG`` and routed directly to the human review queue with zero LLM calls.
3. Crash-proof pre-flight claim: BEFORE invoking ``translate_clause`` for any non-numeric clause,
   ``AUTO_RETRY_TAG`` is persisted and committed to PostgreSQL so even a mid-clause OOM/SIGKILL
   cannot cause the restarted worker to re-translate the same clause again.
4. Immediate batch abort on ``not_translated`` (LLM unavailable / billing error) so a single outage
   never fans out across the rest of the batch.
5. Recomputes ``CountryWhitepaper.source_hash`` and ``lib_stamp`` for any jurisdiction whose
   translations actually improved so ``whitepapers_outdated`` stays ``0``.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.core.resource_gate import background_job_gate
from app.core.rls import system_scope
from app.ingestion.models import Clause
from app.knowledge.models import ClauseTranslation, GlossaryTerm, TranslationReviewStatus
from app.knowledge.numeric_integrity import is_numeric_only
from app.knowledge.translator import PROMPT_VERSION, translate_clause

log = logging.getLogger(__name__)

AUTO_RETRY_TAG = "已执行后台自动重译复核，仍需人工审定"
OVERSIZE_SKIP_TAG = "条款篇幅超限，后台自动补译已熔断跳过，请人工分段或手动触发"
RECENT_HTTP_ERROR_THRESHOLD = 5
RECENT_HTTP_ERROR_WINDOW_MINUTES = 60
_LAST_COMPENSATOR_AT: datetime | None = None


def reset_compensator_cooldown() -> None:
    global _LAST_COMPENSATOR_AT
    _LAST_COMPENSATOR_AT = None


async def _mark_clause_tag(
    session: AsyncSession,
    clause: Clause,
    tag: str,
    *,
    new_row_engine: str = "llm",
    new_row_model: str = "auto_retry_pending",
    new_row_status: str = TranslationReviewStatus.NOT_TRANSLATED.value,
) -> None:
    """Persist a crash-proof circuit-breaker tag on the clause's current translation row."""
    await session.execute(select(Clause.id).where(Clause.id == clause.id).with_for_update())
    cur = (
        await session.scalars(
            select(ClauseTranslation)
            .where(
                ClauseTranslation.clause_id == clause.id,
                ClauseTranslation.is_current.is_(True),
            )
            .order_by(ClauseTranslation.updated_at.desc(), ClauseTranslation.id)
        )
    ).first()
    if cur is not None:
        if cur.quality_check_passed or cur.review_status == TranslationReviewStatus.APPROVED.value:
            return
        issues = list(cur.quality_issues or [])
        if tag not in issues:
            issues.append(tag)
            cur.quality_issues = issues
            cur.updated_at = datetime.now(UTC)
        return
    session.add(
        ClauseTranslation(
            clause_id=clause.id,
            is_current=True,
            translated_text="",
            engine=new_row_engine,
            model_name=new_row_model,
            prompt_version=PROMPT_VERSION,
            tokens_in=0,
            tokens_out=0,
            duration_ms=0,
            glossary_hits=[],
            unmatched_terms=[],
            quality_check_passed=False,
            quality_issues=[tag],
            review_status=new_row_status,
            updated_at=datetime.now(UTC),
        )
    )


async def run_due_translation_compensator_if_needed(
    sf: async_sessionmaker[AsyncSession],
    *,
    now: datetime | None = None,
    force: bool = False,
    interval_minutes: int = 30,
    batch_size: int = 8,
    max_clause_chars: int | None = None,
    max_daily_calls: int | None = None,
) -> dict[str, int | bool | str]:
    global _LAST_COMPENSATOR_AT
    cur = now or datetime.now(UTC)
    summary: dict[str, int | bool | str] = {
        "ran": False,
        "processed": 0,
        "passed": 0,
        "skipped_non_translatable": 0,
        "skipped_oversize": 0,
        "needs_human": 0,
        "aborted_llm_unavailable": False,
        "circuit_open": "",
    }
    settings = get_settings()
    if not force and not settings.auto_translate_enabled:
        summary["circuit_open"] = "disabled"
        return summary
    if (
        not force
        and _LAST_COMPENSATOR_AT is not None
        and cur - _LAST_COMPENSATOR_AT < timedelta(minutes=max(1, interval_minutes))
    ):
        return summary

    has_llm = bool((settings.llm_api_key or "").strip())
    eff_max_chars = (
        settings.auto_translate_max_clause_chars
        if max_clause_chars is None
        else max_clause_chars
    )
    eff_max_daily = (
        settings.auto_translate_max_daily_calls
        if max_daily_calls is None
        else max_daily_calls
    )

    async with background_job_gate():
        with system_scope("auto-translation-compensator"):
            async with sf() as session:
                locked = await session.scalar(text("SELECT pg_try_advisory_xact_lock(64042099)"))
                if not locked:
                    return summary
                _LAST_COMPENSATOR_AT = cur

                # Layer 1a: Restart-proof persisted cooldown (survives worker restarts/OOM kills)
                if not force and has_llm:
                    since_cd = cur - timedelta(minutes=max(1, interval_minutes))
                    recent_started = await session.scalar(
                        text(
                            """
                            SELECT max(created_at)
                            FROM llm_call_audit
                            WHERE purpose = 'clause_translation'
                              AND created_at >= :since_cd
                            """
                        ),
                        {"since_cd": since_cd},
                    )
                    if recent_started is not None:
                        summary["circuit_open"] = "persisted_cooldown"
                        return summary

                # Layer 1b: Persisted recent HTTP error circuit breaker (stops 402/401/outage storms)
                if has_llm:
                    since_err = cur - timedelta(minutes=RECENT_HTTP_ERROR_WINDOW_MINUTES)
                    recent_http_errors = int(
                        await session.scalar(
                            text(
                                """
                                SELECT count(*)
                                FROM llm_call_audit
                                WHERE purpose IN ('clause_translation', 'translation_judge')
                                  AND stage = 'http_error'
                                  AND created_at >= :since_err
                                """
                            ),
                            {"since_err": since_err},
                        )
                        or 0
                    )
                    if recent_http_errors >= RECENT_HTTP_ERROR_THRESHOLD:
                        log.warning(
                            "后台自动补译熔断：近 %d 分钟内翻译模型出现 %d 次异常状态，暂缓自动重试",
                            RECENT_HTTP_ERROR_WINDOW_MINUTES,
                            recent_http_errors,
                        )
                        summary["circuit_open"] = "recent_http_errors"
                        return summary

                # Layer 1c: Persisted 24-hour hard daily call budget cap
                if has_llm and eff_max_daily > 0:
                    since_24h = cur - timedelta(hours=24)
                    daily_calls = int(
                        await session.scalar(
                            text(
                                """
                                SELECT count(*)
                                FROM llm_call_audit
                                WHERE purpose IN ('clause_translation', 'translation_judge')
                                  AND stage = 'started'
                                  AND created_at >= :since_24h
                                """
                            ),
                            {"since_24h": since_24h},
                        )
                        or 0
                    )
                    if daily_calls >= eff_max_daily:
                        log.warning(
                            "后台自动补译熔断：近 24 小时翻译相关模型调用已达 %d 次（上限 %d 次），停止自动补译",
                            daily_calls,
                            eff_max_daily,
                        )
                        summary["circuit_open"] = "daily_budget_exhausted"
                        return summary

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
                                  OR (
                                      ct.review_status IN ('not_translated', 'translation_failed')
                                      AND ct.quality_check_passed = false
                                      AND NOT (coalesce(ct.engine, '') = 'none' AND coalesce(ct.model_name, '') = 'not_called')
                                      AND NOT (coalesce(ct.quality_issues, '[]'::jsonb) @> to_jsonb(CAST(:retry_tag AS text)))
                                      AND NOT (coalesce(ct.quality_issues, '[]'::jsonb) @> to_jsonb(CAST(:oversize_tag AS text)))
                                  )
                              )
                            ORDER BY d.country_code, length(coalesce(cl.original_text, '')) ASC, cl.ordinal ASC
                            LIMIT :lim
                            """
                        ),
                        {
                            "retry_tag": AUTO_RETRY_TAG,
                            "oversize_tag": OVERSIZE_SKIP_TAG,
                            "lim": max(1, batch_size * 3),
                        },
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
                    cleaned_src = unwrap_layout_lines(clean_text(str(clause.original_text or "")))
                    numeric_only = is_numeric_only(cleaned_src) or not any(
                        ch.isalpha() for ch in cleaned_src
                    )

                    # Layer 2: Oversize single-clause guard — never auto-translate mega-annexes unattended
                    if not numeric_only and eff_max_chars > 0 and len(cleaned_src) > eff_max_chars:
                        await _mark_clause_tag(
                            session,
                            clause,
                            OVERSIZE_SKIP_TAG,
                            new_row_engine="none",
                            new_row_model="oversize_skipped",
                            new_row_status=TranslationReviewStatus.TRANSLATION_FAILED.value,
                        )
                        await session.commit()
                        summary["skipped_oversize"] = int(summary["skipped_oversize"]) + 1
                        summary["needs_human"] = int(summary["needs_human"]) + 1
                        log.warning(
                            "后台自动补译跳过超长条款 clause=%s country=%s chars=%d (上限 %d)",
                            cid,
                            cc,
                            len(cleaned_src),
                            eff_max_chars,
                        )
                        continue

                    # Layer 3: Crash-proof pre-flight persisted claim BEFORE calling external LLM
                    if not numeric_only:
                        await _mark_clause_tag(
                            session,
                            clause,
                            AUTO_RETRY_TAG,
                            new_row_engine="llm",
                            new_row_model="auto_retry_pending",
                            new_row_status=TranslationReviewStatus.NOT_TRANSLATED.value,
                        )
                        await session.commit()

                    if cc not in terms_cache:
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
                        summary["skipped_non_translatable"] = (
                            int(summary["skipped_non_translatable"]) + 1
                        )
                    elif attempt.review_status == TranslationReviewStatus.NOT_TRANSLATED.value:
                        # Layer 4: LLM unavailable / 402 billing failure — tag & immediately abort batch
                        q_list = list(attempt.quality_issues or [])
                        if AUTO_RETRY_TAG not in q_list:
                            q_list.append(AUTO_RETRY_TAG)
                            attempt.quality_issues = q_list
                        summary["needs_human"] = int(summary["needs_human"]) + 1
                        summary["aborted_llm_unavailable"] = True
                        await session.commit()
                        log.warning(
                            "后台自动补译检测到模型接口不可用或余额不足，立即中止本轮剩余队列"
                        )
                        break
                    elif attempt.review_status == TranslationReviewStatus.TRANSLATION_FAILED.value:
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
