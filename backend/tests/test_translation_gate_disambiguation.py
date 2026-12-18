# ruff: noqa: E501
"""Regression tests for 6-gate translation disambiguation (zero false positives, zero gate weakening)."""

from __future__ import annotations

from app.knowledge.modality import modality_issues
from app.knowledge.numeric_integrity import amounts, missing_amounts
from app.knowledge.translator import verify_translation


def test_currency_case_sensitivity_and_obd_hex_exclusion():
    # Lowercase French/English 'kgs' (kilograms) must NOT match Kyrgyzstani som 'KGS'
    assert amounts("masse maximale supérieure à 3500 kgs et 400 kgs") == set()
    assert amounts("fine of KGS 50,000") == {("KGS", "50000")}
    assert missing_amounts("400 kgs et 750 kgs", "400 公斤和 750 公斤") == []

    # Automotive OBD-II hex diagnostic IDs must NOT match currency '$'
    obd = "data given in service $ 05 Test ID $ 21 to FF and service $ 06 Test ID $ 00 to FF"
    assert amounts(obd) == set()
    # Genuine currency '$' still strictly enforced
    assert amounts("fine not exceeding $50,000") == {("DOLLAR_UNSPECIFIED", "50000")}
    assert missing_amounts("fine not exceeding $50,000", "罚款不超过 50,000") == [
        "DOLLAR_UNSPECIFIED 50000"
    ]


def test_modality_recognises_english_nothing_and_french_rien_prohibitions():
    en = "Nothing in this Act shall be construed as permitting the censorship of the Internet."
    assert modality_issues(en, "本法任何内容均不得被解释为允许对互联网进行审查。") == []
    fr = "Rien dans la présente loi ne permet de déroger à l'obligation de sécurité."
    assert modality_issues(fr, "本法任何规定均不得允许减损安全义务。") == []
    # Real invented prohibition on purely permissive clause is still caught
    assert modality_issues(
        "The authority may publish annual guidance on compliance.",
        "主管机关不得发布年度合规指南。",
    )


def test_hardware_controller_and_glossary_phrase_disambiguation():
    # 1. OT / ICS field controller is a hardware controller, NOT a privacy data controller
    ok_ot, iss_ot, _ = verify_translation(
        "10.3.2 The CIIO shall verify the integrity of the programme codes in a field controller before use.",
        "10.3.2 关键信息基础设施运营者应在使用前核实现场控制器中程序代码的完整性。",
        [],
    )
    assert ok_ot, iss_ot

    # Privacy-law bare controller mistranslated as 控制器 MUST still be rejected
    ok_priv, _, _ = verify_translation(
        "The controller shall notify the supervisory authority of a personal data breach within 72 hours.",
        "控制器应当在 72 小时内向监管机构通报个人数据泄露。",
        [],
    )
    assert not ok_priv

    # 2. 'data subject to/of' is NOT GDPR 'data subject' (数据主体)
    ok_ds, iss_ds, _ = verify_translation(
        "Service providers shall destroy computer data subject of a preservation and examination.",
        "服务提供者应当销毁作为保存和检查对象的计算机数据。",
        [{"concept_code": "data_subject", "source_term": "data subject", "target_zh": "数据主体"}],
    )
    assert ok_ds, iss_ds

    # 3. 'mass produced', 'commission of an offence', 'number of', verb 'shall register'
    ok_mp, iss_mp, _ = verify_translation(
        "Mass produced vehicles exceed 500 units per year.",
        "批量生产的车辆年产量超过500辆。",
        [{"concept_code": "term_mass", "source_term": "mass", "target_zh": "质量"}],
    )
    assert ok_mp, iss_mp

    ok_cm, iss_cm, _ = verify_translation(
        "A director at the time of the commission of the offence commits an offence.",
        "在犯罪实施时担任董事的人即构成犯罪。",
        [{"concept_code": "term_commission", "source_term": "commission", "target_zh": "委员会"}],
    )
    assert ok_cm, iss_cm

    ok_nm, iss_nm, _ = verify_translation(
        "The Minister may appoint such greater number of members.",
        "部长可任命数量更多的成员。",
        [{"concept_code": "term_number", "source_term": "number", "target_zh": "编号"}],
    )
    assert ok_nm, iss_nm

    ok_rg, iss_rg, _ = verify_translation(
        "A person operating under a class licence shall register with the authority.",
        "依据类别牌照经营的人须向主管机关登记。",
        [{"concept_code": "term_register", "source_term": "register", "target_zh": "登记册"}],
    )
    assert ok_rg, iss_rg

    # 4. Inline English gloss inside Chinese compound term still satisfies target_zh
    ok_gl, iss_gl, _ = verify_translation(
        "No content applications service provider shall provide offensive content.",
        "任何内容应用服务（content applications service）提供者不得提供冒犯性内容。",
        [
            {
                "concept_code": "term_asp",
                "source_term": "applications service provider",
                "target_zh": "应用服务提供者",
                "preserve_original": False,
            }
        ],
    )
    assert ok_gl, iss_gl
