"""否定词一致性校验：法律译文最危险的错误是把“不得”译丢，或凭空译出“不得”。

只抓高把握的错误，宁可少报也不乱报：
  1. 原文是禁止性规定，译文里一个否定词都没有；
  2. 译文出现“不得 / 禁止 / 严禁”，原文却没有任何否定或限制性表达。
“应当”与“可以”的译反不在这里查：shall 在法律英语里大量只是陈述语气
（shall have jurisdiction → 有权），用关键词判断误报极多，改由回译对照这类语义检查处理。
覆盖英语、法语、阿拉伯语原文；其他语言不检查（返回空）。

阿拉伯语注意：本库的阿语文本层常把连字“لا”存成“ال”（如“ال يجوز”实为“لا يجوز”），
所以下面的阿语规则同时接受两种写法。
"""

from __future__ import annotations

import re

_AR_LETTER = "؀-ۿ"
_AR = re.compile(f"[{_AR_LETTER}]")

_ZH_NEG = re.compile(r"[不无禁未勿非否没]")
# 只认明确的禁止性表述。“不可”（不可行、不可抗力）、“不准确”、“不准备”都是描述性用法，不当作禁止
_ZH_PROHIBIT = re.compile(r"不得(?!不)|禁止|严禁|不应|不准(?!确|备)|不允许|不许|无权")

# ---- 英语
_EN_NEGATION_ANY = re.compile(
    r"\b(?:not|no|nothing|none|nobody|nowhere|never|neither|nor|cannot|without|unless|except|prohibit\w*|forbid\w*|ban\w*|"
    r"bar\w*|restrict\w*|prevent\w*|preclud\w*|refus\w*|deny|denies|denied|void|invalid|illegal|unlawful|"
    r"fail\w*|refrain\w*|exclud\w*|exempt\w*|non-\w+|un\w{4,}|in(?:accura|practica|complet|valid|effect)\w*|"
    r"only|solely|exclusively|offence|offense|penalt\w+|otherwise)\b|n't",
    re.IGNORECASE,
)
_EN_PROHIBIT = re.compile(
    r"\b(?:shall|must|may|should|can|will|is|are|be)\s+not\b|\bno\s+(?:person|organi[sz]ation|one|party|"
    r"individual)\b[^.;]{0,100}?\b(?:shall|may|must|can)\b|\bcannot\b|\bprohibit(?:ed|s)?\b|"
    r"\bnot\s+(?:be\s+)?(?:permitted|allowed)\b|\bforbid(?:den|s)?\b",
    re.IGNORECASE,
)
_EN_NOT_REQUIRED = re.compile(
    r"\bnot\s+(?:be\s+)?(?:required|necessary|obliged|obligated)\b|\bneed\s+not\b|\bnot\s+be\s+liable\b",
    re.IGNORECASE,
)

# ---- 法语（ne … que 是“仅”，不是否定；只认 ne … pas/plus/jamais 和 interdit）
_FR_NEGATION_ANY = re.compile(
    r"\bne\b|\bn['’]|\brien\b|\bpersonne\b|\binterdi\w*\b|\bsans\b|\bà\s+moins\b|\bsauf\b|\bnon\b|\bnul\w*\b|\binvalide\b|"
    r"\billégal\w*\b|\billicit\w*\b|\bdéfaut\b|\bsanction\w*\b|\bamende\b|\bpeine\b|\baucun\w*\b|"
    r"\bdéfend\w*\b|\bempêch\w*\b|\babstenir\b|\bsecret\w*\b|\bconfidentiel\w*\b|\bexclus\w*\b|"
    r"\binfraction\w*\b|\bviolation\w*\b|\blimit\w*\b|\brefus\w*\b|\bcontraire\w*\b",
    re.IGNORECASE,
)
_FR_PROHIBIT = re.compile(
    r"\bne\s+(?:\w+\s+){0,2}(?:pas|plus|jamais)\b|\bn['’]\s*\w+\s+(?:\w+\s+){0,2}(?:pas|plus|jamais)\b|"
    r"\best\s+interdit\w*|\bsont\s+interdit\w*|\binterdit\s+de\b|\bil\s+est\s+défendu\b",
    re.IGNORECASE,
)
_FR_ONLY = re.compile(r"\bne\b[^.;]{0,120}?\bque\b", re.IGNORECASE)

# ---- 阿拉伯语（“لا”常被存成“ال”）
_AR_MARKS = re.compile("[ً-ْٰـ]")  # 元音符号与拉长符
_NO = r"(?:لا|ال)"
_AR_PROHIBIT = re.compile(
    rf"(?<![{_AR_LETTER}]){_NO}\s+(?:يجوز|تجوز|يحق|يُسمح|يسمح|يجب|يمكن)|يحظر|يُحظر|محظور|ممنوع|يمتنع"
)
_AR_NEGATION_ANY = re.compile(
    # “لاو / لاأ”是 OCR 粘连；وغير / بغير / ولا 等带单字母前缀；منع / عدم 可带前缀
    rf"(?<![{_AR_LETTER}])[وفبلك]?(?:لا|ال|لم|لن|غير|بدون|دون|إلا|إال|الا)(?![{_AR_LETTER}])"
    rf"|(?<![{_AR_LETTER}])لا[وأإ]"
    r"|عدم|منع|يمتنع|امتنع|امتناع|حظر|محظور|ممنوع|باطل|عقوبة|غرامة|استثناء|يستثنى|مخالفة"
    r"|الإخلال|الاخلال|اإلخالل|القاهرة|ألا|أال|إلا|إال|يحتج|الاحتجاج"
    r"|سري|سرية|قصر|يقتصر|حصرا|فقط|تقييد|يقيد|إلغاء|سحب|رفض|انتهاك"
)


