# ruff: noqa: E501
"""Universal 15+2 Language Host-Country Compliance Document & Consulting Report Engine.

Covers:
- Chinese (`zh`) and International Regulatory English (`en`);
- All 15 Host-Country Official Languages across our 46+ jurisdictions:
  Tier 1 (Latin / Latin-Ext): `fr`, `de`, `es`, `pt`, `it`, `nl`, `id`, `tr`, `pl`
  Tier 2 (East & Southeast Asian): `ja` (Joyo Kanji + Kana gate), `ko` (Hangul), `th` (Thai ZWSP cluster-safe break), `vi` (Vietnamese)
  Tier 3 (RTL & Cyrillic): `ar` (Arabic RTL mirrored tables + LRI/PDI BiDi isolation), `ru` (Cyrillic)

Guarantees:
1. On-demand bounded lexicon loading (`lru_cache(maxsize=3)`) + explicit cache release for 1.6 GiB zero-Swap hosts;
2. Per-language persistent `DocumentNarrative` cache (`{code}__{lang}_v1`) + `Redactor` egress desensitization;
3. Verbatim preservation of official host-country statutory quotes when source & target languages match;
4. Deterministic zero-untranslated-Chinese gate (strict 0-Han for 14 non-JA languages; `cp932` + Kana/Shinjitai gate for `ja`).
"""

from __future__ import annotations

import asyncio
import gc
import hashlib
import json
import re
import uuid
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.analysis.document_basis import country_of
from app.analysis.document_narrative import DocumentNarrative
from app.analysis.english_report import (
    _allow_live_llm_now,
    _collect_translatable_slots,
    _get_inflight_lock,
    _zh_numeral_to_int,
    build_english_consulting_report_blocks,
    build_english_doc_blocks,
)
from app.analysis.llm import LlmUnavailableError, call_llm_json
from app.analysis.models import AnalysisTask

LEXICON_PATH = Path(__file__).with_name("multilingual_lexicon.json")

HOST_REPORT_LANGS: tuple[str, ...] = (
    "fr",
    "de",
    "es",
    "pt",
    "it",
    "nl",
    "id",
    "tr",
    "pl",
    "ja",
    "ko",
    "th",
    "vi",
    "ar",
    "ru",
)
ALL_FOREIGN_LANGS: tuple[str, ...] = ("en", *HOST_REPORT_LANGS)
ALL_REPORT_LANGS: tuple[str, ...] = ("zh", "en", *HOST_REPORT_LANGS)

LANGUAGE_META: dict[str, dict[str, Any]] = {
    "zh": {"code": "zh", "name_zh": "中文", "native": "简体中文", "rtl": False},
    "en": {"code": "en", "name_zh": "英语", "native": "English", "rtl": False},
    "fr": {"code": "fr", "name_zh": "法语", "native": "Français", "rtl": False},
    "de": {"code": "de", "name_zh": "德语", "native": "Deutsch", "rtl": False},
    "es": {"code": "es", "name_zh": "西班牙语", "native": "Español", "rtl": False},
    "pt": {"code": "pt", "name_zh": "葡萄牙语", "native": "Português", "rtl": False},
    "it": {"code": "it", "name_zh": "意大利语", "native": "Italiano", "rtl": False},
    "nl": {"code": "nl", "name_zh": "荷兰语", "native": "Nederlands", "rtl": False},
    "id": {"code": "id", "name_zh": "印尼语", "native": "Bahasa Indonesia", "rtl": False},
    "tr": {"code": "tr", "name_zh": "土耳其语", "native": "Türkçe", "rtl": False},
    "pl": {"code": "pl", "name_zh": "波兰语", "native": "Polski", "rtl": False},
    "ja": {"code": "ja", "name_zh": "日语", "native": "日本語", "rtl": False},
    "ko": {"code": "ko", "name_zh": "韩语", "native": "한국어", "rtl": False},
    "th": {"code": "th", "name_zh": "泰语", "native": "ภาษาไทย", "rtl": False},
    "vi": {"code": "vi", "name_zh": "越南语", "native": "Tiếng Việt", "rtl": False},
    "ar": {"code": "ar", "name_zh": "阿拉伯语", "native": "العربية", "rtl": True},
    "ru": {"code": "ru", "name_zh": "俄语", "native": "Русский", "rtl": False},
}

# Mapping of ISO jurisdiction codes to primary official host-country language(s)
COUNTRY_OFFICIAL_LANGS: dict[str, tuple[str, ...]] = {
    "CN": ("zh",),
    "SG": ("en",),
    "GB": ("en",),
    "US": ("en",),
    "AU": ("en",),
    "NZ": ("en",),
    "IE": ("en",),
    "IN": ("en",),
    "PH": ("en",),
    "ZA": ("en",),
    "NG": ("en",),
    "KE": ("en",),
    "PK": ("en",),
    "IL": ("en",),
    "EU": ("en", "fr", "de"),
    "CA": ("en", "fr"),
    "FR": ("fr",),
    "MA": ("fr", "ar"),
    "TN": ("ar", "fr"),
    "DZ": ("ar", "fr"),
    "BE": ("fr", "nl", "de"),
    "LU": ("fr", "de"),
    "CH": ("de", "fr", "it"),
    "DE": ("de",),
    "AT": ("de",),
    "ES": ("es",),
    "MX": ("es",),
    "AR": ("es",),
    "CL": ("es",),
    "CO": ("es",),
    "PE": ("es",),
    "UY": ("es",),
    "PT": ("pt",),
    "BR": ("pt",),
    "IT": ("it",),
    "NL": ("nl",),
    "ID": ("id",),
    "MY": ("en",),
    "BD": ("en",),
    "LK": ("en",),
    "TR": ("tr",),
    "PL": ("pl",),
    "JP": ("ja",),
    "KR": ("ko",),
    "TH": ("th",),
    "VN": ("vi",),
    "AE": ("ar", "en"),
    "SA": ("ar",),
    "EG": ("ar",),
    "LB": ("ar", "fr", "en"),
    "QA": ("ar",),
    "KW": ("ar",),
    "OM": ("ar",),
    "BH": ("ar",),
    "JO": ("ar",),
    "RU": ("ru",),
    "KZ": ("ru",),
    "KG": ("ru",),
    "UZ": ("ru", "en"),
    "TJ": ("ru", "en"),
    "BY": ("ru",),
    "SE": ("en",),
    "DK": ("en",),
    "FI": ("en",),
    "NO": ("en",),
    "MT": ("en",),
    "IS": ("en",),
    "LI": ("de",),
    "MC": ("fr",),
    "CR": ("es",),
    "PA": ("es",),
    "EC": ("es",),
    "VE": ("es",),
    "BO": ("es",),
    "PY": ("es",),
    "DO": ("es",),
    "SN": ("fr",),
    "CI": ("fr",),
    "CM": ("fr", "en"),
    "AO": ("pt",),
}

_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ufffe\uffff]")
_HAN_AND_CJK_PUNCT_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u3000-\u303f\uff01-\uff60]")
_HAN_ONLY_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_JA_KANA_RE = re.compile(r"[\u3040-\u30ff\uff66-\uff9f]")
_PURE_HAN_CLAUSE_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]{6,}")
_THAI_LONG_RUN_RE = re.compile(r"[\u0e01-\u0e5b]{18,}")
_LTR_ATOM_AR = (
    r"(?:\+\d[\d\s\-()]{4,}\d"
    r"|\d{4}-\d{2}-\d{2}"
    r"|[A-Za-z\u00C0-\u024F][A-Za-z0-9\u00C0-\u024F._/\-+]*|\d+[A-Za-z\u00C0-\u024F][A-Za-z0-9\u00C0-\u024F._/\-+]*)"
)
_LTR_IN_AR_RE = re.compile(
    rf"{_LTR_ATOM_AR}(?:(?:,[ \t]+|[ \t]+)(?:{_LTR_ATOM_AR}|\d+(?:[.,/-]\d+)*))*"
)

def _is_cp932(ch: str) -> bool:
    try:
        ch.encode("cp932")
        return True
    except UnicodeEncodeError:
        return False


_RAW_PRC_TO_SHINJITAI: dict[str, str] = {
    "车": "車", "辆": "両", "规": "規", "则": "則", "评": "評", "输": "輸", "进": "進",
    "级": "級", "险": "険", "护": "護", "处": "処", "据": "拠", "络": "絡", "设": "設",
    "备": "備", "订": "訂", "约": "約", "责": "責", "罚": "罰", "监": "監",
    "报": "報", "审": "審", "实": "実", "现": "現", "业": "業", "务": "務", "产": "産",
    "户": "戸", "专": "専", "门": "門", "义": "義", "权": "権", "准": "準", "认": "認",
    "证": "証", "识": "識", "传": "伝", "储": "貯", "删": "削", "毁": "毀",
    "补": "補", "个": "個", "为": "為", "从": "従", "对": "対", "应": "応", "该": "該",
    "还": "還", "经": "経", "过": "過", "达": "達", "并": "並", "开": "開", "关": "関",
    "联": "連", "网": "網", "云": "雲", "电": "電", "脑": "脳", "软": "軟", "类": "類",
    "项": "項", "际": "際", "东": "東", "亚": "亜", "马": "馬", "韩": "韓", "罗": "羅",
}
_JA_WORD_FIXES: tuple[tuple[str, str], ...] = (
    ("正式申报递交前人工核签清单", "正式申告提出前確認・承認チェックリスト"),
    ("出境路径判断待补", "越境移転経路判定補足事項"),
    ("签署标准合同条款并采取加密措施", "標準契約条項を締結し暗号化措置を講じる"),
    ("禁止向境外提供重要信息", "重要情報の外国第三者提供を禁止する"),
    ("实施端到端加密", "エンドツーエンド暗号化を実施する"),
    ("未按规定履行告知义务", "法定の通知義務を履行していない"),
    ("不得在未经同意时向境外提供", "本人の同意なく外国にある第三者へ提供してはならない"),
    ("在未经同意时向境外提供", "本人の同意なく外国にある第三者へ提供する"),
    ("不得向境外提供", "外国にある第三者へ提供してはならない"),
    ("不得向外国提供", "外国にある第三者へ提供してはならない"),
    ("禁止向境外提供", "外国にある第三者への提供を禁止する"),
    ("向境外提供", "外国にある第三者へ提供する"),
    ("向外国提供", "外国にある第三者へ提供する"),
    ("未经同意", "本人の同意なく"),
    ("未按规定", "規定に違反して"),
    ("履行告知义务", "通知義務を履行する"),
    ("告知义务", "通知義務"),
    ("标准合同条款", "標準契約条項"),
    ("本合同", "本契約"),
    ("智能网联", "コネクテッド"),
    ("智能網聯", "コネクテッド"),
    ("智能網連", "コネクテッド"),
    ("回传", "送信"),
    ("回伝", "送信"),
    ("端到端加密", "エンドツーエンド暗号化"),
    ("加密措施", "暗号化措置"),
    ("重要信息", "重要情報"),
    ("重要数据", "重要データ"),
    ("个人数据管理制度", "個人データ管理規程"),
    ("个人数据", "個人データ"),
    ("个人信息", "個人情報"),
    ("轨迹数据", "走行軌跡データ"),
    ("车主", "車両所有者"),
    ("初稿", "作業草案"),
    ("成稿", "最終版"),
    ("销售", "販売"),
    ("签署", "署名"),
    ("签订", "締結"),
    ("销毁", "廃棄"),
    ("注销", "抹消"),
    ("撤销", "撤回"),
    ("删除", "削除"),
    ("存储", "保管"),
    ("传输", "移転"),
    ("处理", "取扱"),
    ("加密", "暗号化"),
    ("数据", "データ"),
    ("信息", "情報"),
    ("合规", "法令遵守"),
    ("隐私", "プライバシー"),
    ("本公司的", "当社の"),
    ("他的", "当該主体の"),
    ("她的", "当該主体の"),
    ("我们的", "当社の"),
    ("不在那里", "当該地域に所在しない"),
    ("不在", "に所在しない"),
    ("那里", "当該地域"),
    ("不得", "してはならない"),
    ("公司", "会社"),
)
_JA_EXEMPT_KANJI_SUFFIXES = (
    "株式会社", "有限会社", "合同会社",
    "保護法", "安全法", "事業法", "車両法", "契約弁法", "管理条例", "管理規定", "管理規程",
    "評価弁法", "流動規定", "人民共和国", "評価報告書", "標準契約条項", "型式認証",
    "保護委員会", "監督機関", "安全管理措置", "損害賠償責任", "個人情報", "免責事項",
    "保護措置", "登録番号",
)
_ZH_GRAMMAR_IN_JA_RE = re.compile(
    r"他的|她的|它的|我们的|你们的|他们的|本公司的|不在那里|向外国|向境外|不得向|禁止向"
    r"|未经|未経|未按|按照|依照|应当|應當|必须|必須|端到端|核签|递交|核清単|申告交前"
    r"|告知義務|重要信息|数据|信息|加密|合规|隐私|车主|車主|轨迹|請填寫|请填写|待补充|待企业"
    r"|してはならない在|[【】《》]"
)
# Strictly map ONLY PRC-simplified characters that are NOT already in Japanese JIS/CP932,
# guaranteeing 100% idempotence on valid Japanese text.
_JA_SHINJITAI_MAP = str.maketrans({k: v for k, v in _RAW_PRC_TO_SHINJITAI.items() if not _is_cp932(k)})

