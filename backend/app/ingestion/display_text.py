# ruff: noqa: E501
"""Clause text as shown to a reader or quoted in a document — the stored text stays as it was.

Gazette scans and PDFs carry the running header of each page (“الوقائع المصرية — العدد ٢٤٤ تابع …”,
“Journal officiel de la République tunisienne — N° 61”) and, in some files, the gazette's table of
contents glued to the last article. Splitting the files again would mean re-translating and
re-extracting them; the reading view and the quotes drop these lines instead. A line is a running
header only when it is short and starts with the gazette's name (or is just an issue number), so a
sentence that mentions the gazette (“本法自在官方公报上公布之日起生效”) is never touched.
Evidence quotes are checked against the stored text, which is not changed.
"""

from __future__ import annotations

import re

_CONTENTS = re.compile(
    r"^\s*(?:(الفهرس|فهرس|المحتويات|المحتوى|محتويات|sommaire|table des mati[eè]res|table des dispositions|"
    r"contents|table of contents|table of provisions|inhaltsverzeichnis|inhoudsopgave|[íi]ndice|spis tre[śs]ci|содержание|"
    r"目\s*录|目\s*次)\s*$|目\s*录\s+\d{1,2}\s+\S+)",
    re.IGNORECASE,
)
# 正文小节标题“Contents”（如加拿大《电信法》“Contents / (2) An undertaking (a) must...”）：后紧跟法条编号或正文句子，绝非公报目录
_STATUTORY_AFTER_CONTENTS = re.compile(
    r"^\s*(?:[（(](?:\d{1,2}[A-Za-z]?|[a-zA-Z])[)）](?:\s|$)|"
    r"(?:Section|Article|Art\.|Sec\.|Sub-?section)\s+\d|"
    r".*\b(?:shall|must|may\s+not|is\s+guilty|undertaking|contravenes?|applies\s+to)\b.*[.。;；]\s*$)",
    re.IGNORECASE,
)
# 页眉：短、带数字（期号、页码）、不像一句话
_PAGE_HEADER = re.compile(r"^(?=.*[\d٠-٩])[^。.!?；;:：]{1,40}$")
_LEAD = r"^[\s\d٠-٩#\-–—|(（《]*"
_RUNNING = [
    re.compile(_LEAD + r"(الجريدة\s*الرسمية|الوقائع\s*المصرية)", re.U),
    re.compile(r"^\s*(العدد|عدد)\s*[\d٠-٩]*\s*(مكرر|تابع)?\s*[\d٠-٩]*\s*$", re.U),
    re.compile(_LEAD + r"(journal\s+officiel|bulletin\s+officiel)\b", re.IGNORECASE),
    re.compile(_LEAD + r"((突尼斯共和国|埃及|黎巴嫩|摩洛哥)?(官方公报|政府公报)|《(埃及)?公报》)"),
]
_SENTENCE = re.compile(r"本法|本条例|本决定|公布|生效|援引|执行|يعمل|ينشر|يُنشر|publié|entre en vigueur|sera publié", re.IGNORECASE)
_MAX = 70


_DANGLING_GAZETTE_INTRO = re.compile(
    r"(?:\b(?:au|dans le|du|in the|at the)|(?:^|\s)(?:في|فى|بـ|بالجريدة))\s*$",
    re.IGNORECASE,
)
_INLINE_ZH_TOC = re.compile(
    r"^(.{20,300}?)\s+目\s*录\s+(?=(?:序言|前言|引言|1[\s.、]|一[、\s]|第[一1][章编部分]|\d+\s+\S))"
)
_CLAUSE_HEAD = re.compile(
    r"(?m)^\s*(?:第\s*[(（\d一二三四五六七八九十百]|المادة|الفصل|article\b|section\b)",
    re.IGNORECASE,
)


def _running_header(line: str, prev_line: str = "") -> bool:
    s = line.strip()
    if not s or len(s) > _MAX or _SENTENCE.search(s):
        return False
    if re.search(r"[.。]\s*$", s):
        return False
    if prev_line and _DANGLING_GAZETTE_INTRO.search(prev_line.strip()):
        return False
    return any(p.search(s) for p in _RUNNING)


