"""Regression tests for symmetric bilingual display cleaning and Gate-4 loop/meta guards."""

from __future__ import annotations

from app.ingestion.display_text import cut_at_contents, for_reading, for_reading_pair
from app.ingestion.noise import clean_text, clean_translation
from app.knowledge.translator import _has_repetition_loop, verify_translation


def test_cut_at_contents_never_amputates_statutory_contents_subheading():
    """Canada Telecommunications Act regression: a subsection titled 'Contents' followed by
    '(2) An undertaking...' is substantive statutory prose, NOT a gazette Table of Contents."""
    body = (
        "Investigation and Enforcement\n"
        "Inquiries and Undertakings\n"
        "(1) A person may enter into an undertaking with the Commission.\n"
        "Contents\n"
        "(2)\n"
        "An undertaking\n"
        "(a) must be accepted by a person who is authorized to accept an undertaking;\n"
        "(b) must identify every act or omission that is covered by the undertaking.\n"
    )
    out = cut_at_contents(body)
    assert "(2)" in out
    assert "must identify every act or omission" in out


def test_for_reading_never_classifies_japanese_original_as_chinese_translation():
    """Japanese originals contain Kanji + Kana and must go through clean_text, never clean_translation."""
    ja_orig = (
        "第十一条\u3000国は、地方公共団体との適切な役割分担を通じ、個人情報の適正な取扱いを確保する。\n"
        "２\u3000国は、第五章に規定する地方公共団体による個人情報の適正な取扱いを確保する。\n"
        "第三節\u3000地方公共団体の施策\n"
        "（地方公共団体の機関等が保有する個人情報の保護）"
    )
    cleaned = for_reading(ja_orig)
    assert "第三節" not in cleaned
    assert "第十一条" in cleaned
    assert "２\u3000国は" in cleaned


def test_for_reading_pair_prevents_one_sided_toc_amputation():
    """Symmetric bilingual cleaning must keep both sides balanced when only one side triggers TOC cut."""
    ja_preamble = (
        "平成十五年法律第五十七号\n"
        "個人情報の保護に関する法律\n"
        "目次\n"
        "第一章\u3000総則（第一条―第三条）\n"
        "第二章\u3000国及び地方公共団体の責務等（第四条―第六条）\n"
        "第三章\u3000個人情報の保護に関する施策等\n"
    ) * 3
    zh_preamble = (
        "平成十五年法律第五十七号\n"
        "个人信息保护法\n"
        "目录\n"
        "第一章 总则（第一条—第三条）\n"
        "第二章 国家及地方公共团体的职责等（第四条—第六条）\n"
        "第三章 个人信息保护相关政策等\n"
    ) * 3
    o_out, z_out = for_reading_pair(ja_preamble, zh_preamble)
    # Both sides cut symmetrically at 目次 / 目录 -> ratio stays close to 1.0
    ratio = len(z_out) / max(1, len(o_out))
    assert 0.5 <= ratio <= 1.5

    # One-sided TOC cut on an otherwise balanced pair (AU/GB cover + TOC) must revert so both align
    en_cover = (
        "Data Protection Act 2018\n"
        "CHAPTER 12\n"
        "Explanatory Notes have been produced to assist in understanding this Act.\n"
        "CONTENTS\n"
        "PART 1 PRELIMINARY\n"
        "1 Overview\n"
        "2 Protection of personal data\n"
    ) * 6
    zh_cover_inline = (
        "《2018年数据保护法》第12章 已编制解释性说明以协助理解本法。"
        "第一编 序言 第1条 概述 第2条 个人数据保护。"
    ) * 6
    o2, z2 = for_reading_pair(en_cover, zh_cover_inline)
    assert len(o2) > 500
    assert len(z2) / max(1, len(o2)) < 1.2


def test_noise_strips_dutch_lido_zh_mexican_dof_zh_and_go_spam():
    nl_zh = (
        "第4条 在LiDO中显示关系 创建永久链接 显示立法技术信息…… "
        "打印该规章部分 保存该规章部分 管理层由最多3名成员组成。"
    )
    cleaned_nl = clean_translation(nl_zh)
    assert "LiDO" not in cleaned_nl
    assert "打印该规章部分" not in cleaned_nl
    assert "管理层由最多3名成员组成" in cleaned_nl

    mx_zh = (
        "第126条 任何未列入预算的款项均不予支付。\n"
        "议会服务秘书处 最近一次修订载于《联邦官方公报》15-10-2025 155 de 402"
    )
    cleaned_mx = clean_translation(mx_zh)
    assert "议会服务秘书处" not in cleaned_mx
    assert "155 de 402" not in cleaned_mx

    il_orig = "Go\nGo\nGo\nGo\nGo\nProtection of Privacy Law, 5741-1981"
    assert "Go\nGo" not in clean_text(il_orig)
    il_zh = "Go Go Go Go Go Go 隐私保护法，1981年完整版本"
    assert "Go Go" not in clean_translation(il_zh)


