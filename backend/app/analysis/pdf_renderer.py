# ruff: noqa: E501
"""Offline, HarfBuzz-shaped report export. No model, network or data mutation."""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import unicodedata
from functools import lru_cache
from html import escape
from pathlib import Path

from app.analysis.citation_policy import policy_label, review_detail, review_label, review_overview
from app.analysis.rich_text import parse_bold, strip_bold

FONT_DIR = Path(__file__).with_name("fonts")
_RENDER_LOCK = threading.Lock()  # Bound native rendering memory on small prototype hosts.


@lru_cache(maxsize=1)
def verified_fonts():
    manifest = json.loads((FONT_DIR / "open-fonts-manifest.json").read_text(encoding="utf-8"))
    fonts = {}
    for item in manifest["files"]:
        path = (FONT_DIR / item["file"]).resolve()
        if not path.is_relative_to(FONT_DIR.resolve()):
            raise ValueError("字体路径越界")
        if hashlib.sha256(path.read_bytes()).hexdigest() != item["sha256"]:
            raise ValueError("随包字体校验失败")
        if path.suffix.lower() in (".ttf", ".otf"):
            fonts[item["family"]] = path.as_uri()
    return fonts


RTL = "\u0590-\u08ff\ufb1d-\ufdff\ufe70-\ufefc"
_RTL_RUN = re.compile(
    rf"[{RTL}](?:[{RTL}\s0-9\u0660-\u0669.,\u060c\u061b:/\-]*[{RTL}\u0660-\u0669]"
    rf"|[{RTL}\s0-9\u0660-\u0669.,\u060c\u061b:/\-]*[0-9](?![A-Za-z]))?"
)
_LTR_ATOM_IN_RTL = (
    r"(?:\+\d[\d\s\-()]{4,}\d"
    r"|\d{4}-\d{2}-\d{2}"
    r"|(?:[A-Za-z\u00C0-\u024F]|\d+[A-Za-z\u00C0-\u024F])[A-Za-z0-9\u00C0-\u024F._/\-+]*)"
)
_LTR_TOKEN_IN_RTL = re.compile(
    rf"{_LTR_ATOM_IN_RTL}(?:(?:,[ \t]+|[ \t]+)(?:{_LTR_ATOM_IN_RTL}|\d+(?:[.,/-]\d+)*))*"
)


_PUA_CHAR_MAP = str.maketrans(
    {
        "\uf0b7": "\u2022",
        "\uf0a7": "\u25aa",
        "\uf0fc": "\u2713",
        "\uf076": "\u2713",
        "\uf0fe": "\u2611",
        "\uf052": "\u2611",
        "\uf0a8": "\u2610",
        "\uf06f": "\u2610",
        "\uf02a": "\u2610",
    }
)
_PUA_RE = re.compile(r"[\ue000-\uf8ff]")


def _text(value, *, base_dir: str = ""):
    raw = _PUA_RE.sub("", str(value or "").translate(_PUA_CHAR_MAP))
    # 双向文字混排隔离：LTR 段落中隔离阿语片段（U+2068…U+2069），
    # RTL 阿语段落中隔离多词拉丁专名、标准号、型号及国际电话（U+2066…U+2069）
    bidi = {unicodedata.bidirectional(c) for c in raw}
    if not (bidi & {"R", "AL"} and ({"L", "EN"} & bidi)):
        return escape(raw, quote=True)
    clean_raw = raw.replace("\u2066", "").replace("\u2068", "").replace("\u2069", "")
    first_strong = next(
        (
            unicodedata.bidirectional(c)
            for c in clean_raw
            if unicodedata.bidirectional(c) in {"R", "AL", "L"}
        ),
        "L",
    )
    eff_dir = base_dir or ("rtl" if first_strong in {"R", "AL"} else "ltr")
    if eff_dir == "rtl":
        clean_raw = _LTR_TOKEN_IN_RTL.sub(lambda m: "\u2066" + m.group(0) + "\u2069", clean_raw)
    else:
        clean_raw = _RTL_RUN.sub(lambda m: "\u2068" + m.group(0) + "\u2069", clean_raw)
    return escape(clean_raw, quote=True)


