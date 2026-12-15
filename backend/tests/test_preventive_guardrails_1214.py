"""Regression tests for the 6 permanent preventive quality guardrails (2026-12-14)."""

from __future__ import annotations

import hashlib
from pathlib import Path

from app.analysis.clause_gate import cut, find_clean_sentence_cut
from app.ingestion.quality_card import (
    ClauseSample,
    assess,
    cards_in,
    clear_cards_cache,
    detect_dominant_language_conflict,
    todo,
)
from app.knowledge.extractor import (
    NodeType,
    RelationType,
    has_foreign_only_node_name,
    validate_entity_specificity_and_penalty_fidelity,
)
from app.knowledge.translator import verify_translation
from app.knowledge.whitepaper import sanitize_whitepaper_blocks


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


async def _make_doc(
    s,
    *,
    country: str,
    slug: str,
    texts: list[str],
    language: str = "en",
):
    from app.ingestion.models import Clause, Document, DocumentVersion
    from app.sources.models import SourceSite

    url = f"https://guardrails.example/{country.lower()}/{slug}"
    site = SourceSite(
        country_code=country,
        publisher=f"Authority {slug}",
        language=language,
        document_type="LAW",
        entry_url=url,
        strategy="DIRECT",
        terms_status="approved",
        enabled=False,
    )
    s.add(site)
    await s.flush()
    doc = Document(
        site_id=site.id,
        country_code=country,
        title=f"Guardrail Test Law {slug}",
        document_type="LAW",
        language=language,
        source_url=url,
        relevance="relevant",
    )
    s.add(doc)
    await s.flush()
    ver = DocumentVersion(
        document_id=doc.id,
        version_no=1,
        content_hash=_sha256(f"{slug}:{len(texts)}"),
        archive_path=f"test/{slug}",
        mime_type="text/plain",
        size_bytes=sum(len(t) for t in texts),
        final_url=url,
        state="parsed",
    )
    s.add(ver)
    await s.flush()
    clauses = []
    for idx, t in enumerate(texts, start=1):
        c = Clause(
            version_id=ver.id,
            ordinal=idx,
            clause_number=str(idx),
            language=language,
            original_text=t,
            text_hash=_sha256(t),
        )
        s.add(c)
        clauses.append(c)
    await s.flush()
    return doc, ver, clauses


# ---------------------------------------------------------------------------
# Guardrail 1: Translation placeholder / thinking-tag pollution rejection
# ---------------------------------------------------------------------------


def test_guardrail1_blocks_blank_placeholder_and_think_tags():
    orig = "Article 5. Every data controller shall maintain a record of processing activities."
    for bad in (
        "第5条 （官方原件留空待填）",
        "第5条 官方原件留空待填，数据控制者应保留处理活动记录。",
        "<think>思考过程</think>第5条 数据控制者应当保存处理活动记录。",
        "第5条 数据控制者应当保存处理活动记录 [待译]。",
    ):
        ok, issues, _ = verify_translation(orig, bad, [])
        assert not ok, f"Expected failure for polluted translation: {bad}"
        assert any("拒答" in i or "占位标记" in i for i in issues)

    clean = "第5条 每一数据控制者应当保存处理活动记录。"
    ok, issues, _ = verify_translation(orig, clean, [])
    assert ok and not issues


def test_guardrail1_protects_slash_and_french_year_dates_and_prompt_has_no_blank_placeholder():
    from app.knowledge.translator import _build_translation_prompts, _protect_explicit_dates

    prompt, _ = _build_translation_prompts("Article 1.", "en", [], [])
    assert "统一译为“（官方原件留空待填）”" not in prompt

    src = (
        "Lei nº 13.848, de 25/6/2019, publicada em 26/6/2019, e Lei 44/2023; "
        "au 31 décembre de l’année 2000."
    )
    protected, mapping = _protect_explicit_dates(src)
    vals = set(mapping.values())
    assert "2019年6月25日" in vals
    assert "2019年6月26日" in vals
    assert "2000年12月31日" in vals
    assert "44/2023" in protected  # Two-part law number must NOT be misparsed as a date


# ---------------------------------------------------------------------------
# Guardrail 2: Single-clause critical defect veto in QualityCard
# ---------------------------------------------------------------------------


