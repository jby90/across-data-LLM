"""Permanent regression tests for all root-cause defects uncovered during the
2026-11-30 Stage-1 exhaustive verification campaign (T1/T2/T3-B/T4/T7/T8):
1. Fixed-cell comb fields advertise exact cell count in `max_chars` while keeping `store_chars = 4000`.
2. LTR documents/annexes quoting Arabic field labels or statute titles stay LTR (`rtl=False`),
   while genuinely Arabic documents stay RTL (`rtl=True`).
3. `GET /api/admin/opinion/digest-config` cold-first-call returns 200 (zero MissingGreenlet 500).
4. Translation Gate 4 intercepts truncated `__CYSH_*` prefixes (`__CYSH_LITER`) and Gate 6
   intercepts O(N) LLM repetition loops without regex backtracking; pure-punctuation fragments
   bypass LLM cleanly as `not_called`.
5. `classify_topic_and_weight` recognizes French/Spanish/Korean/GDPR personal-data & NIS2 statutes.
6. `question_basis._graph_cards` preserves numbered-article priority and falls back cleanly to
   verified `clause_id` citations (`相关条文`) for unnumbered statutes (e.g. UK DPA 2018 / QA PDPL)
   and to full verified data nodes when a country has no standalone `personal_data` topic doc.
"""

from __future__ import annotations

import uuid

from app.analysis import document_templates as dt
from app.analysis import question_basis as qb
from app.forms import service as form_service
from app.forms.pdf_fill import list_fields
from app.ingestion.phase1_mysql_import import classify_topic_and_weight
from app.knowledge.translator import _has_repetition_loop, verify_translation

from .conftest import bearer, login


def test_fixed_cell_comb_fields_match_exact_cells_across_all_official_forms():
    cat = form_service.catalog()
    checked = 0
    for code, form in cat.items():
        if form.get("kind") == "docx":
            continue
        path = form_service.OFFICIAL / form["file"]
        fields = {
            f.key: f
            for f in (form_service.fixed_fields(form) or list_fields(path.read_bytes()))
        }
        for sec in form["sections"]:
            for it in sec["items"]:
                if it["kind"] != "text" or not it.get("pdf_key"):
                    continue
                f = fields.get(it["pdf_key"])
                if f is not None and f.cells and not f.rules:
                    checked += 1
                    assert it["max_chars"] == f.cells, (
                        f"{code}.{it['id']} has cells={f.cells} but max_chars={it['max_chars']}"
                    )
                    assert it["store_chars"] == 4000
    assert checked >= 35


def test_rtl_detection_ignores_quoted_arabic_table_cells_but_keeps_real_arabic_rtl():
    ltr_annex_blocks = [
        {"type": "title", "text": "Official Form Continuation Sheet"},
        {"type": "paragraph", "text": "Official Form Reference: EG_GOEIC_IMPORTER (2024-01)"},
        {"type": "heading", "text": "Full Declared Content of Continued Fields"},
        {
            "type": "table",
            "head": ["Ref.", "Official Form Field", "Full Declared Content"],
            "rows": [["#1", "انا الموقع على هذا", "Xingtu Auto Connected Vehicle Declaration"]],
        },
    ]
    assert dt._blocks_have_arabic(ltr_annex_blocks, "Continuation Sheet — EG_GOEIC_IMPORTER") is False

    real_arabic_blocks = [
        {"type": "title", "text": "طلب اعتماد نموذجي للمركبات المتصلة"},
        {"type": "heading", "text": "الأساس القانوني ومجال التطبيق"},
        {"type": "paragraph", "text": "تلتزم الشركة بأحكام قانون حماية البيانات الشخصية رقم 13 لسنة 2016."},
    ]
    assert dt._blocks_have_arabic(real_arabic_blocks, "TN_ATTT") is True


def test_translation_gate_catches_truncated_cysh_sentinel_and_repetition_loop():
    orig = (
        "Section 15.05: The company must publish recall notices on its website "
        "within 60 days and retain records for 15 years in accordance with SOR/2009-33."
    )
    truncated_leak = (
        "第15.05条：公司须在60日内在其网站发布召回通知，并依照SOR/2009-33保存记录15年。__CYSH_LITER"
    )
    ok, issues, _ = verify_translation(orig, truncated_leak, [])
    assert not ok
    assert any("占位符" in i or "占位标记" in i for i in issues), issues

    unit = "SOR/2009-33，第1条 SOR/2011-264，第3条 SOR/2013-117，第5条 "
    loop_text = "第15.05条：公司须在60日内发布召回通知并保存记录15年。" + unit * 6
    assert _has_repetition_loop(loop_text) is True
    assert _has_repetition_loop("正常法条文本不会触发复读循环。" * 2) is False
    ok2, issues2, _ = verify_translation(orig, loop_text, [])
    assert not ok2
    assert any("重复循环" in i for i in issues2), issues2


