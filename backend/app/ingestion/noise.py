# ruff: noqa: E501  规则是长正则
"""What is not part of a clause, in any language: removed from the stored text (originals and their
Chinese translations, by the cleaning script) and again when a clause is shown or quoted
(``display_text.for_reading``), so a clause that comes in later is shown clean before it is cleaned.

Six kinds, one rule set for every country:

* web page furniture copied with the text (“学习强国”“返回顶部”“打印本页”“分享到”);
* download links and bare file names / addresses on a line of their own;
* gazette mastheads that ended up inside a sentence of the translation (“国家印刷事务总局 与原件相符的
  副本 埃及官方公报第 244 期 续于 9225 年11月1日”) — only a segment that names the printing office or
  the gazette *and* carries an issue or date is removed, so a sentence about certified copies stays;
* a publisher's postal address, telephone, fax and e-mail block (PDF letterheads);
* the heading of the next chapter or part left at the end of a clause (“第八章 / 直接电子营销”);
* in a Chinese translation, Arabic fragments the translator left untranslated (the currency word is
  translated, other fragments dropped; the original text keeps its Arabic).

Each function returns the cleaned text; ``what_changed`` says which kinds were found (for counts).
"""

from __future__ import annotations

import re

_NAV_TOKENS = re.compile(
    r"学习强国|返回顶部|打印本页|关闭窗口|Nichtamtliches\s+Inhaltsverzeichnis|非官方目录|"
    r"第\s*\d+\s*页\s*[，,/]?\s*共\s*\d+\s*页|第\s*\d+\s*页\s*of\s*\d+|\bPage\s+\d+\s+of\s+\d+\b|"
    r"\bPagina\s+\d+\s+van\s+\d+(?:\s+\d{2}-\d{2}-\d{4}\s+Copyright\s+Belgisch\s+Staatsblad)?\b|"
    r"\b0?\d-\d{2}-\d{4}\s+(?:Copyright\s+Belgisch\s+Staatsblad|比利时国家公报版权所有)|"
    r"议会服务秘书处\s*(?:最近一次修订载于《联邦官方公报》\s*\d{2}-\d{2}-\d{4}\s*)?(?:\d{1,4}\s+de\s+\d{1,4})?|"
    r"(?:最近一次修订|新条例)载于《联邦官方公报》\s*\d{2}-\d{2}-\d{4}(?:\s*\d{1,4}\s+de\s+\d{1,4})?|"
    r"\(\s*GU\s+n\.\s*\d+\s+del\s+\d{1,2}-\d{1,2}-\d{4}(?:\s*-\s*Suppl\.\s*Ordinario\s*n\.\s*\d+)?\s*\)|"
    r"(?:在\s*LiDO\s*中显示(?:相关)?(?:关系|关联|文件|信息)|显示\s*LiDO\s*中的?(?:相关)?(?:关系|关联|文件|信息)|创建永久链接|显示(?:法律|立法|法规)?技术信息[….\s]*|打印该?(?:规章|法规)(?:组成)?部分|保存该?(?:规章|法规)(?:组成)?部分|展开全部内容[／/]?收起全部内容|Expand\s+all(?:\s+content)?\s*/\s*collapse\s+all(?:\s+content)?)\s*|"
    r"R\d+\s+\d{1,2}/\d{1,2}/\d{2,4}\s+《[^》\n]{2,40}》\s*\d{4}\s+生效[^。\n]{0,45}第\s*\d+\s*页\s+经首都领地议会法律顾问授权(?:[^\n。]{0,40}www\.legislation\.act\.gov\.au\s*查阅)?\s*|"
    r"Authorised\s+by\s+the\s+ACT\s+Parliamentary\s+Counsel[^\n]*|"
    r"(?:^|\s)(?:Go\s+){4,}Go\b|"
    r"\bL_?\d{6,10}[A-Z]{2}\.\d{4,8}\.fmx\.xml\b\s*|"
    r"(?:未定义\s+)?跳至页面内容\s*|\bundefined\s+Hoppa\s+till\s+sidans\s+inneh[åa]ll\b\s*|\bHoppa\s+till\s+sidans\s+inneh[åa]ll\b\s*|"
    r"【\s*字体[:：]?\s*大\s*中\s*小\s*】|【\s*打印\s*】|【\s*关闭\s*】|법령보기\s*화면",
    re.IGNORECASE,
)
_NAV_LINE = re.compile(
    r"^\s*(分享到[:：]?.*|扫一扫.{0,20}|相关链接[:：]?|附件下载[:：]?|下载附件[:：]?|上一篇[:：].*|下一篇[:：].*|责任编辑[:：].{0,20}|"
    r"来源[:：].{0,30}|浏览次数[:：].{0,10}|字号[:：]?\s*大\s*中\s*小|back to top|print this page|share this page|"
    r"subir|\[bloque\s+\d+:\s*#[\w\-]+\]|"
    r"toon\s+relaties\s+in\s+lido|maak\s+een\s+permanente\s+link|toon\s+wetstechnische\s+informatie|"
    r"druk\s+het\s+regelingonderdeel\s+af|sla\s+het\s+regelingonderdeel\s+op|"
    r"secretar[íi]a\s+de\s+servicios\s+parlamentarios|"
    r"(?:[úu]ltima\s+reforma|nuevo\s+reglamento)\s+dof\s+\d{2}-\d{2}-\d{4}|"
    r"(?:\d{1,2}/\d{1,2}/\d{4}\s+)?\d{1,4}\s+de\s+\d{1,4})\s*$",
    re.IGNORECASE,
)
_LINK_LINE = re.compile(r"^\s*(附件\s*\d*\s*[:：]?\s*)?(\S+\.(pdf|docx?|xlsx?|zip|rar)|https?://\S+|www\.\S+)\s*$", re.IGNORECASE)

