"""把原文字节解析成按页的文本。不做 OCR:没有文字层的 PDF 交给 OCR 步骤。

PDF 使用 PDFium(pypdfium2)提取文字层。实测对比:pdfminer 在版面复杂的法条页(如新加坡 2012 年版 PDPA)
会把句子顺序弄乱,法律文本不能接受;PDFium 保持内容流顺序,且快得多。
"""

from __future__ import annotations

import re
import threading
import unicodedata
from collections import Counter
from dataclasses import dataclass, field

import pypdfium2 as pdfium
from bs4 import BeautifulSoup

from app.ingestion.clauses import is_article_heading
from app.ingestion.egov_xml import EgovError, egov_lines, is_egov_xml
from app.ingestion.ocr_layout import find_gutter
from app.ingestion.pdf_columns import _segments, column_text
from app.ingestion.rtf_text import RtfError, is_rtf, rtf_paragraphs
from app.ingestion.source_layout import (
    is_english_page,
    is_reference_page,
    ltr_page,
    resolve_unmapped_hyphens,
)
from app.ingestion.word_text import WordError, is_doc, is_docx, word_paragraphs

# 平均每页字符数低于此值,判定为扫描件(没有文字层)
NEEDS_OCR_MIN_CHARS_PER_PAGE = 30

# PDFium 不是线程安全的,全进程所有 pdfium 调用共用同一把可重入锁串行化
_PDFIUM_LOCK = threading.RLock()


class ParseError(Exception):
    pass


@dataclass
class ParsedDocument:
    kind: str  # pdf / html / text
    pages: list[str]
    layout_events: list[dict] = field(default_factory=list)

    @property
    def char_count(self) -> int:
        return sum(len(p.strip()) for p in self.pages)

    @property
    def looks_scanned(self) -> bool:
        if self.kind != "pdf" or not self.pages:
            return False
        return self.char_count / len(self.pages) < NEEDS_OCR_MIN_CHARS_PER_PAGE


def detect_kind(content: bytes, mime: str) -> str:
    head = content[:1024].lstrip()
    if head.startswith(b"%PDF"):
        return "pdf"
    if is_rtf(content):
        return "rtf"
    if is_docx(content) or is_doc(content):
        return "word"
    if is_egov_xml(content):
        return "egov"
    lowered = head[:200].lower()
    if mime in ("text/html", "application/xhtml+xml") or lowered.startswith(
        (b"<!doctype html", b"<html")
    ):
        return "html"
    if mime.startswith("text/"):
        return "text"
    raise ParseError(f"暂不支持的文件类型: {mime or '未知'}")


def _decode(content: bytes) -> str:
    for enc in ("utf-8-sig", "utf-16"):
        try:
            return content.decode(enc)
        except UnicodeDecodeError:
            continue
    raise ParseError("无法识别文本编码(需要 UTF-8)")


_PUA_BULLETS = str.maketrans(
    {
        "\uf0b7": "•",
        "\uf0a7": "•",
        "\uf0d8": "•",
        "\uf0fc": "✓",
        "\uf076": "•",
        "\uf0be": "•",
        "\uf06c": "•",
        "\uf0a8": "☐",
        "\uf0fe": "☑",
    }
)


def _normalise_pdf_text(text: str) -> str:
    """统一换行,去掉空行,将常见私有区项目符号映射为标准 Unicode 符号。"""
    text = text.translate(_PUA_BULLETS)
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return "\n".join(line.rstrip() for line in lines if line.strip())


_REVERSED_LATIN_APOS = re.compile(r"\b[A-Za-zÀ-ÿ]{2,}[’'][ldsnjcm]\b", re.IGNORECASE)


def _has_reversed_latin_tokens(text: str) -> bool:
    """Detect Latin/French PDFs exported from an RTL layout engine where word order on each line
    is mirrored (e.g. ``identifier’d ... ensemble’l regroupe biométrie La``)."""
    letters = [c for c in text if c.isalpha()]
    if len(letters) < 60:
        return False
    latin = sum(1 for c in letters if unicodedata.name(c, "").startswith("LATIN"))
    arabic = sum(1 for c in letters if "\u0600" <= c <= "\u06ff")
    if latin / len(letters) < 0.85 or arabic > 0:
        return False
    return len(_REVERSED_LATIN_APOS.findall(text)) >= 2