async def test_guardrail2_single_clause_critical_defect_vetoes_95pct_doc(session_factory):
    from app.knowledge.models import ClauseTranslation

    prose = "Every organisation shall protect personal data under its possession or control. "
    long_orig = (
        "Article 2. The Data Protection Centre shall exercise regulatory oversight over all "
        "controllers and processors operating inside the Republic, issue binding technical "
        "standards for cross-border transfers, maintain the national register of licensed "
        "operators, inspect automated vehicle telemetry systems, enforce security safeguards, "
        "and publish annual compliance reports covering breach notifications, retention limits, "
        "consent records, data subject access requests, and administrative sanctions across "
        "every regulated economic sector without exception. "
    ) * 2
    assert len(long_orig) >= 600

    # Case A: 24 clean clauses + 1 blank-placeholder clause (96% >= 95%, must STILL fail)
    async with session_factory() as s:
        texts = [f"Article {i}. {prose}" for i in range(1, 26)]
        doc_a, _ver_a, clauses_a = await _make_doc(s, country="QA", slug="g2-a", texts=texts)
        for idx, c in enumerate(clauses_a):
            s.add(
                ClauseTranslation(
                    clause_id=c.id,
                    is_current=True,
                    translated_text=(
                        "（官方原件留空待填）"
                        if idx == 0
                        else f"第{idx + 1}条 每一组织应当保护其持有或控制的个人数据。"
                    ),
                    engine="llm",
                    model_name="test",
                    quality_check_passed=True,
                    review_status="machine_translated",
                )
            )
        await s.commit()

    clear_cards_cache()
    async with session_factory() as s:
        rows = await cards_in(s, country="QA")
    row_a = next(r for r in rows if str(r["document_id"]) == str(doc_a.id))
    assert not row_a["card"].passed
    assert any("译文严重缺陷" in p for p in row_a["card"].problems)
    assert any(t["action"] == "translate" and t["label"] == "补译" for t in row_a["todo"])

    # Case B: 24 clean clauses + 1 severely truncated long clause (>=600 orig -> <=120 zh)
    async with session_factory() as s:
        texts_b = [long_orig] + [f"Article {i}. {prose}" for i in range(2, 26)]
        doc_b, _ver_b, clauses_b = await _make_doc(s, country="EG", slug="g2-b", texts=texts_b)
        for idx, c in enumerate(clauses_b):
            s.add(
                ClauseTranslation(
                    clause_id=c.id,
                    is_current=True,
                    translated_text=(
                        "第2条 数据保护中心依法行使监管职责。"
                        if idx == 0
                        else f"第{idx + 1}条 每一组织应当保护其持有或控制的个人数据。"
                    ),
                    engine="llm",
                    model_name="test",
                    quality_check_passed=True,
                    review_status="machine_translated",
                )
            )
        await s.commit()

    clear_cards_cache()
    async with session_factory() as s:
        rows_b = await cards_in(s, country="EG")
    row_b = next(r for r in rows_b if str(r["document_id"]) == str(doc_b.id))
    assert not row_b["card"].passed
    assert any("译文严重缺陷" in p for p in row_b["card"].problems)

    # Case C: 24 clean clauses + 1 legacy date-swap clause ("2009年14月") marked passed=True
    async with session_factory() as s:
        texts_c = [f"Article {i}. {prose}" for i in range(1, 26)]
        doc_c, _ver_c, clauses_c = await _make_doc(s, country="AU", slug="g2-c", texts=texts_c)
        for idx, c in enumerate(clauses_c):
            s.add(
                ClauseTranslation(
                    clause_id=c.id,
                    is_current=True,
                    translated_text=(
                        "第1条 本规定自2009年14月1日起施行。"
                        if idx == 0
                        else f"第{idx + 1}条 每一组织应当保护其持有或控制的个人数据。"
                    ),
                    engine="llm",
                    model_name="test",
                    quality_check_passed=True,
                    review_status="machine_translated",
                )
            )
        await s.commit()

    clear_cards_cache()
    async with session_factory() as s:
        rows_c = await cards_in(s, country="AU")
    row_c = next(r for r in rows_c if str(r["document_id"]) == str(doc_c.id))
    assert not row_c["card"].passed
    assert any("译文严重缺陷" in p for p in row_c["card"].problems)

    # Case D: Explicit Japanese TOC preamble ("目次") whose chapters clean_text() strips must NOT false-positive
    jp_toc = (
        "平成十五年法律第五十七号\n個人情報の保護に関する法律\n目次\n"
        + "\n".join(f"第{i}章　個人情報保護に関する規定（第{i}条―第{i + 5}条）" for i in range(1, 35))
    )
    assert len(jp_toc) >= 600
    async with session_factory() as s:
        texts_d = [jp_toc] + [f"第{i}条 個人情報取扱事業者は個人データを適切に管理しなければならない。" for i in range(1, 12)]
        doc_d, _ver_d, clauses_d = await _make_doc(s, country="JP", slug="g2-d", texts=texts_d, language="ja")
        for idx, c in enumerate(clauses_d):
            s.add(
                ClauseTranslation(
                    clause_id=c.id,
                    is_current=True,
                    translated_text=(
                        "2003年法律第57号 个人信息保护法 目录"
                        if idx == 0
                        else f"第{idx}条 个人信息处理者应当妥善管理个人数据。"
                    ),
                    engine="llm",
                    model_name="test",
                    quality_check_passed=True,
                    review_status="machine_translated",
                )
            )
        await s.commit()

    clear_cards_cache()
    async with session_factory() as s:
        rows_d = await cards_in(s, country="JP")
    row_d = next(r for r in rows_d if str(r["document_id"]) == str(doc_d.id))
    assert row_d["card"].passed, f"Japanese TOC should not false-positive: {row_d['card'].problems}"

    # Case E: Multi-year timeline ("2018年 2019年") and same year across newline ("2024年\n2024年") must PASS
    async with session_factory() as s:
        texts_e = [f"Article {i}. {prose}" for i in range(1, 6)]
        doc_e, _ver_e, clauses_e = await _make_doc(s, country="SG", slug="g2-e", texts=texts_e)
        for idx, c in enumerate(clauses_e):
            s.add(
                ClauseTranslation(
                    clause_id=c.id,
                    is_current=True,
                    translated_text=(
                        "第1条 2018年 2019年 2020年路线图。第98号，2024年\n2024年《网络安全法》适用。"
                        if idx == 0
                        else f"第{idx + 1}条 每一组织应当保护其持有或控制的个人数据。"
                    ),
                    engine="llm",
                    model_name="test",
                    quality_check_passed=True,
                    review_status="machine_translated",
                )
            )
        await s.commit()

    clear_cards_cache()
    async with session_factory() as s:
        rows_e = await cards_in(s, country="SG")
    row_e = next(r for r in rows_e if str(r["document_id"]) == str(doc_e.id))
    assert row_e["card"].passed, f"Timeline/newline years must not false-positive: {row_e['card'].problems}"

    # Case F: Same-line duplicated year ("2010年2010年5月31日") must FAIL
    async with session_factory() as s:
        texts_f = [f"Article {i}. {prose}" for i in range(1, 6)]
        doc_f, _ver_f, clauses_f = await _make_doc(s, country="NZ", slug="g2-f", texts=texts_f)
        for idx, c in enumerate(clauses_f):
            s.add(
                ClauseTranslation(
                    clause_id=c.id,
                    is_current=True,
                    translated_text=(
                        "第1条 本法于2010年2010年5月31日生效。"
                        if idx == 0
                        else f"第{idx + 1}条 每一组织应当保护其持有或控制的个人数据。"
                    ),
                    engine="llm",
                    model_name="test",
                    quality_check_passed=True,
                    review_status="machine_translated",
                )
            )
        await s.commit()

    clear_cards_cache()
    async with session_factory() as s:
        rows_f = await cards_in(s, country="NZ")
    row_f = next(r for r in rows_f if str(r["document_id"]) == str(doc_f.id))
    assert not row_f["card"].passed
    assert any("译文严重缺陷" in p for p in row_f["card"].problems)