def _p(value, cls=""):
    # HTML dir=auto is not implemented consistently by paged-media engines.
    # Unicode's first-strong rule works for every language without country rules.
    strong = next(
        (
            unicodedata.bidirectional(c)
            for c in str(value or "")
            if unicodedata.bidirectional(c) in {"R", "AL", "L"}
        ),
        "L",
    )
    direction = "rtl" if strong in {"R", "AL"} else "ltr"
    return f'<p class="{cls} {direction}" dir="{direction}">{_text(value)}</p>'


def _rich(value):
    """先转义每个片段，再只为加粗片段包上 <b>；模型文字里的 HTML 不会被执行。"""
    return "".join(
        f"<b>{_text(seg)}</b>" if bold else _text(seg) for seg, bold in parse_bold(str(value or ""))
    )


def _rp(value, cls=""):
    """与 _p 相同的段落（含文字方向判断），内容支持 **加粗**。"""
    plain = strip_bold(str(value or ""))
    strong = next(
        (
            unicodedata.bidirectional(c)
            for c in plain
            if unicodedata.bidirectional(c) in {"R", "AL", "L"}
        ),
        "L",
    )
    direction = "rtl" if strong in {"R", "AL"} else "ltr"
    return f'<p class="{cls} {direction}" dir="{direction}">{_rich(value)}</p>'


def _dir_attr(value: object) -> str:
    strong = next(
        (
            unicodedata.bidirectional(c)
            for c in str(value or "")
            if unicodedata.bidirectional(c) in {"R", "AL", "L"}
        ),
        "L",
    )
    return ' class="rtl" dir="rtl"' if strong in {"R", "AL"} else ""