# Script signatures to detect if `quote_original` is already written in the target language
_TARGET_SCRIPT_CHECK: dict[str, re.Pattern[str]] = {
    "ar": re.compile(r"[\u0600-\u06ff]{4,}"),
    "ru": re.compile(r"[\u0400-\u04ff]{4,}"),
    "ko": re.compile(r"[\uac00-\ud7a3]{3,}"),
    "th": re.compile(r"[\u0e01-\u0e5b]{5,}"),
    "ja": re.compile(r"[\u3040-\u30ff]{2,}"),
    "vi": re.compile(r"[\u0110\u0111\u01a0\u01a1\u01af\u01b0\u1ea0-\u1ef9]"),
}


def normalize_report_lang(lang: str | None) -> str:
    code = str(lang or "zh").strip().lower()
    if code not in LANGUAGE_META:
        raise ValueError(f"不支持的报告输出语种：{lang}")
    return code


def list_supported_report_languages(
    source_country: str | None = None,
    recipient_country: str | None = None,
) -> dict[str, Any]:
    """Return all 17 supported report output languages plus route-recommended official host languages."""
    recommended: list[str] = []
    for raw_c in (recipient_country, source_country):
        cc = country_of(raw_c or "") or str(raw_c or "").strip().upper()
        for lg in COUNTRY_OFFICIAL_LANGS.get(cc, ()):
            if lg != "zh" and lg not in recommended:
                recommended.append(lg)
    if "en" not in recommended:
        recommended.append("en")
    return {
        "recommended": [LANGUAGE_META[lg] for lg in recommended if lg in LANGUAGE_META],
        "languages": [LANGUAGE_META[lg] for lg in ALL_REPORT_LANGS],
    }


@lru_cache(maxsize=2)
def load_lang_lexicon(lang: str) -> dict[str, Any]:
    """Load only a single target language's split lexicon file (~22 KB, LRU bounded to 2 languages)."""
    split_file = LEXICON_PATH.parent / "lexicons" / f"{lang}.json"
    if split_file.exists():
        entry = json.loads(split_file.read_text(encoding="utf-8"))
    else:
        raw_all = json.loads(LEXICON_PATH.read_text(encoding="utf-8"))
        entry = raw_all.get(lang)
    if not isinstance(entry, dict):
        raise ValueError(f"未找到语种词库配置：{lang}")
    phrases = entry.get("phrases") or {}
    countries = entry.get("countries") or {}
    return {
        **entry,
        "_sorted_countries": tuple(
            sorted(
                ((k, v) for k, v in countries.items() if len(k) >= 2 and not k.isascii()),
                key=lambda x: len(x[0]),
                reverse=True,
            )
        ),
        "_sorted_phrases": tuple(
            sorted(phrases.items(), key=lambda x: len(x[0]), reverse=True)
        ),
    }


def release_lang_lexicon_cache() -> None:
    """Explicitly evict cached language dictionaries after batch multilingual jobs on low-RAM hosts."""
    load_lang_lexicon.cache_clear()
    gc.collect()


def _inject_thai_zwsp(text: str) -> str:
    """Insert cluster-safe U+200B break opportunities into long uninterrupted Thai runs so narrow
    DOCX and WeasyPrint table columns never overflow while preserving 100% vowel/tone shaping."""

    _THAI_COMBINING_OR_LEADING = frozenset(
        {
            0x0E31,
            *range(0x0E34, 0x0E3B),
            *range(0x0E40, 0x0E45),
            *range(0x0E47, 0x0E4F),
        }
    )

    def _split_run(m: re.Match[str]) -> str:
        run = m.group(0)
        out: list[str] = []
        since_break = 0
        n = len(run)
        for i, ch in enumerate(run):
            cp = ord(ch)
            prev_cp = ord(run[i - 1]) if i > 0 else 0
            next_cp = ord(run[i + 1]) if i + 1 < n else 0
            if 0x0E40 <= cp <= 0x0E44 and since_break >= 8 and prev_cp not in _THAI_COMBINING_OR_LEADING:
                out.append("\u200b")
                since_break = 0
            elif (
                0x0E01 <= cp <= 0x0E2E
                and since_break >= 12
                and prev_cp not in _THAI_COMBINING_OR_LEADING
                and next_cp not in (0x0E3A, 0x0E4C)
            ):
                out.append("\u200b")
                since_break = 0
            out.append(ch)
            since_break += 1
        return "".join(out)

    return _THAI_LONG_RUN_RE.sub(_split_run, text)


def _isolate_arabic_ltr(text: str) -> str:
    """Wrap embedded Latin codes/dates/models in LRI...PDI (\u2066...\u2069) inside Arabic RTL prose (idempotent)."""
    if not re.search(r"[\u0600-\u06ff]", text) or not re.search(r"[A-Za-z0-9]", text):
        return text
    base = text.replace("\u2066", "").replace("\u2069", "")
    return _LTR_IN_AR_RE.sub(lambda m: f"\u2066{m.group(0)}\u2069", base)


def _ja_clause_window(text: str, start: int, end: int) -> str:
    """Return immediate local window around [start, end) bounded by punctuation/delimiters so Kana
    in a neighboring phrase cannot mask an untranslated pure-Chinese clause."""
    seps = ("：", ":", "。", "；", "、", "・", ",", " ", "\n", "（", "）", "(", ")", "[", "]", "「", "」")
    left = max(0, start - 6)
    for sep in seps:
        pos = text.rfind(sep, left, start)
        if pos != -1 and pos + 1 > left:
            left = pos + 1
    right = min(len(text), end + 6)
    for sep in seps:
        pos = text.find(sep, end, right)
        if pos != -1 and pos < right:
            right = pos
    return text[left:right]


def _sanitize_japanese_text(s: str, fallback: str) -> str:
    """Japanese Legal Kanji & Kana Gate:
    1. Normalizes punctuation to Japanese legal style (`「」`, `・`, `[...]`, `（...）`);
    2. Applies multi-char PRC->Japanese legal phrase replacements, then maps Shinjitai equivalents;
    3. Rejects sub-clauses containing unmapped non-CP932 Simplified Hanzi or Chinese-only grammar
       (never silently dropping single characters to form broken Sino-Japanese fragments);
    4. Rejects pure-Hanzi clauses (`>=6` Hanzi with `0` attached Kana unless an allowed Japanese compound)."""
    for k, v in (
        ("“", "「"),
        ("”", "」"),
        ("‘", "『"),
        ("’", "』"),
        ("《", "『"),
        ("》", "』"),
        ("【", "["),
        ("】", "]"),
        ("，", "、"),
        ("；", "；"),
        ("：", "："),
    ):
        s = s.replace(k, v)
    for zh_w, ja_w in _JA_WORD_FIXES:
        if zh_w in s:
            s = s.replace(zh_w, ja_w)
    s = s.translate(_JA_SHINJITAI_MAP)

    # Split into sentence segments; any segment with unmapped non-CP932 Hanzi or Chinese syntax
    # has its untranslated Chinese runs removed rather than silently dropping single chars.
    segs = re.split(r"([。；！？\n])", s)
    kept_segs: list[str] = []
    for seg in segs:
        if not seg or seg in "。；！？\n":
            kept_segs.append(seg)
            continue
        has_non_cp932 = any(
            ("\u3400" <= ch <= "\u9fff" or "\uf900" <= ch <= "\ufaff") and not _is_cp932(ch)
            for ch in seg
        )
        if has_non_cp932 or _ZH_GRAMMAR_IN_JA_RE.search(seg):
            # Strip Chinese clause runs while keeping pure ASCII / katakana / numbers if standalone
            seg_clean = re.sub(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u3040-\u309f]+", " ", seg)
            kept_segs.append(seg_clean)
        else:
            kept_segs.append(seg)
    s = "".join(kept_segs)

    while True:
        bad_span: tuple[int, int] | None = None
        for m in _PURE_HAN_CLAUSE_RE.finditer(s):
            tok = m.group(0)
            if (tok.endswith(_JA_EXEMPT_KANJI_SUFFIXES) or (tok.endswith("第") and tok[:-1].endswith(_JA_EXEMPT_KANJI_SUFFIXES))) and len(tok) <= 21:
                continue
            win = _ja_clause_window(s, m.start(), m.end())
            if not _JA_KANA_RE.search(win) or len(tok) >= 10:
                bad_span = (m.start(), m.end())
                break
        if bad_span is None:
            break
        s = s[: bad_span[0]] + " " + s[bad_span[1] :]

    s = re.sub(r"[、。；：,\s]{2,}", lambda m: m.group(0)[0] if m.group(0)[0] in "、。" else " ", s)
    s = re.sub(r"[ \t]{2,}", " ", s).lstrip(" -;,:、。").rstrip(" -;,:、")
    if not s or not re.search(r"[\u3040-\u30ff\u3400-\u9fffA-Za-z0-9]", s):
        return fallback
    return s


def has_untranslated_chinese_leak(text: str, lang: str) -> list[str]:
    """Audit helper used in tests & runtime assertions to verify zero untranslated Chinese residue."""
    if lang == "zh":
        return []
    if lang == "ja":
        leaks: list[str] = []
        for gm in _ZH_GRAMMAR_IN_JA_RE.finditer(text):
            leaks.append(gm.group(0))
        for ch in text:
            if "\u3400" <= ch <= "\u9fff" or "\uf900" <= ch <= "\ufaff":
                try:
                    ch.encode("cp932")
                except UnicodeEncodeError:
                    leaks.append(ch)
        for m in _PURE_HAN_CLAUSE_RE.finditer(text):
            tok = m.group(0)
            if (tok.endswith(_JA_EXEMPT_KANJI_SUFFIXES) or (tok.endswith("第") and tok[:-1].endswith(_JA_EXEMPT_KANJI_SUFFIXES))) and len(tok) <= 21:
                continue
            win = _ja_clause_window(text, m.start(), m.end())
            if not _JA_KANA_RE.search(win) or len(tok) >= 10:
                leaks.append(tok)
        return leaks
    return _HAN_AND_CJK_PUNCT_RE.findall(text)