# ---------------------------------------------------------------------------
# Guardrail 3: Script-vs-language mismatch detection & parse-time auto-fix
# ---------------------------------------------------------------------------


def test_guardrail3_detects_script_conflict_without_false_positive_on_latin():
    en_text = (
        "The Communication and Information Technology Regulatory Authority hereby issues "
        "these regulations governing personal data protection, cross-border data transfers, "
        "and telecommunications compliance obligations for all licensed operators. "
    ) * 3
    fr_text = (
        "La Commission Nationale de Contrôle de la Protection des Données à Caractère "
        "Personnel veille au respect des obligations relatives au transfert de données. "
    ) * 3
    ar_text = (
        "تلتزم كل جهة بضمان حماية البيانات الشخصية وعدم نقلها خارج الدولة إلا بموافقة "
        "السلطة المختصة ووفق الضوابط المحددة في هذا القانون واللائحة التنفيذية. "
    ) * 3

    assert detect_dominant_language_conflict([en_text], "ar") == "en"
    assert detect_dominant_language_conflict([ar_text], "en") == "ar"
    # Never false-positive across Latin-script languages
    assert detect_dominant_language_conflict([fr_text], "en") is None
    assert detect_dominant_language_conflict([en_text], "fr") is None
    # Short fragments (<200 letters) do not trigger
    assert detect_dominant_language_conflict(["CITRA Regulation 2024"], "ar") is None

    card = assess([ClauseSample("1", en_text, True)], "ar", needs_translation=True)
    assert not card.passed
    assert any("语种标注与正文文字明显不符" in p for p in card.problems)
    items = todo(card, [], False)
    assert any(i["action"] == "review" and i["label"] == "去核对" for i in items)


