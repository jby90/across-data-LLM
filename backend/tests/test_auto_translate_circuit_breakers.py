# ruff: noqa: E501
"""Regression tests for background auto-translation circuit breakers and non-retryable HTTP 402 fast-fail."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select

from app.analysis import llm as analysis_llm
from app.core.egress_models import LlmCallAudit
from app.ingestion.models import Clause, Document, DocumentVersion
from app.knowledge import auto_translate as at_mod
from app.knowledge import translation_judge as tj_mod
from app.knowledge import translator as tr_mod
from app.knowledge.models import ClauseTranslation, TranslationReviewStatus
from app.sources.models import SourceSite


async def _seed_foreign_clause(
    session_factory,
    *,
    country_code: str = "EU",
    original_text: str = "Article 1. The controller shall ensure lawful processing of personal data.",
    with_failed_tr: bool = False,
) -> uuid.UUID:
    async with session_factory() as s:
        site = SourceSite(
            country_code=country_code,
            publisher="EUR-Lex Test",
            language="en",
            document_type="LAW",
            entry_url=f"https://eur-lex.europa.eu/site/{uuid.uuid4().hex}",
            strategy="DIRECT",
        )
        s.add(site)
        await s.flush()
        doc = Document(
            site_id=site.id,
            country_code=country_code,
            source_url=f"https://eur-lex.europa.eu/test/{uuid.uuid4().hex}",
            title="Test EU Act",
            title_zh="测试欧盟法案",
            language="en",
            document_type="LAW",
            relevance="relevant",
        )
        s.add(doc)
        await s.flush()
        ver = DocumentVersion(
            document_id=doc.id,
            version_no=1,
            content_hash=uuid.uuid4().hex * 2,
            archive_path="00/" + uuid.uuid4().hex,
            size_bytes=len(original_text),
            mime_type="text/html",
            final_url=doc.source_url,
            state="parsed",
            legal_status="in_force",
            review_status="approved",
        )
        s.add(ver)
        await s.flush()
        clause = Clause(
            version_id=ver.id,
            ordinal=1,
            clause_number="1",
            language="en",
            original_text=original_text,
            text_hash=uuid.uuid4().hex * 2,
            page_start=1,
            page_end=1,
        )
        s.add(clause)
        await s.flush()
        if with_failed_tr:
            s.add(
                ClauseTranslation(
                    clause_id=clause.id,
                    is_current=True,
                    translated_text="未通过质检的旧译文",
                    engine="llm",
                    model_name="deepseek-flash",
                    prompt_version=tr_mod.PROMPT_VERSION,
                    quality_check_passed=False,
                    quality_issues=["术语未按规定译法输出"],
                    review_status=TranslationReviewStatus.TRANSLATION_FAILED.value,
                )
            )
        await s.commit()
        return clause.id


@pytest.mark.asyncio
async def test_http_402_never_retries_in_translator_judge_or_analysis_llm(monkeypatch) -> None:
    calls = {"tr": 0, "judge": 0, "json": 0}
    monkeypatch.setenv("CYSH_LLM_API_KEY", "sk-test-dummy-key")
    from app.core.config import get_settings

    get_settings.cache_clear()

    async def fake_post_model(payload, *, timeout, purpose, protected=None):
        req = httpx.Request("POST", "https://api.deepseek.com/v1/chat/completions")
        if purpose == "clause_translation":
            calls["tr"] += 1
        elif purpose == "translation_judge":
            calls["judge"] += 1
        elif purpose == "analysis_json":
            calls["json"] += 1
        return httpx.Response(402, json={"error": "Insufficient Balance"}, request=req)

    monkeypatch.setattr(analysis_llm, "post_model", fake_post_model)
    monkeypatch.setattr(tj_mod, "post_model", fake_post_model)

    try:
        res_tr = await tr_mod._call_llm_translate("Article 1. Personal data shall be protected.", "en", [], [])
        assert res_tr is None
        assert calls["tr"] == 1  # Fast-fail on 402: NEVER retry 3 times

        res_judge = await tj_mod.judge_translation("Article 1.", "第1条。", "en")
        assert res_judge is None
        assert calls["judge"] == 1  # Fast-fail on 402: NEVER retry twice

        with pytest.raises(analysis_llm.LlmUnavailableError) as exc_info:
            await analysis_llm.call_llm_json([{"role": "user", "content": "hi"}])
        assert calls["json"] == 1  # Fast-fail on 402: NEVER retry twice
        assert "余额不足" in str(exc_info.value) or "鉴权失败" in str(exc_info.value)
    finally:
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_multi_chunk_translate_clause_aborts_remaining_waves_on_first_402(
    session_factory, monkeypatch
) -> None:
    # Build a 20-chunk clause (~26,000 chars); when wave 1 fails with None (402), waves 2..3 must NEVER run
    long_text = "\n\n".join(
        f"Paragraph {i}. Personal data processing requires lawful transparency and accountability measures."
        for i in range(1, 260)
    )
    cid = await _seed_foreign_clause(session_factory, original_text=long_text)
    invoked = 0

    async def fake_translate(*args, **kwargs):
        nonlocal invoked
        invoked += 1
        return None

    monkeypatch.setattr(tr_mod, "_call_llm_translate", fake_translate)
    async with session_factory() as s:
        clause = await s.get(Clause, cid)
        chunks = tr_mod.split_clause_into_chunks(long_text, max_chars=tr_mod.MAX_CHUNK_CHARS)
        assert len(chunks) >= 12
        attempt = await tr_mod.translate_clause(s, clause, "EU", [])
        await s.commit()
    assert attempt.review_status == TranslationReviewStatus.NOT_TRANSLATED.value
    # Only wave 1 (<= 8 chunks) could start before abort_event halts the rest
    assert invoked <= max(4, tr_mod.DEFAULT_CONCURRENCY * 2)
    assert invoked < len(chunks)


@pytest.mark.asyncio
async def test_auto_translate_skips_oversize_clauses_without_calling_llm(
    session_factory, monkeypatch
) -> None:
    monkeypatch.setenv("CYSH_LLM_API_KEY", "sk-test-dummy-key")
    from app.core.config import get_settings

    get_settings.cache_clear()
    at_mod.reset_compensator_cooldown()

    giant_text = "Annex clause. " * 2000  # ~28,000 chars > 15,000 limit
    cid = await _seed_foreign_clause(session_factory, original_text=giant_text, with_failed_tr=True)
    llm_calls = 0

    async def forbidden_translate(*args, **kwargs):
        nonlocal llm_calls
        llm_calls += 1
        raise AssertionError("LLM must never be called for oversize clauses in background compensator")

    monkeypatch.setattr(at_mod, "translate_clause", forbidden_translate)
    try:
        res1 = await at_mod.run_due_translation_compensator_if_needed(
            session_factory, force=True, max_clause_chars=15000
        )
        assert res1["skipped_oversize"] == 1
        assert res1["processed"] == 0
        assert llm_calls == 0

        # Second run must NOT even select the oversize clause again
        res2 = await at_mod.run_due_translation_compensator_if_needed(
            session_factory, force=True, max_clause_chars=15000
        )
        assert res2["ran"] is False
        assert res2["skipped_oversize"] == 0
        assert llm_calls == 0

        async with session_factory() as s:
            cur = await s.scalar(
                select(ClauseTranslation).where(
                    ClauseTranslation.clause_id == cid,
                    ClauseTranslation.is_current.is_(True),
                )
            )
            assert cur is not None
            assert at_mod.OVERSIZE_SKIP_TAG in (cur.quality_issues or [])
    finally:
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_auto_translate_preflight_claim_prevents_crash_restart_infinite_loop(
    session_factory, monkeypatch
) -> None:
    monkeypatch.setenv("CYSH_LLM_API_KEY", "sk-test-dummy-key")
    from app.core.config import get_settings

    get_settings.cache_clear()
    at_mod.reset_compensator_cooldown()

    cid = await _seed_foreign_clause(session_factory, with_failed_tr=True)
    attempts = 0

    async def crashing_translate(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        raise RuntimeError("Simulated worker OOM crash mid-clause")

    monkeypatch.setattr(at_mod, "translate_clause", crashing_translate)
    try:
        # First run: pre-flight commits AUTO_RETRY_TAG BEFORE calling translate_clause -> crash!
        with pytest.raises(RuntimeError, match="Simulated worker OOM crash"):
            await at_mod.run_due_translation_compensator_if_needed(session_factory, force=True)
        assert attempts == 1

        # Simulate container restart (in-memory cooldown cleared!)
        at_mod.reset_compensator_cooldown()
        res2 = await at_mod.run_due_translation_compensator_if_needed(session_factory, force=True)
        assert res2["ran"] is False
        assert attempts == 1  # Crash-proof: NEVER re-selected after restart!

        async with session_factory() as s:
            cur = await s.scalar(
                select(ClauseTranslation).where(
                    ClauseTranslation.clause_id == cid,
                    ClauseTranslation.is_current.is_(True),
                )
            )
            assert cur is not None
            assert at_mod.AUTO_RETRY_TAG in (cur.quality_issues or [])
    finally:
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_auto_translate_aborts_batch_on_not_translated_and_trips_audit_breakers(
    session_factory, monkeypatch
) -> None:
    monkeypatch.setenv("CYSH_LLM_API_KEY", "sk-test-dummy-key")
    from app.core.config import get_settings

    get_settings.cache_clear()
    at_mod.reset_compensator_cooldown()

    c1 = await _seed_foreign_clause(session_factory, original_text="Article 1. Lawful transfer rule.")
    _c2 = await _seed_foreign_clause(session_factory, original_text="Article 2. Consent obligation rule.")
    calls = 0

    async def unavailable_translate(session, clause, cc, terms):
        nonlocal calls
        calls += 1
        # Simulate translate_clause returning NOT_TRANSLATED (LLM 402/unavailable)
        tr = ClauseTranslation(
            clause_id=clause.id,
            is_current=True,
            translated_text="",
            engine="llm",
            model_name="deepseek-flash",
            prompt_version=tr_mod.PROMPT_VERSION,
            quality_check_passed=False,
            quality_issues=["LLM 服务不可用或未配置密钥，未生成译文"],
            review_status=TranslationReviewStatus.NOT_TRANSLATED.value,
        )
        # Supersede preflight row
        prev = await session.scalars(
            select(ClauseTranslation).where(
                ClauseTranslation.clause_id == clause.id, ClauseTranslation.is_current.is_(True)
            )
        )
        for p in prev:
            p.is_current = False
            p.review_status = TranslationReviewStatus.SUPERSEDED.value
        session.add(tr)
        await session.flush()
        return tr

    monkeypatch.setattr(at_mod, "translate_clause", unavailable_translate)
    try:
        # 1. Batch abort on first NOT_TRANSLATED (must NOT proceed to c2!)
        res = await at_mod.run_due_translation_compensator_if_needed(session_factory, force=True, batch_size=5)
        assert res["aborted_llm_unavailable"] is True
        assert calls == 1

        # Verify c1's NOT_TRANSLATED row now carries AUTO_RETRY_TAG so it won't loop
        async with session_factory() as s:
            cur1 = await s.scalar(
                select(ClauseTranslation).where(
                    ClauseTranslation.clause_id == c1, ClauseTranslation.is_current.is_(True)
                )
            )
            assert cur1 is not None and at_mod.AUTO_RETRY_TAG in (cur1.quality_issues or [])

        # 2. Recent HTTP error circuit breaker trips when >= 5 recent http_error rows exist
        now = datetime.now(UTC)
        async with session_factory() as s:
            for _ in range(at_mod.RECENT_HTTP_ERROR_THRESHOLD):
                s.add(
                    LlmCallAudit(
                        call_id=uuid.uuid4(),
                        purpose="clause_translation",
                        model="deepseek-flash",
                        input_hash=uuid.uuid4().hex * 2,
                        redaction_mode="on",
                        redaction_hits={},
                        stage="http_error",
                        tokens_in=0,
                        tokens_out=0,
                        duration_ms=10,
                        created_at=now - timedelta(minutes=5),
                    )
                )
            await s.commit()

        res_err = await at_mod.run_due_translation_compensator_if_needed(
            session_factory, force=True, now=now
        )
        assert res_err["circuit_open"] == "recent_http_errors"
        assert res_err["ran"] is False
        assert calls == 1

        # 3. Persisted 24-hour daily budget cap trips even when recent http_errors are old
        future_now = now + timedelta(hours=2)
        async with session_factory() as s:
            for _ in range(10):
                s.add(
                    LlmCallAudit(
                        call_id=uuid.uuid4(),
                        purpose="clause_translation",
                        model="deepseek-flash",
                        input_hash=uuid.uuid4().hex * 2,
                        redaction_mode="on",
                        redaction_hits={},
                        stage="started",
                        tokens_in=0,
                        tokens_out=0,
                        duration_ms=0,
                        created_at=future_now - timedelta(hours=1),
                    )
                )
            await s.commit()

        res_cap = await at_mod.run_due_translation_compensator_if_needed(
            session_factory, force=True, now=future_now, max_daily_calls=10
        )
        assert res_cap["circuit_open"] == "daily_budget_exhausted"
        assert res_cap["ran"] is False
        assert calls == 1
    finally:
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_72h_auto_update_window_defaults_off_gates_worker_and_enforces_rbac(
    client, seed, session_factory, tmp_path, monkeypatch
) -> None:
    from app.iam import service as iam_service
    from app.iam.models import Role
    from app.ingestion.archive import ArchiveStore
    from app.sources.models import AutoUpdateWindow
    from app.sources.scheduler import is_auto_update_window_active, run_due_once

    from .conftest import PASSWORD, bearer, login
    from .helpers import make_fetcher
    from .test_pipeline import Site

    async with session_factory() as s:
        await iam_service.create_user(
            s,
            email="ops@example.com",
            display_name="运维管理员",
            password=PASSWORD,
            role=Role.OPS_ADMIN,
            org_id=None,
        )
        await s.commit()

    admin_hdr = bearer(await login(client, "admin", "admin@example.com"))
    ops_hdr = bearer(await login(client, "admin", "ops@example.com"))
    user_hdr = bearer(await login(client, "user", "a-member@example.com"))

    # 1. Default state is OFF (silent)
    r_def = await client.get("/api/admin/sites/auto-update-window", headers=admin_hdr)
    assert r_def.status_code == 200
    d_def = r_def.json()
    assert d_def["active"] is False and d_def["can_manage"] is True and d_def["remaining_seconds"] == 0

    # Ops admin can view read-only (can_manage=False) and is blocked (403) from toggling
    r_ops_get = await client.get("/api/admin/sites/auto-update-window", headers=ops_hdr)
    assert r_ops_get.status_code == 200 and r_ops_get.json()["can_manage"] is False
    r_ops_post = await client.post(
        "/api/admin/sites/auto-update-window",
        headers=ops_hdr,
        json={"enabled": True, "hours": 72},
    )
    assert r_ops_post.status_code == 403

    # User side cannot access admin gate at all
    r_usr = await client.get("/api/admin/sites/auto-update-window", headers=user_hdr)
    assert r_usr.status_code in (401, 403)

    # 2. With gate OFF, worker (respect_auto_window=True) skips scheduled sites AND auto_translate,
    #    while still allowing an explicit manual "立即检查" (run_requested=True).
    now = datetime(2026, 12, 13, 10, 0, tzinfo=UTC)
    state = Site()
    archive = ArchiveStore(tmp_path / "arch_gate")
    async with session_factory() as s:
        sched_site = SourceSite(
            country_code="SG",
            publisher="Scheduled Portal",
            language="en",
            document_type="LAW",
            entry_url="https://sched.example.org/index",
            strategy="INDEX_PAGE",
            config={"extensions": [".pdf", ".html"]},
            enabled=True,
            terms_status="approved",
            next_run_at=now - timedelta(minutes=5),
            interval_hours=168,
            run_requested=False,
        )
        manual_site = SourceSite(
            country_code="SG",
            publisher="Manual Portal",
            language="en",
            document_type="LAW",
            entry_url="https://manual.example.org/index",
            strategy="INDEX_PAGE",
            config={"extensions": [".pdf", ".html"]},
            enabled=True,
            terms_status="approved",
            next_run_at=now - timedelta(minutes=5),
            interval_hours=168,
            run_requested=True,
        )
        s.add_all([sched_site, manual_site])
        await s.commit()
        sched_id, manual_id = sched_site.id, manual_site.id

    comp_calls = 0

    async def spy_compensator(*args, **kwargs):
        nonlocal comp_calls
        comp_calls += 1
        return {"ran": False}

    monkeypatch.setattr(at_mod, "run_due_translation_compensator_if_needed", spy_compensator)

    runs_off = await run_due_once(
        session_factory,
        lambda: make_fetcher(state.handler),
        archive,
        now_fn=lambda: now,
        respect_auto_window=True,
    )
    assert runs_off == 1  # ONLY manual_site ran; sched_site stayed silent!
    assert comp_calls == 0  # Background auto_translate stayed completely silent!
    async with session_factory() as s:
        assert (await s.get(SourceSite, manual_id)).last_status == "success"
        assert (await s.get(SourceSite, sched_id)).last_status is None

    # 3. Super admin enables 72h window via API -> active=True, remaining ~72h
    r_on = await client.post(
        "/api/admin/sites/auto-update-window",
        headers=admin_hdr,
        json={"enabled": True, "hours": 72},
    )
    assert r_on.status_code == 200
    d_on = r_on.json()
    assert d_on["active"] is True and d_on["duration_hours"] == 72 and d_on["remaining_seconds"] > 71 * 3600

    # Set exact enabled_until = now + 72h to test active vs expired boundary deterministically
    async with session_factory() as s:
        row = await s.get(AutoUpdateWindow, "global")
        row.enabled_until = now + timedelta(hours=72)
        await s.commit()

    active_now, _ = await is_auto_update_window_active(session_factory, now + timedelta(hours=71))
    assert active_now is True
    active_expired, _ = await is_auto_update_window_active(session_factory, now + timedelta(hours=72, seconds=1))
    assert active_expired is False

    # Within 72h window: scheduled site AND background compensator run cleanly
    runs_on = await run_due_once(
        session_factory,
        lambda: make_fetcher(state.handler),
        archive,
        now_fn=lambda: now + timedelta(hours=1),
        respect_auto_window=True,
    )
    assert runs_on == 1
    assert comp_calls == 1
    async with session_factory() as s:
        assert (await s.get(SourceSite, sched_id)).last_status == "success"

    # 4. Super admin disables window early -> immediately back to OFF
    r_off = await client.post(
        "/api/admin/sites/auto-update-window",
        headers=admin_hdr,
        json={"enabled": False},
    )
    assert r_off.status_code == 200 and r_off.json()["active"] is False and r_off.json()["remaining_seconds"] == 0