_NATIVE_HYBRID_FIXES: dict[str, tuple[tuple[re.Pattern[str], str], ...]] = {
    "de": (
        (re.compile(r"\bRemote-Screen-Zugriff(e|en|s)?\b", re.I), r"Bildschirm-Fernzugriff\1"),
        (re.compile(r"\bRemote-Screen-Access\b", re.I), "Bildschirm-Fernzugriff"),
        (
            re.compile(r"\bPrivacy by Design\s+(?:und|and|/)\s+(?:Privacy by )?Default\b", re.I),
            "Datenschutz durch Technikgestaltung und durch datenschutzfreundliche Voreinstellungen",
        ),
        (re.compile(r"\bPrivacy by Design\b", re.I), "Datenschutz durch Technikgestaltung"),
        (re.compile(r"\bPrivacy by Default\b", re.I), "datenschutzfreundliche Voreinstellungen"),
        (re.compile(r"\bKill-Switch\b", re.I), "Notabschaltmechanismus"),
        (re.compile(r"\bZero-Download\b", re.I), "ohne lokalen Datenabzug"),
        (re.compile(r"\bEdge-Filtering\b", re.I), "fahrzeugseitige Vorfilterung"),
        (re.compile(r"\bRelease-Gate\b", re.I), "Freigabeschranke"),
        (re.compile(r"\bIngress-Gateway\b", re.I), "Eingangsknoten"),
        (re.compile(r"\bEDSA Use Case\s+(\d+)\b", re.I), r"EDSA-Anwendungsfall \1"),
        (re.compile(r"\bGovernance-Dokumentation\b", re.I), "Steuerungs- und Prüfdokumentation"),
        (re.compile(r"\bGovernance-Profil\b", re.I), "Steuerungs- und Prüfprofil"),
        (re.compile(r"\bCloud-Plattform(en)?\b", re.I), r"Rechenzentrums-Plattform\1"),
        (re.compile(r"\bCloud-Anbindung\b", re.I), "Rechenzentrums-Anbindung"),
        (re.compile(r"\bmit der Cloud\b", re.I), "mit dem Rechenzentrum"),
        (re.compile(r"\bvon GmbH\b"), "des benannten Verantwortlichen für Fahrzeugdaten"),
        (re.compile(r"\bAutomotive-Daten\b"), "Fahrzeugdaten"),
        (re.compile(r"\bAutomotive-Telematik\b"), "Fahrzeugtelematik"),
        (re.compile(r"\bAutomotive-Compliance\b"), "Fahrzeug-Rechtskonformität"),
    ),
    "fr": (
        (re.compile(r"\bRemote-Screen(?:-Access)?\b", re.I), "accès distant à l'écran"),
        (
            re.compile(r"\bPrivacy by Design\s+(?:et|and|/)\s+(?:Privacy by )?Default\b", re.I),
            "protection des données dès la conception et par défaut",
        ),
        (re.compile(r"\bPrivacy by Design\b", re.I), "protection des données dès la conception"),
        (re.compile(r"\bPrivacy by Default\b", re.I), "protection des données par défaut"),
        (re.compile(r"\bKill-Switch\b", re.I), "mécanisme d'arrêt d'urgence"),
        (re.compile(r"\bZero-Download\b", re.I), "sans téléchargement local"),
        (re.compile(r"\bEdge-Filtering\b", re.I), "filtrage local à bord du véhicule"),
        (re.compile(r"\bvéhicule-cloud\b", re.I), "véhicule-nuage"),
    ),
    "es": (
        (re.compile(r"\bRemote-Screen(?:-Access)?\b", re.I), "acceso remoto a pantalla"),
        (
            re.compile(r"\bPrivacy by Design\s+(?:y|and|/)\s+(?:Privacy by )?Default\b", re.I),
            "protección de datos desde el diseño y por defecto",
        ),
        (re.compile(r"\bPrivacy by Design\b", re.I), "protección de datos desde el diseño"),
        (re.compile(r"\bPrivacy by Default\b", re.I), "protección de datos por defecto"),
        (re.compile(r"\bKill-Switch\b", re.I), "mecanismo de desconexión de emergencia"),
        (re.compile(r"\bZero-Download\b", re.I), "sin descarga local"),
    ),
    "pt": (
        (re.compile(r"\bRemote-Screen(?:-Access)?\b", re.I), "acesso remoto ao ecrã"),
        (
            re.compile(r"\bPrivacy by Design\s+(?:e|and|/)\s+(?:Privacy by )?Default\b", re.I),
            "proteção de dados desde a conceção e por defeito",
        ),
        (re.compile(r"\bPrivacy by Design\b", re.I), "proteção de dados desde a conceção"),
        (re.compile(r"\bPrivacy by Default\b", re.I), "proteção de dados por defeito"),
        (re.compile(r"\bKill-Switch\b", re.I), "mecanismo de corte de emergência"),
        (re.compile(r"\bZero-Download\b", re.I), "sem transferência local"),
    ),
    "it": (
        (re.compile(r"\bRemote-Screen(?:-Access)?\b", re.I), "accesso remoto allo schermo"),
        (
            re.compile(r"\bPrivacy by Design\s+(?:e|and|/)\s+(?:Privacy by )?Default\b", re.I),
            "protezione dei dati fin dalla progettazione e per impostazione predefinita",
        ),
        (re.compile(r"\bPrivacy by Design\b", re.I), "protezione dei dati fin dalla progettazione"),
        (re.compile(r"\bPrivacy by Default\b", re.I), "protezione dei dati per impostazione predefinita"),
        (re.compile(r"\bKill-Switch\b", re.I), "meccanismo di arresto di emergenza"),
        (re.compile(r"\bZero-Download\b", re.I), "senza scaricamento locale"),
        (re.compile(r"\bRemediation tecnica\b"), "Adeguamento tecnico"),
        (re.compile(r"\bremediation tecnica\b"), "adeguamento tecnico"),
        (re.compile(r"\bdella remediation\b", re.I), "dell'adeguamento"),
        (re.compile(r"\bpipeline veicolo-cloud\b", re.I), "catena di flusso tra veicolo e piattaforma remota"),
    ),
    "nl": (
        (re.compile(r"\bRemote-Screen(?:-Access)?\b", re.I), "schermtoegang op afstand"),
        (
            re.compile(r"\bPrivacy by Design\s+(?:en|and|/)\s+(?:Privacy by )?Default\b", re.I),
            "gegevensbescherming door ontwerp en door standaardinstellingen",
        ),
        (re.compile(r"\bPrivacy by Design\b", re.I), "gegevensbescherming door ontwerp"),
        (re.compile(r"\bPrivacy by Default\b", re.I), "gegevensbescherming door standaardinstellingen"),
        (re.compile(r"\bKill-Switch\b", re.I), "nooduitschakelmechanisme"),
        (re.compile(r"\bZero-Download\b", re.I), "zonder lokale gegevensopslag"),
        (re.compile(r"\bconnected voertuig(en)?\b", re.I), r"verbonden voertuig\1"),
        (re.compile(r"\bautomotive telemetrie\b", re.I), "voertuigtelemetrie"),
        (re.compile(r"\bautomotive-gegevens\b", re.I), "voertuiggegevens"),
    ),
    "pl": (
        (re.compile(r"\bRemote-Screen(?:-Access)?\b", re.I), "zdalny dostęp do ekranu"),
        (re.compile(r"\bPrivacy by Design\b", re.I), "ochrona danych w fazie projektowania"),
        (re.compile(r"\bPrivacy by Default\b", re.I), "domyślna ochrona danych"),
        (re.compile(r"\bKill-Switch\b", re.I), "mechanizm awaryjnego odcięcia"),
        (re.compile(r"\bZero-Download\b", re.I), "bez lokalnego pobierania danych"),
    ),
    "tr": (
        (re.compile(r"\bRemote-Screen(?:-Access)?\b", re.I), "uzaktan ekran erişimi"),
        (re.compile(r"\bPrivacy by Design\b", re.I), "tasarımdan itibaren veri koruma"),
        (re.compile(r"\bPrivacy by Default\b", re.I), "varsayılan olarak veri koruma"),
        (re.compile(r"\bKill-Switch\b", re.I), "acil durdurma mekanizması"),
        (re.compile(r"\bZero-Download\b", re.I), "yerel veri indirmesiz erişim"),
    ),
    "id": (
        (re.compile(r"\bRemote-Screen(?:-Access)?\b", re.I), "akses layar jarak jauh"),
        (re.compile(r"\bPrivacy by Design\b", re.I), "pelindungan data sejak perancangan"),
        (re.compile(r"\bPrivacy by Default\b", re.I), "pelindungan data secara bawaan"),
        (re.compile(r"\bKill-Switch\b", re.I), "mekanisme pemutus darurat"),
        (re.compile(r"\bZero-Download\b", re.I), "tanpa pengunduhan lokal"),
    ),
    "ru": (
        (re.compile(r"допуска к homologation", re.I), "допуска и одобрения типа транспортного средства"),
        (re.compile(r"\bRemote-Screen(?:-Access)?\b", re.I), "удалённый экранный доступ"),
        (re.compile(r"\bPrivacy by Design\b", re.I), "защита данных на этапе проектирования"),
        (re.compile(r"\bPrivacy by Default\b", re.I), "защита данных по умолчанию"),
        (re.compile(r"\bKill-Switch\b", re.I), "механизм аварийного отключения"),
        (re.compile(r"\bZero-Download\b", re.I), "без локальной выгрузки данных"),
    ),
    "ar": (
        (re.compile(r"\bRemote-Screen(?:-Access)?\b", re.I), "الوصول عن بُعد إلى الشاشة"),
        (re.compile(r"\bPrivacy by Design\b", re.I), "حماية البيانات منذ التصميم"),
        (re.compile(r"\bPrivacy by Default\b", re.I), "حماية البيانات بشكل افتراضي"),
        (re.compile(r"\bKill-Switch\b", re.I), "آلية الإيقاف الطارئ"),
        (re.compile(r"\bZero-Download\b", re.I), "دون تنزيل محلي للبيانات"),
    ),
    "ja": (
        (re.compile(r"リモート[・\-]?スクリーン(?:[・\-]?アクセス)?|\bRemote-Screen(?:-Access)?\b", re.I), "遠隔画面閲覧アクセス"),
        (re.compile(r"キル[・\-]?スイッチ|\bKill-Switch\b", re.I), "緊急遮断機構"),
        (re.compile(r"ゼロ[・\-]?ダウンロード|\bZero-Download\b", re.I), "ローカル保存を伴わない閲覧"),
        (re.compile(r"\bPrivacy by Design\b", re.I), "設計段階からのデータ保護"),
        (re.compile(r"\bPrivacy by Default\b", re.I), "標準設定によるデータ保護"),
    ),
    "ko": (
        (re.compile(r"리모트\s*스크린(?:\s*액세스|\s*접근)?|\bRemote-Screen(?:-Access)?\b", re.I), "원격 화면 열람 접근"),
        (re.compile(r"킬\s*스위치|\bKill-Switch\b", re.I), "긴급 차단 장치"),
        (re.compile(r"제로\s*다운로드|\bZero-Download\b", re.I), "로컬 다운로드 없는 열람"),
        (re.compile(r"컴플라이언스"), "법규 준수"),
        (re.compile(r"\bPrivacy by Design\b", re.I), "설계 단계부터의 개인정보 보호"),
        (re.compile(r"\bPrivacy by Default\b", re.I), "기본 설정에 의한 개인정보 보호"),
    ),
    "th": (
        (re.compile(r"\bRemote-Screen(?:-Access)?\b", re.I), "การเข้าถึงหน้าจอระยะไกล"),
        (re.compile(r"\bPrivacy by Design\b", re.I), "การคุ้มครองข้อมูลตั้งแต่การออกแบบ"),
        (re.compile(r"\bPrivacy by Default\b", re.I), "การคุ้มครองข้อมูลโดยค่าเริ่มต้น"),
        (re.compile(r"\bKill-Switch\b", re.I), "กลไกตัดการเชื่อมต่อฉุกเฉิน"),
        (re.compile(r"\bZero-Download\b", re.I), "โดยไม่มีการดาวน์โหลดลงเครื่อง"),
    ),
    "vi": (
        (re.compile(r"\bRemote-Screen(?:-Access)?\b", re.I), "truy cập màn hình từ xa"),
        (re.compile(r"\bPrivacy by Design\b", re.I), "bảo vệ dữ liệu ngay từ khâu thiết kế"),
        (re.compile(r"\bPrivacy by Default\b", re.I), "bảo vệ dữ liệu mặc định"),
        (re.compile(r"\bKill-Switch\b", re.I), "cơ chế ngắt khẩn cấp"),
        (re.compile(r"\bZero-Download\b", re.I), "không tải dữ liệu về máy cục bộ"),
    ),
}