async def test_guardrail3_parse_version_auto_corrects_mismatched_language(
    session_factory, tmp_path: Path
):
    from sqlalchemy import select

    from app.ingestion.archive import ArchiveStore
    from app.ingestion.models import Clause, Document, DocumentVersion, PipelineEvent
    from app.ingestion.pipeline import parse_version
    from app.sources.models import SourceSite

    en_body = (
        "Article 1. The Authority shall regulate personal data processing and cross-border "
        "transfers by all licensed telecommunications and connected-vehicle service providers.\n\n"
        "Article 2. Controllers must implement appropriate technical and organisational security "
        "measures to safeguard personal data against unauthorised access or disclosure.\n"
    )
    raw_bytes = en_body.encode("utf-8")
    archive = ArchiveStore(tmp_path)
    digest, rel_path = archive.put(raw_bytes)

    async with session_factory() as s:
        site = SourceSite(
            country_code="KW",
            publisher="CITRA",
            language="ar",
            document_type="REGULATION",
            entry_url="https://citra.example/reg-g3",
            strategy="DIRECT",
            terms_status="approved",
            enabled=False,
        )
        s.add(site)
        await s.flush()
        doc = Document(
            site_id=site.id,
            country_code="KW",
            title="CITRA Data Privacy Protection Regulation",
            document_type="REGULATION",
            language="ar",  # Deliberately wrong tag for an English document
            source_url="https://citra.example/reg-g3",
        )
        s.add(doc)
        await s.flush()
        ver = DocumentVersion(
            document_id=doc.id,
            version_no=1,
            content_hash=digest,
            archive_path=rel_path,
            mime_type="text/plain",
            size_bytes=len(raw_bytes),
            final_url="https://citra.example/reg-g3",
            state="downloaded",
        )
        s.add(ver)
        await s.commit()

    async with session_factory() as s:
        ver_db = await s.get(DocumentVersion, ver.id)
        await parse_version(s, archive, ver_db, language="ar")
        await s.commit()

    async with session_factory() as s:
        doc_after = await s.get(Document, doc.id)
        clauses = list((await s.scalars(select(Clause).where(Clause.version_id == ver.id))).all())
        events = list(
            (
                await s.scalars(
                    select(PipelineEvent).where(
                        PipelineEvent.version_id == ver.id,
                        PipelineEvent.step == "language_guard",
                    )
                )
            ).all()
        )
        assert doc_after.language == "en"
        assert clauses and all(c.language == "en" for c in clauses)
        assert len(events) == 1 and events[0].status == "ok"


# ---------------------------------------------------------------------------
# Guardrail 4: Cascade-retire KG edges & admission entries on out-of-scope
# ---------------------------------------------------------------------------