# 译文里夹进句子的公报页眉：印刷局 / 公报名 + 期号或日期，到日期（或页码）为止
_PRESS = r"(?:(?:国家|阿米里|阿拉伯埃及共和国国家)?印刷(?:事务)?(?:总局|管理局|局|事务局)|印刷事务总局|主管机构\s*与原件相符的副本)"
_GAZETTE = r"(?:(?:埃及|突尼斯共和国|黎巴嫩|摩洛哥)?(?:官方公报|官报|政府公报)|《?埃及(?:事实报|公报|官方公报)》?)"
_DATE = r"(?:续\s*)?(?:重复)?于\s*[\d\s]{1,9}年\s*\d{1,2}\s*月\s*(?:\d{1,2}\s*日)?(?:增刊|续)?"
_ISSUE = r"(?:第\s*\d+\s*[号期]|期号\s*\d+)"
_GAZETTE_SEGMENT = re.compile(
    r"[A-Za-z ]{0,8}" + _PRESS + r"[^。；;]{0,60}?(?:" + _DATE + r"|" + _ISSUE + r"[^。；;]{0,30}?" + _DATE + r")\s*\d{0,3}"
    r"|\d{0,3}\s*" + _GAZETTE + r"\s*(?:副本|核证副本|（与原件相符）)?\s*" + _ISSUE + r"[^。；;]{0,24}?" + _DATE + r"\s*\d{0,3}"
)
_GAZETTE_LINE = re.compile(
    r"^\s*([A-Za-z]{0,4}\s*)?(" + _PRESS + r"\s*(?:核证|认证|原样|真实)?副本|" + _PRESS + r"|副本|正本|与原件相符的副本|" + _GAZETTE + r"\s*" + _ISSUE + r".{0,20}|\d{3,4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日\s*续|目)\s*$"
)
# 另一类写法：“埃及官方公报第 44 期，225年11月1日续刊”“官方印刷局 核证副本 《埃及官方公报》第44期，附表A，225年11月1日”
# “编号 244 续 于 225年11月1日”“《埃及事件报》 续号 于 203年7月”：公报名后面必须跟期号 / 续号 / 附刊，再跟日期，
# 引用公布方式的句子（“自在官方公报上公布之日起生效”）不会命中
_GAZETTE_SEGMENT2 = re.compile(
    r"(?:[^\s。；]{0,12}(?:印刷|主管机构)[^\s。；]{0,8}\s*(?:核证|认证|原样|真实)?副本\s*\d{0,3}\s*)?"
    r"《?(?:埃及|突尼斯共和国|突尼斯|黎巴嫩|摩洛哥)?(?:官方公报|政府公报|官报|事件报|事实报|公报)》?\s*"
    r"(?:[，,]?\s*(?:第\s*\d+\s*[期号]|编号\s*\d+|期号\s*\d+|续号|附刊|增刊|续)\s*[，,]?\s*)+(?:附表\s*[A-Za-z]\s*[，,]?\s*)?"
    r"(?:于\s*)?\d{1,5}\s*年\s*\d{1,2}\s*月(?:\s*\d{1,2}\s*日)?(?:续刊|续)?\s*\d{0,3}"
)

_CONTACT = re.compile(
    r"(电话|固定电话|座机|手机|传真|电子邮件|邮箱|网址|T[ée]l\.?|Telefon|Faks|Telp\.?|Telepon|Fax|E-?mail|Courriel|Phone|Land\s*Line|Mobile|Cell(?:ular)?|هاتف|فاكس)\s*[:：]\s*[+(\dA-Za-z]|"
    r"\b(T[ée]l|Telefon|Faks|Fax)\s*[:：]\s*\d",
    re.IGNORECASE,
)
_STATUTORY_CLAUSE_LINE_RE = re.compile(
    r"^\s*(?:[（(][0-9a-zA-Z一二三四五六七八九十]+[）)]|\d+[.、)）]|[a-zA-Z][.)])\s+\S|"
    r"\b(?:shall|must|may|within|days?|hours?|notify|notification|submit|submitted|sent\s+to|addressed\s+to|article|section|"
    r"doit|doivent|peut|dans\s+les|jours?|heures?|notifier|d[ée]clar[ée]e?s?|adress[ée]e?s?|transmise?s?|"
    r"hat|muss|m[üu]ssen|innerhalb|tagen?|stunden?|melden|meldung|artikel|absatz|"
    r"deber[áa]n?|deve|devem|entro|dentro\s+de|d[íi]as?|horas?|notificar|art[íi]culo|artigo|"
    r"i[çc]inde|g[üu]n|saat|bildir\w*|madde)\b|"
    r"应当|必须|不得|可以|日内|小时内|通知|报送|提交|发送至|递交至|申报|يجب|يتعين|خلال|إخطار|إشعار|المادة",
    re.IGNORECASE,
)
_ADDRESS = re.compile(r"大道|大街|大楼|街\s*\d|路\s*\d|\d+\s*号楼|层\b|第\s*\d+\s*层|邮编|B\.?P\.?\s*\d|Avenue|Angle|Rue|Immeuble|Hay\s|Bd\.?|boulevard", re.IGNORECASE)

