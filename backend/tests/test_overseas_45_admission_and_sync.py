"""回归测试：45 国海外准入全覆盖、新增 9 套官方原表（含 OOXML 命名空间保真与多语种续表）与 46 国合规生成同步。"""

from __future__ import annotations

import json
import zipfile
from xml.etree import ElementTree as ET

import pypdfium2 as pdfium
import pytest

from .conftest import bearer, login

NEW_FORM_CODES = (
    "ZA_IR_PRIOR_AUTH",
    "ZA_IR_IO_REG",
    "ZA_IR_SCN1",
    "ES_AEPD_ACCESO",
    "ES_AEPD_OPOSICION",
    "FR_CNIL_REGISTRE",
    "BR_ANPD_CIS",
    "JP_PPC_BREACH",
    "SE_TS_AV_TRAFFIC",
)

ALL_45_OVERSEAS = {
    "AE", "AR", "AU", "BD", "BE", "BR", "CA", "CO", "DE", "DZ", "EG", "ES", "EU", "FR", "GB",
    "ID", "IL", "IN", "IT", "JP", "KG", "KR", "KW", "KZ", "LB", "MA", "MX", "MY", "NG", "NL",
    "OM", "PE", "PH", "PK", "PL", "QA", "RU", "SA", "SE", "SG", "TH", "TN", "TR", "VN", "ZA",
}


def test_nine_new_official_forms_catalog_sha256_version_and_zero_jargon():
    from app.forms import service
    from app.forms.models import FormInstance

    service.catalog.cache_clear()
    cat = service.catalog()
    assert len(cat) >= 29
    ver_limit = FormInstance.__table__.c.form_version.type.length
    for code in NEW_FORM_CODES:
        assert code in cat, f"Missing registered official form: {code}"
        f = cat[code]
        assert len(str(f.get("version") or "")) <= ver_limit
        dumped = json.dumps(f, ensure_ascii=False, default=str)
        assert "OCR" not in dumped and "乱码" not in dumped


def test_docx_official_forms_preserve_inner_xml_namespaces_and_japanese_text():
    """回归：official_docx._serialise 必须保留内嵌图片/图形的 xmlns:a / xmlns:pic 命名空间，
    且日语官方原表 foreign_only=True 时保留日文假名与全角标点。"""
    from app.forms import service

    facts = {
        "company_name": "Qiheng Intelligent Mobility GmbH",
        "company_address": "120 Innovation Parkway, Tokyo",
        "company_city": "Tokyo",
        "company_postcode": "100-0001",
        "company_reg_no": "2024/889102/07",
        "company_phone": "+81 3 5555 0198",
        "company_email": "compliance@qiheng-mobility.com",
        "legal_rep_name": "Li Ming",
        "contact_name": "Zhang Wei",
        "dpo_name": "Zhang Wei",
        "dpo_phone": "+55 11 5555 0198",
        "dpo_email": "dpo@qiheng-mobility.com",
    }

    # 1. Brazil ANPD DOCX (embeds ANPD logo using local xmlns:a / xmlns:pic)
    br_bytes, br_rep, _ = service.render(
        service.get_form("BR_ANPD_CIS"),
        {"company_state": "SP", "date_occurred": "10/12/2026"},
        facts,
        foreign_only=True,
    )
    assert len(br_rep.placed) >= 10
    with zipfile.ZipFile(io_bytes(br_bytes)) as zf:
        root = ET.fromstring(zf.read("word/document.xml"))
        assert root is not None

    # 2. Japan PPC DOCX (Japanese Kanji + Kana preserved without ASCII-punctuation mangling)
    jp_note = "2026年12月10日、コネクテッド車両向け基盤にて不正アクセス試行を検知しました。"
    jp_bytes, jp_rep, _ = service.render(
        service.get_form("JP_PPC_BREACH"),
        {"incident_timeline": jp_note},
        facts,
        foreign_only=True,
    )
    assert len(jp_rep.placed) >= 4
    with zipfile.ZipFile(io_bytes(jp_bytes)) as zf:
        xml_bytes = zf.read("word/document.xml")
        ET.fromstring(xml_bytes)
        assert jp_note in xml_bytes.decode("utf-8")

    # 3. Sweden Transportstyrelsen AV DOCX
    se_bytes, se_rep, _ = service.render(
        service.get_form("SE_TS_AV_TRAFFIC"),
        {"ch2_traffic_signals": "Redundant dual cameras with deterministic stop fallback."},
        facts,
        foreign_only=True,
    )
    assert len(se_rep.placed) >= 1
    with zipfile.ZipFile(io_bytes(se_bytes)) as zf:
        ET.fromstring(zf.read("word/document.xml"))