def _blocks_html(blocks):
    """咨询版内容块 → HTML；文字一律转义，不执行任何内容。"""
    out = []
    for blk in blocks:
        kind = blk["t"]
        if kind == "h1":
            out.append(f"<h1{_dir_attr(blk['text'])}>{_text(blk['text'])}</h1>")
        elif kind == "meta":
            out.append(_p(blk["text"], "meta"))
        elif kind == "notice":
            out.append(_p(blk["text"], "notice"))
        elif kind == "verdict":
            head = strip_bold(blk["headline"])
            out.append(f'<p class="verdict">{_text(blk["label"])}：{_text(head)}</p>')
        elif kind == "h2":
            out.append(f"<h2{_dir_attr(blk['text'])}>{_text(blk['text'])}</h2>")
        elif kind == "h3":
            out.append(f"<h3{_dir_attr(blk['text'])}>{_text(blk['text'])}</h3>")
        elif kind == "pagebreak":
            out.append('<div class="pagebreak"></div>')
        elif kind == "p":
            s_plain = strip_bold(str(blk["text"] or "")).strip()
            is_lead_keep = not blk.get("center") and len(s_plain) <= 45 and s_plain.endswith(("：", ":"))
            is_prose = (
                not blk.get("center")
                and len(re.findall(r"[\u4e00-\u9fff]", s_plain)) >= 6
                and not s_plain.startswith(("•", "·", "[", "【部分样稿】", "任务:", "任务："))
                and not is_lead_keep
                and not (" → " in s_plain and not s_plain.endswith("。"))
            )
            p_cls = "center" if blk.get("center") else ("lead-keep" if is_lead_keep else ("prose" if is_prose else ""))
            out.append(_rp(blk["text"], p_cls))
        elif kind == "item":
            out.append(
                f'<div class="item">{_rp(str(blk["n"]) + ". " + blk["text"], "itemhead")}</div>'
            )
        elif kind == "finding":
            head = f"{_rich(blk['title'])}{_text(blk['refs'])}（{_text(blk['chips'])}）"
            rows = "".join(
                f'<p class="kv"><b>{_text(lab)}：</b>{_rich(text)}</p>' for lab, text in blk["rows"]
            )
            out.append(f'<div class="finding"><p class="ftitle"><b>{head}</b></p>{rows}</div>')
        elif kind == "table":
            head = "".join(f"<th>{_p(h)}</th>" for h in blk["head"])
            raw_spans = blk.get("spans")
            b_rows = blk["rows"]
            ncols = len(blk["head"]) or max((len(r) for r in b_rows), default=1)
            if raw_spans:
                if isinstance(raw_spans, list) and raw_spans and isinstance(raw_spans[0], dict):
                    norm_sp: list[list[list[int]]] = [[[1, 1] for _ in range(ncols)] for _ in range(len(b_rows))]
                    for sp_item in raw_spans:
                        sr = int(sp_item.get("r", 0))
                        sc = int(sp_item.get("c", 0))
                        srs = max(1, int(sp_item.get("rs", 1)))
                        scs = max(1, int(sp_item.get("cs", 1)))
                        if 0 <= sr < len(norm_sp) and 0 <= sc < ncols:
                            for dr in range(srs):
                                for dc in range(scs):
                                    if sr + dr < len(norm_sp) and sc + dc < ncols:
                                        norm_sp[sr + dr][sc + dc] = [srs, scs] if (dr == 0 and dc == 0) else [0, 0]
                else:
                    norm_sp = raw_spans
                tr_list: list[str] = []
                for r_idx, row in enumerate(b_rows):
                    td_list: list[str] = []
                    for c_idx, c_val in enumerate(row):
                        rs, cs = (
                            norm_sp[r_idx][c_idx]
                            if r_idx < len(norm_sp)
                            and isinstance(norm_sp[r_idx], list)
                            and c_idx < len(norm_sp[r_idx])
                            else [1, 1]
                        )
                        if rs == 0 or cs == 0:
                            continue
                        td_list.append(f'<td colspan="{cs}" rowspan="{rs}">{_rp(c_val)}</td>')
                    tr_list.append("<tr>" + "".join(td_list) + "</tr>")
                rows = "".join(tr_list)
            else:
                rows = "".join(
                    "<tr>" + "".join(f"<td>{_rp(c)}</td>" for c in row) + "</tr>" for row in b_rows
                )
            # 列宽写死：自动列宽会把“时限”这类窄列挤成一字一行
            widths = blk.get("widths") or []
            cols = "".join(f'<col style="width:{w}%">' for w in widths)
            out.append(
                f"<table style='table-layout:fixed'><colgroup>{cols}</colgroup>"
                f"<thead><tr>{head}</tr></thead><tbody>{rows}</tbody></table>"
            )
        elif kind == "grid":
            # 官方表格原样：合并单元格照原表合并（横向 colspan、纵向 rowspan）
            cols = "".join(f'<col style="width:{w}%">' for w in blk.get("widths") or [])
            body = "".join(
                "<tr>"
                + "".join(
                    f'<td colspan="{c["span"]}" rowspan="{c["rows"]}"'
                    + (' class="blank"' if c.get("blank") else "")
                    + f">{_rp(c['text'])}</td>"
                    for c in row
                )
                + "</tr>"
                for row in blk["rows"]
            )
            out.append(f"<table class='grid' style='table-layout:fixed'><colgroup>{cols}</colgroup><tbody>{body}</tbody></table>")
        elif kind == "ref":
            subs = "".join(_p(s, "meta") for s in blk["sub"])
            head = f"[{blk['n']}] {_text(blk['text'])}"
            out.append(f'<div class="ref"><p class="refhead">{head}</p>{subs}</div>')
    return "".join(out)


