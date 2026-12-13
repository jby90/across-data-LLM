"""Regression tests for 2026-12-11 multi-country ingestion, parsing, and official-source upgrades."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from app.ingestion.clauses import split_clauses
from app.ingestion.fetcher import PoliteFetcher
from app.ingestion.parsing import parse_html
from app.ingestion.source_lock import SourceNotOfficial, require_official


def test_parse_html_unwraps_inline_heading_and_merges_subsection_markers() -> None:
    html = b"""
    <html><body>
      <h2><span class="num">1</span> <span class="heading">Basic concepts</span></h2>
      <p><span class="num">(1)</span> This Act sets out rules for automated vehicles.</p>
      <p>(2)<br/>The Secretary of State may issue authorisations.</p>
      <h2><span class="num">2</span> <span class="heading">Statement of safety principles</span></h2>
      <p>(1) The Secretary of State must prepare a statement of safety principles.</p>
      <h2><span class="num">3</span> <span class="heading">Power to authorise</span></h2>
      <p>(1) An authorised automated vehicle must satisfy the self-driving test.</p>
    </body></html>
    """
    pages = parse_html(html)
    text = pages[0]
    assert "1 Basic concepts" in text
    assert "(1) This Act sets out rules" in text
    assert "(2) The Secretary of State" in text

    clauses, _meta = split_clauses(pages)
    nums = [c.clause_number for c in clauses if c.clause_number]
    assert nums == ["1", "2", "3"]


def test_toc_pages_ignores_dot_leader_width_on_commonwealth_pdfs() -> None:
    toc_page = "\n".join(
        [
            "Contents",
            "1 Short title" + "." * 85 + "1",
            "2 Commencement" + "." * 82 + "1",
            "3 Objects of this Act" + "." * 78 + "4",
            "4 Simplified outline of this Act" + "." * 68 + "4",
            "5 Definitions" + "." * 84 + "5",
            "6 Road vehicles" + "." * 82 + "8",
            "7 Register of Approved Vehicles" + "." * 68 + "12",
            "8 Providing road vehicle for the first time" + "." * 56 + "16",
        ]
    )
    body_page = "\n".join(
        [
            "1 Short title",
            "This Act is the Road Vehicle Standards Act 2018.",
            "2 Commencement",
            "(1) Each provision of this Act commences on the day specified.",
            "3 Objects of this Act",
            "The objects of this Act are to regulate road vehicles imported into Australia.",
        ]
    )
    clauses, _meta = split_clauses([toc_page, body_page])
    toc_blocks = [c for c in clauses if c.heading == "目录(自动识别)"]
    numbered = [c.clause_number for c in clauses if c.clause_number]
    assert len(toc_blocks) == 1
    assert numbered == ["1", "2", "3"]


def test_polite_fetcher_extra_headers_merges_accept_without_overriding_ua() -> None:
    seen_headers: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        seen_headers.update({k.lower(): v for k, v in request.headers.items()})
        return httpx.Response(
            200,
            headers={"Content-Type": "application/xhtml+xml"},
            content=b"<html><body>Article 1</body></html>",
        )

    async def _run() -> None:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            fetcher = PoliteFetcher(
                client,
                user_agent="CheYanShuHeBot/1.0",
                delay_seconds=0.0,
                resolver=lambda _host: asyncio.sleep(0, result=["93.184.216.34"]),
            )
            res = await fetcher.get(
                "https://publications.europa.eu/resource/celex/32023R2854",
                extra_headers={
                    "Accept": "application/xhtml+xml",
                    "Accept-Language": "eng",
                    "User-Agent": "ShouldNotOverride",
                },
            )
            assert res.status == 200
            assert seen_headers["accept"] == "application/xhtml+xml"
            assert seen_headers["accept-language"] == "eng"
            assert seen_headers["user-agent"] == "CheYanShuHeBot/1.0"

    asyncio.run(_run())


def test_source_lock_registers_new_official_regulators_and_rejects_unofficial() -> None:
    for url in (
        "https://api.sejm.gov.pl/eli/acts/DU/2023/919/text.pdf",
        "https://elaw.klri.re.kr/eng_mobile/viewer.do?hseq=57571",
        "https://cdn.nca.gov.sa/ar/ecc-en.pdf",
        "https://mobilit.belgium.be/fr/file/12740/download",
        "https://www.bipt.be/sectors/publication/nis-2-registration",
        "http://www.kremlin.ru/acts/bank/42128",
        "https://eec.eaeunion.org/comission/department/deptexreg/",
        "https://www.mot.gov.qa/en",
        "https://www.lachambre.be/FLWB/PDF/55/3862/55K3862003.pdf",
        "https://elibrary.judiciary.gov.ph/thebookshelf/showdocs/2/50264",
        "https://www2.camara.leg.br/legin/fed/lei/1997/lei-9503-23-setembro-1997-372348-normaatualizada-pl.html",
        "https://bibliotecadigital.mj.gov.br/bitstream/1/13458/2/RES_ANPD_2024_19.pdf",
    ):
        basis = require_official(url)
        assert "官方站点" in basis

    with pytest.raises(SourceNotOfficial):
        require_official("https://random-blog.example.com/fake-law.pdf")


def test_choose_numeric_skips_dot_leader_toc_lines_on_mixed_pages() -> None:
    mixed_toc = "\n".join(
        [
            "Recommandation sur les véhicules connectés",
            "2.1 À qui s'adresse cette recommandation ? " + "." * 55 + " 7",
            "2.2 Qu'est-ce qu'une donnée de localisation ? " + "." * 50 + " 12",
            "3.1 Respecter la réglementation applicable " + "." * 52 + " 18",
        ]
    )
    body = "\n".join(
        [
            "2.1 À qui s'adresse cette recommandation ?",
            "La présente recommandation s'adresse aux constructeurs automobiles.",
            "2.2 Qu'est-ce qu'une donnée de localisation ?",
            "Une donnée de localisation permet de déterminer la position géographique.",
            "3.1 Respecter la réglementation applicable",
            "Les responsables de traitement doivent respecter le RGPD.",
        ]
    )
    clauses, _meta = split_clauses([mixed_toc, body])
    numbered = [c for c in clauses if c.clause_number]
    assert [c.clause_number for c in numbered] == ["2.1", "2.2", "3.1"]
    assert all("...." not in c.text for c in numbered)


def test_is_numeric_only_preserves_bengali_and_indic_words_with_combining_marks() -> None:
    from app.knowledge.numeric_integrity import is_numeric_only

    assert is_numeric_only("(২৩) “নির্ধারিত” অর্থ বিধি বা প্রবিধান দ্বারা নির্ধারিত;") is False
    assert is_numeric_only("সংজ্ঞা") is False
    assert is_numeric_only("m Il I Il 1") is True
    assert is_numeric_only("123.45 / 678") is True


def test_parse_json_object_accepts_pdf_control_chars_in_verbatim_quotes() -> None:
    from app.knowledge.extractor import _parse_json_object

    raw = '```json\n{"entities": [], "relations": [{"evidence_quote": "provide the Com\x02missioner with access"}]}\n```'
    parsed = _parse_json_object(raw)
    assert parsed["relations"][0]["evidence_quote"] == "provide the Com\x02missioner with access"


def test_translation_judge_squash_matches_script_and_fullwidth_digits() -> None:
    from app.knowledge.translation_judge import build_verdict

    orig = "(২) সরকার, প্রয়োজনে ট্রাস্টি বোর্ডের সদস্য হিসাবে কো-অপ্ট করিতে পারিবে।"
    tr = "（২）政府可在必要时增选受托委员会成员。"
    data = {
        "pairs": [
            {
                "src": orig,
                "src_type": "permission",
                "tgt": "（２）政府可在必要时增选受托委员会成员。",
                "tgt_type": "permission",
            }
        ]
    }
    verdict = build_verdict(data, orig, tr)
    assert verdict.errors == ()
    assert verdict.pairs == 1


def test_parse_html_uk_si_trailing_num_span_and_schedule_continuity() -> None:
    from app.ingestion.quality_card import ClauseSample, assess

    html = b"""
    <html><body>
      <h2><span class="heading">Citation and commencement</span><span class="num">1.</span></h2>
      <p>These Regulations may be cited as the Example Regulations 2020.</p>
      <h2><span class="heading">Interpretation</span><span class="num">2.</span></h2>
      <p>In these Regulations terms have the following meanings.</p>
      <h2><span class="heading">Approval authority</span><span class="num">3.</span></h2>
      <p>The Secretary of State is appointed as the approval authority.</p>
      <h2><span class="heading">Enforcement</span><span class="num">4.</span></h2>
      <p>The authority must enforce these Regulations.</p>
      <h2><span class="heading">Offences</span><span class="num">5.</span></h2>
      <p>Contravention is an offence under these Regulations.</p>
      <h2>SCHEDULE 1 Technical Requirements</h2>
      <p>69 Electrical Safety</p>
      <p>The technical provisions of UNECE Regulation 100 apply.</p>
    </body></html>
    """
    pages = parse_html(html)
    clauses, _meta = split_clauses(pages)
    body_nums = [
        c.clause_number
        for c in clauses
        if c.clause_number and not (c.section_path or "").startswith("SCHEDULE")
    ]
    assert body_nums == ["1", "2", "3", "4", "5"]
    card = assess(
        [ClauseSample(c.clause_number, c.text, True, c.section_path) for c in clauses],
        "en",
        needs_translation=True,
    )
    assert card.passed is True
    assert card.number_continuity == 1.0


def test_clauses_ignores_bare_running_section_headers_and_handles_wrapped_headings() -> None:
    pages = [
        "\n".join(
            [
                "Section 1",
                "1 Short title",
                "This Act is the Example Cyber Act 2024.",
                "Section 2",
                "2 Internal review of decision to give compliance or recall",
                "notice",
                "(1) An entity may apply in writing for internal review.",
                "Section 3",
                "3 Meaning of \u201cconnectable product\u201d under section 1",
                "(1) A product is connectable if it connects to the internet.",
                "Section 4",
                "4 Power to obtain information etc.",
                "(1) The Secretary may require information by notice.",
                "Section 5",
                "5 Concurrent operation of State laws",
                "This Act does not limit State laws.",
            ]
        )
    ]
    clauses, strat = split_clauses(pages)
    assert strat == "numbered"
    assert [c.clause_number for c in clauses if c.clause_number] == ["1", "2", "3", "4", "5"]


def test_protect_explicit_dates_handles_abbreviated_months_with_periods() -> None:
    from app.knowledge.translator import _protect_explicit_dates, restore_markers

    src = "Amended on Aug. 11, 2015; Dec. 29, 2009; and 31 Mar. 2005."
    masked, mapping = _protect_explicit_dates(src)
    assert len(mapping) == 3
    restored = restore_markers(masked, mapping)
    assert "2015年8月11日" in restored
    assert "2009年12月29日" in restored
    assert "2005年3月31日" in restored


def test_clean_text_strips_unicode_roman_trailing_chapter_symmetrically() -> None:
    from app.ingestion.noise import clean_text

    src = "Article 4 (Treaties)\nInternational treaties prevail.\nCHAPTER \u2161 SECURING RADIO WAVE RESOURCES 법령보기 화면"
    cleaned = clean_text(src)
    assert "CHAPTER" not in cleaned
    assert "법령보기" not in cleaned
    assert "International treaties prevail." in cleaned
    assert clean_text("Enforcement F121notices for F29each F1“EU” F31(a)") == "Enforcement notices for each “EU” (a)"
    assert clean_text("section 64 of the Scotland Act 1998 M20.") == "section 64 of the Scotland Act 1998."
    assert clean_text("vehicles of category M1 and N1") == "vehicles of category M1 and N1"


def test_find_glossary_hits_skips_single_auto_term_inside_title_case_proper_noun() -> None:
    from types import SimpleNamespace

    from app.knowledge.translator import match_clause_glossary

    term_sys = SimpleNamespace(
        id="t1",
        concept_code="term_system",
        source_term="System",
        target_zh="系统",
        priority_level=1,
        statutory_definition="A system",
        source_reference="UN R156",
        country_code="EU",
        aliases=[],
        preserve_original=True,
    )
    hits_compound, _ = match_clause_glossary(
        "The Approval Authority granted the Software Update Management System certificate.",
        [term_sys],
    )
    assert hits_compound == []
    hits_standalone, _ = match_clause_glossary(
        "The vehicle system shall record update logs.",
        [term_sys],
    )
    assert len(hits_standalone) == 1


def test_parse_html_strips_aside_and_hidden_d_none_menus() -> None:
    html = b"""
    <html><body>
      <aside>Sidebar menu links</aside>
      <ul><li class="agg-1 d-none">agg.23 agg.22 agg.21 orig.</li></ul>
      <div hidden>Hidden modal</div>
      <main><h2>Art. 1</h2><p>Operative statutory text stays intact.</p></main>
    </body></html>
    """
    text = parse_html(html)[0]
    assert "Sidebar menu" not in text
    assert "agg.23" not in text
    assert "Hidden modal" not in text
    assert "Operative statutory text stays intact." in text


def test_parse_html_keeps_main_body_when_schedule_also_has_numbered_headings() -> None:
    html = b"""
    <html><body>
      <div class="statute">
        <div class="body">
          <h2><span class="heading">Citation</span><span class="num">1.</span></h2>
          <p>These Regulations may be cited as the NIS Regulations 2018.</p>
          <h2><span class="heading">Interpretation</span><span class="num">2.</span></h2>
          <p>In these Regulations terms have the following meanings.</p>
          <h2><span class="heading">Competent authority</span><span class="num">3.</span></h2>
          <p>The authority must supervise essential operators.</p>
        </div>
        <div class="schedule">
          <h4>1.</h4><p>Electricity subsector threshold.</p>
          <h4>2.</h4><p>Oil subsector threshold.</p>
          <h4>3.</h4><p>Gas subsector threshold.</p>
        </div>
      </div>
    </body></html>
    """
    pages = parse_html(html)
    assert "NIS Regulations 2018" in pages[0]
    assert "Competent authority" in pages[0]
    assert "Electricity subsector threshold." in pages[0]


def test_is_numeric_only_has_no_redos_on_long_dot_leader_toc() -> None:
    import time

    from app.knowledge.numeric_integrity import is_numeric_only

    long_toc = "\n".join(
        f"{i} Section title with long dot leader " + "." * 75 + f" {i}"
        for i in range(1, 120)
    ) + "\nUnmatched trailing " + "." * 90 + " text without page number"
    t0 = time.perf_counter()
    res = is_numeric_only(long_toc)
    elapsed_ms = (time.perf_counter() - t0) * 1000
    assert res is True
    assert elapsed_ms < 200.0, f"is_numeric_only took {elapsed_ms:.1f} ms (ReDoS regression!)"


def test_split_clauses_recognizes_abbreviated_sec_headings() -> None:
    pages = [
        "\n".join(
            [
                "REPUBLIC ACT NO. 10175",
                "SECTION 1. Title. — This Act shall be known as the Cybercrime Prevention Act.",
                "SEC. 2. Declaration of Policy. — The State recognizes the vital role of ICT.",
                "SEC. 3. Definition of Terms. — For purposes of this Act, the following terms apply.",
                "SEC. 4. Cybercrime Offenses. — Illegal access and data interference are punishable.",
            ]
        )
    ]
    clauses, strat = split_clauses(pages)
    assert strat == "numbered"
    assert [c.clause_number for c in clauses if c.clause_number] == ["1", "2", "3", "4"]


def test_paddle_ocr_supports_multilingual_latin_and_cyrillic_codes() -> None:
    from app.ingestion.ocr_paddle import PADDLE_LANG

    for code in ("ar", "en", "fr", "es", "pt", "de", "ru", "id", "tr", "vi"):
        assert code in PADDLE_LANG


def test_clean_text_strips_wrapped_portuguese_and_roman_article_division_headings() -> None:
    from app.ingestion.noise import clean_text

    br_wrapped = (
        "Art. 37. O regulamento disporá sobre o funcionamento do Conselho.\n"
        "TÍTULO\nIV\nDA\nATIVIDADE E DO CONTROLE"
    )
    assert clean_text(br_wrapped) == "Art. 37. O regulamento disporá sobre o funcionamento do Conselho."

    br_livro = (
        "Art. 7º Normas gerais aplicam-se ao setor.\n"
        "LIVRO II\nDO ÓRGÃO REGULADOR\nTÍTULO\nI\nDA CRIAÇÃO"
    )
    assert clean_text(br_livro) == "Art. 7º Normas gerais aplicam-se ao setor."

    ph_div = (
        "SEC. 13. Payment of taxes upon registration.—No original registration shall be accepted.\n"
        "ARTICLE III.—Registration Certificates, Records, Number Plates"
    )
    assert clean_text(ph_div) == "SEC. 13. Payment of taxes upon registration.—No original registration shall be accepted."


def test_unwrap_layout_lines_preserves_annex_and_technical_standard_table_rows() -> None:
    from app.knowledge.translator import unwrap_layout_lines

    src = (
        "Annex 1: Standards for Mobile Devices\n"
        "ETSI EN 301 908-14\n"
        "ETSI EN 301 908-15\n"
        "3GPP TS 38.521 -3\n"
        "Annex 2: Standards for Base Stations"
    )
    out = unwrap_layout_lines(src)
    assert out.splitlines() == src.splitlines()


def test_split_clauses_handles_canadian_space_numbered_and_repealed_sections() -> None:
    pages = [
        "\n".join(
            [
                "Registration SOR/96-484",
                "1 [Repealed, SOR/2021-40, s. 2]",
                "2 In these Regulations, equipment means radio apparatus.",
                "3 (1) The following persons are eligible to be issued radio licences.",
                "4 Where a fixed station referred to in section 2 or 3 operates continuously,",
                "the licence fee applies.",
            ]
        )
    ]
    clauses, strat = split_clauses(pages)
    assert strat == "numbered"
    assert [c.clause_number for c in clauses if c.clause_number] == ["1", "2", "3", "4"]


def test_source_lock_recognizes_wipo_lex() -> None:
    from app.ingestion.source_lock import is_official_host

    assert is_official_host("https://www.wipo.int/wipolex/en/legislation/details/11023") is True


def test_clean_text_strips_indonesian_and_turkish_trailing_division_headings() -> None:
    from app.ingestion.noise import clean_text

    id_txt = (
        "Pasal 32\nKetentuan lebih lanjut diatur dengan peraturan Presiden.\n"
        "Bagian Keempat\nTerminal\nParagraf 1\nFungsi dan Klasifikasi"
    )
    assert clean_text(id_txt) == "Pasal 32\nKetentuan lebih lanjut diatur dengan peraturan Presiden."

    tr_txt = (
        "MADDE 13- (1) Gizlilik taşıyan bilgiler açıklanamaz.\n"
        "DÖRDÜNCÜ BÖLÜM\nGelir ve Muafiyetler"
    )
    assert clean_text(tr_txt) == "MADDE 13- (1) Gizlilik taşıyan bilgiler açıklanamaz."


def test_numeric_integrity_normalizes_vietnamese_metric_comma_decimals() -> None:
    from app.knowledge.numeric_integrity import tokens

    assert tokens("chiều cao dưới 1,35 mét") == tokens("身高不足1,35米")


def test_translator_gate4_blocks_utf8_replacement_mojibake() -> None:
    from app.knowledge.translator import verify_translation

    ok, issues, _ = verify_translation(
        "Section 65. Access to data is allowed only where necessary.",
        "第65条 仅在确有必\ufffd访问数据时方可访问。",
        [],
    )
    assert ok is False
    assert any("严禁入库" in msg for msg in issues)

    ok_jp, issues_jp, _ = verify_translation(
        "運転者が警報に従って運転操作を行わないときは、MRMが作動し安全に停止する。",
        "運転者が警報に従って運転操作を行わないときは、MRMが作動し安全に停止する。",
        [],
    )
    assert ok_jp is False
    assert any("日文假名" in msg for msg in issues_jp)


def test_clean_translation_normalizes_bengali_thai_digits_and_uk_markers() -> None:
    from app.ingestion.noise import clean_translation

    th_zh = "第๔๒条 网络安全维护政策须包含：（๑）整合管理；（๒）建立机制。"
    assert clean_translation(th_zh) == "第42条 网络安全维护政策须包含：（1）整合管理；（2）建立机制。"

    bd_zh = "第৭৫条 罚款不得超过৭৫০০塔卡。"
    assert clean_translation(bd_zh) == "第75条 罚款不得超过7500塔卡。"

    uk_zh = (
        "F39符合性声明与F40UK标志10。\n"
        "F267a型式认证规定。\n"
        "“1994年法令”指《1994年车辆消费税与登记法令》M5；\n"
        "F76（2）。。。。。。。。。。。\n"
        "适用于M1类及N1类机动车辆，遵循F1级技术要求。"
    )
    cleaned = clean_translation(uk_zh)
    assert "F39" not in cleaned
    assert "F40" not in cleaned
    assert "F267a" not in cleaned
    assert "型式认证规定" in cleaned
    assert "F76" not in cleaned
    assert "法令》M5" not in cleaned
    assert "。。。。。。" not in cleaned
    # Must preserve vehicle categories M1/N1 and standalone F1
    assert "M1类及N1类" in cleaned
    assert "F1级" in cleaned


def test_align_verbatim_quote_handles_cjk_pdf_midword_line_breaks() -> None:
    from app.knowledge.extractor import align_verbatim_quote

    orig = "十 自動運行装置の作動中、他の交通又は障害物との衝突を防\n止する又は被害を軽減するための基準に適合すること。"
    cand = "他の交通又は障害物との衝突を防止する又は被害を軽減するための基準に適合すること。"
    aligned = align_verbatim_quote(orig, cand)
    assert aligned is not None
    assert aligned in orig
    assert "衝突を防\n止する" in aligned


def test_deterministic_semantic_judge_supports_japanese_and_multilingual_predicates() -> None:
    from app.knowledge.extractor import _deterministic_semantic_judge, _rule_relevance_hint
    from app.knowledge.models import NodeType, RelationType

    v_jp = _deterministic_semantic_judge(
        relation_type=RelationType.REQUIRES,
        source_name="自動運転車",
        source_type=NodeType.INSTRUMENT,
        target_name="道路交通法遵守",
        target_type=NodeType.OBLIGATION,
        evidence_quote="① 自動運転車は、道路交通法を遵守（※）する",
    )
    assert v_jp.supports == "yes"

    v_es = _deterministic_semantic_judge(
        relation_type=RelationType.PENALIZES,
        source_name="Código de Tránsito",
        source_type=NodeType.INSTRUMENT,
        target_name="罚款1000索尔",
        target_type=NodeType.PENALTY,
        evidence_quote="El infractor será sancionado con multa equivalente al 12% de la UIT.",
    )
    assert v_es.supports == "yes"

    # Automotive/road-traffic/HD-map/type-approval titles hit core scope hint
    for title in (
        "The Motor Vehicles Act, 1988",
        "Act on the Establishment and Management of Spatial Data",
        "ICASA Equipment Type Approval Standard Operating Procedure",
        "国土交通省：自動運転車の安全確保に関するガイドライン",
    ):
        hint = _rule_relevance_hint(title)
        assert hint is not None and hint[0] == "relevant"


def test_whitepaper_tidy_brackets_strips_decimal_section_before_ellipsis() -> None:
    from app.analysis.document_narrative import _article_mismatch
    from app.knowledge.whitepaper import _tidy_brackets

    raw = "申请须以纸质或电子方式提交至监管机构。\n5.1.……"
    cleaned = _tidy_brackets(raw)
    assert "5.1." not in cleaned
    assert cleaned.endswith("。……")

    # Decimal statute numbers such as 第24.449号 must never be misclassified as mismatched section numbers
    cited = [
        {
            "document": "阿根廷第24.449号道路交通法",
            "clause": "第28条",
            "text": "第28条 凡进口车辆均须符合主动和被动安全条件。",
        }
    ]
    assert _article_mismatch("整车进口须依据第24.449号道路交通法第28条办理安全认证。", cited) == ""


def test_real_label_and_article_mismatch_for_commonwealth_multi_section_and_toc() -> None:
    from app.analysis.doc_rules import real_label
    from app.analysis.document_narrative import _article_mismatch

    # UK DPA 2018: Part/Chapter heading + Section 74 + inline cross-ref to Directive Art. 36 -> must be 第74条, NOT 第36条
    orig_s74 = (
        "Part 3 — Law enforcement processing\n"
        "Chapter 5 — Transfers of personal data to third countries etc\n"
        "74 Transfers on the basis of an adequacy decision\n"
        "A transfer of personal data is based on an adequacy decision where—\n"
        "(a) the European Commission has decided, in accordance with Article 36 of the Law Enforcement Directive...\n"
        "75 Transfers on the basis of appropriate safeguards\n"
        "(1) A transfer is based on appropriate safeguards where a binding instrument exists."
    )
    zh_s74 = (
        "第3编 执法处理 第5章 向第三国等传输个人数据 74 基于充分性决定的传输 向第三国传输个人数据：\n"
        "(a) 欧盟委员会已依照《执法指令》第36条作出决定。\n"
        "75 基于适当保障措施的传输\n"
        "（1）向第三国传输个人数据可基于具有约束力的法律文书进行。"
    )
    assert real_label(None, orig_s74, zh_s74, "2018年数据保护法") == "第74条"

    # Multi-section chunk allows asserting Section 75 heading, while still blocking asserting inline cross-ref Article 36
    cited = [{"document": "2018年数据保护法", "clause": "第74条", "text": zh_s74, "original": orig_s74}]
    assert _article_mismatch("《2018年数据保护法》第75条规定可基于适当保障措施传输个人数据。", cited) == ""
    assert _article_mismatch("《2018年数据保护法》第36条规定充分性决定要求。", cited) == "第36条"

    # UK legislation TOC page without dot leaders must return None
    toc_orig = (
        "31 “The law enforcement purposes”\n"
        "32 Meaning of “controller” and “processor”\n"
        "33 Other definitions\n"
        "34 Overview and general duty of controller\n"
        "35 The first data protection principle\n"
    )
    assert real_label(None, toc_orig, "31 执法目的 32 控制者含义", "2018年数据保护法") is None

    # GDPR chapter-section heading "Section 5 of Chapter IV" must not be mislabeled as Article 5
    assert real_label(None, "Section 5 of Chapter IV of the GDPR (codes of conduct)", "", "2018年数据保护法") is None