_FR_ORD = r"(?:[\dIVXLC\u2160-\u217f]+[a-z]?|1er|1[eè]re|Ier|IIe|premier|premi[eè]re|deuxi[eè]me|troisi[eè]me|quatri[eè]me|cinqui[eè]me|sixi[eè]me|septi[eè]me|huiti[eè]me|neuvi[eè]me|dixi[eè]me|un|une|deux|trois|quatre|cinq|six|sept|huit|neuf|dix|onze|douze|pr[ée]liminaire|unique|primero|primera|segundo|segunda|tercero|tercera|cuarto|cuarta|quinto|quinta|primo|prima|secondo|seconda|terzo|terza|sexto|sexta|s[ée]ptimo|s[ée]ptima|octavo|octava|noveno|novena|d[ée]cimo|d[ée]cima|eerste|tweede|derde|vierde|birinci|ikinci|[üu][çc][üu]nc[üu]|d[öo]rd[üu]nc[üu]|be[şs]inci|alt[ıi]nc[ıi]|yedinci|sekizinci|dokuzuncu|onuncu|pierwszy|drugi|trzeci|kesatu|pertama|kedua|ketiga|keempat|kelima|keenam|ketujuh|kedelapan|kesembilan|kesepuluh|kesebelas|kedua\s*belas|ketiga\s*belas|keempat\s*belas|kelima\s*belas|keenam\s*belas|ketujuh\s*belas|kedelapan\s*belas|kesembilan\s*belas)"
_HEADING = re.compile(
    r"^[\s\u200e\u200f\ufeff]*[（(]?\s*(第\s*[一二三四五六七八九十百零\dIVXLC\u2160-\u217f]+(?:\.\d+)?[a-zA-Z]?\s*(章|编|編|篇|部分|节|節|小节|分编|卷)|第\s*[一二三四五六七八九十]+\s*[：:]|序编(?:\s+\S.*)?$|"
    r"\d{1,2}\s*章(?:\s+[^。；！？\n]{1,40})?$|"
    r"제\s*\d+(?:조의\d+)?\s*(?:장|절|편|관)(?:\s+\S.*|\s*$)|"
    r"(chapitre|chapter|titre|title|part|partie|livre|kapitel|teil|abschnitt|unterabschnitt|paragraphe|paragraaf|paragraf|sous-section|subdivision|division|"
    r"hoofdstuk|hoofstuk|afdeling|onderafdeling|titel|boek|deel|cap[íi]tulo|t[íi]tulo|secci[óo]n|se[çc][ãa]o|subse[çc][ãa]o|sezione|capo|libro|livro|parte|"
    r"rozdzia[łl]|dzia[łl]|oddzia[łl]|b[öo]l[üu]m|k[ıi]s[ıi]m|bab|bagian|chương|chuong|mục|muc|phần|phan|rule|глава|раздел|подраздел|часть)\s+"
    + _FR_ORD
    + r"(?:\.\d+)?\.?(\b|(?=\s|$|[:.\-–—]))(?:\s*\([*\d]+\))?(?!\s*\()|"
    r"(?:birinci|ikinci|[üu][çc][üu]nc[üu]|d[öo]rd[üu]nc[üu]|be[şs]inci|alt[ıi]nc[ıi]|yedinci|sekizinci|dokuzuncu|onuncu)\s+(?:b[öo]l[üu]m|k[ıi]s[ıi]m)\b|"
    r"a\s+f\s+d\s+e\s+l\s+i\s+n\s+g\s+\d+(?:\s+\S.*)?$|"
    r"disposici[óo]n(?:es)?\s+(?:adicional(?:es)?|transitoria(?:s)?|final(?:es)?|derogatoria(?:s)?|complementaria(?:s)?)\b.*$|"
    r"rule\s*$|"
    r"\d+\s*kap\.(?=\s|$)|"
    r"(\d+|[IVXLC]+)\.\s*(?:b[öo]l[üu]m|k[ıi]s[ıi]m)\b|"
    r"section\s+" + _FR_ORD + r"\.?(?:\s*\([*\d]+\))?(?:\s*[:.\-–—]\s*\D|\s*$)|"
    r"article\s+[IVXLC]+\.?[—–-]\s*\S|"
    r"Section\s+\d+[A-Za-z]*(?:\(\d+\))?\s*$|"
    r"(الباب|الفصل|القسم|الكتاب|الفرع)(?:\s+\S+|(?:ال|األ|الأ)\S*))",
    re.IGNORECASE,
)
_SENTENCE_END = re.compile(r"[。；;.!?！？：:]\s*$")
_DANGLING_PREV_RE = re.compile(
    r"(?:\b(?:au|aux|du|des|de|dans|sur|sous|par|pour|en|under|of|in|to|from|with|by|and|or|at|on|via)|(?:^|\s)(?:من|في|إلى|على|عن|بمقتضى|و))\s*$|[,،]\s*$",
    re.IGNORECASE,
)
_INLINE_LAW_REF_RE = re.compile(
    r"\b(?:de la pr[ée]sente loi|du pr[ée]sent d[ée]cret|of this Act|of the Act|of these Regulations)\b",
    re.IGNORECASE,
)
_LINK_INTRO_RE = re.compile(
    r"(?:\b(?:at|on|via|from|to|in|or|ou|visit|see|website|portal|url|au|aux|sur|à|sous|"
    r"unter|an|[üu]ber|por|para|mediante|en|presso|tramite|naar|op|przez|na|pod|[üu]zerinden|adresine|"
    r"через|по\s+адресу|на\s+адрес)\s*$|"
    r"(?:عبر|على|إلى)\s*$|"
    r"[:：—–-]\s*$|"
    r"(?:\bonline\s+at|网址为|网站|载于|详见|参见|见|登录|访问|发送至|发至|提交至|报送至|申报至|递交至|寄送至|通过|经由|或|或者|以及|及|至|于|在)\s*$)",
    re.IGNORECASE,
)
_BARE_EMAIL_LINE_RE = re.compile(r"^\s*[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}[.;,。；]?\s*$")
_TRAILING_EXPLANATORY_BILL_RE = re.compile(
    r"\n[ \t]*(?:EXPLANATORY STATEMENT[ \t]*\n[ \t]*This Bill seeks to\b|STATEMENT OF OBJECTS AND REASONS[ \t]*\n)[\s\S]*$"
)

_ARABIC = r"[؀-ۿݐ-ݿﭐ-﷿ﹰ-﻿]"
_ARABIC_PAREN = re.compile(r"[（(]\s*" + _ARABIC + r"(?:" + _ARABIC + r"|[\s\-–—/«»\"'])*[）)]")
_ARABIC_RUN = re.compile(_ARABIC + r"+(?:\s+" + _ARABIC + r"+)*")
_CURRENCY = [(re.compile(r"\s*جني(?:ه|هاً|ها)\s*"), "埃及镑"), (re.compile(r"\s*(?:ليرة|ل\.ل\.?)\s*"), "黎巴嫩镑"), (re.compile(r"\s*(?:دينار|د\.ت\.?)\s*"), "第纳尔"), (re.compile(r"\s*درهم\s*"), "迪拉姆")]
_CJK = re.compile(r"[一-鿿]")
_INDIC_DIGITS = str.maketrans(
    "٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹০১২৩৪৫৬৭৮৯๐๑๒๓๔๕๖๗๘๙٫٬",
    "0123456789012345678901234567890123456789.,",
)
_ABJAD = {"أ": "一", "ا": "一", "ب": "二", "ج": "三", "د": "四", "هـ": "五", "ه": "五", "و": "六", "ز": "七", "ح": "八", "ط": "九", "ي": "十"}
_ABJAD_ITEM = re.compile(r"(^|\n)\s*(هـ|[أابجدهوزحطي])\s*[-–).]\s*")
RETRANSLATE_ARABIC = 12  # 译文里没译的阿拉伯字母超过这么多：删掉会断句，整条重译