def test_translator_gate4_blocks_counting_loops_and_dictionary_refusals():
    # Counting loop hallucination (Italy Art. 166 regression) must be caught
    loop_zh = "第166条 违反" + "，".join(f"第（{i}）款" for i in range(12, 60))
    assert _has_repetition_loop(loop_zh) is True

    # Legitimate 15-article constitutional transitional list must NOT false-trigger
    legit_zh = "修订宪法" + "、".join(f"第{i}条" for i in range(93, 108)) + "的适用规定。"
    assert _has_repetition_loop(legit_zh) is False

    # Single-word Arabic dictionary explanation / refusal leak (Qatar Law 16/2010 regression) must be blocked
    ok1, issues1, _ = verify_translation(
        "ذوى",
        "该词“ذوى”在阿拉伯语法律文本中通常表示“具有……的人”，请提供完整条款或上下文以便准确翻译。",
        [],
    )
    assert ok1 is False
    assert any("拒答" in i for i in issues1)

    ok2, issues2, _ = verify_translation(
        "أخر",
        "抱歉，您提供的待翻译原文仅为“”（意为“另一个”），内容过短且不构成完整的法律条款，无法进行逐句翻译。请提供完整的法律条款原文。",
        [],
    )
    assert ok2 is False
    assert any("拒答" in i for i in issues2)


def test_round2_gates_block_bare_refusals_year_as_article_bad_dates_and_protect_multilingual_dates():
    from app.knowledge.translator import (
        _protect_explicit_dates,
        _protect_numeric_literals,
        unwrap_layout_lines,
    )

    # Bare refusal phrasing without "完整" ("请提供待翻译的阿拉伯语法律条款原文。") must be blocked
    ok_ref, iss_ref, _ = verify_translation("المادة", "请提供待翻译的阿拉伯语法律条款原文。", [])
    assert ok_ref is False
    assert any("拒答" in i for i in iss_ref)

    # Hallucinated year-as-article ("第2018条" when orig only cites "Act 2018") must be blocked
    ok_yr, iss_yr, _ = verify_translation(
        "Under the Data Protection Act 2018, the controller shall notify the authority.",
        "根据《数据保护法》第2018条，数据控制者应当通知主管机关。",
        [],
    )
    assert ok_yr is False
    assert any("年份误译为条号" in i for i in iss_yr)

    # Legitimate Russian official gazette item "ст. 1988" must NOT false-trigger
    ok_ru, iss_ru, _ = verify_translation(
        "Собрание законодательства Российской Федерации, 2010, № 17, ст. 1988.",
        "《俄罗斯联邦立法汇编》，2010年，第17号，第1988条。",
        [],
    )
    assert ok_ru is True, iss_ru

    # Impossible calendar month ("2009年14月" / "22年2026月") must be blocked
    ok_dt, iss_dt, _ = verify_translation(
        "Directive 2009/79/EC of 14 January 2009 applies to motor vehicles.",
        "2009年14月第2009/79/EC号指令适用于机动车。",
        [],
    )
    assert ok_dt is False
    assert any("日期" in i or "月份" in i for i in iss_dt)

    # Upgraded explicit date & slash-year & comma-decimal protection
    ko_wrapped = "<개정 2015. 6.\n22., 2020. 2. 4.>"
    ko_unwrapped = unwrap_layout_lines(ko_wrapped)
    safe_ko, dmap_ko = _protect_explicit_dates(ko_unwrapped)
    assert set(dmap_ko.values()) == {"2015年6月22日", "2020年2月4日"}
    assert "__CYSH_DATE_" in safe_ko

    safe_eu, dmap_eu = _protect_explicit_dates("DOF 04-02-2004 and ABl. 29.7.1993")
    assert set(dmap_eu.values()) == {"2004年2月4日", "1993年7月29日"}

    _, nmap = _protect_numeric_literals("Verordnung (EU) Nr. 168/2013 und > 0,3 x Länge")
    assert "168/2013" in nmap.values()
    assert "0,3" in nmap.values()


def test_noise_and_for_reading_pair_clean_act_footer_vertical_dot_leaders_and_asymmetric_double_toc():
    # ACT Chinese footer & vertical dot-leaders
    zh_act = (
        "第13条\n"
        "R13 16/12/25 《信息隐私法》2014 生效（Effective）：16/12/25 第 61 页 "
        "经首都领地议会法律顾问授权——亦可在 www.legislation.act.gov.au 查阅\n"
        "12.9 如公共部门机构拒绝提供个人数据查阅，应当书面说明理由。"
    )
    cleaned_act = clean_translation(zh_act)
    assert "经首都领地议会法律顾问授权" not in cleaned_act
    assert "12.9 如公共部门机构拒绝提供个人数据查阅" in cleaned_act

    qld_dots = "1 简称 。\n.\n.\n.\n.\n.\n.\n9 2 生效 。"
    cleaned_dots = clean_text(qld_dots)
    assert "\n.\n.\n." not in cleaned_dots

    # Both sides drop >3% at different TOC positions (AU ACT cover: orig drops 94%, zh drops 42%)
    orig_double_toc = (
        "Information Privacy Act 2014\n"
        "Contents\n"
        "Part 1 Preliminary\n" + ("1 Short title ... 2\n" * 60)
    )
    zh_double_toc = (
        "《2014年信息隐私法》\n" + ("重要说明条款正文内容示例。\n" * 35) + "目录\n" + ("1 简称 2\n" * 30)
    )
    o_out, z_out = for_reading_pair(orig_double_toc, zh_double_toc)
    assert len(o_out) > 400 and len(z_out) / len(o_out) < 1.5