def io_bytes(b: bytes):
    import io

    return io.BytesIO(b)


def test_spanish_official_form_overflow_uses_native_spanish_annex():
    from app.forms import service

    es_form = service.get_form("ES_AEPD_ACCESO")
    # Pick a short field to intentionally trigger native Spanish continuation sheet
    short_item = next(
        it for s in es_form["sections"] for it in s["items"] if it["kind"] == "text" and (it.get("max_chars") or 99) <= 10
    )
    pdf_bytes, _, _ = service.render(
        es_form,
        {short_item["id"]: "Datos de telemetria conectados de vehiculos electricos para verificacion integral"},
        {"company_name": "Qiheng Mobility S.L."},
        allow_annex=True,
        foreign_only=True,
    )
    doc = pdfium.PdfDocument(pdf_bytes)
    assert len(doc) >= 2
    p1 = doc[0].get_textpage().get_text_bounded() or ""
    p_last = doc[len(doc) - 1].get_textpage().get_text_bounded() or ""
    assert "Anexo" in p1 or "#1" in p1
    assert "Anexo complementario" in p_last
    doc.close()


def test_portals_catalogue_covers_all_45_overseas_countries_with_valid_schema():
    from app.admission import engine
    from app.admission.router import _portals_catalogue

    _portals_catalogue.cache_clear()
    portals = _portals_catalogue()
    assert len(portals) >= 100
    countries = {p["country"] for p in portals}
    assert ALL_45_OVERSEAS <= countries
    pilot_5 = {"EG", "LB", "MA", "SG", "TN"}
    for p in portals:
        assert p["authority_zh"] and p["site"].startswith("https://")
        assert p.get("channel") in ("online_portal", "hybrid", "paper_or_email")
        links = p.get("links") or []
        if p["country"] not in pilot_5:
            assert links, f"Expanded portal without links: {p}"
        for lk in links:
            assert lk.get("label") and lk.get("url", "").startswith("https://")
        # Ensure engine.route_steps never raises KeyError on any portal record
        steps = engine.route_steps(
            {
                "name_zh": "测试准入事项",
                "authority_zh": p["authority_zh"],
                "portal": p,
                "steps": [],
                "profile": {},
            },
            [],
        )
        assert isinstance(steps, list)


def test_admission_names_is_law_recognizes_lowercase_statute_and_decree():
    from app.admission import names

    for dtype in ("statute", "law", "regulation", "decree", "act", "code", "directive", "STATUTE", "LAW"):
        assert names.is_law("00000000-0000-0000-0000-000000000000", dtype, None) is True


def test_compliance_generation_generalized_for_expanded_countries():
    from app.analysis import doc_sections, document_basis

    # 1. Official forms & basis_kind automatically pick up South Africa export form
    za_forms = document_basis.official_forms("ZA", "source")
    assert any(f["code"] == "ZA_IR_PRIOR_AUTH" for f in za_forms)
    kind, label = document_basis.basis_kind("declaration", {"source_country": "南非"})
    assert kind == "official" and "南非" in label

    # 2. Processing forms cover BR, JP, FR, ES, ZA
    for cc, expected in (
        ("BR", "BR_ANPD_CIS"),
        ("JP", "JP_PPC_BREACH"),
        ("FR", "FR_CNIL_REGISTRE"),
        ("ES", "ES_AEPD_ACCESO"),
        ("ZA", "ZA_IR_IO_REG"),
    ):
        assert any(f["code"] == expected for f in document_basis.processing_forms(cc)), f"{cc} missing {expected}"

    # 3. Statutory supervisors & EU/EEA sets cover expanded jurisdictions
    for cc in ("AE", "BR", "CL", "DZ", "GB", "IN", "JP", "MY", "NG", "NZ", "PH", "RU", "TH", "TR", "US", "UZ", "ZA"):
        assert cc in doc_sections._STATUTORY_SUPERVISORS
    assert len(doc_sections._EU_EEA_CODES) >= 30