def arabic_left(text: str | None) -> int:
    """Arabic letters a Chinese translation left untranslated (digits and the currency word aside)."""
    if not text or not _CJK.search(text):
        return 0
    t = text.translate(_INDIC_DIGITS)
    for pat, _ in _CURRENCY:
        t = pat.sub("", t)
    return len(re.findall(_ARABIC, t))


def _is_heading_line(line: str) -> bool:
    s = line.strip()
    if not s or len(s) > 220 or _INLINE_LAW_REF_RE.search(s):
        return False
    if re.search(r"。\s*$", s):
        return False
    if re.search(r"(?<!\.)[.;；]\s*$", s) and (s[0].islower() or len(s) > 45):
        return False
    return bool(_HEADING.match(s))


def _short_title(line: str) -> bool:
    s = line.strip()
    return (
        bool(s)
        and len(s) <= 210
        and not re.search(r"[。；;.!?！？]\s*$", s)
        and not re.match(
            r"^(?:\d{1,3}(?![/\d])|[（(]\s*(?:\d{1,3}[A-Za-z]?|[a-zA-Z]|[ivxIVX]{1,5}|[一二三四五六七八九十]+)\s*[）)])",
            s,
        )
    )


_BARE_DIVISION_KW = re.compile(
    r"^(?:livro|libro|livre|t[íi]tulo|titre|title|cap[íi]tulo|chapitre|chapter|se[çc][ãa]o|subse[çc][ãa]o|secci[óo]n|section|part|partie)$",
    re.IGNORECASE,
)


def _drop_trailing_heading(lines: list[str]) -> list[str]:
    """The next chapter's heading (and its one- to five-line wrapped title) left at the end of a clause."""
    out = list(lines)
    for _ in range(24):
        end = len(out)
        while end and not out[end - 1].strip():
            end -= 1
        peeled = False
        for title_lines in (5, 4, 3, 2, 1, 0):  # “第八章” + 一至五行折行标题，或只有“第八章 …”一行
            k = end - 1 - title_lines
            if k < 1:
                continue
            head_ok = _is_heading_line(out[k])
            if not head_ok and k + 1 < end and _BARE_DIVISION_KW.match(out[k].strip()):
                head_ok = _is_heading_line(f"{out[k].strip()} {out[k + 1].strip()}")
            if not head_ok:
                continue
            # 若前一行停在介词/冠词/逗号（如 "prévus au\nchapitre II..." 或 "offences under\nPart 3."），绝不是下一章标题
            p = k - 1
            while p >= 0 and not out[p].strip():
                p -= 1
            if p >= 0 and _DANGLING_PREV_RE.search(out[p].strip()):
                continue
            if all(_short_title(x) for x in out[k + 1 : end]):
                out = out[:k]
                peeled = True
                break
        if not peeled:
            # 特判法文 Paragraphe N - Title 被旧译文直译在句末独立一行的“第2款——车辆尺寸与装载”
            if end >= 2:
                last_ln = out[end - 1].strip()
                prev_ln = out[end - 2].strip()
                if (
                    re.search(r"[。；！？]\s*$", prev_ln)
                    and re.match(r"^第\s*\d{1,2}\s*[款段]\s*(?:——|[—–-])\s*[^。；;!?！？]{2,32}$", last_ln)
                ):
                    out = out[: end - 1]
                    continue
            break
    return out


def _drop_contact_block(lines: list[str]) -> list[str]:
    """A letterhead's address / telephone / e-mail lines. A clause that is itself a list of contacts
    (most of its text is contact lines) is content, not a letterhead, and stays."""
    drop: set[int] = set()
    for i, line in enumerate(lines):
        s_ln = line.strip()
        m_contact = _CONTACT.search(s_ln)
        is_letterhead_contact = m_contact is not None and m_contact.start() < 24
        if len(s_ln) <= 120 and not _STATUTORY_CLAUSE_LINE_RE.search(s_ln) and (is_letterhead_contact or _BARE_EMAIL_LINE_RE.match(s_ln)):
            prev_ne = next((lines[p].strip() for p in range(i - 1, -1, -1) if lines[p].strip()), "")
            if is_letterhead_contact:
                if ("@" in s_ln or re.search(r"https?://|www\.", s_ln, re.IGNORECASE)) and prev_ne and _LINK_INTRO_RE.search(prev_ne):
                    continue
            elif _BARE_EMAIL_LINE_RE.match(s_ln):
                if prev_ne and (
                    _LINK_INTRO_RE.search(prev_ne)
                    or (_STATUTORY_CLAUSE_LINE_RE.search(prev_ne) and not re.search(r"[.。!！?？]\s*$", prev_ne))
                ):
                    continue
            drop.add(i)
            j = i - 1
            while j >= 0 and j >= i - 3 and len(lines[j].strip()) <= 60 and (_ADDRESS.search(lines[j]) or j in drop):
                drop.add(j)
                j -= 1
    if not drop:
        return lines
    removed = sum(len(lines[i]) for i in drop)
    if removed > 0.4 * max(1, sum(len(x) for x in lines)):
        return lines
    return [x for i, x in enumerate(lines) if i not in drop]


def _split(text: str) -> list[str]:
    # 抽取文本里“ / ”是换行的代用写法（条文表、引文）；只在真正的换行处切
    return text.split("\n")


_HIJRI = r"(朱马达|主马达|赖比尔|舍尔邦|斋月|穆哈兰|萨法尔|拉贾布|沙瓦勒|都尔喀尔德|都尔黑哲|回历)"
_GAZETTE_DATELINE = re.compile(r"^\s*第\s*\d{3,5}\s*号\s*[—–-]+\s*\d{1,2}\s*" + _HIJRI + r".{0,60}$")
_PAGE_NO_LINE = re.compile(r"^\s*[/／|]\s*\d{1,3}\s*[/／|]\s*$|^\s*[.…·．]{3,}\s*$|^\s*[-–—]\s*\d{1,3}\s*[-–—]\s*$")
_FORM_WATERMARK_INLINE = re.compile(
    r"w(?:\s+w){2}\s*\.\s*c\s+n\s+d\s+p\s*\.\s*m\s+a|Strictement réservé à la CNDP|严格保留给\s*CNDP|CNDP-F\d{3}\s*\d+/\d+|SAMPLE\s+XYZ|第\s*\d+\s*页的第\s*\d+\s*页",
    re.IGNORECASE,
)
_FORM_RESIDUE = re.compile(r"^\s*S\s*\d{1,4}\s*/\s*\d{4}\s*$|^\s*\d{1,3}\s*$", re.IGNORECASE)