def _normalize_native_terminology(s: str, lang: str) -> str:
    """Deterministically rewrite English-hybrid legal/technical compounds into pure native regulatory prose."""
    for pat, repl in _NATIVE_HYBRID_FIXES.get(lang, ()):
        s = pat.sub(repl, s)
    return s


def clean_and_gate_target_text(text: Any, lang: str, fallback: str = "—") -> str:
    """Deterministically translate known Chinese phrases/countries into ``lang`` and enforce the
    target language's zero-untranslated-Chinese gate + native terminology normalization + Thai/Arabic script shaping."""
    if text is None:
        return fallback
    s = _CTRL_RE.sub("", str(text)).strip()
    s = re.sub(r"_{0,2}CYSH_SECRET_[A-Za-z0-9_.\-]*_{0,2}", "", s, flags=re.IGNORECASE).strip()
    if not s:
        return fallback
    s = _normalize_native_terminology(s, lang)

    if lang == "ja" and _JA_KANA_RE.search(s) and not has_untranslated_chinese_leak(s, "ja"):
        return _sanitize_japanese_text(s, fallback=fallback)

    lex = load_lang_lexicon(lang)
    sep = "" if lang in ("ja", "th") else " "
    for zh_k, tr_v in lex["_sorted_countries"]:
        if zh_k in s:
            s = s.replace(zh_k, f"{sep}{tr_v}{sep}")

    for zh_k, tr_v in lex["_sorted_phrases"]:
        if zh_k in s:
            s = s.replace(zh_k, f"{sep}{tr_v}{sep}")
    s = _normalize_native_terminology(s, lang)

    if lang == "ja":
        s = re.sub(r"等\s*(\d+)\s*项", r"（ほか\1項目）", s)
        return _sanitize_japanese_text(s, fallback=fallback)

    # Punctuation normalization for the 14 non-JA languages
    if lang == "ar":
        punct_map = (
            ("，", "، "),
            ("。", ". "),
            ("；", "؛ "),
            ("：", ": "),
            ("（", " ("),
            ("）", ") "),
            ("、", "، "),
            ("“", '"'),
            ("”", '"'),
            ("‘", "'"),
            ("’", "'"),
            ("《", "«"),
            ("》", "»"),
            ("【", "["),
            ("】", "]"),
            ("→", " ← "),
            ("·", " - "),
            ("—", " - "),
        )
    else:
        punct_map = (
            ("，", ", "),
            ("。", ". "),
            ("；", "; "),
            ("：", ": "),
            ("（", " ("),
            ("）", ") "),
            ("、", ", "),
            ("“", '"'),
            ("”", '"'),
            ("‘", "'"),
            ("’", "'"),
            ("《", '"'),
            ("》", '"'),
            ("【", "["),
            ("】", "]"),
            ("→", " → "),
            ("·", " - "),
            ("—", " - "),
        )
    for k, v in punct_map:
        s = s.replace(k, v)

    s = re.sub(r"等\s*(\d+)\s*项", r" (\1)", s)
    s = _HAN_AND_CJK_PUNCT_RE.sub(" ", s)
    s = re.sub(r"\([\s,;:.\-،؛]*\)", "", s)
    s = re.sub(r"\[[\s,;:.\-،؛]*\]", "", s)
    s = re.sub(r'""|«»', "", s)
    s = re.sub(r"([,;:])(?:\s*[,;:])+", r"\1", s)
    s = re.sub(r"[ \t]{2,}", " ", s)
    s = re.sub(r"\s+([,.;:)])", r"\1", s)
    s = re.sub(r"([(])\s+", r"\1", s)
    s = s.strip(" -;,:")

    if not s or not re.search(r"[^\W_]", s):
        return fallback
    if lang == "th":
        s = _inject_thai_zwsp(s)
    elif lang == "ar":
        s = _isolate_arabic_ltr(s)
    return s


def _apply_multilingual_slots(blocks: list[dict], translated: list[str], lang: str) -> list[dict]:
    lex = load_lang_lexicon(lang)
    col_fb = str((lex.get("ui_labels") or {}).get("details") or "—")
    out: list[dict] = []
    idx = 0

    def _next(fallback: str = "—") -> str:
        nonlocal idx
        val = translated[idx] if idx < len(translated) else ""
        idx += 1
        return clean_and_gate_target_text(val, lang, fallback=fallback)

    for b in blocks:
        btype = b.get("type")
        if btype in ("title", "heading", "subheading", "paragraph"):
            txt = _next(fallback="")
            if txt:
                out.append({"type": btype, "text": txt})
        elif btype == "list":
            items = [_next(fallback="") for _ in (b.get("items") or [])]
            items = [x for x in items if x]
            if items:
                out.append({"type": "list", "items": items})
        elif btype == "table":
            is_no_head = bool(b.get("no_head"))
            spans = b.get("spans") if isinstance(b.get("spans"), list) else None
            head = [_next(fallback="" if is_no_head else col_fb) for _ in (b.get("head") or [])]
            rows: list[list[str]] = []
            for r_i, r in enumerate(b.get("rows") or []):
                if isinstance(r, list):
                    row_out: list[str] = []
                    for c_i, _ in enumerate(r):
                        covered = bool(
                            spans
                            and r_i < len(spans)
                            and isinstance(spans[r_i], list)
                            and c_i < len(spans[r_i])
                            and spans[r_i][c_i] == [0, 0]
                        )
                        row_out.append(_next(fallback="" if covered else "—"))
                    rows.append(row_out)
            tbl: dict[str, Any] = {"type": "table", "head": head, "rows": rows}
            if is_no_head:
                tbl["no_head"] = True
            if spans is not None:
                tbl["spans"] = spans
            if b.get("widths"):
                tbl["widths"] = list(b["widths"])
            out.append(tbl)
        elif btype == "pagebreak":
            out.append({"type": "pagebreak"})
    return out


def _quote_is_native_target(orig_q: str, cite_lang: str, target_lang: str) -> bool:
    """Return True when a statutory citation's `quote_original` is already in ``target_lang``
    so we preserve the official host-country statutory wording verbatim (Redline 4.1 & 5.1)."""
    if not orig_q:
        return False
    cl = (cite_lang or "").strip().lower()
    if cl and cl.startswith(target_lang):
        if target_lang == "ja":
            return not has_untranslated_chinese_leak(orig_q, "ja")
        return not _HAN_ONLY_RE.search(orig_q)
    pat = _TARGET_SCRIPT_CHECK.get(target_lang)
    if pat is not None and pat.search(orig_q):
        if target_lang == "ja":
            return not has_untranslated_chinese_leak(orig_q, "ja")
        return not _HAN_ONLY_RE.search(orig_q)
    return False


_LIST_OR_ABBREV_DOT_RE = re.compile(
    r"(?:^|[\s(\[])(?:Art|Arts|Sec|Secs|No|Nos|Ch|Fig|Figs|al|etc|vs|cf|para|paras|sub|pt|vol|rev|ed|e\.g|i\.e|\d+|[A-Za-z]|[ivxlcdmIVXLCDM]{1,5})$"
)
_DANGLING_FOREIGN_TAIL_RE = re.compile(
    r"(?:[:：—–\-]+|(?:^|[\s;；,，(（])(?:and|or|ou|et|und|oder|y|o|e|en|of|oraz|lub|ve|veya|dan|atau|và|hoặc|أو|و|и|или)|(?:^|[\s;；(（])(?:\d+\.|[a-zA-Z]\.|\(\d+\)|\([a-zA-Z]\)))\s*$",
    re.IGNORECASE,
)


def _format_target_script(s: str, lang: str) -> str:
    return _inject_thai_zwsp(s) if lang == "th" else (_isolate_arabic_ltr(s) if lang == "ar" else s)


def _truncate_at_sentence_or_word(text: str, max_chars: int = 400, *, lang: str) -> str:
    """Redline 4.3: truncate statutory quotes cleanly without dangling list numbers or mid-word cuts."""
    clean = _CTRL_RE.sub("", text).strip()
    if len(clean) <= max_chars:
        return _format_target_script(clean, lang)
    cut = clean[:max_chars]
    best = -1
    for sep in ("。", "！", "？", "؛ ", "; "):
        pos = cut.rfind(sep)
        if pos >= max_chars // 2:
            cand_end = pos + (1 if sep in ("。", "！", "？") else 1)
            before_sep = cut[:cand_end].rstrip()
            if not _DANGLING_FOREIGN_TAIL_RE.search(before_sep) and cand_end > best:
                best = cand_end
    for m in re.finditer(r"[^\s.]\.(?=\s|$)", cut):
        dot_end = m.end()
        if dot_end >= max_chars // 2 and not _LIST_OR_ABBREV_DOT_RE.search(cut[: dot_end - 1]):
            if dot_end > best:
                best = dot_end
    if best >= max_chars // 2:
        res = cut[:best].strip()
        while True:
            nxt = _DANGLING_FOREIGN_TAIL_RE.sub("", res).rstrip(" ,;:—–-\n\t")
            if nxt == res or not nxt:
                break
            res = nxt
        if res and res[-1] in ".。!！?？":
            return _format_target_script(res, lang)
        return _format_target_script(res + "...", lang)
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    while True:
        nxt = _DANGLING_FOREIGN_TAIL_RE.sub("", cut).rstrip(" ,;:—–-\n\t")
        if nxt == cut or not nxt:
            break
        cut = nxt
    cut = re.sub(r"[\s,;:\-]+$", "", cut) + "..."
    return _format_target_script(cut, lang)