@pytest.mark.asyncio
async def test_api_portals_and_compliance_overview_expanded_country_names(client, seed, session_factory):
    from app.admission.models import AdmissionEntry, AdmissionProject, AdmissionStep

    auth = bearer(await login(client, "user", "a-admin@example.com"))

    # 1. GET /api/admission/portals returns verified portals across 45 overseas countries
    r_p = await client.get("/api/admission/portals", headers=auth)
    assert r_p.status_code == 200
    portals = r_p.json()
    assert len(portals) >= 100
    assert ALL_45_OVERSEAS <= {p["country"] for p in portals}

    # 2. Expanded-country admission project in compliance-overview renders Chinese name ("德国"), never raw "DE"
    async with session_factory() as s:
        entry = AdmissionEntry(
            country_code="DE",
            name_zh="车辆EG型式认证",
            category="vehicle_approval",
            authority_zh="德国联邦机动车运输管理局（KBA）",
            summary_zh="投放市场前须取得车辆型式认证。",
            profile={"cited_laws": ["德国道路交通许可条例"]},
            edited=["profile:cited_laws"],
        )
        s.add(entry)
        await s.flush()
        s.add(
            AdmissionStep(
                entry_id=entry.id,
                seq=1,
                title_zh="提交型式认证申请",
                detail_zh="向 KBA 提交整车与车载系统技术档案。",
                materials=["技术档案"],
                evidence_quote="Typgenehmigung",
            )
        )
        s.add(
            AdmissionProject(
                org_id=seed["org_a"].id,
                entry_id=entry.id,
                title="德国 KBA 整车型式认证项目",
                status="in_progress",
            )
        )
        await s.commit()

    r_ov = await client.get("/api/analysis/doc-projects/compliance-overview", headers=auth)
    assert r_ov.status_code == 200
    todos = r_ov.json().get("todos") or []
    de_todo = next((t for t in todos if t.get("kind") == "admission_pending"), None)
    assert de_todo is not None
    assert "德国 属地准入" in (de_todo.get("detail") or "")
    assert "DE 属地准入" not in (de_todo.get("detail") or "")


@pytest.mark.asyncio
async def test_compliance_overview_with_existing_doc_project_returns_200(client, seed, session_factory):
    """回归：存在合规文件项目时，首页总览 _progress_stamp 不得访问不存在的 Document.updated_at 导致 HTTP 500。"""
    from app.analysis.models import AnalysisTask

    auth = bearer(await login(client, "user", "a-admin@example.com"))
    async with session_factory() as s:
        s.add(
            AnalysisTask(
                org_id=seed["org_a"].id,
                created_by=seed["a_admin"].id,
                kind="documents",
                title="中国 → 德国 · 远程诊断与OTA",
                country_code="DE",
                vehicle_model="QH-S9",
                scenario_type="ota",
                status="completed",
                facts_json={
                    "source_country": "中国",
                    "dest_country": "德国",
                    "data_type": "远程诊断与OTA",
                },
            )
        )
        await s.commit()

    r = await client.get("/api/analysis/doc-projects/compliance-overview", headers=auth)
    assert r.status_code == 200
    body = r.json()
    assert (body.get("summary") or {}).get("projects_total", 0) >= 1
    assert isinstance(body.get("recent_docs"), list)


