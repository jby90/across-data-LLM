"""Regression tests for hyphenated sub-articles (Article 8-1, Article 28-8),
Latin Bis/Ter sub-articles and Spanish ASCII ordinals (Artículo 6o. Bis, Artículo 7o.),
and English word-number chapter/part/section divisions (Section One, Chapter Two, Part Two)."""

from __future__ import annotations

from app.ingestion.clauses import article_number, article_numbers_covered, split_clauses


def test_split_clauses_recognizes_hyphenated_sub_articles():
    sample = (
        "Chapter 2. State Regulation\n"
        "Article 8. Competence of the authorized body\n"
        "The authorized body regulates telecommunications networks.\n"
        "Article 8-1. Competence in cybersecurity\n"
        "The authorized body oversees telecom cybersecurity compliance.\n"
        "Article 9. Radio frequency bodies\n"
        "Radio frequency bodies allocate spectrum.\n"
        "Article 9-1. State monopoly in communications\n"
        "The state establishes core registry rules.\n"
        "Article 9-2. State monopoly in cybersecurity on communication networks\n"
        "Operators must integrate technical protection systems.\n"
        "Article 10. Licensing\n"
        "Licensing follows national law.\n"
    )
    clauses, strategy = split_clauses([sample])
    assert strategy == "numbered"
    nums = [c.clause_number for c in clauses if c.clause_number]
    assert nums == ["8", "8-1", "9", "9-1", "9-2", "10"]


def test_split_clauses_recognizes_latin_bis_ter_and_spanish_ordinals():
    sample = (
        "Artículo 6o.- Se requiere de concesión para construir caminos.\n"
        "Artículo 6o. Bis.- Para el otorgamiento de los títulos de concesión.\n"
        "Artículo 7o.- Las concesiones se otorgarán mediante concurso.\n"
        "Artículo 8o.- Tratándose de arrendamiento puro y financiero.\n"
        "Artículo 8o. Bis.- Toda Autoridad Federal cuando determine la remisión.\n"
        "Artículo 8o. Bis 1.- Las notificaciones a que se refiere esta Ley.\n"
        "Artículo 9o.- Las infracciones a lo dispuesto en la misma.\n"
        "Artículo 9o. Bis.- La Secretaría de Gobernación impondrá sanciones.\n"
        "Artículo 9o. Ter.- La Secretaría podrá retirar vehículos.\n"
        "Artículo 10.- El que sin haber obtenido concesión.\n"
    )
    clauses, strategy = split_clauses([sample])
    assert strategy == "numbered"
    nums = [c.clause_number for c in clauses if c.clause_number]
    assert nums == [
        "6",
        "6o. Bis",
        "7",
        "8",
        "8o. Bis",
        "8o. Bis 1",
        "9",
        "9o. Bis",
        "9o. Ter",
        "10",
    ]
    assert article_number("1o") == 1
    assert article_number("9o.") == 9
    assert article_numbers_covered("6o") == [6]


def test_split_clauses_strips_english_word_number_divisions():
    sample = (
        "Article (1)\n"
        "Definitions\n"
        "For applying this Decree-Law, terms have the meanings below.\n"
        "Section One\n"
        "CRIMES AND PENALTIES\n"
        "Chapter One\n"
        "CRIMES AGAINST INFORMATION TECHNOLOGY\n"
        "Article (2)\n"
        "Unauthorized Access\n"
        "Whoever accesses an information system unlawfully shall be punished.\n"
        "Chapter Two\n"
        "CRIMES RELATING TO CONTENT\n"
        "Part Two\n"
        "SPREADING RUMORS\n"
        "Article (3)\n"
        "Spreading False News\n"
        "Whoever publishes false news shall be punished.\n"
    )
    clauses, strategy = split_clauses([sample])
    assert strategy == "numbered"
    by_num = {c.clause_number: c for c in clauses if c.clause_number}
    assert set(by_num) == {"(1)", "(2)", "(3)"}
    assert "Section One" not in by_num["(1)"].text
    assert "Chapter One" not in by_num["(1)"].text
    assert "Chapter Two" not in by_num["(2)"].text
    assert "Part Two" not in by_num["(2)"].text
    assert by_num["(2)"].section_path and "CHAPTER One" in by_num["(2)"].section_path
    assert by_num["(3)"].section_path and "PART Two" in by_num["(3)"].section_path