async def test_guardrail4_relevance_override_cascades_kg_and_admission(
    client, seed, session_factory
):
    from app.admission.models import AdmissionEntry
    from app.knowledge.models import KgEdge, KgNode

    from .conftest import bearer, login

    async with session_factory() as s:
        doc_target, _ver_t, clauses_t = await _make_doc(
            s,
            country="SG",
            slug="g4-target",
            texts=["Every vehicle importer must obtain type approval from the authority."],
        )
        doc_other, _ver_o, clauses_o = await _make_doc(
            s,
            country="SG",
            slug="g4-other",
            texts=["Every data controller must report breaches within 72 hours."],
        )

        n_law_t = KgNode(
            country_code="SG",
            node_type="INSTRUMENT",
            node_key="guard4_law_t",
            name_zh="测试范围外法规",
            document_id=doc_target.id,
            evidence_clause_id=clauses_t[0].id,
            review_status="approved",
        )
        n_ob_t = KgNode(
            country_code="SG",
            node_type="OBLIGATION",
            node_key="guard4_ob_t",
            name_zh="获取整车型式认证",
            evidence_clause_id=clauses_t[0].id,
            review_status="approved",
        )
        n_law_o = KgNode(
            country_code="SG",
            node_type="INSTRUMENT",
            node_key="guard4_law_o",
            name_zh="测试有效法规",
            document_id=doc_other.id,
            evidence_clause_id=clauses_o[0].id,
            review_status="approved",
        )
        n_ob_o = KgNode(
            country_code="SG",
            node_type="OBLIGATION",
            node_key="guard4_ob_o",
            name_zh="72小时数据泄露通报",
            evidence_clause_id=clauses_o[0].id,
            review_status="approved",
        )
        s.add_all([n_law_t, n_ob_t, n_law_o, n_ob_o])
        await s.flush()

        edge_t = KgEdge(
            country_code="SG",
            source_node_id=n_law_t.id,
            target_node_id=n_ob_t.id,
            relation_type="REQUIRES",
            evidence_clause_id=clauses_t[0].id,
            evidence_quote=clauses_t[0].original_text,
            extractor_model="test",
            review_status="approved",
        )
        edge_o = KgEdge(
            country_code="SG",
            source_node_id=n_law_o.id,
            target_node_id=n_ob_o.id,
            relation_type="REQUIRES",
            evidence_clause_id=clauses_o[0].id,
            evidence_quote=clauses_o[0].original_text,
            extractor_model="test",
            review_status="approved",
        )
        s.add_all([edge_t, edge_o])
        await s.flush()

        adm_t = AdmissionEntry(
            country_code="SG",
            name_zh="整车型式认证（范围外测试）",
            category="vehicle",
            authority_zh="陆路交通管理局",
            edge_id=edge_t.id,
            evidence_clause_id=clauses_t[0].id,
            evidence_quote=clauses_t[0].original_text,
            review_status="approved",
        )
        adm_o = AdmissionEntry(
            country_code="SG",
            name_zh="数据泄露通报备案（保留测试）",
            category="data",
            authority_zh="个人数据保护委员会",
            edge_id=edge_o.id,
            evidence_clause_id=clauses_o[0].id,
            evidence_quote=clauses_o[0].original_text,
            review_status="approved",
        )
        s.add_all([adm_t, adm_o])
        await s.commit()

    admin = bearer(await login(client, "admin", "admin@example.com"))
    resp = await client.patch(
        f"/api/admin/documents/{doc_target.id}/relevance",
        json={"relevance": "out_of_scope", "note": "非智能网联汽车相关法规"},
        headers=admin,
    )
    assert resp.status_code == 200
    assert resp.json()["relevance"] == "out_of_scope"

    async with session_factory() as s:
        e_t = await s.get(KgEdge, edge_t.id)
        e_o = await s.get(KgEdge, edge_o.id)
        a_t = await s.get(AdmissionEntry, adm_t.id)
        a_o = await s.get(AdmissionEntry, adm_o.id)
        assert e_t.review_status == "superseded"
        assert a_t.review_status == "out_of_scope"
        # Unrelated active document must remain untouched
        assert e_o.review_status == "approved"
        assert a_o.review_status == "approved"


# ---------------------------------------------------------------------------
# Guardrail 5: Non-LAW / non-INSTRUMENT KG node localization gate
# ---------------------------------------------------------------------------