def test_whitepaper_legislature_filter_blocks_law_portals_and_keeps_real_regulators():
    from app.knowledge.whitepaper_graph import LEGISLATURE

    noise_samples = (
        "日本数字厅电子政府法令检索 e-Gov",
        "德国联邦司法部法律门户 Gesetze im Internet",
        "英国国家立法数据库 Legislation.gov.uk",
        "法国政府公共法律门户 Légifrance",
        "欧盟官方公报（EUR-Lex / 欧盟出版局）",
        "西班牙国家官方公报 BOE",
        "波兰众议院官方法律开放接口（ELI API）",
        "俄罗斯联邦官方门户法律信息系统 Pravo.gov.ru",
        "行政機関の長等",
    )
    for nm in noise_samples:
        assert any(w in nm for w in LEGISLATURE), f"Law-portal noise not filtered: {nm}"

    real_regulators = (
        "日本国土交通省（MLIT）",
        "摩洛哥信息系统安全总局（DGSSI）",
        "黎巴嫩国家网络安全与信息系统局（NCISA）",
        "德国联邦网络局（BNetzA）",
        "法国国家信息与自由委员会（CNIL）",
    )
    for nm in real_regulators:
        assert not any(w in nm for w in LEGISLATURE), f"Real regulator wrongly filtered: {nm}"


def test_admission_portals_zero_alias_overlap_and_same_category_routing():
    from types import SimpleNamespace

    from app.admission import router as adm_router

    adm_router._PORTALS_CACHE = None
    adm_router._portals_catalogue.cache_clear()
    portals = adm_router._portals_catalogue()

    by_cc: dict[str, list[dict]] = {}
    for p in portals:
        by_cc.setdefault(p["country"], []).append(p)
    for cc, ps in by_cc.items():
        for i, a in enumerate(ps):
            for j, b in enumerate(ps):
                if i >= j:
                    continue
                ov = [(x, y) for x in a["aliases"] for y in b["aliases"] if x in y or y in x]
                assert not ov, f"Cross-portal alias collision in {cc}: {ov}"

    cases = [
        ("IT", "data_filing", "Autorità nazionale competente NIS（国家NIS主管机构）", "acn.gov.it"),
        ("IT", "data_filing", "CSIRT Italia", "acn.gov.it"),
        ("EU", "vehicle_approval", "欧盟委员会", "single-market-economy.ec.europa.eu"),
        ("MY", "vehicle_approval", "Director General", "jpj.gov.my"),
        ("CO", "vehicle_approval", "交通部", "mintransporte.gov.co"),
        ("OM", "data_filing", "الوزارة", "mtcit.gov.om"),
        ("TH", "data_filing", "สำนักงาน（泰国个人数据保护办公室）", "pdpc.or.th"),
    ]
    for cc, cat, raw_auth, expected_host in cases:
        entry = SimpleNamespace(
            country_code=cc,
            category=cat,
            authority_zh=raw_auth,
            name_zh="测试准入事项",
            profile={},
        )
        portal = adm_router.entry_portal(entry)
        assert portal is not None and expected_host in portal["site"], (
            f"{cc}/{cat}/{raw_auth} routed to {portal}"
        )


def test_audit_describe_auto_update_window_label():
    from app.audit.describe import action_name

    assert action_name("POST", "/api/admin/sites/auto-update-window") == "切换后台自动采集与补译总开关"


def test_official_docx_serialise_handles_single_quoted_xmlns_without_duplicates():
    """回归：原始 OOXML 根节点采用单引号声明 xmlns:w='...' / xmlns:r='...'（如网信办标准合同原件）时，
    _serialise 不得重复追加双引号 xmlns:w="..." 导致 XML ParseError 与 PDF 导出 500。"""
    from app.analysis import official_docx

    original = (
        b"<?xml version='1.0' encoding='UTF-8' standalone='yes'?>\r\n"
        b"<w:document xmlns:w='http://schemas.openxmlformats.org/wordprocessingml/2006/main' "
        b"xmlns:r='http://schemas.openxmlformats.org/officeDocument/2006/relationships'>"
        b"<w:body><w:p><w:r><w:t>Hello</w:t></w:r></w:p></w:body></w:document>"
    )
    official_docx._register_namespaces(original)
    root = ET.fromstring(original)
    serialised = official_docx._serialise(root, original)
    reparsed = ET.fromstring(serialised)
    assert reparsed is not None