# 条文开头的小标题和条号乱序（“同意的撤回的同意 16。——（1）”“本法4的适用。——”“需要取得同意\n13。”）、
# 公报修订标记（“[22/2016]”“1 S 86/2026”）、页眉（“个人数据保护”单独一行）、条文末尾带出的下一章标题
_AMEND_TAG = re.compile(r"[ \t]*\[\s*(?:\d{1,3}\s*/\s*(?:19|20)\d{2}|Act\s+\d+\s+of\s+(?:19|20)\d{2}[^\]]*|S\s*\d{1,4}\s*/\s*(?:19|20)\d{2}[^\]]*|(?:19|20)\d{2}\s*年第\s*\d+\s*号法[^\]]*)\s*\]|[ \t]*(?:\b\d\s+)?\bS\s*\d{1,4}\s*/\s*(?:19|20)\d{2}\b")
_SRC_AMEND_TAG = re.compile(r"[ \t]*\[\s*(?:\d{1,3}\s*/\s*(?:19|20)\d{2}|Act\s+\d+\s+of\s+(?:19|20)\d{2}[^\]]*|S\s*\d{1,4}\s*/\s*(?:19|20)\d{2}[^\]]*)\s*\]|[ \t]*(?:\b\d\s+)?\bS\s*\d{1,4}\s*/\s*(?:19|20)\d{2}\b")
_SRC_LEAD_SECTION = re.compile(
    r"^\s*(?:Section|Sec\.|Subdivision|Paragraphe|Sous-section)\s+\d+\s*[—–\-]+\s*[^\n/]{1,60}[\n/]\s*(?=(?:Article|Art\.)\s+\d+\b)",
    re.IGNORECASE,
)
_AR_GAZETTE_LINE = re.compile(r"^\s*(?:[\d٠-٩]{1,4}\s*)?(?:الوقائع\s*المصرية|الجريدة\s*الرسمية)\s*(?:[—–-]+\s*)?(?:العدد|عدد)[^\n.。]{0,90}$")
_RUNNING_HEAD = re.compile(r"(?m)^[ \t]*个人数据保护(?:（Personal Data Protection）)?[ \t]*$\n?")
_LEAD_NUM = re.compile(r"^(?!第)(?:[^\n。；：（()\d]|（[^）\n]{1,30}）|\([^)\n]{1,30}\)){1,50}?[ \t]*(?:/[ \t]*|\n+)?(\d{1,3}[A-Z]{0,2})(?:[ \t]*[.。][ \t]*[—–-]{1,3}[ \t]*(?=[（(\d]|[一-鿿A-Za-z])|[ \t]*[.。](?!\d)[ \t]*(?=[（(]|[一-鿿A-Za-z]))")
_LEAD_NUM_EMBEDDED = re.compile(r"^(?!第)[^\n。；：（()\d]{0,30}?(\d{1,3}[A-Z]{0,2})[^\n。；：（()\d]{0,14}[.。][ \t]*[—–-]{2,3}[ \t]*")
_LEAD_NUM_ARTICLE = re.compile(r"^(?!第)[^\n。；]{2,60}?第(\d{1,3}[A-Z]{0,2})条[.。]?[ \t]*[—–-]{2,3}[ \t]*")
_LEAD_NUM_SPACED = re.compile(r"^(?!第)[^\n。；：]{2,50}?\s(\d{1,3}[A-Z]{0,2})[ \t]*。[ \t]*[—–-]{2,3}[ \t]*")
_LEAD_SECTION = re.compile(r"^第\s*\d+\s*(?:节\s*[—–-]+|条(?=\s*[—–-]+\s*关于)\s*[—–-]+)\s*[^\n/]{0,30}[\n/]\s*(?=第\s*\d+\s*条)")
_TAIL_HEADING = re.compile(r"(?<=[。；\n])\s*(?:第\s*[一二三四五六七八九十]+\s*[：:][^。；\n]{2,40}|第\s*[IVXLC]+\s*章[^。；\n]{0,40})\s*$")


def structure(text: str) -> str:
    """Page and layout residue inside a clause: amendment tags, running heads, a heading with the
    article number run into it at the start, the next chapter's heading at the end."""
    if not text or not _CJK.search(text[:200]):  # 只处理中文（外文原文不动）
        return text or ""
    out = _AMEND_TAG.sub("", text)
    out = _RUNNING_HEAD.sub("", out)
    out = _LEAD_SECTION.sub("", out)
    m = _LEAD_NUM.match(out) or _LEAD_NUM_EMBEDDED.match(out) or _LEAD_NUM_SPACED.match(out) or _LEAD_NUM_ARTICLE.match(out)
    if m:
        lead_prefix = out[: m.start(1)].strip(" \t\n/—–-。.")
        if re.search(r"[（(]\s*[A-Za-z]", lead_prefix):
            out = "第" + m.group(1) + "条 " + lead_prefix + " " + out[m.end() :]
        else:
            out = "第" + m.group(1) + "条 " + out[m.end() :]
    out = re.sub(r"^(第\s*\d+[A-Z]{0,2}\s*条)[ \t]+[^\n。；：（(]{2,30}。[ \t]*[—–-]{2,3}[ \t]*(?=第|\(|（)", r"\1 ", out)  # “第22条 个人数据的更正。——第1款”：小标题去掉
    out = re.sub(r"^(第\s*\d+[A-Z]{0,2}\s*条)\s*\((\d)\)\s*\(\2\)", r"\1 (\2)", out)
    out = re.sub(r"(\d{1,3}[A-Z]{0,2}[.。]\s*[—–-]{1,3}\s*\(1\))\s*\(1\)", r"\1", out)
    out = _TAIL_HEADING.sub("", out)
    out = _LAYOUT_JUNK.sub("", out)
    out = _STAMP.sub("", out)
    out = _STRAY_CODE.sub(" ", out)
    m_tc = _TAIL_CHAPTER.search(out)
    if m_tc and not _TAIL_CHAPTER_CLAUSE_VERB.search(m_tc.group(0)):
        out = out[: m_tc.start()]
    out = _TAIL_ITEM_HEAD.sub("", out)
    out = re.sub(r"[ \t]+\n", "\n", out).strip()
    return out if len(out) >= 10 else text