def _reconstruct_reversed_latin_page(page, text_page) -> str | None:
    """Reconstruct natural top-to-bottom, column-aware LTR reading order from PDF glyph boxes."""
    try:
        width, height = page.get_size()
        cnt = text_page.count_rects()
        if cnt < 5 or cnt > 20000:
            return None
        rects = [text_page.get_rect(k) for k in range(cnt)]
        rects = [r for r in rects if r[2] > r[0] and r[3] > r[1]]
        segs = sorted(_segments(rects, width), key=lambda r: -((r[1] + r[3]) / 2))
        mid_lo, mid_hi = width * 0.44, width * 0.56
        ordered_segs: list[tuple[float, float, float, float]] = []
        band: list[tuple[float, float, float, float]] = []

        def flush_band() -> None:
            if not band:
                return
            boxes = [(x0, height - t, x1, height - b) for (x0, b, x1, t) in band]
            gutter = find_gutter(boxes, width)
            if gutter is not None:
                by_y = lambda r: -((r[1] + r[3]) / 2)  # noqa: E731
                left_col = sorted([s for s in band if s[2] <= gutter + 2.0], key=by_y)
                right_col = sorted([s for s in band if s not in left_col], key=by_y)
                ordered_segs.extend(left_col)
                ordered_segs.extend(right_col)
            else:
                band.sort(key=lambda r: (-round(((r[1] + r[3]) / 2) / 4), r[0]))
                ordered_segs.extend(band)
            band.clear()

        for s in segs:
            if s[0] < mid_lo and s[2] > mid_hi:
                flush_band()
                ordered_segs.append(s)
            else:
                band.append(s)
        flush_band()

        used: set[int] = set()
        lines_out: list[str] = []
        n_chars = text_page.count_chars()
        for bx0, bb, bx1, bt in ordered_segs:
            lines: list[list] = []
            for idx in range(n_chars):
                if idx in used:
                    continue
                ch = text_page.get_text_range(idx, 1)
                if ch in ("", "\r", "\n", "\ufffd", "\ufffe"):
                    continue
                x0, b, x1, t = text_page.get_charbox(idx, loose=True)
                cx, cy = (x0 + x1) / 2, (b + t) / 2
                if bx0 - 2.0 <= cx <= bx1 + 2.0 and bb - 2.0 <= cy <= bt + 2.0:
                    used.add(idx)
                    row = next((x for x in lines if abs(x[0] - cy) < 3.5), None)
                    if row is None:
                        row = [cy, []]
                        lines.append(row)
                    row[1].append((x0, x1, ch))
            for _, gl in sorted(lines, key=lambda x: -x[0]):
                gl.sort(key=lambda g: g[0])
                s_txt, end = "", None
                for x0, x1, ch in gl:
                    need_space = (
                        end is not None
                        and x0 - end > 2.2
                        and not ch.isspace()
                        and (not s_txt or not s_txt[-1].isspace())
                    )
                    if need_space:
                        s_txt += " "
                    s_txt += ch
                    end = x1
                cleaned = " ".join(s_txt.split())
                if cleaned:
                    lines_out.append(cleaned)
        joined = "\n".join(lines_out)
        joined = re.sub(r"\)([0-9A-Za-zÀ-ÿ][^()\n]{0,60})\(", r"(\1)", joined)
        joined = re.sub(r"\(([^()]{1,240}?)\((?=[\s.;:,!?]|$)", r"(\1)", joined)
        return joined if len(joined) >= 60 else None
    except Exception:  # noqa: BLE001
        return None