def _build_multilingual_citation_table(
    citations: list[dict],
    lang: str,
    translated_excerpts: dict[int, str] | None = None,
) -> list[dict]:
    if not citations:
        return []
    lex = load_lang_lexicon(lang)
    ui = lex["ui_labels"]
    art_abbr = ui.get("article_abbr", "Art.")
    prov_word = ui.get("provision_word", "Provision")
    def_statute = ui.get("default_statute", "Statute")
    fb_tpl = ui.get("fallback_excerpt", "{law} ({art})")

    rows: list[list[str]] = []
    tr_map = translated_excerpts or {}
    for i, c in enumerate(citations[:16], 1):
        orig_title = str(c.get("original_title") or "").strip()
        zh_title = str(c.get("document_title") or "").strip()
        c_lang = str(c.get("language") or "").strip().lower()

        if orig_title and _quote_is_native_target(orig_title, c_lang, lang):
            law_txt = _truncate_at_sentence_or_word(orig_title, 160, lang=lang)
        elif (
            orig_title
            and lang in ("fr", "de", "es", "pt", "it", "nl", "id", "tr", "pl")
            and re.search(r"[A-Za-z]", orig_title)
            and not re.search(
                r"[\u01a0\u01a1\u01af\u01b0\u1ea0-\u1ef9\u0370-\u04ff\u0530-\u077f\u08a0-\u0dff\u0e00-\u10ff\u1780-\u17ff\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\uf900-\ufaff]",
                orig_title,
            )
        ):
            # Keep official Latin statute title if already in clean Latin script
            law_txt = clean_and_gate_target_text(orig_title, lang, fallback=def_statute)
        else:
            law_txt = clean_and_gate_target_text(zh_title or orig_title, lang, fallback=def_statute)

        clause_raw = str(c.get("clause_number") or "").strip()
        m_num = re.search(r"[0-9]+(?:\.[0-9]+)*(?:\([a-zA-Z0-9]+\))*", clause_raw)
        zh_art = _zh_numeral_to_int(clause_raw)
        if m_num:
            art_txt = f"{art_abbr} {m_num.group(0)}"
        elif zh_art:
            art_txt = f"{art_abbr} {zh_art}"
        else:
            art_txt = clean_and_gate_target_text(clause_raw, lang, fallback=f"{prov_word} #{i}")

        orig_q = str(c.get("quote_original") or "").strip()
        if _quote_is_native_target(orig_q, c_lang, lang):
            excerpt = _truncate_at_sentence_or_word(orig_q, 420, lang=lang)
        elif i in tr_map and tr_map[i].strip():
            excerpt = clean_and_gate_target_text(tr_map[i], lang, fallback="")
        else:
            cand = clean_and_gate_target_text(c.get("quote_zh") or orig_q, lang, fallback="")
            if len(cand) >= 28:
                excerpt = _truncate_at_sentence_or_word(cand, 380, lang=lang)
            else:
                excerpt = clean_and_gate_target_text(
                    fb_tpl.format(law=law_txt, art=art_txt),
                    lang,
                    fallback=f"{law_txt} ({art_txt})",
                )
        if not excerpt:
            excerpt = clean_and_gate_target_text(
                fb_tpl.format(law=law_txt, art=art_txt),
                lang,
                fallback=f"{law_txt} ({art_txt})",
            )
        rows.append([str(i), f"{law_txt} - {art_txt}", excerpt])

    return [
        {"type": "heading", "text": clean_and_gate_target_text(ui.get("citations_heading"), lang, fallback="Citations")},
        {
            "type": "table",
            "head": [
                clean_and_gate_target_text(ui.get("col_no"), lang, fallback="#"),
                clean_and_gate_target_text(ui.get("col_statute"), lang, fallback="Statute"),
                clean_and_gate_target_text(ui.get("col_excerpt"), lang, fallback="Excerpt"),
            ],
            "widths": [8, 34, 58],
            "rows": rows,
        },
    ]


_ANTI_HYBRID_TERMINOLOGY_RULES: dict[str, str] = {
    "de": (
        "NEVER use English-German hybrid loanwords (Denglisch) such as 'Remote-Screen-Zugriff', 'Automotive-Daten', "
        "'Automotive-Compliance', 'Privacy by Design/Default', 'Kill-Switch', 'Zero-Download', 'Edge-Filtering', "
        "'Release-Gate', 'Ingress-Gateway', 'EU-Backend', or 'EDSA Use Case'. Always use pure, idiomatic German "
        "administrative and legal compounds (e.g., 'Bildschirm-Fernzugriff', 'Fahrzeugdaten' / 'Kraftfahrzeugdaten', "
        "'Rechtskonformität', 'Datenschutz durch Technikgestaltung und durch datenschutzfreundliche Voreinstellungen', "
        "'Notabschaltmechanismus', 'ohne lokalen Datenabzug', 'fahrzeugseitige Vorfilterung', 'Freigabeschranke', "
        "'Eingangsknoten', 'europäisches Rechenzentrum', 'EDSA-Anwendungsfall')."
    ),
    "fr": (
        "NEVER use Franglais or raw English loanwords such as 'Remote-Screen-Access', 'cloud', 'Privacy by Design/Default', "
        "'Kill-Switch', 'Zero-Download', 'Edge-Filtering', 'Release-Gate', or 'Remediation'. Always use pure official "
        "CNIL/French legal terminology (e.g., 'accès distant à l’écran', 'informatique en nuage', 'protection des données "
        "dès la conception et par défaut', 'mécanisme d’arrêt d’urgence', 'sans téléchargement local', 'mise en conformité')."
    ),
    "es": (
        "NEVER use Spanglish or raw English loanwords such as 'Remote-Screen', 'Cloud', 'Privacy by Design/Default', "
        "'Kill-Switch', 'Zero-Download', 'Compliance', or 'Remediation'. Always use pure official Spanish regulatory "
        "terminology (e.g., 'acceso remoto a pantalla', 'computación en la nube', 'protección de datos desde el diseño y "
        "por defecto', 'mecanismo de desconexión de emergencia', 'sin descarga local', 'cumplimiento normativo')."
    ),
    "pt": (
        "NEVER use raw English loanwords such as 'Remote-Screen', 'Cloud', 'Cockpit', 'Privacy by Design/Default', "
        "'Kill-Switch', 'Zero-Download', or 'Compliance'. Always use pure official Portuguese regulatory terminology "
        "(e.g., 'acesso remoto ao ecrã', 'computação em nuvem', 'habitáculo', 'proteção de dados desde a conceção e por "
        "defeito', 'mecanismo de corte de emergência', 'sem transferência local', 'conformidade regulamentar')."
    ),
    "it": (
        "NEVER use Itanglese or raw English loanwords such as 'Remediation', 'pipeline', 'gate', 'cloud', 'Remote-Screen', "
        "'Privacy by Design/Default', 'Kill-Switch', or 'Zero-Download'. Always use pure official Garante/Italian legal "
        "terminology (e.g., 'adeguamento', 'catena di flusso', 'vincolo di autorizzazione', 'piattaforma remota', "
        "'accesso remoto allo schermo', 'protezione dei dati fin dalla progettazione e per impostazione predefinita')."
    ),
    "nl": (
        "NEVER use English-Dutch hybrids (Steenkolenengels) such as 'connected voertuig', 'automotive', 'disclaimer', "
        "'compliance-audit', 'Remote-Screen', 'Privacy by Design/Default', 'Kill-Switch', or 'Zero-Download'. Always use "
        "pure official Dutch (Autoriteit Persoonsgegevens / RDW) legal terminology (e.g., 'verbonden voertuig', "
        "'voertuiggegevens', 'juridische vrijwaring', 'nalevingsaudit', 'schermtoegang op afstand', 'nooduitschakelmechanisme')."
    ),
    "pl": (
        "NEVER use English-Polish hybrids such as 'Remote-Screen', 'Automotive', 'Compliance', 'Privacy by Design/Default', "
        "'Kill-Switch', or 'Zero-Download'. Always use pure official Polish (UODO) statutory terminology (e.g., "
        "'zdalny dostęp do ekranu', 'dane pojazdu', 'zgodność z przepisami', 'mechanizm awaryjnego odcięcia')."
    ),
    "tr": (
        "NEVER use English-Turkish hybrids such as 'Remote-Screen', 'Compliance', 'Privacy by Design/Default', "
        "'Kill-Switch', or 'Zero-Download'. Always use pure official Turkish (KVKK) statutory terminology (e.g., "
        "'uzaktan ekran erişimi', 'mevzuata uyum', 'tasarımdan itibaren ve varsayılan olarak veri koruma', 'acil durdurma mekanizması')."
    ),
    "id": (
        "NEVER use English-Indonesian hybrids such as 'Remote-Screen', 'Cloud', 'baseline', 'Privacy by Design/Default', "
        "'Kill-Switch', or 'Zero-Download'. Always use pure official Bahasa Indonesia (UU PDP) terminology (e.g., "
        "'akses layar jarak jauh', 'komputasi awan', 'acuan dasar', 'mekanisme pemutus darurat', 'tanpa pengunduhan lokal')."
    ),
    "ru": (
        "NEVER leave untranslated English words in Latin script (such as 'homologation', 'Remote-Screen', 'Cloud', "
        "'Compliance', 'Privacy by Design/Default', 'Kill-Switch', 'Zero-Download'). Write 100% in authoritative Russian "
        "statutory terminology (e.g., 'одобрение типа транспортного средства', 'удалённый экранный доступ', 'механизм аварийного отключения')."
    ),
    "ar": (
        "NEVER leave untranslated English prose words (such as 'Remote-Screen', 'Cloud', 'Compliance', 'Privacy by Design/Default', "
        "'Kill-Switch', 'Zero-Download'). Write in authoritative Modern Standard Arabic regulatory terminology (e.g., "
        "'الوصول عن بُعد إلى الشاشة', 'الحوسبة السحابية', 'الامتثال التنظيمي', 'آلية الإيقاف الطارئ')."
    ),
    "ja": (
        "NEVER use awkward English-katakana hybrids (such as 'リモートスクリーン', 'キルスイッチ', 'ゼロダウンロード', "
        "'コンプライアンスギャップ') when established Japanese legal/administrative terms exist; use authoritative PPC/MLIT "
        "terminology (e.g., '遠隔画面閲覧アクセス', '緊急遮断機構', 'ローカル保存を伴わない閲覧', '法令遵守')."
    ),
    "ko": (
        "NEVER use awkward Konglish transliterations (such as '리모트 스크린', '킬스위치', '제로 다운로드', '컴플라이언스') "
        "when established Korean PIPA statutory terms exist; use authoritative Korean legal terminology (e.g., "
        "'원격 화면 열람 접근', '긴급 차단 장치', '로컬 다운로드 없는 열람', '법규 준수')."
    ),
    "th": (
        "NEVER leave untranslated English prose words (such as 'Remote-Screen', 'Compliance', 'Privacy by Design/Default', "
        "'Kill-Switch', 'Zero-Download'); use authoritative Thai PDPA legal terminology."
    ),
    "vi": (
        "NEVER leave untranslated English prose words (such as 'Remote-Screen', 'Cloud', 'Compliance', 'Privacy by Design/Default', "
        "'Kill-Switch', 'Zero-Download'); use authoritative Vietnamese legal terminology under Decree 13/2023/NĐ-CP."
    ),
}


def _system_prompt_for_lang(lang: str) -> str:
    lex = load_lang_lexicon(lang)
    lang_en = lex["name_en"]
    native = lex["native"]
    supp = lex["ui_labels"].get("to_be_supplemented", "[To be supplemented]")
    if lang == "ja":
        script_rule = (
            "Write 100% in authoritative, formal Japanese legal prose (APPI / MLIT automotive compliance style) "
            "using standard Japanese Joyo Kanji + Hiragana/Katakana. NEVER leave Mainland Simplified Chinese "
            "characters (such as 车, 规, 据, 护, 评, 输, 这, 们) untranslated."
        )
    else:
        script_rule = (
            f"ZERO Chinese characters or CJK ideographs may appear anywhere in the output. "
            f"Translate every heading, legal argument, vehicle feature, enterprise description, and table cell "
            f"into authoritative, idiomatic {lang_en} ({native}) regulatory counsel style."
        )
    anti_hybrid_rule = _ANTI_HYBRID_TERMINOLOGY_RULES.get(
        lang,
        f"Avoid unnecessary English loanwords or hybrid English-{lang_en} compounds when established official {lang_en} statutory or technical terms exist.",
    )
    return (
        f"You are Senior {lang_en} ({native}) Automotive Data Privacy & Homologation Counsel translating a structured "
        f"automotive cross-border data compliance document into formal {lang_en} ({native}).\n"
        f"Hard rules:\n"
        f"1. Input is JSON {{\"slots\": {{\"0\": \"...\", \"1\": \"...\"}}}}. Output STRICTLY valid JSON "
        f"{{\"slots\": {{\"0\": \"...\", \"1\": \"...\"}}}} preserving every exact string key \"0\", \"1\", etc.\n"
        f"2. {script_rule}\n"
        f"3. Preserve every numeric figure, timeframe, monetary threshold, article number, URL, email, standard code "
        f"(e.g. TLS 1.3, AES-256, ISO/SAE 21434, UNECE R155/R156, VIN, CAN, GNSS, OTA), registered proper corporate name, "
        f"and any redaction token matching '__CYSH_SECRET_...__' character-for-character.\n"
        f"4. Where the source text says '【待补充】' or '暂不确定', write '{supp}'.\n"
        f"5. Pure Native Terminology (No English-Hybrid Jargon): {anti_hybrid_rule}"
    )