def test_guardrail5_rejects_foreign_only_non_law_nodes():
    assert has_foreign_only_node_name("Abgasproben", NodeType.DATA_CATEGORY)
    assert has_foreign_only_node_name("Sveriges riksdag", NodeType.REGULATOR)
    assert has_foreign_only_node_name("Kişisel verilerin korunması", NodeType.OBLIGATION)
    assert has_foreign_only_node_name("الهيئة الوطنية", NodeType.REGULATOR)

    # Allowed: Chinese label with optional parenthetical foreign original
    assert not has_foreign_only_node_name("尾气排放样品数据（Abgasproben）", NodeType.DATA_CATEGORY)
    assert not has_foreign_only_node_name("瑞典议会（Sveriges riksdag）", NodeType.REGULATOR)
    # Allowed: official foreign title on INSTRUMENT / LAW
    assert not has_foreign_only_node_name("Personal Data Protection Act 2012", NodeType.INSTRUMENT)
    # Allowed: standard regulatory acronyms
    assert not has_foreign_only_node_name("CNIL", NodeType.REGULATOR)

    ok, reason, msg = validate_entity_specificity_and_penalty_fidelity(
        relation_type=RelationType.GOVERNS,
        source_type=NodeType.INSTRUMENT,
        source_name="Bundes-Immissionsschutzgesetz",
        target_type=NodeType.DATA_CATEGORY,
        target_name="Abgasproben",
        evidence_quote="Abgasproben sind zu dokumentieren.",
    )
    assert not ok and reason == "entity_language_localization" and "中文" in msg


async def test_guardrail5_admin_node_review_blocks_foreign_only_approval(
    client, seed, session_factory
):
    from app.knowledge.models import KgNode

    from .conftest import bearer, login

    async with session_factory() as s:
        _doc, _ver, clauses = await _make_doc(
            s,
            country="SE",
            slug="g5-node",
            texts=["Sveriges riksdag enacts rules on vehicle telemetry."],
        )
        node = KgNode(
            country_code="SE",
            node_type="REGULATOR",
            node_key="guard5_sveriges_riksdag",
            name_zh="Sveriges riksdag",
            evidence_clause_id=clauses[0].id,
            review_status="pending_review",
        )
        s.add(node)
        await s.commit()

    admin = bearer(await login(client, "admin", "admin@example.com"))
    resp = await client.post(
        f"/api/admin/knowledge/nodes/{node.id}/review",
        json={"decision": "approved"},
        headers=admin,
    )
    assert resp.status_code == 409
    assert "中文" in resp.json()["detail"]


# ---------------------------------------------------------------------------
# Guardrail 6: Clean sentence truncation & whitepaper dangling-stub sanitizer
# ---------------------------------------------------------------------------


def test_guardrail6_no_dangling_decimal_section_stubs_before_ellipsis():
    text = (
        "个人数据控制者在跨境传输数据前应当完成安全影响评估，并书面告知数据主体接收方身份与救济途径。"
        " 5.1. 跨境传输至未获充分性认定的国家时应当签署标准合同条款并报监管机构备案。"
    )
    # Force truncation right near "5.1."
    idx = text.index("5.1.") + len("5.1.") + 2
    cut_pos = find_clean_sentence_cut(text, idx)
    assert cut_pos > 0
    assert not text[:cut_pos].rstrip().endswith("5.1.")

    excerpt = cut(text, limit=idx)
    assert not excerpt.endswith("5.1.……")
    assert not excerpt.endswith("5.1……")
    assert excerpt.endswith("。……") or excerpt.endswith("。")

    blocks = [
        {
            "type": "bullets",
            "items": [
                {"text": "境外传输必须具备合法依据。 5.1.……", "clause_ids": []},
                {"text": "数据控制者应当采取技术与组织安全措施以及……", "clause_ids": []},
                {"text": "监管机构有权开展合规检查。（1）……", "clause_ids": []},
                {"text": "完整句子不受影响。", "clause_ids": []},
            ],
        }
    ]
    cleaned = sanitize_whitepaper_blocks(blocks)
    texts = [it["text"] for it in cleaned[0]["items"]]
    assert texts[0] == "境外传输必须具备合法依据。……"
    assert texts[1] == "数据控制者应当采取技术与组织安全措施……"
    assert texts[2] == "监管机构有权开展合规检查。……"
    assert texts[3] == "完整句子不受影响。"