def parse_pdf(content: bytes, *, layout_events: list[dict] | None = None) -> list[str]:
    try:
        with _PDFIUM_LOCK:
            doc = pdfium.PdfDocument(content)
            try:
                pages = []
                for i in range(len(doc)):
                    page = doc[i]
                    text_page = page.get_textpage()
                    try:
                        text = _normalise_pdf_text(text_page.get_text_range())
                        # Restrict geometric ordering to English bibliography pages;
                        # Arabic/mixed text and normative multi-column pages stay untouched.
                        if text.count("://https") >= 3 and is_english_page(text):
                            try:
                                layout = ltr_page(text_page)
                                if is_reference_page(layout["text"]):
                                    layout = resolve_unmapped_hyphens(page, text_page, layout)
                                    text = layout["text"]
                                    if layout_events is not None:
                                        layout_events.append({"page_number": i + 1, **layout})
                            except ValueError as exc:
                                raise ParseError(f"参考文献页 {i + 1} 版面核验失败: {exc}") from exc
                        elif _has_reversed_latin_tokens(text):
                            repaired = _reconstruct_reversed_latin_page(page, text_page)
                            if repaired:
                                text = _normalise_pdf_text(repaired)
                        else:
                            ordered = column_text(page, text_page)
                            if ordered:
                                text = _normalise_pdf_text(ordered)
                        pages.append(text)
                    finally:
                        text_page.close()
                        page.close()
                return pages
            finally:
                doc.close()
    except pdfium.PdfiumError as e:
        raise ParseError(f"PDF 解析失败: {e}") from e


_INLINE_TAGS = frozenset(
    {
        "span", "a", "em", "strong", "b", "i", "u", "small", "abbr",
        "dfn", "cite", "mark", "sup", "sub", "bdi", "bdo", "font", "q",
        "code", "var", "time", "ins", "del", "s",
    }
)


def _unwrap_inline_tags(root) -> None:
    """Collapse inline formatting tags inside HTML so a heading like
    ``<h2><span class="num">1</span><span class="heading">Basic concepts</span></h2>``
    stays on one line (``1 Basic concepts``) instead of breaking across multiple lines."""
    from bs4 import NavigableString

    for tag in list(root.find_all(_INLINE_TAGS)):
        if tag.parent is None:
            continue
        prev = tag.previous_sibling
        txt = tag.get_text()
        if (
            prev is not None
            and txt
            and not txt[0].isspace()
            and txt[0] not in ".,;:!?)]}»”’"
        ):
            prev_txt = str(prev) if isinstance(prev, NavigableString) else prev.get_text()
            if prev_txt and not prev_txt[-1].isspace() and prev_txt[-1] not in "([{«“‘/-—–":
                # Keep drop-cap capital joined to lowercase continuation ("B" + "e it enacted")
                is_drop_cap = (
                    len(prev_txt.strip()) == 1
                    and prev_txt.strip().isupper()
                    and txt[0].islower()
                )
                if not is_drop_cap:
                    tag.insert_before(" ")
        tag.unwrap()
    root.smooth()


def parse_html(content: bytes) -> list[str]:
    soup = BeautifulSoup(content, "html.parser")
    for tag in soup(["script", "style", "noscript", "nav", "footer", "header", "aside"]):
        tag.decompose()
    for tag in list(soup.find_all(attrs={"hidden": True})):
        if tag.parent is not None:
            tag.decompose()
    for tag in list(
        soup.find_all(
            class_=lambda c: bool(c)
            and "d-none" in (c if isinstance(c, list) else str(c).split())
        )
    ):
        if tag.parent is not None:
            tag.decompose()
    # UK Statutory Instruments place <span class="num">1.</span> after <span class="heading">
    # inside <h2>; split onto separate lines so clauses.py attaches the heading to number "1.".
    for h in soup.find_all(re.compile(r"^h[1-6]$")):
        hd = h.find("span", class_="heading")
        nm = h.find("span", class_="num")
        if hd is not None and nm is not None and nm in hd.find_all_next("span"):
            nm.insert_before("\n")
    _unwrap_inline_tags(soup)
    # Reusable structural adapter: choose the narrowest container containing all
    # numbered legal headings. No site selectors, law names or expected articles.
    from app.ingestion.clauses import match_header

    numbered = [
        h
        for h in soup.find_all(re.compile(r"^h[1-6]$"))
        if any(match_header(ln) for ln in h.get_text("\n").splitlines())
    ]
    root = soup
    if len(numbered) >= 3:
        candidates = [
            t
            for t in soup.find_all(["main", "article", "section", "div"])
            if all(h in t.descendants for h in numbered)
        ]
        if candidates:
            root = min(candidates, key=lambda t: len(t.get_text()))
    lines = [" ".join(line.split()) for line in root.get_text("\n").splitlines()]
    nonblank = [line for line in lines if line]
    # Join standalone subsection/paragraph markers like "(1)" or "(a)" emitted by structured HTML
    # legislation (e.g. <h2 class="num">(1)</h2><p>...</p>) onto their body line.
    _sub_only = re.compile(r"^\((?:\d{1,3}[A-Za-z]?|[a-z]{1,2}|[ivxlcdm]{1,5})\)$")
    merged: list[str] = []
    idx = 0
    while idx < len(nonblank):
        cur = nonblank[idx]
        if (
            _sub_only.match(cur)
            and idx + 1 < len(nonblank)
            and not _sub_only.match(nonblank[idx + 1])
        ):
            merged.append(f"{cur} {nonblank[idx + 1]}")
            idx += 2
            continue
        merged.append(cur)
        idx += 1
    return ["\n".join(merged)]