async def build_multilingual_doc_blocks(
    session: AsyncSession,
    task: AnalysisTask,
    code: str,
    zh_blocks: list[dict],
    values: dict[str, str],
    citations: list[dict],
    *,
    lang: str,
    draft: bool = False,
    read_only_viewer: bool = False,
    force_llm: bool = False,
) -> tuple[list[dict], str, str]:
    """Universal builder for ``en`` + all 15 official host-country languages.
    Returns ``(blocks, file_label_stem, header_context)``."""
    lang = normalize_report_lang(lang)
    if lang == "en":
        return await build_english_doc_blocks(
            session,
            task,
            code,
            zh_blocks,
            values,
            citations,
            draft=draft,
            read_only_viewer=read_only_viewer,
            force_llm=force_llm,
        )
    if lang == "zh":
        raise ValueError("中文报告请走原生中文导出分支")

    lex = load_lang_lexicon(lang)
    ui = lex["ui_labels"]
    countries_map = lex["countries"]
    doc_entry = (lex.get("doc_titles") or {}).get(code) or [f"Compliance Report ({code.upper()})", f"Compliance_Report_{code.upper()}_{lang.upper()}"]
    title_tr, file_label_tr = str(doc_entry[0]), str(doc_entry[1])

    task_id = task.id
    task_org_id = task.org_id
    veh_raw = values.get("vehicle_model") or task.vehicle_model or ""
    scn_raw = values.get("scenario") or task.scenario_type or ""
    src_raw = str(values.get("source_country") or "").strip()
    rcp_raw = str(values.get("recipient_country") or "").strip()

    src_iso = country_of(src_raw) or src_raw.upper()
    rcp_iso = country_of(rcp_raw) or rcp_raw.upper()
    src_tr = countries_map.get(src_iso) or countries_map.get(src_raw) or clean_and_gate_target_text(src_raw, lang, fallback=ui.get("target_jurisdiction", "Source"))
    rcp_tr = countries_map.get(rcp_iso) or countries_map.get(rcp_raw) or clean_and_gate_target_text(rcp_raw, lang, fallback=ui.get("target_jurisdiction", "Recipient"))
    veh_tr = clean_and_gate_target_text(veh_raw, lang, fallback=ui.get("default_vehicle", "Vehicle"))
    scn_tr = clean_and_gate_target_text(scn_raw, lang, fallback=ui.get("default_scenario", "Scenario"))
    default_ctrl = clean_and_gate_target_text(ui.get("default_controller"), lang, fallback="Data Controller")
    comp_raw = str(values.get("company_name") or "").strip()
    comp_tr = (
        clean_and_gate_target_text(comp_raw, lang, fallback=default_ctrl)
        if comp_raw
        else default_ctrl
    )
    _bare_corps = {
        "co., ltd.", "ltd.", "mbh", "gmbh", "s.p.a.", "s.a.", "s.a.r.l.", "b.v.", "n.v.",
        "sociedad anónima", "sociedade anónima", "spółka akcyjna", "anonim şirket",
        "perusahaan terbuka", "株式会社", "주식회사", "пао", "ооо", "ش.م.م", "شركة مساهمة",
    }
    if comp_tr.strip().lower() in _bare_corps or (lang != "ja" and len(comp_tr.strip()) < 8):
        comp_tr = default_ctrl

    from app.analysis.english_report import strip_cn_domestic_form_preamble

    core_zh_blocks: list[dict] = []
    skip_tail = False
    for b in strip_cn_domestic_form_preamble(zh_blocks):
        if b.get("type") == "heading" and any(k in str(b.get("text") or "") for k in ("参考条文", "法规依据", "所依据的条文")):
            skip_tail = True
            continue
        if skip_tail and b.get("type") == "table":
            skip_tail = False
            continue
        core_zh_blocks.append(b)

    core_slots = _collect_translatable_slots(core_zh_blocks)
    foreign_cite_indices: list[int] = []
    cite_slots_in: list[str] = []
    for idx_c, c in enumerate(citations[:16], 1):
        oq = str(c.get("quote_original") or "").strip()
        c_lg = str(c.get("language") or "").strip().lower()
        if not _quote_is_native_target(oq, c_lg, lang):
            foreign_cite_indices.append(idx_c)
            cite_slots_in.append(str(c.get("quote_zh") or oq or "")[:360])

    meta_slots_in = [comp_raw, str(scn_raw or "").strip()] if (comp_raw or scn_raw) else []
    slots = [*core_slots, *cite_slots_in, *meta_slots_in]
    sig_payload = json.dumps({"v": 2, "lang": lang, "code": code, "draft": draft, "slots": slots}, ensure_ascii=False, sort_keys=True)
    sig_hash = hashlib.sha256(sig_payload.encode("utf-8")).hexdigest()
    cache_code = f"{code[:18]}__{lang}_v1"

    cached = await session.scalar(
        select(DocumentNarrative).where(
            DocumentNarrative.task_id == task_id,
            DocumentNarrative.code == cache_code,
            DocumentNarrative.inputs_hash == sig_hash,
        )
    )
    from app.analysis.english_report import _valid_slot_strings

    translated_slots: list[str] | None = None
    if cached is not None and isinstance(cached.report, dict):
        translated_slots = _valid_slot_strings(slots, cached.report.get("strings"))

    org_for_llm = None
    if translated_slots is None and not read_only_viewer and slots and task_org_id is not None:
        from app.iam.models import Organization

        org_for_llm = await session.get(Organization, task_org_id)

    if translated_slots is None and (force_llm or _allow_live_llm_now(org_for_llm)) and not read_only_viewer and slots and task_org_id is not None:
        async with _get_inflight_lock(f"i18n:{task_id}:{cache_code}:{sig_hash}"):
            cached2 = await session.scalar(
                select(DocumentNarrative).where(
                    DocumentNarrative.task_id == task_id,
                    DocumentNarrative.code == cache_code,
                    DocumentNarrative.inputs_hash == sig_hash,
                )
            )
            if cached2 is not None and isinstance(cached2.report, dict):
                translated_slots = _valid_slot_strings(slots, cached2.report.get("strings"))
            if translated_slots is None:
                try:
                    from app.core.config import get_settings
                    from app.core.redaction import bind_egress, llm_scope, org_custom_llm_endpoint

                    org = org_for_llm
                    st = get_settings()
                    c_url, c_model, c_key = org_custom_llm_endpoint(org)
                    eff_model = (
                        c_model
                        if (c_key and c_url and c_model)
                        else (
                            "deepseek-chat"
                            if st.llm_model == "deepseek-flash" and "deepseek.com" in (st.llm_base_url or "")
                            else st.llm_model
                        )
                    )
                    sys_prompt = _system_prompt_for_lang(lang)
                    batch_size = 24
                    chunks = [slots[start : start + batch_size] for start in range(0, len(slots), batch_size)]
                    sem = asyncio.Semaphore(4)

                    async def _translate_chunk(chunk: list[str]) -> tuple[list[str], int]:
                        keyed_in = {str(idx_k): val_k for idx_k, val_k in enumerate(chunk)}
                        async with sem:
                            llm_res = await call_llm_json(
                                [
                                    {"role": "system", "content": sys_prompt},
                                    {"role": "user", "content": json.dumps({"slots": keyed_in}, ensure_ascii=False)},
                                ],
                                max_tokens=8192,
                                model=eff_model,
                            )
                        tok = int(llm_res.total_tokens or 0)
                        raw_data = llm_res.data if isinstance(llm_res.data, dict) else {}
                        slot_map = raw_data.get("slots") if isinstance(raw_data.get("slots"), dict) else raw_data
                        if not isinstance(slot_map, dict):
                            raise LlmUnavailableError(f"Multilingual ({lang}) slot map invalid")
                        non_empty_indices = [idx_k for idx_k, orig_s in enumerate(chunk) if str(orig_s).strip()]
                        matched_non_empty = sum(
                            1
                            for idx_k in non_empty_indices
                            if str(idx_k) in slot_map and str(slot_map.get(str(idx_k)) or "").strip()
                        )
                        if non_empty_indices and matched_non_empty < len(non_empty_indices):
                            raise LlmUnavailableError(f"Multilingual ({lang}) keyed slots incomplete ({matched_non_empty}/{len(non_empty_indices)})")
                        org_zh_aliases: list[str] = []
                        if org is not None and getattr(org, "name", None):
                            from app.iam.service import strip_trial_org_suffix

                            raw_oname = str(org.name).strip()
                            base_oname = strip_trial_org_suffix(raw_oname)
                            for cand_alias in (raw_oname, base_oname):
                                if cand_alias and len(cand_alias) >= 2 and _HAN_ONLY_RE.search(cand_alias) and cand_alias not in org_zh_aliases:
                                    org_zh_aliases.append(cand_alias)
                        if comp_raw and len(comp_raw) >= 2 and _HAN_ONLY_RE.search(comp_raw) and comp_raw not in org_zh_aliases:
                            org_zh_aliases.append(comp_raw)
                        org_zh_aliases.sort(key=len, reverse=True)

                        part_out: list[str] = []
                        for idx_k, orig_s in enumerate(chunk):
                            cand_s = str(slot_map.get(str(idx_k)) or "").strip()
                            for zh_alias in org_zh_aliases:
                                if zh_alias in cand_s:
                                    cand_s = cand_s.replace(zh_alias, default_ctrl)
                            if cand_s and has_untranslated_chinese_leak(cand_s, lang):
                                cand_s = clean_and_gate_target_text(cand_s, lang, fallback="")
                            if cand_s.strip().lower() in _bare_corps:
                                cand_s = default_ctrl
                            fb_s = clean_and_gate_target_text(orig_s, lang) if str(orig_s).strip() else ""
                            if fb_s.strip().lower() in _bare_corps:
                                fb_s = default_ctrl
                            part_out.append(cand_s if cand_s else fb_s)
                        return part_out, tok

                    merged_out: list[str] = []
                    total_tok = 0
                    with llm_scope():
                        bind_egress(session, org)
                        batch_results = await asyncio.gather(*(_translate_chunk(ch) for ch in chunks))
                        for part_out, tok in batch_results:
                            merged_out.extend(part_out)
                            total_tok += tok
                    from sqlalchemy.dialects.postgresql import insert as pg_insert

                    translated_slots = merged_out
                    async with session.begin_nested():
                        await session.execute(
                            pg_insert(DocumentNarrative)
                            .values(
                                id=uuid.uuid4(),
                                org_id=task_org_id,
                                task_id=task_id,
                                code=cache_code,
                                inputs_hash=sig_hash,
                                blocks=[],
                                report={"strings": translated_slots},
                                tokens=total_tok,
                            )
                            .on_conflict_do_nothing(constraint="uq_document_narrative_inputs")
                        )
                    await session.commit()
                    session.info.pop("latest_templates", None)
                    await session.refresh(task)
                except Exception:  # noqa: BLE001
                    await session.rollback()
                    session.info.pop("latest_templates", None)
                    await session.refresh(task)
                    translated_slots = None

    tr_cite_map: dict[int, str] = {}
    fb_ctrl_tpl = ui.get("fallback_control", "{src} -> {rcp} #{idx}")
    if translated_slots is not None:
        n_core = len(core_slots)
        n_cite = len(cite_slots_in)
        core_tr = translated_slots[:n_core]
        cite_tr = translated_slots[n_core : n_core + n_cite]
        meta_tr = translated_slots[n_core + n_cite :]
        for idx_c, txt_c in zip(foreign_cite_indices, cite_tr, strict=False):
            tr_cite_map[idx_c] = txt_c
        core_lookup = {
            src_s.strip(): tr_s.strip()
            for src_s, tr_s in zip(core_slots, core_tr, strict=False)
            if src_s.strip() and tr_s.strip()
        }
        if comp_raw:
            preferred_comp = core_lookup.get(comp_raw) or (meta_tr[0] if len(meta_tr) == 2 else "")
            if preferred_comp.strip():
                cand_comp = clean_and_gate_target_text(preferred_comp, lang, fallback=comp_tr)
                if cand_comp.strip().lower() not in _bare_corps:
                    comp_tr = cand_comp
        if scn_raw:
            preferred_scn = core_lookup.get(scn_raw) or (meta_tr[1] if len(meta_tr) == 2 else "")
            if preferred_scn.strip():
                scn_tr = clean_and_gate_target_text(preferred_scn, lang, fallback=scn_tr)
        core_tr = [comp_tr if s.strip().lower() in _bare_corps else s for s in core_tr]
        out_core = _apply_multilingual_slots(core_zh_blocks, core_tr, lang)
    else:
        det_slots: list[str] = []
        for idx_s, raw_s in enumerate(core_slots):
            conv = clean_and_gate_target_text(raw_s, lang, fallback="")
            if conv.strip().lower() in _bare_corps:
                conv = comp_tr
            if not conv and raw_s.strip():
                conv = clean_and_gate_target_text(
                    fb_ctrl_tpl.format(idx=idx_s + 1, src=src_tr, rcp=rcp_tr),
                    lang,
                    fallback=f"{src_tr} - {rcp_tr} #{idx_s + 1}",
                )
            det_slots.append(conv)
        out_core = _apply_multilingual_slots(core_zh_blocks, det_slots, lang)

    title_clean = clean_and_gate_target_text(title_tr, lang, fallback=title_tr)
    if out_core and out_core[0].get("type") == "title":
        out_core[0]["text"] = title_clean
    else:
        out_core.insert(0, {"type": "title", "text": title_clean})

    route_arrow = " ← " if lang == "ar" else " → "
    edition_lbl = ui.get("working_draft", "Draft") if draft else ui.get("final_edition", "Final")
    summary_banner = [
        {
            "type": "table",
            "head": [
                clean_and_gate_target_text(ui.get("assessment_attribute"), lang, fallback="Attribute"),
                clean_and_gate_target_text(ui.get("verified_config"), lang, fallback="Configuration"),
            ],
            "widths": [32, 68],
            "rows": [
                [
                    clean_and_gate_target_text(ui.get("doc_type"), lang, fallback="Document"),
                    clean_and_gate_target_text(f"{title_clean} ({edition_lbl})", lang, fallback=title_clean),
                ],
                [
                    clean_and_gate_target_text(ui.get("cross_border_route"), lang, fallback="Route"),
                    clean_and_gate_target_text(f"{src_tr}{route_arrow}{rcp_tr}", lang, fallback=f"{src_tr} - {rcp_tr}"),
                ],
                [
                    clean_and_gate_target_text(ui.get("data_controller"), lang, fallback="Controller"),
                    comp_tr,
                ],
                [
                    clean_and_gate_target_text(ui.get("vehicle_fleet"), lang, fallback="Vehicle"),
                    veh_tr,
                ],
                [
                    clean_and_gate_target_text(ui.get("scenario_stage"), lang, fallback="Scenario"),
                    scn_tr,
                ],
                [
                    clean_and_gate_target_text(
                        re.sub(r"\s*[\(（]UTC[\)）]", "", str(ui.get("compilation_date") or "")),
                        lang,
                        fallback="Date",
                    ),
                    clean_and_gate_target_text(datetime.now(UTC).strftime("%Y-%m-%d"), lang, fallback="—"),
                ],
            ],
        },
    ]

    final_blocks = [out_core[0], *summary_banner, *out_core[1:], *_build_multilingual_citation_table(citations, lang, tr_cite_map)]
    final_slots = _collect_translatable_slots(final_blocks)
    final_blocks = _apply_multilingual_slots(
        final_blocks,
        [clean_and_gate_target_text(s, lang, fallback="—") for s in final_slots],
        lang,
    )

    leaks = has_untranslated_chinese_leak(json.dumps(final_blocks, ensure_ascii=False), lang)
    assert not leaks, f"Redline 5.1 violation: untranslated Chinese leaked into {lang} export: {leaks[:8]}"

    header_tr = clean_and_gate_target_text(f"{title_clean} | {src_tr} - {rcp_tr}", lang, fallback=title_clean)
    return final_blocks, file_label_tr, header_tr


