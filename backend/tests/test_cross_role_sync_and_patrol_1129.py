# ruff: noqa: E501
"""Regression tests for 5-role cross-page caliber synchronization, 30-day manual site check
reminder loop, revisit last_error protection, and background auto-translation compensator."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.admission.models import AdmissionEntry, AdmissionProject
from app.iam import service as iam_service
from app.iam.models import Role
from app.ingestion.archive import ArchiveStore
from app.ingestion.fetcher import BlockedError
from app.ingestion.models import Clause, Document, DocumentVersion
from app.ingestion.pipeline import ingest_site
from app.knowledge.auto_translate import (
    AUTO_RETRY_TAG,
    reset_compensator_cooldown,
    run_due_translation_compensator_if_needed,
)
from app.knowledge.graph_verify import clean_verify_note
from app.knowledge.models import ClauseTranslation
from app.sources.attention import attention_of
from app.sources.models import SourceSite
from app.sources.scheduler import claim_due_site
from app.updates.models import RegulatoryDiscovery

from .conftest import PASSWORD, bearer, login


def test_manual_check_30d_attention_and_verify_note_scrubber():
    now = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
    # 1. Manual check within 30 days raises NO alarm even if historical consecutive_failures >= 3
    assert (
        attention_of(
            enabled=True,
            terms_status="approved",
            consecutive_failures=9,
            last_run_at=now - timedelta(days=20),
            interval_hours=168,
            now=now,
            manual_check_mode=True,
            manual_checked_at=(now - timedelta(days=29, hours=23)).isoformat(),
            manual_check_interval_days=30,
        )
        is None
    )
    # 2. Exactly at 30 days, automatic reminder fires for the administrator!
    due_msg = attention_of(
        enabled=True,
        terms_status="approved",
        consecutive_failures=0,
        last_run_at=now - timedelta(days=31),
        interval_hours=168,
        now=now,
        manual_check_mode=True,
        manual_checked_at=(now - timedelta(days=30)).isoformat(),
        manual_check_interval_days=30,
    )
    assert due_msg is not None and "30 天" in due_msg and "人工核查" in due_msg

    # 3. Missing manual_checked_at immediately prompts initial confirmation
    init_msg = attention_of(
        enabled=True,
        terms_status="approved",
        consecutive_failures=0,
        last_run_at=None,
        interval_hours=168,
        now=now,
        manual_check_mode=True,
        manual_checked_at=None,
        manual_check_interval_days=30,
    )
    assert init_msg is not None and "30 天" in init_msg

    # 4. clean_verify_note strips raw 'unsure' / 'unsupported' without corrupting lowercase English quotes
    cleaned = clean_verify_note(
        '条款原文出现 "additional obligations for certain public bodies"，陈述未指明主体，故为unsure'
    )
    assert "unsure" not in cleaned.lower()
    assert "待人工确认" in cleaned
    assert "additional obligations for certain public bodies" in cleaned


async def test_manual_site_check_loop_scheduler_skip_and_parsed_doc_error_shield(
    client, seed, session_factory, tmp_path
):
    now = datetime.now(UTC)
    async with session_factory() as s:
        await iam_service.create_user(
            s,
            email="ops-sync@example.com",
            display_name="运维专员",
            password=PASSWORD,
            role=Role.OPS_ADMIN,
            org_id=None,
        )
        site = SourceSite(
            country_code="SG",
            publisher="新加坡个人数据保护委员会（PDPC）",
            language="en",
            document_type="LAW",
            entry_url="https://www.pdpc.gov.sg/legislation-and-guidelines",
            strategy="INDEX_PAGE",
            enabled=True,
            terms_status="approved",
            terms_approval_scope="production",
            consecutive_failures=9,
            last_status="failed",
            next_run_at=now - timedelta(hours=2),
        )
        s.add(site)
        await s.flush()
        doc = Document(
            site_id=site.id,
            country_code="SG",
            title="Personal Data Protection Act 2012",
            source_url="https://www.pdpc.gov.sg/pdpa.pdf",
            document_type="LAW",
            language="en",
            relevance="relevant",
            last_error="robots.txt 不允许抓取或无法确认: https://www.pdpc.gov.sg/pdpa.pdf",
        )
        s.add(doc)
        await s.flush()
        ver = DocumentVersion(
            document_id=doc.id,
            version_no=1,
            parse_revision=1,
            content_hash="b" * 64,
            archive_path="SG/pdpa.pdf",
            size_bytes=512,
            mime_type="application/pdf",
            final_url="https://www.pdpc.gov.sg/pdpa.pdf",
            state="parsed",
            legal_status="in_force",
            review_status="approved",
        )
        s.add(ver)
        await s.flush()
        cl1 = Clause(
            version_id=ver.id,
            ordinal=1,
            clause_number="1",
            original_text="1. (1) — 2026 %",
            text_hash="1" * 64,
            language="en",
            needs_review=False,
        )
        cl2 = Clause(
            version_id=ver.id,
            ordinal=2,
            clause_number="26D",
            original_text="An organisation must notify the Commission as soon as practicable and no later than 3 calendar days after assessing a notifiable data breach.",
            text_hash="2" * 64,
            language="en",
            needs_review=False,
        )
        s.add_all([cl1, cl2])
        # Out-of-scope unparsed discovery must NOT pollute ops_admin pending_updates or 30d intake!
        out_doc = Document(
            site_id=site.id,
            country_code="MA",
            title="Décret relatif à la police de l'environnement",
            source_url="https://www.sgg.gov.ma/2_14_782.pdf",
            document_type="REGULATION",
            language="fr",
            relevance="out_of_scope",
        )
        s.add(out_doc)
        await s.flush()
        s.add(
            RegulatoryDiscovery(
                site_id=site.id,
                document_id=out_doc.id,
                country_code="MA",
                source_url=out_doc.source_url,
                title=out_doc.title,
                discovered_at=now - timedelta(days=5),
                last_seen_at=now - timedelta(days=5),
            )
        )
        entry = AdmissionEntry(
            country_code="SG",
            name_zh="新加坡陆路交通局车辆型式批准",
            category="vehicle_approval",
            authority_zh="新加坡陆路交通管理局（LTA）",
            summary_zh="实车投放前取得型式批准。",
            evidence_clause_id=cl2.id,
            evidence_quote=cl2.original_text,
            review_status="approved",
        )
        s.add(entry)
        await s.flush()
        s.add(
            AdmissionProject(
                org_id=seed["org_a"].id,
                entry_id=entry.id,
                title="新加坡车型准入申报",
                applicant="星途汽车",
                vehicle_model="QH-S9",
            )
        )
        site_id = site.id
        doc_id = doc.id
        cl1_id = cl1.id
        cl2_id = cl2.id
        await s.commit()

    sup_hdr = bearer(await login(client, "admin", "admin@example.com"))
    ops_hdr = bearer(await login(client, "admin", "ops-sync@example.com"))

    # Before switching to manual check: attention_sites_total == 1, foreign_clauses_total == 2, translated == 0 (0.0%, NOT masked as 100%!)
    ck0 = (await client.get("/api/admin/cockpit/overview", headers=sup_hdr)).json()
    assert ck0["operations"]["attention_sites_total"] == 1
    assert ck0["headline"]["foreign_clauses_total"] == 2
    assert ck0["headline"]["translated_clauses_total"] == 0
    assert ck0["headline"]["translation_coverage_pct"] == 0.0

    # ops_admin posture pending_updates matches /updates/sla (0, NOT 1 from out-of-scope discovery!)
    ops_posture = (await client.get("/api/admin/knowledge/posture", headers=ops_hdr)).json()
    sla_res = (await client.get("/api/admin/updates/sla", headers=ops_hdr)).json()
    assert ops_posture["operations"]["pending_updates"] == sla_res["pending_updates"] == 0
    assert sla_res["intake"]["pending"] == 0

    # ops_admin confirms 30-day manual check -> clears attention + clears stale last_error on parsed doc + skips scheduler!
    r_mc = await client.post(
        f"/api/admin/sites/{site_id}/manual-check",
        headers=ops_hdr,
        json={"enabled_manual_mode": True, "interval_days": 30, "note": "官方防爬限制，今日人工核对无新增法规"},
    )
    assert r_mc.status_code == 200, r_mc.text
    mc_body = r_mc.json()
    assert mc_body["manual_check_mode"] is True
    assert mc_body["manual_due"] is False
    assert mc_body["attention"] is None

    # Scheduler skips manual-check site unless run_requested=True
    assert await claim_due_site(session_factory, now + timedelta(days=10)) is None

    # Stale last_error on parsed doc was cleared, AND future revisit BlockedError does NOT re-dirty parsed doc!
    async with session_factory() as s:
        refreshed_doc = await s.get(Document, doc_id)
        assert refreshed_doc is not None and refreshed_doc.last_error is None

    class _BlockedRevisitFetcher:
        async def get(self, url, **kwargs):
            if url.endswith(".pdf"):
                raise BlockedError("robots.txt 不允许抓取或无法确认")
            from types import SimpleNamespace

            return SimpleNamespace(
                url=url,
                content=b'<a href="https://www.pdpc.gov.sg/pdpa.pdf">PDPA</a>',
                mime="text/html",
                etag=None,
                last_modified=None,
                not_modified=False,
            )

    await ingest_site(
        session_factory,
        _BlockedRevisitFetcher(),  # type: ignore[arg-type]
        ArchiveStore(tmp_path / "arch"),
        site_id,
        trigger="manual",
    )
    async with session_factory() as s:
        still_clean = await s.get(Document, doc_id)
        assert still_clean is not None and still_clean.last_error is None

    # Background auto-translation compensator deterministically classifies numeric-only cl1 ('not_called') even without LLM key!
    reset_compensator_cooldown()
    comp_res = await run_due_translation_compensator_if_needed(
        session_factory, force=True, batch_size=10
    )
    assert comp_res["ran"] is True and comp_res["skipped_non_translatable"] == 1
    async with session_factory() as s:
        tr1 = await s.scalar(
            select(ClauseTranslation).where(
                ClauseTranslation.clause_id == cl1_id, ClauseTranslation.is_current.is_(True)
            )
        )
        assert tr1 is not None and tr1.engine == "none" and tr1.model_name == "not_called"
        # Also verify AUTO_RETRY_TAG prevents infinite retry loops on human-review clauses
        s.add(
            ClauseTranslation(
                clause_id=cl2_id,
                is_current=True,
                translated_text="组织须通知委员会",
                engine="llm",
                model_name="test",
                prompt_version="translate-v13",
                quality_check_passed=False,
                quality_issues=["译文缺失原文数字或比例: 3", AUTO_RETRY_TAG],
                review_status="translation_failed",
            )
        )
        await s.commit()

    comp_res2 = await run_due_translation_compensator_if_needed(
        session_factory, force=True, batch_size=10
    )
    assert comp_res2["processed"] == 0

    # Cockpit foreign_clauses_total now excludes non-translatable cl1 ('not_called') and matches /countries pending_translations_count (1 == 1)!
    countries_after = (await client.get("/api/admin/knowledge/countries", headers=sup_hdr)).json()
    sg_pending = next(c["pending_translations_count"] for c in countries_after if c["country_code"] == "SG")

    # Super-admin AgentStudio admission-projects ledger matches Cockpit admission_projects_total (1 == 1), while ops_admin gets 403!
    r_adm_ops = await client.get("/api/admin/agent-studio/admission-projects", headers=ops_hdr)
    assert r_adm_ops.status_code == 403
    r_adm_sup = await client.get("/api/admin/agent-studio/admission-projects", headers=sup_hdr)
    assert r_adm_sup.status_code == 200
    adm_rows = r_adm_sup.json()
    ck_after = (await client.get("/api/admin/cockpit/overview", headers=sup_hdr)).json()
    assert ck_after["headline"]["foreign_clauses_total"] - ck_after["headline"]["translated_clauses_total"] == sg_pending == 1
    assert len(adm_rows) == ck_after["headline"]["admission_projects_total"] == 1
    assert ck_after["operations"]["manual_check_sites_total"] == 1
    assert ck_after["operations"]["attention_sites_total"] == 0


def test_cleaner_verifier_symmetry_and_numeric_token_invariants():
    from app.ingestion.noise import clean_text, clean_translation
    from app.knowledge.legal_terms import is_stopword_term
    from app.knowledge.numeric_integrity import amounts, is_numeric_only, tokens

    # 1. Fullwidth CJK commas ('，', '、') do not fuse adjacent citation numbers under NFKC
    assert tokens("（出处：BGBl. I 2012，734 - 740）") == {
        ("2012", False),
        ("734", False),
        ("740", False),
    }
    assert tokens("DORS/90-326，345；50,000") == {
        ("90", False),
        ("326", False),
        ("345", False),
        ("50000", False),
    }

    # 2. Same-line currency matching & French lowercase 'ils' disambiguation
    assert amounts("auxquels ils 7.3 s'appliquent") == set()
    assert amounts("ILS 7.3") == {("ILS", "7.3")}
    assert amounts("5 Subseksyen 9(1) Akta 709\n£ Bahagian II") == set()
    assert amounts("Article 15 $50,000") == {("DOLLAR_UNSPECIFIED", "50000")}

    # 3. Code/omission stubs need no translation
    assert is_numeric_only("RSP-100")
    assert is_numeric_only("19. 31[xxxxx]")

    # 4. Legislative cross-reference phrases are never statutory defined terms
    assert is_stopword_term("following subsection")
    assert is_stopword_term("the preceding paragraph")
    assert not is_stopword_term("personal data")

    # 5. Symmetric stripping of web toolbars, gazette footers, and multi-language trailing headings
    nl_src = (
        "Artikel 4c\nDe Dienst Wegverkeer verricht haar taken.\n"
        "Paragraaf 3. De organen\nToon relaties in LiDO\n"
        "Maak een permanente link\nDruk het regelingonderdeel af\nSla het regelingonderdeel op"
    )
    assert "Paragraaf 3" not in clean_text(nl_src)
    assert "LiDO" not in clean_text(nl_src)

    kr_src = "제28조 개인정보처리자는 필요한 교육을 실시하여야 한다.\n제3절 가명정보의 처리에 관한 특례 <신설 2020. 2. 4.>"
    assert "제3절" not in clean_text(kr_src)

    se_src = "Ett tillstånd får inte återkallas enligt detta kapitel.\n13 kap. Straff"
    assert "13 kap." not in clean_text(se_src)

    za_src = "24. Jurisdiksie van die hof.\nHOOFSTUK 4"
    assert "HOOFSTUK 4" not in clean_text(za_src)

    fr_src = (
        "Article 70\nLes dispositions du présent décret sont applicables.\n"
        "Titre II : TRAITEMENTS RELEVANT DU RÈGLEMENT (UE) 2016/679 DU 27 AVRIL 2016\n"
        "(Articles 71 à 128)"
    )
    fr_zh = (
        "第70条 本法令的规定予以适用。\n"
        "第二编 适用2016年4月27日欧盟第2016/679号条例的个人数据处理\n"
        "（第71条至第128条）"
    )
    assert "2016" not in clean_text(fr_src)
    assert "2016" not in clean_translation(fr_zh)