_DIGITS = re.compile(r"[0-9٠-٩]+")
_EDGE_LINES = 2  # 只看每页开头/结尾各 2 行
_MAX_FURNITURE_LEN = 120


def _norm_furniture(line: str) -> str:
    return _DIGITS.sub("#", " ".join(line.split())).strip()


# 官方公报的报头行（“公报名 + 期号/日期/页码”）：名称是各语种“官方公报”的通用说法，
# 新增国家只需补词，不针对某个国家或文件。
GAZETTE_NAMES = (
    "الجريدة الرسمية",
    "الوقائع المصرية",
    "Journal Officiel",
    "Bulletin Officiel",
    "Official Gazette",
    "Gazzetta Ufficiale",
    "Amtsblatt",
    "Boletín Oficial",
)
_MASTHEAD = re.compile(
    r"^\s*(?:(?:N°|No\.?|Page|صفحة|عدد)?\s*[0-9٠-٩]{1,5}\s+)*"
    r"(?:" + "|".join(re.escape(n) for n in GAZETTE_NAMES) + r")\b"
    r"(?=[^\n]{0,60}?(?:العدد|N°|No\.|Page|Seite|[—–-]))[^\n.]{0,100}$",
    re.IGNORECASE,
)
_PAGE_NO_ONLY = re.compile(r"^\s*[0-9٠-٩]{1,4}\s*$")


def strip_gazette_mastheads(text: str) -> tuple[str, int]:
    """Remove running gazette mastheads from a text (page or clause): a short line that starts with
    the gazette's name and carries an issue number, date or page number. A page number on its own
    line right next to a masthead goes with it. Returns (text, mastheads removed). A sentence that
    merely cites the gazette ("publié au Journal Officiel n° 12 du …") is long or ends with a full
    stop and stays."""
    lines = text.splitlines()
    drop: set[int] = set()
    found = 0
    for i, line in enumerate(lines):
        if len(line.strip()) <= 120 and _MASTHEAD.match(line):
            drop.add(i)
            found += 1
            for j in (i - 1, i + 1):
                if 0 <= j < len(lines) and _PAGE_NO_ONLY.match(lines[j]):
                    drop.add(j)
    if not drop:
        return text, 0
    return "\n".join(ln for i, ln in enumerate(lines) if i not in drop), found