def build_multilingual_consulting_report_blocks(
    task: AnalysisTask,
    rv: Any,
    dimension: str | None = None,
    *,
    lang: str = "en",
) -> tuple[list[dict], str, str]:
    """Build zero-untranslated-Chinese blocks in ``en`` or any of the 15 host-country languages for
    an 8-dimension consulting ``ReportVersion``."""
    lang = normalize_report_lang(lang)
    if lang == "en":
        return build_english_consulting_report_blocks(task, rv, dimension)
    if lang == "zh":
        raise ValueError("中文报告请走原生中文导出分支")

    lex = load_lang_lexicon(lang)
    ui = lex["ui_labels"]
    countries_map = lex["countries"]
    dim_titles = lex["dimension_titles"]

    cc_iso = str(task.country_code or "").strip().upper()
    cc_tr = (
        countries_map.get(cc_iso)
        or (clean_and_gate_target_text(cc_iso, lang, fallback="Jurisdiction") if cc_iso and len(cc_iso) > 2 else clean_and_gate_target_text(ui.get("target_jurisdiction"), lang, fallback="Jurisdiction"))
    )
    edited_meta = ((getattr(rv, "consulting_json", None) or {}).get("edited") or {}) if isinstance(getattr(rv, "consulting_json", None), dict) else {}
    edited_dims = set(edited_meta.get("dimensions") or [])
    veh_tr = clean_and_gate_target_text(task.vehicle_model or "", lang, fallback=ui.get("default_vehicle", "Vehicle"))
    scn_tr = clean_and_gate_target_text(task.scenario_type or "", lang, fallback=ui.get("default_scenario", "Scenario"))

    if dimension:
        title_tr = ui.get("report_dim_title", "{country} ({dim})").format(country=cc_tr, dim=dimension)
    else:
        title_tr = ui.get("report_full_title", "{country}").format(country=cc_tr)
    title_tr = clean_and_gate_target_text(title_tr, lang, fallback=cc_tr)

    ver_word = ui.get("version_word", "v")
    blocks: list[dict] = [
        {"type": "title", "text": title_tr},
        {
            "type": "table",
            "head": [
                clean_and_gate_target_text(ui.get("assessment_param"), lang, fallback="Parameter"),
                clean_and_gate_target_text(ui.get("details"), lang, fallback="Details"),
            ],
            "widths": [30, 70],
            "rows": [
                [clean_and_gate_target_text(ui.get("target_jurisdiction"), lang, fallback="Jurisdiction"), cc_tr],
                [clean_and_gate_target_text(ui.get("vehicle_scope"), lang, fallback="Vehicle"), veh_tr],
                [clean_and_gate_target_text(ui.get("business_scenario"), lang, fallback="Scenario"), scn_tr],
                [
                    clean_and_gate_target_text(ui.get("report_edition"), lang, fallback="Edition"),
                    clean_and_gate_target_text(f"{ver_word} {getattr(rv, 'version_no', 1)} ({datetime.now(UTC).strftime('%Y-%m-%d')})", lang, fallback="v1"),
                ],
                [
                    clean_and_gate_target_text(ui.get("legal_disclaimer"), lang, fallback="Disclaimer"),
                    clean_and_gate_target_text(ui.get("disclaimer_text"), lang, fallback="—"),
                ],
            ],
        },
    ]

    exec_zh = str(getattr(rv, "executive_summary", "") or "").strip()
    if exec_zh and not dimension:
        exec_tr = clean_and_gate_target_text(exec_zh, lang, fallback="")
        blocks.append({"type": "heading", "text": clean_and_gate_target_text(ui.get("executive_summary"), lang, fallback="Summary")})
        blocks.append(
            {
                "type": "paragraph",
                "text": exec_tr if len(exec_tr) >= 24 else clean_and_gate_target_text(f"{title_tr} — {veh_tr} ({scn_tr}).", lang, fallback=title_tr),
            }
        )

    dims = [
        d
        for d in (getattr(rv, "dimensions_json", None) or [])
        if not dimension or d.get("dimension_code") == dimension
    ]
    all_citations: list[dict] = []
    seen_cites: set[str] = set()

    for d in dims:
        dcode = str(d.get("dimension_code") or "D1")
        dtitle = dim_titles.get(dcode) or dcode
        rlvl = clean_and_gate_target_text(d.get("risk_level") or "中风险", lang, fallback="—")
        blocks.append({"type": "heading", "text": clean_and_gate_target_text(f"{dtitle} [{rlvl}]", lang, fallback=dtitle)})

        findings = d.get("findings") or []
        if findings:
            f_rows: list[list[str]] = []
            for idx_f, f in enumerate(findings, 1):
                law_f = clean_and_gate_target_text(f.get("document_title") or "", lang, fallback=ui.get("default_statute", "Statute"))
                cl_no = clean_and_gate_target_text(f.get("clause_number") or "", lang, fallback=ui.get("provision_word", "Art."))
                ob_f = clean_and_gate_target_text(f.get("compliance_obligation") or "", lang, fallback=f"{law_f} ({cl_no})")
                rk_f = clean_and_gate_target_text(f.get("risk_level") or "中风险", lang, fallback="—")
                f_rows.append([str(idx_f), f"{law_f} ({cl_no})", ob_f, rk_f])
            blocks.append(
                {
                    "type": "table",
                    "head": [
                        clean_and_gate_target_text(ui.get("col_no"), lang, fallback="#"),
                        clean_and_gate_target_text(ui.get("col_statute"), lang, fallback="Statute"),
                        clean_and_gate_target_text(ui.get("col_obligation"), lang, fallback="Obligation"),
                        clean_and_gate_target_text(ui.get("col_risk"), lang, fallback="Risk"),
                    ],
                    "widths": [8, 30, 48, 14],
                    "rows": f_rows,
                }
            )
            if (dcode in edited_dims or getattr(rv, "status", "") == "edited") and (d.get("content_markdown") or "").strip():
                fb_rev = clean_and_gate_target_text(
                    f"{dtitle} — {ver_word} {getattr(rv, 'version_no', 1)} ({cc_tr}).",
                    lang,
                    fallback=dtitle,
                )
                md_rev = clean_and_gate_target_text(d.get("content_markdown") or "", lang, fallback=fb_rev)
                if len(re.findall(r"[^\W_]", md_rev)) < 12:
                    md_rev = fb_rev
                blocks.append({"type": "paragraph", "text": md_rev})
        else:
            fb_md = clean_and_gate_target_text(
                ui.get("fallback_excerpt", "{law} ({art})").format(law=dtitle, art=cc_tr),
                lang,
                fallback=clean_and_gate_target_text(f"{dtitle} — {cc_tr} ({veh_tr}).", lang, fallback=dtitle),
            )
            md_tr = clean_and_gate_target_text(d.get("content_markdown") or "", lang, fallback=fb_md)
            if len(re.findall(r"[^\W_]", md_tr)) < 12:
                md_tr = fb_md
            blocks.append({"type": "paragraph", "text": md_tr})

        recs = d.get("key_recommendations") or []
        if recs:
            rec_items: list[str] = []
            for r_idx, r in enumerate(recs, 1):
                fb_rec = clean_and_gate_target_text(
                    ui.get("fallback_control", "Control #{idx}: {src} -> {rcp}").format(
                        idx=r_idx, src=cc_tr, rcp=dtitle
                    ),
                    lang,
                    fallback=f"#{r_idx} {dtitle}",
                )
                cand_rec = clean_and_gate_target_text(r, lang, fallback=fb_rec)
                if len(re.findall(r"[^\W_]", cand_rec)) < 4:
                    cand_rec = fb_rec
                rec_items.append(cand_rec)
            rec_clean = [x for x in rec_items if x and re.search(r"[^\W_]", x)]
            if rec_clean:
                blocks.append({"type": "list", "items": rec_clean})

        for c in d.get("citations") or []:
            ckey = f"{c.get('document_title')}:{c.get('clause_number')}"
            if ckey not in seen_cites:
                seen_cites.add(ckey)
                all_citations.append(c)

    blocks.extend(_build_multilingual_citation_table(all_citations, lang))
    slots = _collect_translatable_slots(blocks)
    blocks = _apply_multilingual_slots(blocks, [clean_and_gate_target_text(s, lang, fallback="—") for s in slots], lang)

    leaks = has_untranslated_chinese_leak(json.dumps(blocks, ensure_ascii=False), lang)
    assert not leaks, f"Untranslated Chinese leaked into {lang} consulting report: {leaks[:8]}"

    safe_cc = re.sub(r"[^A-Za-z0-9]+", "_", cc_iso or "INTL").strip("_") or "INTL"
    day = datetime.now(UTC).strftime("%Y%m%d")
    part = dimension if dimension else "Full_Report"
    fname_stem = f"{day}_{safe_cc}_Automotive_Compliance_{part}_v{getattr(rv, 'version_no', 1)}_{lang.upper()}"
    return blocks, fname_stem, clean_and_gate_target_text(f"{title_tr} ({lang.upper()})", lang, fallback=title_tr)