# 版面残留：单独一行的“-”“L”“E”、“^”、公报印刷局的印章字样、夹在句中的“ZE 13”这类识别乱码、
# 条文末尾带出的下一章（“第十三章 司法管制”）和下一小节（“第五，行政制裁”）标题
_LAYOUT_JUNK = re.compile(r"(?m)^[ \t]*[-–—L-Z][ \t]*\n|\n[ \t]*[-–—L-Z][ \t]*$|[ \t]*\^[ \t]*")
_STAMP = re.compile(r"公共机构印刷事务埃米尔副本[^。\n]{0,20}。?|埃米尔(印刷|副本)[^。\n]{0,12}")
_STRAY_CODE = re.compile(r"(?<=[一-鿿）)])\s*\bZ[A-Z]\s?\d{1,3}\b\s*")
_TAIL_CHAPTER = re.compile(
    r"(?<=[。；\n\]>〉])\s*(?:(?:第\s*[一二三四五六七八九十百\dIVXLC]+(?:\.\d+)?\s*(?:部分|编|章|节|小节)|\d{1,2}\s*章)"
    r"(?:\s+[^。；！？\n]{1,60})?)+$"
)
_TAIL_CHAPTER_CLAUSE_VERB = re.compile(r"应当|不得|可以|必须|违反|依照|依据|适用于|予以处罚")
_TAIL_ITEM_HEAD = re.compile(r"\n[ \t]*第[一二三四五六七八九十]+[，,][^。；\n]{2,30}。?\s*$")
_GO_SPAM_LINES = re.compile(r"(?m)(?:^[ \t]*Go[ \t]*\n){3,}", re.IGNORECASE)


_MARGIN_UNIT_GUARD = (
    r"(?:(?i:days?|months?|years?|hours?|minutes?|seconds?|weeks?|working|business|calendar|per\s*cent|percent|"
    r"jours?|mois|ans?|ann[ée]es?|heures?|secondes?|semaines?|ouvrables?|"
    r"tagen?|monaten?|jahren?|stunden?|sekunden?|wochen?|werktagen?|prozent|"
    r"d[íi]as?|meses|a[ñn]os?|horas?|segundos?|semanas?|h[áa]biles|[úu]teis|"
    r"giorn[io]|mesi|ann[io]|ore|settiman[ea]|lavorativ[io]|"
    r"dagen|maanden|jaren|uren|weken|werkdagen|"
    r"dni(?:ach)?|miesi[ęe]cy|lat(?:ach)?|godzin\w*|tygodni\w*|roboczych|"
    r"g[üu]n\w*|ay\w*|y[ıi]l\w*|saat\w*|hafta\w*|i[şs]\s*g[üu]n\w*|"
    r"hari|bulan|tahun|jam|minggu|ng[àa]y|th[áa]ng|n[ăa]m|gi[ờo]|tu[ầa]n|"
    r"to|or|and|[àa]|ou|bis|oder|"
    r"дн(?:ей|я|ень|ями|ях)|суток|сутк\w*|месяц\w*|лет|год\w*|час\w*|минут\w*|секунд\w*|недел\w*|рабоч\w*|календарн\w*|процент\w*|рубл\w*|тысяч\w*|миллион\w*|до|или)\b|"
    r"(?:يوم(?:اً|ا)?|أيام|شهر(?:اً|ا)?|أشهر|شهور|سن(?:ة|وات)|عام(?:اً|ا)?|أعوام|ساع(?:ة|ات)|دقيق(?:ة|ات)|دقائق|ثاني(?:ة|ات)|ثوان|"
    r"أسبو(?:ع|عين)|أسابيع|عمل|تقويم\w*|بالمئة|بالمائة|في\s*المئة|في\s*المائة|درهم\w*|دينار\w*|جنيه\w*|ريال\w*|ليرة|ألف|آلاف|مليون|ملايين|إلى|أو)(?![\u0600-\u06ff])|"
    r"年|个月|月|日|天|周|星期|礼拜|小时|时|分钟|分|秒|工作日|自然日|历日|营业日|人|万|千|百|亿|"
    r"元|镑|迪拉姆|第纳尔|新元|里拉|美元|欧元|卢布|日元|日圆|韩元|泰铢|盾|比索|雷亚尔|法郎|瑞郎|克朗|兹罗提|谢克尔|卢比|塔卡|兰特|奈拉|坚戈|索姆|林吉特|"
    r"円|원|บาท|일|개월|월|년|시간|분|초|주|영업일|퍼센트|パーセント|営業日|時間|週間|か月|ヶ月|ヵ月|วัน|เดือน|ปี|ชั่วโมง|นาที|วินาที|สัปดาห์|เปอร์เซ็นต์|"
    r"项|条|款|目|章|节|段|编|步|处|份|部|类|种|个|次|家|名|位|辆|台|套|张|页|米|千米|公里|倍|成|级|档|号|版|分之|至|到|或|及|与|以上|以下|以内|%|％)"
)