def test_whitepaper_clip_balances_quotes_and_unnamed_role_blocks_generic_bodies():
    from app.knowledge.whitepaper_graph import UNNAMED_ROLE, _clip

    clipped = _clip("违反“第17、18(1)(c)、19、20、21、22、23及25条所列犯罪为可审理犯罪”的法律责任", 34)
    assert clipped.count("“") == clipped.count("”")
    assert not clipped.endswith(("、…", "及…", "或…", "，…"))
    assert UNNAMED_ROLE.search("授权机构") is not None
    assert UNNAMED_ROLE.search("数据保护监管机构") is not None
    assert UNNAMED_ROLE.search("日本国土交通省（MLIT）") is None


def test_noise_strips_eurlex_fmx_xml_and_swedish_skip_link_symmetrically():
    from app.ingestion.noise import clean_text, clean_translation

    orig_eu = "L_202302854EN.000101.fmx.xml\nOfficial Journal of the European Union Regulation (EU) 2023/2854"
    zh_eu = "L202302854EN.000101.fmx.xml 欧盟官方公报 EN L系列 2023/2854 欧洲议会和理事会数据法条例"
    assert "fmx.xml" not in clean_text(orig_eu)
    assert "fmx.xml" not in clean_translation(zh_eu)

    orig_se = "Produktsäkerhetslag (2004:451) undefined Hoppa till sidans innehåll 1 § Denna lag syftar till att."
    zh_se = "产品安全法（2004:451）未定义 跳至页面内容 第1条 本法旨在确保产品安全。"
    assert "Hoppa till sidans" not in clean_text(orig_se)
    assert "跳至页面内容" not in clean_translation(zh_se)
    assert "未定义" not in clean_translation(zh_se)


def test_doc_rules_transfer_clause_regex_and_embedded_article():
    from app.analysis import doc_rules

    # 非个人数据法不得误匹配主干个人数据法；GDPR 通用数据保护条例不得降级为附属条例
    assert not doc_rules._DATA_LAW.search("欧盟数据法（(EU) 2023/2854，智能网联产品数据共享与非个人数据跨境保障）")
    assert doc_rules._DATA_LAW.search("欧盟通用数据保护条例")
    assert not doc_rules._SUBSIDIARY.search("欧盟通用数据保护条例")
    assert doc_rules._SUBSIDIARY.search("法国CNIL智能网联汽车与个人数据合规包")

    # 阿根廷第12条国际传输、印尼领土外传输均命中 _OUTBOUND
    assert doc_rules._OUTBOUND.search("第12条——（国际传输）。禁止向未提供适当保护水平的国家或国际组织传输任何类型的个人数据。")
    assert doc_rules._OUTBOUND.search("个人数据向印度尼西亚共和国国家领土外的传输必须与部长进行协调。")

    # 泰国 PDPA 多条合并文本能定位紧邻的法定条号
    th_block = "前条规定。第28条 若个人数据控制者向境外发送或传输个人数据，目的地国必须具备充分保护标准。"
    pos = th_block.index("向境外")
    assert doc_rules._embedded_article_near(th_block, pos) == "第28条"