def strip_running_headers(pages: list[str]) -> tuple[list[str], list[str]]:
    """去掉 PDF 里每页重复出现的页眉/页脚/页码(例如"Page 3 of 20"、文件名)。

    保守规则:至少 3 页;只看每页开头/结尾各 2 行;数字归一后,在不少于一半的页面上重复出现才算;
    长度不超过 120 字符。返回 (处理后的页面, 被移除的行模式),被移除内容会写进处理事件,便于核对。
    原文件始终保留在归档中,这里只影响条款文本。
    """
    masthead_pages = [strip_gazette_mastheads(p) for p in pages]
    removed_mastheads = sum(n for _, n in masthead_pages)
    pages = [p for p, _ in masthead_pages]
    marker = ["公报报头"] if removed_mastheads else []
    if len(pages) < 3:
        return pages, marker
    split_pages = [p.splitlines() for p in pages]
    counts: Counter[str] = Counter()
    for lines in split_pages:
        nonblank = [i for i, ln in enumerate(lines) if ln.strip()]
        edge_n = 3 if len(nonblank) >= 8 else _EDGE_LINES
        edge = nonblank[:edge_n] + nonblank[-edge_n:]
        seen = {
            _norm_furniture(lines[i])
            for i in set(edge)
            if len(lines[i].strip()) <= _MAX_FURNITURE_LEN and not is_article_heading(lines[i])
        }
        counts.update(s for s in seen if s)
    # 奇偶页页眉不同的文件里,每种页眉只出现在约一半的页面上,所以阈值取 40%
    threshold = max(3, int(len(pages) * 0.4))
    furniture = {s for s, c in counts.items() if c >= threshold}
    if not furniture:
        return pages, marker

    cleaned: list[str] = []
    for lines in split_pages:
        nonblank = [i for i, ln in enumerate(lines) if ln.strip()]
        edge_n = 3 if len(nonblank) >= 8 else _EDGE_LINES
        edge = set(nonblank[:edge_n] + nonblank[-edge_n:])
        keep = [
            ln
            for i, ln in enumerate(lines)
            if not (i in edge and _norm_furniture(ln) in furniture and not is_article_heading(ln))
        ]
        cleaned.append("\n".join(keep))
    return cleaned, marker + sorted(furniture)


_MARGIN_NO = re.compile(r"^(?:(?P<body>.*\S)\s+)?(?P<n>\d{1,2})$")  # 行尾数字,或单独成行的数字


def _longest_margin_chain(hits: list[tuple[int, int]]) -> list[tuple[int, int]]:
    best: list[tuple[int, int]] = []
    for start in range(len(hits)):
        chain = [hits[start]]
        for idx, n in hits[start + 1 :]:
            prev_idx, prev_n = chain[-1]
            if n > prev_n and abs((idx - prev_idx) - (n - prev_n)) <= 2:
                chain.append((idx, n))
        if len(chain) > len(best):
            best = chain
    return best


def strip_margin_line_numbers(pages: list[str]) -> tuple[list[str], int]:
    """去掉法条页边的行号(新加坡早期版式每 5 行在行尾带一个 5、10、15...)。

    保守规则(防止误删正文里的 "section 5" 之类):候选行以 5 的倍数结尾;必须形成至少 3 个的"链":
    后一个数字比前一个大,且行号之间的行距与数字差基本一致(误差不超过 2 行)。
    只清除链上的行号。返回 (处理后的页面, 被清除的行号个数)。
    """
    cleaned: list[str] = []
    removed = 0
    for page in pages:
        lines = page.splitlines()
        hits: list[tuple[int, int]] = []  # (行下标, 行号)
        for i, line in enumerate(lines):
            m = _MARGIN_NO.match(line)
            if m and int(m.group("n")) % 5 == 0 and int(m.group("n")) <= 60:
                hits.append((i, int(m.group("n"))))
        chain = _longest_margin_chain(hits)
        if len(chain) >= 3:
            drop: set[int] = set()
            for i, _ in chain:
                m = _MARGIN_NO.match(lines[i])
                assert m is not None
                if m.group("body"):
                    lines[i] = m.group("body")
                else:
                    drop.add(i)  # 整行只有行号:删除该行
            removed += len(chain)
            cleaned.append("\n".join(ln for i, ln in enumerate(lines) if i not in drop))
        else:
            cleaned.append(page)
    return cleaned, removed