_EDITORIAL_FN_INLINE = re.compile(
    r"(?<![A-Za-z0-9])F\d{2,4}(?=[A-Za-z\u4e00-\u9fff“\"‘'(（…，,])"
    r"|(?<![A-Za-z0-9])F\d{2,4}[a-z](?=[A-Z\u4e00-\u9fff“\"‘'(（…，,])"
    r"|(?<![A-Za-z0-9])F[1-9](?=[A-Za-z“\"‘'(（…]|(?!级|类|型|版|赛|键)[\u4e00-\u9fff])"
    r"|(?<![A-Za-z0-9])F\d{1,4}[a-z]?(?=[ \t]+F\d{1,4})"
    r"|(?<![A-Za-z0-9])F\d{2,4}[a-z]?[ \t]+(?=[A-Za-z\u4e00-\u9fff“\"‘'(（…])"
    r"|(?<![A-Za-z0-9])F\d{1,4}[a-z]?(?=[。\.]{2,}|[ \t]*[。.;；，,](?=\s|$))"
    r"|(?<=\bAct\s(?:18|19|20)\d{2})[ \t]+M\d{1,3}(?=[;.,)\s]|$)"
    r"|(?<=\bOrder\s(?:18|19|20)\d{2})[ \t]+M\d{1,3}(?=[;.,)\s]|$)"
    r"|(?<=\bRegulations\s(?:18|19|20)\d{2})[ \t]+M\d{1,3}(?=[;.,)\s]|$)"
    r"|(?<=法案》)[ \t]*M\d{1,3}(?!类|级|型)(?=[\u4e00-\u9fff；;，,。.)）”、\s]|$)"
    r"|(?<=法令》)[ \t]*M\d{1,3}(?!类|级|型)(?=[\u4e00-\u9fff；;，,。.)）”、\s]|$)"
    r"|(?<=条例》)[ \t]*M\d{1,3}(?!类|级|型)(?=[\u4e00-\u9fff；;，,。.)）”、\s]|$)"
    r"|(?<=法》)[ \t]*M\d{1,3}(?!类|级|型)(?=[\u4e00-\u9fff；;，,。.)）”、\s]|$)"
)


def clean_text(text: str | None) -> str:
    """Any clause text (original or translation)."""
    if not text:
        return text or ""
    text = re.sub(r"[\ufffe\uE000-\uF8FF]", "", text)
    text = _EDITORIAL_FN_INLINE.sub("", text)
    text = re.sub(r"(?<=[:：])\s*¾", "—", text)
    text = re.sub(r"(?i)\bCNDP-F\d{3}[ \t]*\n[ \t]*\d{1,3}/\d{1,3}\b", "", text)
    text = _FORM_WATERMARK_INLINE.sub("", text)
    text = _SRC_AMEND_TAG.sub("", text)
    text = _SRC_LEAD_SECTION.sub("", text)
    margin_mults = set(re.findall(r"(?m)^[ \t]*(5|10|15|20|25|30|35|40|45|50)[ \t]+", text))
    # 若文本行首同时出现非 5 倍数的连续两位数页码（如目录中的 27、31、32），则 30/35 是目录页码而非公报 5 倍边注行号
    has_non_mult5_page_nums = len(set(re.findall(r"(?m)^[ \t]*([1-4][1-46-9])[ \t]+(?=[A-Za-z\u4e00-\u9fff第])", text))) >= 2
    if len(margin_mults) >= 2 and not has_non_mult5_page_nums:
        text = re.sub(
            rf"(?m)^[ \t]*(?:5|10|15|20|25|30|35|40|45|50)[ \t]+(?=(?!{_MARGIN_UNIT_GUARD})"
            r"[\u4e00-\u9fffA-Za-zÀ-žА-Яа-яЁё\u0600-\u06ff\u3040-\u30ff\uac00-\ud7af\u0e00-\u0e7f（(第“\"«「『])",
            "",
            text,
        )
    text = "\n".join(ln for ln in text.split("\n") if not (_GAZETTE_DATELINE.match(ln) or _AR_GAZETTE_LINE.match(ln) or _PAGE_NO_LINE.match(ln) or _FORM_RESIDUE.match(ln)))
    # 折叠纵排目录点线（如英文 `. . . .` 译后变成每行一个 `.` 连续数十行）以保双边行结构对称
    text = re.sub(r"(?:\n[ \t]*[.。·][ \t]*){4,}", " ", text)
    text = _GO_SPAM_LINES.sub("", text)
    out = _NAV_TOKENS.sub("", text)
    out = re.sub(r"(?m)(?<=\S)[ \t]+\.\.\.[ \t]*$", "", out)
    out = re.sub(
        r"(?m)^[ \t]*Chapter\s+\d+:\s+Australian\s+Privacy\s+Principle\s+\d+\s+[—–-][^\n]+\n[ \t]*Version\s+\d+\.\d+,\s+[A-Za-z]+\s+\d{4}[ \t]*$\n?",
        "",
        out,
    )
    out = _TRAILING_EXPLANATORY_BILL_RE.sub("", out)
    out = re.sub(r"([；;，,])\s*\1", r"\1", out)  # 去掉页脚后留下的重复标点
    out = re.sub(r"(电话|固定电话|座机|手机|传真|电子邮件|T[ée]l\.?|Telefon|Faks|Telp\.?|Telepon|Fax|Phone|Land\s*Line|Mobile|Cell(?:ular)?)\s*[:：]\s*[+()\d][\d\s()+/\-–]{5,}[；;，,]?\s*", "", out, flags=re.IGNORECASE)
    raw_lines = _split(out)
    lines: list[str] = []
    for ln in raw_lines:
        if _NAV_LINE.match(ln):
            continue
        if _LINK_LINE.match(ln):
            prev_nonempty = next((x.strip() for x in reversed(lines) if x.strip()), "")
            is_url_only = bool(re.match(r"^\s*(?:https?://\S+|www\.\S+)\s*$", ln, re.IGNORECASE))
            if is_url_only and (
                _LINK_INTRO_RE.search(prev_nonempty) or re.search(r"[.;；。]\s*$", ln)
            ):
                lines.append(ln)
            continue
        lines.append(ln)
    lines = _drop_contact_block(lines)
    lines = _drop_trailing_heading(lines)
    cleaned = "\n".join(lines).strip("\n")
    return cleaned if len(cleaned.strip()) >= 10 else text


