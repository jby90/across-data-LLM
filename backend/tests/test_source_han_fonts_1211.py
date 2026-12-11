"""Regression tests verifying unified client Source Han Sans (思源字体包) adoption across
backend fonts manifest, fontconfig, DOCX/PDF/XLSX exporters, PDF official form filler, and frontend CSS."""

from __future__ import annotations

import hashlib
from pathlib import Path

from app.analysis.document_instances import build_xlsx
from app.analysis.pdf_renderer import report_html, verified_fonts
from app.analysis.report_exporter import FONTS, _docx_package, _w_p, build_report_pdf
from app.forms.pdf_fill import FONT_PATH as FORM_PDF_FONT_PATH
from tests.test_s12_delivery import sample

REPO_ROOT = Path(__file__).resolve().parents[2]
FONTS_DIR = REPO_ROOT / "backend" / "app" / "analysis" / "fonts"


def test_client_source_han_originals_verified_in_backend():
    shs = FONTS_DIR / "sourcehansans"
    expected = {
        "SourceHanSansSC-Normal.otf": 17_862_884,
        "SourceHanSansCN-Medium.ttf": 8_137_048,
        "SourceHanSansCN-Bold.otf": 9_036_076,
    }
    for fn, sz in expected.items():
        p = shs / fn
        assert p.exists(), f"Missing client font: {p}"
        assert p.stat().st_size == sz

    # Root SourceHanSansCN-Medium.ttf stays byte-identical to client Medium TTF
    assert (
        hashlib.sha256((FONTS_DIR / "SourceHanSansCN-Medium.ttf").read_bytes()).hexdigest()
        == hashlib.sha256((shs / "SourceHanSansCN-Medium.ttf").read_bytes()).hexdigest()
    )

    vf = verified_fonts()
    assert len(vf) == 7
    assert vf["notosanssc"].endswith("SourceHanSansSC-Normal.otf")
    assert vf["inter"].endswith("SourceHanSansCN-Bold.otf")
    assert FORM_PDF_FONT_PATH.name == "SourceHanSansCN-Medium.ttf"


def test_docx_xlsx_and_weasyprint_pdf_use_source_han_sans():
    assert "Source Han Sans SC" in FONTS
    assert "Microsoft YaHei" not in FONTS and "Calibri" not in FONTS

    docx_bytes = _docx_package([_w_p("思源黑体中文与 English 123 排版测试")], "思源字体测试")
    assert docx_bytes.startswith(b"PK")

    xlsx_bytes = build_xlsx([{"type": "heading", "level": 1, "text": "思源黑体表格"}], title="测试")
    assert xlsx_bytes.startswith(b"PK")

    task, rv = sample()
    html = report_html(task, rv, dimension="D3", context="source-han", country="中国", notices=[])
    assert "SourceHanSansSC-Normal.otf" in html
    assert "SourceHanSansCN-Bold.otf" in html
    assert html.count("@font-face") == 3

    pdf_bytes = build_report_pdf(task, rv, "D3")
    assert pdf_bytes.startswith(b"%PDF-") and len(pdf_bytes) > 10_000

    fc_xml = (FONTS_DIR / "fontconfig.xml").read_text(encoding="utf-8")
    assert "sourcehansans" in fc_xml
    assert "Source Han Sans CN Bold" in fc_xml
    assert "Source Han Sans CN Medium" in fc_xml


def test_frontend_dual_portals_reference_source_han_sans():
    theme = (REPO_ROOT / "packages" / "shared" / "src" / "ui" / "theme.css").read_text(encoding="utf-8")
    assert "CyshuheSiYuan" in theme and "Source Han Sans SC" in theme
    assert "'Inter'" not in theme and "'Noto Sans SC'" not in theme

    for app in ("web-user", "web-admin"):
        style = (REPO_ROOT / "apps" / app / "src" / "style.css").read_text(encoding="utf-8")
        assert "source-han-sans.css" in style
        assert "@fontsource/inter" not in style
        assert "@fontsource/noto-sans-sc" not in style

    web_css = (REPO_ROOT / "packages" / "shared" / "src" / "ui" / "fonts" / "source-han-sans.css").read_text(
        encoding="utf-8"
    )
    assert "cyshuhe-siyuan-400-00-latin.woff2" in web_css
    assert "cyshuhe-siyuan-500-00-latin.woff2" in web_css
    assert "cyshuhe-siyuan-600-00-latin.woff2" in web_css
    woff2_files = list((REPO_ROOT / "packages" / "shared" / "src" / "ui" / "fonts" / "source-han-sans").glob("*.woff2"))
    assert len(woff2_files) >= 40
    for wf in woff2_files:
        assert wf.read_bytes()[:4] == b"wOF2", f"Invalid WOFF2 magic bytes in {wf.name}"