def _lang(text: str) -> str:
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return "other"
    if sum(1 for c in letters if "一" <= c <= "鿿") / len(letters) > 0.3:
        return "other"  # 中文/日文汉字原文不在英法阿词表检查范围（交由第二阶段语义核验）
    if sum(1 for c in letters if _AR.match(c)) / len(letters) > 0.3:
        return "ar"
    # 非拉丁字母体系（泰文、韩文、西里尔文、孟加拉文、希伯来文、日文假名等）不套用英语词表
    ascii_latin = sum(
        1 for c in letters if ("A" <= c <= "Z") or ("a" <= c <= "z") or ("\u00c0" <= c <= "\u024f")
    )
    if ascii_latin / len(letters) < 0.7:
        return "other"
    # 法语特有的功能词；短句（如 “On ne peut préalablement renoncer au droit d’accès.”）也要能认出来
    fr = len(
        re.findall(
            r"\b(?:le|la|les|des|du|au|aux|ne|pas|que|qui|une|est|sont|doit|peut|peuvent|pour|dans|par|sur|avec)\b",
            text,
            re.IGNORECASE,
        )
    )
    # 德/西/葡/意/荷/瑞/波/土/越/印尼语高频虚词高于英语/法语特征词时，交由第二阶段语义核验
    if re.search(r"[áíóúñ¿¡]", text, re.IGNORECASE):
        return "other"
    other_latin = len(
        re.findall(
            r"\b(?:der|die|das|dem|den|und|nicht|kein\w*|dürfen|darf|müssen|werden|durch|oder|für|mit|von|auf|ist|sind|"
            r"el|los|las|del|una|para|por|con|como|más|esta|este|será|no|ni|sin|al|se|su|sus|pero|cuando|"
            r"ante|sobre|não|dos|das|pelos|pelas|pelo|pela|aos|ou|também|poderá|deverá|"
            r"della|delle|degli|nel|nella|sono|può|essere|"
            r"het|een|van|voor|met|niet|worden|vir|deur|nie|word|geen|teen|ingevolge|"
            r"och|att|det|som|för|med|inte|ska|"
            r"oraz|jest|nie|przez|tego|który|"
            r"bir|için|olan|olarak|veya|göre|"
            r"yang|dan|atau|untuk|dalam|dengan|tidak|pada|"
            r"của|và|các|được|trong|không|theo)\b",
            text,
            re.IGNORECASE,
        )
    )
    en = len(
        re.findall(
            r"\b(?:the|of|and|shall|must|with|that|this|from|which|not|should|may|any|under|where|such)\b",
            text,
            re.IGNORECASE,
        )
    )
    if (
        fr >= 2
        and fr > en
        and fr >= other_latin
        and re.search(r"[àâçéèêëîïôùûü]|\b(?:ne|des|du|au|aux|les)\b", text, re.IGNORECASE)
    ):
        return "fr"
    if en >= 2 and en > fr and en > other_latin:
        return "en"
    return "other"


def modality_issues(original: str, translated: str) -> list[str]:
    """返回否定不一致问题清单；空表示没发现高把握的错误。"""
    orig, trans = (original or "").strip(), (translated or "").strip()
    if not orig or not trans:
        return []
    lang = _lang(orig)
    if lang == "other":
        return []
    if lang == "en":
        prohibited = bool(_EN_PROHIBIT.search(orig)) and not _EN_NOT_REQUIRED.search(orig)
        bilingual_fr = (
            len(re.findall(r"\b(?:ne|pas|que|les|des|aux|peuvent|peut)\b", orig, re.I)) >= 2
        )
        bilingual_af = (
            len(re.findall(r"\b(?:van|vir|deur|nie|ingevolge|wetsbepaling)\b", orig, re.I)) >= 2
        )
        negated = bool(
            _EN_NEGATION_ANY.search(orig)
            or (bilingual_fr and _FR_NEGATION_ANY.search(orig))
            or (bilingual_af and re.search(r"\b(?:nie|geen)\b", orig, re.I))
        )
    elif lang == "fr":
        # “ne … que”（仅可）整句都不当作禁止
        prohibited = bool(_FR_PROHIBIT.search(orig)) and not _FR_ONLY.search(orig)
        bilingual_en = (
            len(re.findall(r"\b(?:the|shall|must|may|not|without|only)\b", orig, re.I)) >= 2
        )
        negated = bool(
            _FR_NEGATION_ANY.search(orig) or (bilingual_en and _EN_NEGATION_ANY.search(orig))
        )
    else:
        # 官方公报的阿语常带元音符号（يحظَّر、ُ يحظّر ُ），会把“يحظر”从中间打断；匹配前先去掉
        plain = _AR_MARKS.sub("", orig)
        prohibited = bool(_AR_PROHIBIT.search(plain))
        negated = bool(_AR_NEGATION_ANY.search(plain))

    issues: list[str] = []
    if prohibited and not _ZH_NEG.search(trans):
        issues.append("原文含禁止性表述，译文里没有任何否定词，可能把“不得”译丢了")
    if _ZH_PROHIBIT.search(trans) and not negated:
        issues.append("译文出现“不得/禁止”等禁止性表述，原文没有对应的否定或限制性表达")
    return issues