_RISK_ZH = {
    "CRITICAL": "极高",
    "HIGH": "高",
    "MEDIUM": "中",
    "LOW": "低",
    "INFO": "提示",
    "UNKNOWN": "待核实",
    "PENDING_VERIFICATION": "待核实",
    "PENDING": "待核实",
    "NONE": "无显著风险",
}
_INLINE_RISK_RE = re.compile(
    r"(风险\s*[:：]\s*)(CRITICAL|HIGH|MEDIUM|LOW|INFO|PENDING_VERIFICATION|UNKNOWN)\b",
    re.IGNORECASE,
)


def _risk_zh(value: object) -> str:
    s = str(value or "").strip()
    return _RISK_ZH.get(s.upper(), s)


def _localize_inline_enums(value: object) -> str:
    s = str(value or "")
    return _INLINE_RISK_RE.sub(
        lambda m: f"风险：{_RISK_ZH.get(m.group(2).upper(), m.group(2))}", s
    )


_CORE_FONT_FAMILIES: tuple[str, ...] = ("inter", "notosanssc", "notonaskharabic")
_EXTENDED_SCRIPT_PATTERNS: dict[str, re.Pattern[str]] = {
    "notosanssc": re.compile(r"[\u3000-\u30ff\u3400-\u9fff\uf900-\ufaff\uff00-\uffef]"),
    "notonaskharabic": re.compile(r"[\u0600-\u06ff\u0750-\u077f\ufb50-\ufdff\ufe70-\ufeff]"),
    "notosanskr": re.compile(r"[\u1100-\u11ff\u3130-\u318f\ua960-\ua97f\uac00-\ud7ff]"),
    "notosansthai": re.compile(r"[\u0e00-\u0e7f]"),
    "notosansbengali": re.compile(r"[\u0980-\u09ff]"),
    "notosanshebrew": re.compile(r"[\u0590-\u05ff\ufb1d-\ufb4f]"),
}


def _active_fonts_for_html(fonts: dict[str, str], body_html: str) -> dict[str, str]:
    """Emit @font-face for Latin Inter always, plus CJK/Arabic/extended script fonts strictly on demand."""
    selected: dict[str, str] = {}
    for name, uri in fonts.items():
        if name in _CORE_FONT_FAMILIES:
            selected[name] = uri
            continue
        pat = _EXTENDED_SCRIPT_PATTERNS.get(name)
        if pat is None or pat.search(body_html):
            selected[name] = uri
    return selected