def test_guardrail1_blocks_invalid_days_month_year_swaps_and_web_chrome():
    orig = "Article 10. Effective from 31 December 2024 under this Regulation."
    for bad in (
        "第10条 本条例自2020年10月0日起生效。",
        "第10条 依据5月95日第3/2018号法律生效。",
        "第10条 发布日期为1月2016日。",
        "第10条 经01年06月2009日公报修订。",
        "第10条 版本1.2，2019月发布。",
        "第10条 每年自1月1日至30月30日止。",
        "第10条 依据29月2024日法律施行。",
        "第10条 本条例于2006年2006年12月31日公布。",
        "第10条 考虑到2022年2019年9月21日第105号法令。",
        "第10条 在LiDO中显示相关关系 本条例自2024年12月31日起生效。",
        "展开全部内容／收起全部内容 第10条 本条例自2024年12月31日起生效。",
    ):
        ok, issues, _ = verify_translation(orig, bad, [])
        assert not ok, f"Expected failure for: {bad}"

    valid = "第10条 本条例自2024年12月31日起生效。"
    ok, issues, _ = verify_translation(orig, valid, [])
    assert ok and not issues

    # Different consecutive years (roadmap timeline) or same year separated by newline must NOT false-positive
    orig_timeline = "Roadmap years: 2018 2019 2020. Act No. 98, 2024\nCyber Security Act 2024."
    valid_timeline = "路线图年份：2018年 2019年 2020年。第98号，2024年\n2024年《网络安全法》。"
    ok_tl, issues_tl, _ = verify_translation(orig_timeline, valid_timeline, [])
    assert ok_tl and not issues_tl


def test_guardrail_noise_symmetry_strips_de_nl_ca_portal_chrome_and_pk_objects():
    from app.ingestion.noise import clean_text, clean_translation

    assert "Nichtamtliches" not in clean_text("§ 1\nNichtamtliches Inhaltsverzeichnis\nGeltung.")
    assert "非官方目录" not in clean_translation("第1条 非官方目录 本法适用于全国范围内的机动车管理。")
    assert "LiDO" not in clean_translation("第6条 显示LiDO中的关系 显示法律技术信息…… 禁止在道路上危险驾驶。")
    assert "LiDO" not in clean_translation("第117条 在LiDO中显示相关文件 申请人应当向市镇市长提交驾驶证申领材料。")
    assert "展开全部内容" not in clean_translation("展开全部内容／收起全部内容 前言 本标准规定无线电设备认证要求。")
    pk_orig = "Section 50. Good faith.\nSTATEMENT OF OBJECTS AND REASONS\nCurrently Pakistan..."
    cleaned_pk = clean_text(pk_orig)
    assert "STATEMENT OF OBJECTS AND REASONS" not in cleaned_pk
    assert "Good faith." in cleaned_pk


async def test_guardrail5_admission_review_blocks_foreign_only_authority_or_name(
    client, seed, session_factory
):
    from app.admission.models import AdmissionEntry

    from .conftest import bearer, login

    async with session_factory() as s:
        e = AdmissionEntry(
            country_code="IN",
            name_zh="私人服务车辆许可",
            category="vehicle_approval",
            authority_zh="Regional Transport Authority",
            summary_zh="车辆营运前须取得地区交通管理局核发的许可。",
            review_status="pending_review",
        )
        s.add(e)
        await s.commit()

    admin = bearer(await login(client, "admin", "admin@example.com"))
    bad_resp = await client.patch(
        f"/api/admin/admission/entries/{e.id}",
        json={"review_status": "approved"},
        headers=admin,
    )
    assert bad_resp.status_code == 409
    assert "中文" in bad_resp.json()["detail"]

    async with session_factory() as s:
        e_db = await s.get(AdmissionEntry, e.id)
        e_db.authority_zh = "地区交通管理局（Regional Transport Authority）"
        await s.commit()

    ok_resp = await client.patch(
        f"/api/admin/admission/entries/{e.id}",
        json={"review_status": "approved"},
        headers=admin,
    )
    assert ok_resp.status_code == 200
    assert ok_resp.json()["review_status"] == "approved"