def test_classify_topic_recognizes_multilingual_data_protection_and_nis2_statutes():
    cases = [
        (
            "1978年1月6日第78-17号关于信息技术、档案和自由的法律",
            "Loi n° 78-17 du 6 janvier 1978 relative à l'informatique, aux fichiers et aux libertés",
            "personal_data",
        ),
        ("2012年第1581号法定法", "Ley Estatutaria 1581 de 2012", "personal_data"),
        ("GDPR 指南", "A guide to the data — protection principles", "personal_data"),
        ("位置信息保护及利用法", "위치정보의 보호 및 이용 등에 관한 법률", "personal_data"),
        (
            "2024年第138号立法法令：实施欧盟NIS2指令",
            "Decreto Legislativo 4 settembre 2024, n. 138 (Recepimento della direttiva NIS2)",
            "cybersecurity",
        ),
    ]
    for zh, orig, expect_topic in cases:
        topic, _ = classify_topic_and_weight(zh, orig, "", "LAW", "LAW")
        assert topic == expect_topic, (zh, orig, topic)


async def test_get_opinion_digest_config_cold_first_call_returns_200(client, seed, monkeypatch):
    from app.iam import cockpit_router as cr
    from app.knowledge import cache_sync
    from app.knowledge import whitepaper_router as wpr

    tok = await login(client, "admin", "admin@example.com")
    r = await client.get("/api/admin/opinion/digest-config", headers=bearer(tok))
    assert r.status_code == 200, r.text
    body = r.json()
    assert "enabled" in body and "updated_at" in body

    # Also verify cockpit overview never invokes blocking whitepaper_router.current_hash when keeper_active=True
    async def _forbid_current_hash(*_a, **_kw):
        raise AssertionError("cockpit_overview must not invoke blocking current_hash when keeper_active=True")

    cr._KB_POSTURE_CACHE.clear()
    wpr._hash_cache.clear()
    monkeypatch.setattr(cache_sync, "keeper_active", True)
    monkeypatch.setattr(wpr, "current_hash", _forbid_current_hash)
    rc = await client.get("/api/admin/cockpit/overview", headers=bearer(tok))
    assert rc.status_code == 200, rc.text


async def test_question_basis_falls_back_cleanly_for_unnumbered_verified_clauses(monkeypatch):
    from types import SimpleNamespace

    from app.knowledge import whitepaper_graph as W

    cid_unnumbered = uuid.uuid4()
    did = uuid.uuid4()
    fake_node = SimpleNamespace(
        id=uuid.uuid4(),
        name_zh="指定数据保护官（DPO）义务",
        document_id=did,
        evidence_clause_id=cid_unnumbered,
        attributes={},
    )

    async def fake_pools(_s, _cc):
        return (
            {"governance": [fake_node]},
            {str(did): ("core", "personal_data")},
            None,
        )

    async def fake_cite(_s, _n):
        return {
            "law": "2018年数据保护法",
            "article": "",
            "document_id": str(did),
            "clause_id": str(cid_unnumbered),
        }

    monkeypatch.setattr(W, "requirement_pools", fake_pools)
    monkeypatch.setattr(W, "citation_of", fake_cite)
    cards = await qb._graph_cards(None, "GB", ["security_officer"])  # type: ignore[arg-type]
    assert len(cards["security_officer"]) == 1
    c0 = cards["security_officer"][0]
    assert c0["law"] == "《2018年数据保护法》"
    assert c0["article"] == "相关条文"
    assert c0["clause_id"] == str(cid_unnumbered)


def test_rtl_pure_latin_cells_preserve_ltr_order_while_arabic_keeps_bidi():
    from app.analysis.pdf_renderer import _text as pdf_text
    from app.analysis.report_exporter import _w_p

    latin_addr = "Elgazala Technopark, Building B3, 2088 Ariana"
    p_latin = _w_p(latin_addr, rtl=True)
    assert "<w:bidi/>" not in p_latin
    assert "<w:rtl/>" not in p_latin
    assert "<w:jc w:val='right'/>" in p_latin
    assert latin_addr in p_latin

    mixed_ar = "تلتزم الشركة (QH-S9) بمتطلبات الاعتماد في Elgazala Technopark, Building B3, 2088 Ariana"
    p_mixed = _w_p(mixed_ar, rtl=True)
    assert "<w:bidi/>" in p_mixed
    assert "<w:rtl/>" in p_mixed
    assert f"\u200e{latin_addr}\u200e" in p_mixed

    rendered = pdf_text(f"العنوان: {latin_addr}", base_dir="rtl")
    assert f"\u2066{latin_addr}\u2069" in rendered