@pytest.mark.asyncio
async def test_whitepaper_graph_unblocks_five_gate_verified_nodes_and_clause_fallback(session_factory):
    """回归：新扩展国家已通过五道抽取门禁（judge_verdict='yes'、confidence>=0.75、verify_state=NULL）
    的合规义务节点应纳入国家页统计；某维度图谱节点为空时从现行条款回退，空库国家仍返回 0。"""
    from app.ingestion.models import Clause, Document, DocumentVersion
    from app.knowledge import whitepaper_graph as wg
    from app.knowledge.models import ClauseTranslation, KgEdge, KgNode
    from app.sources.models import SourceSite

    async with session_factory() as s:
        # 1. 空库国家（XX）保持严格 0
        _, empty_page = await wg.build(s, "XX")
        empty_dims = {d["code"]: len(d.get("items") or []) for d in empty_page.get("dimensions", [])}
        assert empty_dims["D3"] == 0 and empty_dims["D6"] == 0

        # 2. 有现行数据法、通过五道门禁的 verify_state=NULL 义务节点（D3）与罚则条款（D6 回退）
        site = SourceSite(
            country_code="TH",
            publisher="PDPC Thailand",
            language="th",
            document_type="law",
            entry_url="https://pdpc.or.th/pdpa-test",
        )
        s.add(site)
        await s.flush()
        doc = Document(
            site_id=site.id,
            country_code="TH",
            title="Personal Data Protection Act B.E. 2562",
            title_zh="泰国个人数据保护法",
            document_type="law",
            relevance="relevant",
            business_weight="core",
            business_topic="personal_data",
            source_url="https://pdpc.or.th/pdpa",
            language="th",
        )
        s.add(doc)
        await s.flush()
        ver = DocumentVersion(
            document_id=doc.id,
            version_no=1,
            content_hash="th-pdpa-v1-sha256",
            archive_path="archive/th/pdpa.pdf",
            size_bytes=4096,
            mime_type="application/pdf",
            final_url="https://pdpc.or.th/pdpa",
            state="parsed",
            legal_status="in_force",
            review_status="approved",
        )
        s.add(ver)
        await s.flush()
        cl_d3 = Clause(
            version_id=ver.id,
            ordinal=1,
            clause_number="28",
            original_text="Section 28 Transfer of personal data to a foreign country requires adequate protection.",
            language="th",
            text_hash="th-pdpa-28-hash",
        )
        cl_d6 = Clause(
            version_id=ver.id,
            ordinal=2,
            clause_number="82",
            original_text="Section 82 Any Data Controller who fails to comply shall be punished with an administrative fine not exceeding five million Baht.",
            language="th",
            text_hash="th-pdpa-82-hash",
        )
        s.add_all([cl_d3, cl_d6])
        await s.flush()
        s.add_all([
            ClauseTranslation(
                clause_id=cl_d3.id,
                translated_text="第28条 数据控制者向境外传输个人数据时，接收国须具备充分保护标准或取得数据主体明确同意。",
                engine="test",
                model_name="test-model",
                is_current=True,
                quality_check_passed=True,
                review_status="machine_translated",
            ),
            ClauseTranslation(
                clause_id=cl_d6.id,
                translated_text="第82条 数据控制者违反本法跨境传输规定的，处以最高500万泰铢行政罚款。",
                engine="test",
                model_name="test-model",
                is_current=True,
                quality_check_passed=True,
                review_status="machine_translated",
            ),
        ])
        n_inst = KgNode(
            country_code="TH",
            node_type="INSTRUMENT",
            node_key="inst:th-pdpa-test",
            name_zh="泰国个人数据保护法",
            document_id=doc.id,
            review_status="pending_review",
        )
        n_ob = KgNode(
            country_code="TH",
            node_type="OBLIGATION",
            node_key="ob:th-pdpa-28-transfer",
            name_zh="向境外传输个人数据须满足充分保护或明确同意条件",
            document_id=doc.id,
            evidence_clause_id=cl_d3.id,
            review_status="pending_review",
            verify_state=None,
            attributes={"node_class": "concrete"},
        )
        s.add_all([n_inst, n_ob])
        await s.flush()
        s.add(
            KgEdge(
                country_code="TH",
                source_node_id=n_inst.id,
                target_node_id=n_ob.id,
                relation_type="REQUIRES",
                evidence_clause_id=cl_d3.id,
                evidence_quote="Section 28 Transfer of personal data to a foreign country requires adequate protection.",
                extractor_model="test-model",
                judge_verdict="yes",
                confidence=0.92,
                review_status="pending_review",
            )
        )
        await s.commit()

        _, th_page = await wg.build(s, "TH")
        th_dims = {d["code"]: d.get("items") or [] for d in th_page.get("dimensions", [])}
        assert len(th_dims["D3"]) >= 1
        assert len(th_dims["D6"]) >= 1
        assert th_dims["D6"][0]["ref"] is not None