def clean_translation(text: str | None) -> str:
    """A Chinese translation: the rules above, plus gazette segments inside sentences and Arabic
    fragments the translation left behind."""
    if not text:
        return text or ""
    out = clean_text(text)
    gone = _GAZETTE_SEGMENT.sub("<GZ>", out)
    gone = _GAZETTE_SEGMENT2.sub("<GZ>", gone)
    if gone != out:  # 删掉页眉的地方：两边的空格并成一个，重复的句号只留一个
        gone = re.sub(r"[ \t]*<GZ>[ \t]*", " ", gone)
        gone = re.sub(r"([。；，])[ \t]*\1", r"\1", gone)
        gone = re.sub(r"(?<=[。；，]) (?=\S)", "", gone)
        out = re.sub(r" {2,}", " ", gone)
    out = "\n".join(ln for ln in out.split("\n") if not _GAZETTE_LINE.match(ln))
    # 译文开头残留的外文条号行（“Article 28”“Art. 5 :”）：条号已在前面写了
    out = re.sub(r"^\s*(Article|Art\.?|Section)\s*\d+[A-Za-z]*\s*[:：.]?\s*(\n|[/／]\s*)", "", out)
    # 列举项编号：第 9 项之后紧跟的“1 ”其实是“10 ”（识别时丢了 0）；只改紧跟 9 号项、后面接中文的“1 ”
    out = re.sub(r"(?<=\n)(9[ 、.]\s*[^\n]{4,300}[；;。]\s*\n)1(?=\s+[一-鿿])", lambda m: m.group(1) + "10", out)
    # 新加坡等法典修订版标注“2020 Ed.”若被误译为“第2020条 Ed.”，还原为“2020年修订版”
    out = re.sub(r"第\s*((?:19|20)\d{2})\s*条\s*(?:Rev\.?\s*)?Ed\.?", r"\1年修订版", out, flags=re.IGNORECASE)
    # 译文里没译的英文介词“of”夹在两个中文词之间（“类别 of 日志”“第48J条of修订”）：就是“的”
    out = re.sub(r"(?<=[一-鿿）)》\]\d])\s*(?<![A-Za-z])of(?![A-Za-z])\s*(?=[一-鿿《（(第])", "的", out)
    # 阿拉伯文法律引用“第 173 号、2023 年”译成了“173 年第 2023 号”：年份和编号颠倒的换回来
    out = re.sub(r"(?<![0-9])([0-9]{1,3})\s*年第\s*((?:19|20)[0-9]{2})\s*号", r"\2年第\1号", out)
    # 欧洲日-月-年语序误排为“30年6月2003日”（不可能存在 2003 日）或德文序数点残留“2014年2月26.日”：确定性归正为“YYYY年M月D日”
    out = re.sub(
        r"(?<![0-9])(0?[1-9]|[12][0-9]|3[01])\s*年\s*(1[0-2]|0?[1-9])\s*月\s*((?:18|19|20)[0-9]{2})\s*日",
        lambda m: f"{int(m.group(3))}年{int(m.group(2))}月{int(m.group(1))}日",
        out,
    )
    out = re.sub(
        r"((?:18|19|20)[0-9]{2})\s*年\s*(1[0-2]|0?[1-9])\s*月\s*([12]?[0-9]|3[01])\.\s*日",
        lambda m: f"{int(m.group(1))}年{int(m.group(2))}月{int(m.group(3))}日",
        out,
    )
    # 俄/波/意语日期后缀 r./г. 残留导致的“2018年12月11日日”“2020年11月18日年《法》”确定性去重
    out = re.sub(
        r"((?:18|19|20)[0-9]{2}年(?:1[0-2]|0?[1-9])月(?:[12]?[0-9]|3[01])日)[ \t]*日",
        r"\1",
        out,
    )
    out = re.sub(
        r"((?:18|19|20)[0-9]{2}年(?:1[0-2]|0?[1-9])月(?:[12]?[0-9]|3[01])日)年(?![度龄检限])",
        r"\1",
        out,
    )
    if _CJK.search(out):
        # 阿拉伯-印度数字、波斯数字、孟加拉数字与泰文数字在中文译文中统一转为标准阿拉伯数字 0-9
        out = out.translate(_INDIC_DIGITS)
        # 英国等废止条款的连续句点/省略号折行收拢为标准中文省略号
        out = re.sub(r"[。]{6,}|[…]{4,}|(?:\.[ \t]*){8,}", "……", out)
    if _CJK.search(out) and re.search(_ARABIC, out):
        out = re.sub(r"٪\s*(\d+(?:,\d{3})*(?:\.\d+)?)", r"\1%", out)
        out = out.replace("٪", "%")
        # 条目序号“أ- ب- ج-”换成“（一）（二）（三）”，不能删
        out = _ABJAD_ITEM.sub(lambda m: m.group(1) + "（" + _ABJAD[m.group(2)] + "）", out)
        # 括号内纯阿拉伯文（如机构阿文原名括注）不管长短一律删掉，不会断句
        out = _ARABIC_PAREN.sub("", out)
        if arabic_left(out) <= RETRANSLATE_ARABIC:  # 多的整条重译（清洗脚本标记），这里不删，免得断句
            for pat, zh in _CURRENCY:
                out = pat.sub(zh, out)
            out = _ARABIC_RUN.sub("", out)
        out = re.sub(r"(?<=[一-鿿，。；：、]) +(?=\S)|(?<=\S) +(?=[，。；：、）])", "", out)
    out = structure(out.strip())
    out = re.sub(
        r"(?:\n|\s)*[（(]?(?:原文仅含[^。\n]{0,40}无可翻译[^。\n]*[。.]?)[)）]?\s*$",
        "",
        out,
    ).strip()
    fallback = text.translate(_INDIC_DIGITS) if _CJK.search(text) else text
    return out if len(out) >= 10 else fallback


def what_changed(before: str, after: str) -> list[str]:
    kinds = []
    if _NAV_TOKENS.search(before) or any(_NAV_LINE.match(x) for x in before.split("\n")):
        kinds.append("网页导航")
    if any(_LINK_LINE.match(x) for x in before.split("\n")):
        kinds.append("下载链接")
    if _GAZETTE_SEGMENT.search(before) or _GAZETTE_SEGMENT2.search(before) or any(_GAZETTE_LINE.match(x) for x in before.split("\n")):
        kinds.append("公报页眉")
    if any(_CONTACT.search(x) for x in before.split("\n") if len(x.strip()) <= 120):
        kinds.append("地址电话")
    if _CJK.search(before) and re.search(_ARABIC, before) and not re.search(_ARABIC, after):
        kinds.append("阿拉伯文残片")
    lines = before.rstrip("\n").split("\n")
    if _drop_trailing_heading(lines) != lines:
        kinds.append("下一章标题")
    return kinds if before != after else []