_STOPWORDS = {
    "en": {
        "the",
        "of",
        "and",
        "to",
        "in",
        "a",
        "is",
        "be",
        "that",
        "or",
        "for",
        "by",
        "any",
        "this",
    },
    "fr": {
        "de",
        "la",
        "le",
        "et",
        "les",
        "des",
        "du",
        "en",
        "un",
        "une",
        "que",
        "est",
        "pour",
        "au",
    },
}
_WORD = re.compile(r"[^\W\d_]+", re.UNICODE)


def _is_arabic(c: str) -> bool:
    return "\u0600" <= c <= "\u06ff" or "\u0750" <= c <= "\u077f" or "\ufb50" <= c <= "\ufefc"


def text_layer_garbled(pages: list[str], language: str) -> str | None:
    """PDF 有文字层但内容是乱码(字体编码缺失导致)时返回原因,否则返回 None。

    这类文件如果当成"已解析"会把乱码入库,所以要和"没有文字层"一样走 OCR。
    判断依据:控制字符比例;预期文字(阿拉伯文/拉丁文)占字母的比例;英法文的常用词命中率。
    """
    text = "\n".join(pages)
    if len(text.strip()) < 200:
        return None
    controls = sum(1 for c in text if unicodedata.category(c) == "Cc" and c not in "\n\r\t\f")
    if controls / len(text) > 0.01:
        return f"文字层含大量控制字符({controls} 个),疑似字体编码缺失导致的乱码"
    letters = [c for c in text if c.isalpha()]
    if len(letters) < 100:
        return None
    broken_glyphs = sum(1 for c in text if c == "\ufffd" or "\ue000" <= c <= "\uf8ff")
    if broken_glyphs >= 8 and broken_glyphs / len(letters) > 0.005:
        return f"文字层含未映射缺字或私有编码字符({broken_glyphs} 个),疑似字体编码缺失"
    lang = language.split("-")[0].lower()
    if lang == "ar":
        ratio = sum(1 for c in letters if _is_arabic(c)) / len(letters)
        if ratio < 0.6:
            return f"阿拉伯文文件的文字层里阿拉伯字母只占 {ratio:.0%},疑似乱码"
    elif lang == "bn":
        ratio = sum(1 for c in letters if "\u0980" <= c <= "\u09ff") / len(letters)
        if ratio < 0.5:
            return f"孟加拉文文件的文字层里孟加拉字母只占 {ratio:.0%},疑似旧版非标准字体乱码"
    elif lang in _STOPWORDS:
        latin = sum(1 for c in letters if unicodedata.name(c, "").startswith("LATIN")) / len(
            letters
        )
        if latin < 0.9:
            return f"拉丁字母只占 {latin:.0%},疑似乱码"
        words = [w.lower() for w in _WORD.findall(text)]
        if words:
            hit = sum(1 for w in words if w in _STOPWORDS[lang]) / len(words)
            if hit < 0.04:
                return f"常用词命中率仅 {hit:.1%},疑似乱码"
        corrupted_tokens = len(re.findall(r"[A-Za-z]+[€\[\]{};~|]+[A-Za-z]+", text))
        if corrupted_tokens >= 5 and corrupted_tokens / max(len(words), 1) > 0.0005:
            return f"文字层含旧版识别错乱词({corrupted_tokens} 处),需重新图像识别"
    return None


def parse_document(content: bytes, mime: str) -> ParsedDocument:
    kind = detect_kind(content, mime)
    if kind == "pdf":
        events = []
        return ParsedDocument(kind, parse_pdf(content, layout_events=events), events)
    if kind == "html":
        return ParsedDocument(kind, parse_html(content))
    if kind == "egov":
        try:
            return ParsedDocument(kind, [chr(10).join(egov_lines(content))])
        except EgovError as exc:
            raise ParseError(str(exc)) from exc
    if kind == "word":
        try:
            return ParsedDocument(kind, [chr(10).join(word_paragraphs(content))])
        except WordError as exc:
            raise ParseError(str(exc)) from exc
    if kind == "rtf":
        try:
            return ParsedDocument(kind, [chr(10).join(rtf_paragraphs(content))])
        except RtfError as exc:
            raise ParseError(str(exc)) from exc
    return ParsedDocument(kind, [_decode(content)])