async def test_foreign_letter_surgical_single_block_repair_clears_cjk_bpe_slip(monkeypatch):
    from types import SimpleNamespace

    from app.admission import foreign_letter as fl

    src_blocks = [
        {"type": "title", "text": "电信终端设备型式认证申请书"},
        {"type": "paragraph", "text": "本企业依法向国家电信研究院申请电信终端及无线电设备型式认证。"},
    ]
    calls: list[dict] = []

    async def fake_llm(messages, *, temperature=0.1, max_tokens=8192):
        calls.append({"temp": temperature, "n_blocks": messages[-1]["content"]})
        if len(calls) <= 3:
            # Simulate stubborn BPE token slip on block 2 across all 3 slice attempts
            return SimpleNamespace(
                data={
                    "blocks": [
                        {"type": "title", "text": "طلب اعتماد نموذجي لأجهزة الاتصالات الطرفية"},
                        {"type": "paragraph", "text": "تتقدم الشركة بطلب اعتماد نموذجي لل终端ات اللاسلكية."},
                    ]
                }
            )
        # Surgical single-block retry on block 2 succeeds cleanly
        return SimpleNamespace(
            data={
                "blocks": [
                    {
                        "type": "paragraph",
                        "text": "تتقدم الشركة بطلب اعتماد نموذجي للأجهزة الطرفية واللاسلكية.",
                    }
                ]
            }
        )

    monkeypatch.setattr(fl, "call_llm_json", fake_llm)
    out_blocks, replaced = await fl._translate_block_slice(
        src_blocks, "ar", "Arabic", "CERT Tunisia", [], "[Applicant]"
    )
    assert replaced is False
    assert len(out_blocks) == 2
    assert not fl._CJK_RE.search(out_blocks[1]["text"])
    assert [c["temp"] for c in calls[:3]] == [0.1, 0.25, 0.4]
    assert len(calls) == 4


async def test_english_report_executive_banner_matches_llm_translated_company_and_scenario():
    from types import SimpleNamespace

    from app.analysis import english_report as er

    comp_zh = "星途智行汽车科技有限公司"
    scn_zh = "智能网联乘用车车联网遥测与跨境云平台同步；跨境远程故障诊断与OTA升级"
    zh_blocks = [
        {"type": "title", "text": "数据保护影响评估（DPIA）"},
        {
            "type": "table",
            "head": ["项目", "内容"],
            "rows": [
                ["数据发出方（数据控制者）", comp_zh],
                ["业务场景", scn_zh],
            ],
        },
    ]
    slots = er._collect_translatable_slots(zh_blocks)
    tr_map = {
        "数据保护影响评估（DPIA）": "Personal Data Protection Impact Assessment (DPIA) Report",
        "项目": "Item",
        "内容": "Content",
        "数据发出方（数据控制者）": "Data Exporter (Data Controller)",
        comp_zh: "Xingtu Zhixing Automotive Technology Co., Ltd.",
        "业务场景": "Business Scenario",
        scn_zh: "Connected vehicle telematics synchronization, remote diagnostics and OTA upgrades",
    }
    fake_cached = SimpleNamespace(report={"strings": [tr_map[s] for s in slots]})

    class FakeSession:
        async def scalar(self, _stmt):
            return fake_cached

    fake_task = SimpleNamespace(
        id=uuid.uuid4(),
        org_id=uuid.uuid4(),
        vehicle_model="QH-S9-SG",
        scenario_type=scn_zh,
    )
    en_blocks, _, _ = await er.build_english_doc_blocks(
        FakeSession(),  # type: ignore[arg-type]
        fake_task,  # type: ignore[arg-type]
        "dpia",
        zh_blocks,
        {
            "source_country": "中国",
            "recipient_country": "新加坡",
            "company_name": comp_zh,
            "vehicle_model": "QH-S9-SG",
            "scenario": scn_zh,
        },
        [],
        force_llm=False,
    )
    banner_rows = dict(en_blocks[1]["rows"])
    assert banner_rows["Data Controller / Exporter"] == "Xingtu Zhixing Automotive Technology Co., Ltd."
    assert (
        banner_rows["Business Scenario & Stage"]
        == "Connected vehicle telematics synchronization, remote diagnostics and OTA upgrades"
    )

    from app.analysis import multilingual_report as mr

    fake_ml_cached = SimpleNamespace(
        report={
            "strings": [
                *(tr_map[s] for s in slots),
                "Conflicting Alt Company Name Co., Ltd.",
                "Conflicting Alt Scenario",
            ]
        }
    )

    class FakeMlSession:
        async def scalar(self, _stmt):
            return fake_ml_cached

    it_blocks, _, _ = await mr.build_multilingual_doc_blocks(
        FakeMlSession(),  # type: ignore[arg-type]
        fake_task,  # type: ignore[arg-type]
        "dpia",
        zh_blocks,
        {
            "source_country": "中国",
            "recipient_country": "新加坡",
            "company_name": comp_zh,
            "vehicle_model": "QH-S9-SG",
            "scenario": scn_zh,
        },
        [],
        lang="it",
        force_llm=False,
    )
    it_banner_vals = [row[1] for row in it_blocks[1]["rows"]]
    assert "Xingtu Zhixing Automotive Technology Co., Ltd." in it_banner_vals
    assert "Conflicting Alt Company Name Co., Ltd." not in it_banner_vals