def cut_at_contents(text: str) -> str:
    """Drop a gazette table of contents glued to the end of a clause (with the header lines before it)."""
    lines = text.split("\n")
    for i, line in enumerate(lines):
        if i and _CONTENTS.match(line):
            # 防止把法规正文中题为“Contents”（如“承诺书的内容”）的小节标题误判为目录而截断后续法条
            after_nonempty = [x.strip() for x in lines[i + 1 : i + 10] if x.strip()]
            if after_nonempty and any(_STATUTORY_AFTER_CONTENTS.match(x) for x in after_nonempty[:3]):
                continue
            kept = lines[:i]
            while kept and (len(kept[-1].strip()) <= 3 or _PAGE_HEADER.match(kept[-1].strip())):
                kept.pop()
            candidate = "\n".join(kept).rstrip()
            if len(candidate) >= 120 or (len(candidate) >= 12 and _CLAUSE_HEAD.search(candidate)):
                return candidate
        m_in = _INLINE_ZH_TOC.match(line)
        if m_in and (i > 0 or len(text) >= 800):
            kept = [*lines[:i], m_in.group(1).rstrip()]
            candidate = "\n".join(kept).rstrip()
            if len(candidate) >= 120 or (len(candidate) >= 12 and _CLAUSE_HEAD.search(candidate)):
                return candidate
    return text


_CTRL_PUA = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ue000-\uf8ff]")
_CJK = re.compile(r"[一-鿿]")
_KANA = re.compile(r"[\u3040-\u30ff]")
_COMPACT_SCRIPT = re.compile(r"[\u3040-\u30ff\uac00-\ud7af]")


def for_reading(
    text: str | None,
    *,
    is_translation: bool | None = None,
    strip_contents: bool = True,
) -> str:
    if not text:
        return text or ""
    from app.ingestion.noise import clean_text, clean_translation

    text = _CTRL_PUA.sub("", text.replace("\ufffd", ""))
    if strip_contents:
        text = cut_at_contents(text)
    raw_lines = text.split("\n")
    lines: list[str] = []
    for line in raw_lines:
        prev_nonempty = next((x for x in reversed(lines) if x.strip()), "")
        if _running_header(line, prev_nonempty):
            continue
        lines.append(line)
    text = "\n".join(lines).strip("\n") or text
    # 网页导航、下载链接、地址电话、下一章标题；中文译文另去句中的公报页眉和阿拉伯文残片（见 noise）
    # 日文原文含汉字和假名，绝不可误判为中文译文！
    if is_translation is None:
        use_tr = bool(_CJK.search(text[:400])) and not bool(_KANA.search(text[:400]))
    else:
        use_tr = is_translation
    cleaned = clean_translation(text) if use_tr else clean_text(text)
    return _CTRL_PUA.sub("", cleaned)


def _ratio_band_distance(ratio: float, low: float, high: float) -> float:
    if low <= ratio <= high:
        return 0.0
    if ratio < low:
        return (low - ratio) / max(low, 1e-6)
    return (ratio - high) / max(high, 1e-6)


def for_reading_pair(original: str | None, translated: str | None) -> tuple[str, str]:
    """Symmetric bilingual reader cleaning: guarantees one-sided TOC truncation can never
    amputate only one side of a balanced bilingual pair while keeping genuine one-sided
    gazette TOC stripping intact."""
    orig_raw = original or ""
    zh_raw = translated or ""
    if not orig_raw or not zh_raw:
        return (
            for_reading(orig_raw, is_translation=False),
            for_reading(zh_raw, is_translation=True) if zh_raw else "",
        )
    o_nocut = for_reading(orig_raw, is_translation=False, strip_contents=False)
    z_nocut = for_reading(zh_raw, is_translation=True, strip_contents=False)
    o_cut = for_reading(orig_raw, is_translation=False, strip_contents=True)
    z_cut = for_reading(zh_raw, is_translation=True, strip_contents=True)

    drop_o = (len(o_nocut) - len(o_cut)) / max(1, len(o_nocut))
    drop_z = (len(z_nocut) - len(z_cut)) / max(1, len(z_nocut))

    # 均未触发裁切：直接采纳
    if drop_o <= 0.03 and drop_z <= 0.03:
        return o_cut, z_cut

    # 只要两侧裁切幅度差距 >= 15%（无论是一侧未裁，还是如澳首都领地封面页两侧在“第1个/第2个目录”错位裁切），
    # 仅当裁切使译文/原文长度比严格更接近健康区间时保留，否则双边同保留防失衡！
    if abs(drop_o - drop_z) >= 0.15:
        is_compact = bool(_COMPACT_SCRIPT.search(o_nocut[:600]))
        low, high = (0.45, 1.35) if is_compact else (0.18, 1.15)
        r_nocut = len(z_nocut) / max(1, len(o_nocut))
        r_cut = len(z_cut) / max(1, len(o_cut))
        if _ratio_band_distance(r_cut, low, high) >= _ratio_band_distance(r_nocut, low, high):
            return o_nocut, z_nocut
    return o_cut, z_cut