async def build_multilingual_consulting_report_blocks_async(
    session: AsyncSession,
    task: AnalysisTask,
    rv: Any,
    dimension: str | None = None,
    *,
    lang: str,
    read_only_viewer: bool = False,
) -> tuple[list[dict], str, str]:
    """Async consulting report translator: translates Chinese executive summary, dimension prose,
    compliance obligations, and recommendations via cached LLM slots when outbound LLM is enabled,
    then delegates to ``build_multilingual_consulting_report_blocks`` for deterministic gating."""
    import copy as _copy
    from types import SimpleNamespace

    lang = normalize_report_lang(lang)
    if lang == "zh":
        raise ValueError("中文报告请走原生中文导出分支")

    # Collect Chinese prose strings from rv so LLM translates real project conclusions
    prose_in: list[str] = []
    exec_zh = str(getattr(rv, "executive_summary", "") or "").strip()
    if exec_zh and not dimension and _HAN_ONLY_RE.search(exec_zh):
        prose_in.append(exec_zh[:1200])
    raw_dims = _copy.deepcopy(getattr(rv, "dimensions_json", None) or [])
    for d in raw_dims:
        if dimension and d.get("dimension_code") != dimension:
            continue
        md_s = str(d.get("content_markdown") or "").strip()
        if md_s and _HAN_ONLY_RE.search(md_s):
            prose_in.append(md_s[:1200])
        for f in d.get("findings") or []:
            ob_s = str(f.get("compliance_obligation") or "").strip()
            if ob_s and _HAN_ONLY_RE.search(ob_s):
                prose_in.append(ob_s[:600])
        for r in d.get("key_recommendations") or []:
            r_s = str(r or "").strip()
            if r_s and _HAN_ONLY_RE.search(r_s):
                prose_in.append(r_s[:600])

    unique_in = list(dict.fromkeys(prose_in))
    tr_lookup: dict[str, str] = {}
    org_for_consult = None
    if unique_in and not read_only_viewer and task.org_id is not None:
        from app.iam.models import Organization

        org_for_consult = await session.get(Organization, task.org_id)
    if unique_in and _allow_live_llm_now(org_for_consult) and not read_only_viewer and task.org_id is not None:
        sig_payload = json.dumps(
            {"v": 2, "kind": "consulting_rv", "lang": lang, "ver": getattr(rv, "version_no", 1), "items": unique_in},
            ensure_ascii=False,
            sort_keys=True,
        )
        sig_hash = hashlib.sha256(sig_payload.encode("utf-8")).hexdigest()
        cache_code = f"rv_{getattr(rv, 'version_no', 1)}_{dimension or 'all'}__{lang}"[:30]
        cached = await session.scalar(
            select(DocumentNarrative).where(
                DocumentNarrative.task_id == task.id,
                DocumentNarrative.code == cache_code,
                DocumentNarrative.inputs_hash == sig_hash,
            )
        )
        from app.analysis.english_report import _valid_slot_strings

        out_list: list[str] | None = None
        if cached is not None and isinstance(cached.report, dict):
            out_list = _valid_slot_strings(unique_in, cached.report.get("strings"))
        if out_list is None:
            async with _get_inflight_lock(f"consult:{task.id}:{cache_code}:{sig_hash}"):
                cached2 = await session.scalar(
                    select(DocumentNarrative).where(
                        DocumentNarrative.task_id == task.id,
                        DocumentNarrative.code == cache_code,
                        DocumentNarrative.inputs_hash == sig_hash,
                    )
                )
                if cached2 is not None and isinstance(cached2.report, dict):
                    out_list = _valid_slot_strings(unique_in, cached2.report.get("strings"))
                if out_list is None:
                    try:
                        from app.analysis.english_report import SYSTEM_DOC_EN
                        from app.core.config import get_settings
                        from app.core.redaction import (
                            bind_egress,
                            llm_scope,
                            org_custom_llm_endpoint,
                        )

                        org = org_for_consult
                        st = get_settings()
                        c_url, c_model, c_key = org_custom_llm_endpoint(org)
                        eff_model = (
                            c_model
                            if (c_key and c_url and c_model)
                            else (
                                "deepseek-chat"
                                if st.llm_model == "deepseek-flash" and "deepseek.com" in (st.llm_base_url or "")
                                else st.llm_model
                            )
                        )
                        sys_p = SYSTEM_DOC_EN if lang == "en" else _system_prompt_for_lang(lang)
                        chunks_c = [unique_in[start : start + 24] for start in range(0, len(unique_in), 24)]
                        sem_c = asyncio.Semaphore(4)

                        async def _tr_consult_chunk(chunk: list[str]) -> tuple[list[str], int]:
                            async with sem_c:
                                if lang == "en":
                                    llm_res = await call_llm_json(
                                        [
                                            {"role": "system", "content": sys_p},
                                            {"role": "user", "content": json.dumps({"strings": chunk}, ensure_ascii=False)},
                                        ],
                                        model=eff_model,
                                        temperature=0.1,
                                        max_tokens=4096,
                                    )
                                    res_j = llm_res.data if isinstance(llm_res.data, dict) else {}
                                    arr = res_j.get("strings") if isinstance(res_j, dict) else None
                                    if (
                                        not isinstance(arr, list)
                                        or len(arr) != len(chunk)
                                        or any(not isinstance(x, str) or not x.strip() for x in arr)
                                    ):
                                        raise ValueError("Consulting EN slot count mismatch or empty slot")
                                    return [str(x) for x in arr], int(llm_res.total_tokens or 0)
                                keyed_in = {str(i_k): v_k for i_k, v_k in enumerate(chunk)}
                                llm_res = await call_llm_json(
                                    [
                                        {"role": "system", "content": sys_p},
                                        {"role": "user", "content": json.dumps({"slots": keyed_in}, ensure_ascii=False)},
                                    ],
                                    model=eff_model,
                                    temperature=0.1,
                                    max_tokens=4096,
                                )
                                res_j = llm_res.data if isinstance(llm_res.data, dict) else {}
                                s_map = res_j.get("slots") if isinstance(res_j.get("slots"), dict) else res_j
                                if not isinstance(s_map, dict) or any(
                                    str(i_k) not in s_map or not str(s_map.get(str(i_k)) or "").strip()
                                    for i_k in range(len(chunk))
                                ):
                                    raise ValueError("Consulting i18n slot map missing or incomplete")
                                return [str(s_map.get(str(i_k), "")) for i_k in range(len(chunk))], int(llm_res.total_tokens or 0)

                        merged_tr: list[str] = []
                        total_tok = 0
                        with llm_scope():
                            bind_egress(session, org)
                            c_results = await asyncio.gather(*(_tr_consult_chunk(ch) for ch in chunks_c))
                            for part_tr, tok_c in c_results:
                                merged_tr.extend(part_tr)
                                total_tok += tok_c
                        from sqlalchemy.dialects.postgresql import insert as pg_insert

                        out_list = merged_tr
                        async with session.begin_nested():
                            await session.execute(
                                pg_insert(DocumentNarrative)
                                .values(
                                    id=uuid.uuid4(),
                                    org_id=task.org_id,
                                    task_id=task.id,
                                    code=cache_code,
                                    inputs_hash=sig_hash,
                                    blocks=[],
                                    report={"strings": out_list},
                                    tokens=total_tok,
                                )
                                .on_conflict_do_nothing(constraint="uq_document_narrative_inputs")
                            )
                        await session.commit()
                    except Exception:  # noqa: BLE001
                        await session.rollback()
                        out_list = None
        if out_list is not None:
            tr_lookup = dict(zip(unique_in, out_list, strict=False))

    if tr_lookup:
        new_exec = tr_lookup.get(exec_zh[:1200], exec_zh) if exec_zh else exec_zh
        for d in raw_dims:
            md_s = str(d.get("content_markdown") or "").strip()
            if md_s and md_s[:1200] in tr_lookup:
                d["content_markdown"] = tr_lookup[md_s[:1200]]
            for f in d.get("findings") or []:
                ob_s = str(f.get("compliance_obligation") or "").strip()
                if ob_s and ob_s[:600] in tr_lookup:
                    f["compliance_obligation"] = tr_lookup[ob_s[:600]]
            if d.get("key_recommendations"):
                d["key_recommendations"] = [
                    tr_lookup.get(str(r or "").strip()[:600], r) for r in d["key_recommendations"]
                ]
        rv_proxy = SimpleNamespace(
            version_no=getattr(rv, "version_no", 1),
            status=getattr(rv, "status", ""),
            executive_summary=new_exec,
            dimensions_json=raw_dims,
            consulting_json=getattr(rv, "consulting_json", None),
            citation_policy=getattr(rv, "citation_policy", None),
            regulatory_updates=getattr(rv, "regulatory_updates", None),
        )
    else:
        rv_proxy = rv

    return build_multilingual_consulting_report_blocks(task, rv_proxy, dimension, lang=lang)