def report_html(
    task,
    rv,
    *,
    dimension,
    context,
    country,
    notices,
    blocks=None,
    table_style: str = "formal_black",
    rtl: bool = False,
):
    fonts = verified_fonts()
    bdr_col = "#0a105d" if table_style == "edpb" else "#000000"
    head_col = "#0a105d" if table_style == "edpb" else "#000000"
    outer_w = "0.5pt" if table_style == "edpb" else "0.75pt"
    body_attr = " dir='rtl' class='rtl-doc'" if rtl else ""
    top_slot = "@top-right" if rtl else "@top-left"
    body_parts = [
        f"<header>{_text(context)}" + (f"<br>{_text(notices[0])}" if notices else "") + "</header>",
    ]
    if blocks is not None:
        body_parts.append(_blocks_html(blocks))
    else:
        body_parts += [
            f"<h1>{_text(country)} 汽车数据跨境合规评估报告 {_text(dimension or '八维度')}</h1>",
            _p(f"任务：{task.title} | v{rv.version_no} | 车型：{task.vehicle_model}", "meta"),
            *[_p(n, "notice") for n in notices],
            _p(review_overview(rv.dimensions_json)),
            _p(f"生成时引用策略：{policy_label(rv.citation_policy)}", "meta"),
            "<h2>一、执行摘要</h2>",
            _rp(rv.executive_summary),
            "<h2>二、合规分析判定矩阵</h2>",
        ]
        for idx, finding in enumerate(task.findings_json or [], 1):
            body_parts.extend(
                [
                    '<section class="finding">',
                    _rp(f"[{idx}] {finding.get('business_fact', '')}"),
                    _p(
                        f"{finding.get('document_title', '')} {finding.get('clause_number', '')} "
                        f"(v{finding.get('version_no', 1)}) | 风险：{_risk_zh(finding.get('risk_level', ''))}"
                    ),
                    _rp(f"义务：{finding.get('compliance_obligation', '')}"),
                    _p(finding.get("basis_quote", ""), "citation"),
                    "</section>",
                ]
            )
        if not task.findings_json:
            body_parts.append(_p("该版本未保存判定矩阵快照，请查看本章引用；未借用当前任务数据。"))
        body_parts.append("<h2>三、评估章节</h2>")
        for dim in rv.dimensions_json:
            body_parts.append(
                f"<h3>{_text(dim.get('dimension_code'))} "
                f"{_text(dim.get('dimension_title'))} / {_text(_risk_zh(dim.get('risk_level')))}</h3>"
            )
            if dim.get("missing_gap_note"):
                body_parts.append(_p("核查缺口：" + dim["missing_gap_note"], "notice"))
            body_parts.append(_rp(_localize_inline_enums(dim.get("content_markdown"))))
            for cite in dim.get("citations", []) or []:
                body_parts.extend(
                    [
                        '<aside class="citation-block">',
                        _p(
                            f"引用 {cite.get('citation_tag', '')}：{cite.get('document_title', '')} "
                            f"{cite.get('clause_number', '')} (v{cite.get('version_no', 1)})",
                            "citation",
                        ),
                        _p(cite.get("source_notice"), "meta") if cite.get("source_notice") else "",
                        _p(cite.get("quote_original")),
                        _p(cite.get("quote_zh")) if cite.get("quote_zh") else "",
                        _p(f"来源：{cite.get('source_url') or '未提供'}", "meta"),
                        _p(f"人工复核：{review_label(cite)}；{review_detail(cite)}", "meta"),
                        "</aside>",
                    ]
                )
    body_html = "".join(body_parts)
    html_lang = ("he" if re.search(r"[\u0590-\u05ff]", body_html) else "ar") if rtl else "zh-CN"
    active_fonts = _active_fonts_for_html(fonts, body_html)
    css_rules: list[str] = []
    for name, uri in active_fonts.items():
        if name == "notosanssc":
            css_rules.append(f"@font-face{{font-family:'SourceHanSans';src:url('{uri}');font-weight:100 599}}")
        elif name == "inter":
            css_rules.append(f"@font-face{{font-family:'SourceHanSans';src:url('{uri}');font-weight:600 900}}")
        else:
            css_rules.append(f"@font-face{{font-family:'{name}';src:url('{uri}');font-weight:100 900}}")
    css_fonts = "\n".join(css_rules)
    ext_stack = ",".join(k for k in active_fonts if k not in _CORE_FONT_FAMILIES)
    font_stack = f"SourceHanSans,{ext_stack + ',' if ext_stack else ''}notonaskharabic,sans-serif"
    head_parts = [
        f"<!doctype html><html lang='{html_lang}'><meta charset='utf-8'><style>",
        css_fonts,
        f"""
        @page {{size:A4; margin:28mm 18mm 22mm;
          {top_slot} {{content:element(reportHeader)}}
          @bottom-center {{content:counter(page) ' / ' counter(pages);font-family:{font_stack};font-size:10pt;color:#000000}}}}
        body{{font-family:{font_stack};
          font-size:10.5pt;color:#000000;line-height:1.5;hyphens:none}}
        body.rtl-doc{{direction:rtl;text-align:right}}
        body.rtl-doc table{{direction:rtl}}
        body.rtl-doc th,body.rtl-doc td,body.rtl-doc th p,body.rtl-doc td p{{text-align:right}}
        header{{position:running(reportHeader);font-size:10pt;color:#000000}}
        h1{{font-size:20pt;line-height:1.4;color:{head_col}}} h2{{font-size:14pt;color:{head_col}}}
        h3{{font-size:12pt;color:{head_col}}} h1,h2,h3{{break-after:avoid}}
        p{{margin:5pt 0;white-space:pre-wrap;overflow-wrap:anywhere}}
        .rtl{{direction:rtl;text-align:right;font-size:12pt}}
        .notice{{padding:7pt;background:#ffffff;color:#000000;border:0.5pt solid #000000}}
        .meta,.citation{{font-size:10pt;color:#000000}}
        .finding{{border-left:2pt solid #000000;padding-left:8pt;margin:10pt 0}}
        .citation{{border-top:0.5pt solid #000000;padding-top:5pt}}
        .citation-block{{break-inside:avoid}}
        table{{border-collapse:collapse;width:100%;font-size:10pt;margin:6pt 0 10pt;border:{outer_w} solid {bdr_col}}}
        th,td{{border:0.5pt solid {bdr_col};padding:3.5pt 5pt;vertical-align:top;color:#000000}}
        th{{background:#ffffff;border-bottom:{outer_w} solid {bdr_col};text-align:left;font-weight:700;color:#000000}}
        td p,th p{{margin:0}}
        tr{{break-inside:avoid}}
        .verdict{{font-size:16pt;font-weight:700;color:#000000;margin:14pt 0 6pt}}
        .item{{margin:6pt 0;break-inside:avoid}} .itemhead{{font-weight:700;margin-bottom:1pt}}
        .finding{{break-inside:avoid;margin:9pt 0;padding-left:8pt;border-left:2pt solid #000000}}
        .finding .ftitle{{font-size:11pt;margin:0 0 2pt}} .finding .kv{{margin:1.5pt 0}}
        .ref{{break-inside:avoid;margin:5pt 0}}
        p.center{{text-align:center}}
        p.lead-keep{{break-after:avoid;page-break-after:avoid}}
        .pagebreak{{break-before:page;page-break-before:always;height:0;margin:0;padding:0}}
        p.prose.ltr{{text-indent:2em;text-align:justify}}
        table.grid td{{font-size:10pt}} table.grid td.blank{{border:0}}
        .ref .refhead{{font-weight:700;font-size:10pt}}
        </style><body{body_attr}>""",
    ]
    return "".join(head_parts) + body_html + "</body></html>"


def render_pdf(task, rv, **kwargs):
    # Lazy import: installation/runtime failures must not degrade to unshaped text.
    os.environ.setdefault("FONTCONFIG_FILE", str(FONT_DIR / "fontconfig.xml"))
    from weasyprint import HTML
    from weasyprint.text.fonts import FontConfiguration
    from weasyprint.urls import URLFetcher

    allowed = frozenset(verified_fonts().values())

    class OfflineFonts(URLFetcher):
        def fetch(self, url, headers=None):
            if url not in allowed:
                raise ValueError("报告渲染禁止网络及非字体文件访问")
            return super().fetch(url, headers)

    from app.analysis.export_sanitize import sanitize_pdf_metadata

    def _clear_pdf_info(_doc, pdf) -> None:
        info = getattr(pdf, "info", None)
        if info is not None:
            for k in ("Producer", "Creator", "Author", "Subject", "Keywords"):
                info.pop(k, None)
                info.pop(k.encode(), None)

    from app.core.resource_gate import pdf_render_slot

    with pdf_render_slot(), _RENDER_LOCK:
        html_str = report_html(task, rv, **kwargs)
        fc = FontConfiguration()
        try:
            raw_pdf = HTML(
                string=html_str,
                url_fetcher=OfflineFonts(
                    allowed_protocols={"file"},
                    fail_on_errors=True,
                ),
            ).write_pdf(
                font_config=fc,
                full_fonts=False,
                finisher=_clear_pdf_info,
            )
        finally:
            del fc
    return sanitize_pdf_metadata(raw_pdf)
