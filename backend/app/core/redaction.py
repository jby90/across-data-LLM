# ruff: noqa: E501
"""Reversible in-memory redaction. Mappings never belong in logs or audit rows."""

import ipaddress
import re
import secrets
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass


@dataclass(frozen=True)
class EgressContext:
    org_id: object = None
    aliases: tuple[str, ...] = ()
    session_factory: object = None
    has_org_context: bool = False
    builtin_automotive_pack: bool = True
    custom_llm_base_url: str | None = None
    custom_llm_model: str | None = None
    custom_llm_api_key: str | None = None


_EMPTY_CONTEXT = EgressContext()
egress_context = ContextVar("llm_egress", default=_EMPTY_CONTEXT)

# 系统直接提供的《汽车行业数据出站默认保护词库与规则包》（1202 会议明确要求：开箱即用，无需企业从零手配）
AUTOMOTIVE_DEFAULT_SENSITIVE_TERMS: tuple[str, ...] = (
    "激光雷达原始点云",
    "高精度测绘母库",
    "车端根密钥",
    "OTA升级签名私钥",
    "未公开测试场坐标",
    "实车路测原始视频流",
    "驾驶员声纹原始样本",
    "舱内人脸特征向量",
)

AUTOMOTIVE_REDACTION_PRESET_PACKS: list[dict[str, object]] = [
    {
        "code": "mandatory_pii_vehicle",
        "title": "个人身份与车辆唯一标识（系统强制内置）",
        "mode": "always_on",
        "items": [
            "17位车辆识别代号（VIN）",
            "中国机动车号牌",
            "身份证与护照证件号",
            "境内外手机与固话号码",
            "电子邮箱地址",
            "银行账户与卡号",
            "网络通信地址（IPv4 / IPv6）",
            "本企业工商全称与简称",
        ],
    },
    {
        "code": "automotive_geo_credential",
        "title": "汽车测绘地理与车云通信凭证（系统默认提供并开启）",
        "mode": "default_on",
        "items": [
            "高精度经纬度测绘坐标对（小数点后5位及以上）",
            "车云通信访问密钥与令牌标识",
            *AUTOMOTIVE_DEFAULT_SENSITIVE_TERMS,
        ],
    },
    {
        "code": "enterprise_rd_templates",
        "title": "车企研发代号与商业秘密推荐模板（可一键载入后按需改名）",
        "mode": "template",
        "items": [
            "QH-*",
            "PRJ-*",
            "内部未上市车型研发代号",
            "智驾封闭测试场桩号",
            "定点供应商保密协议编号",
            "底盘电控标定核心参数表",
            "电池热失控预警阈值参数",
            "自动驾驶影子模式触发批次",
        ],
    },
]

REDACTION_USAGE_GUIDE: list[dict[str, str]] = [
    {
        "rule": "固定专有名词精确匹配",
        "syntax": "每行填写一个完整名称或代号（如：鲲鹏智驾平台）",
        "example_in": "本次路测依托鲲鹏智驾平台采集数据",
        "example_out": "本次路测依托【已脱敏·敏感词#1】采集数据（返回后自动还原）",
    },
    {
        "rule": "前缀 + 星号（*）通配屏蔽",
        "syntax": "针对“固定前缀 + 随机编号”类无规律代号，使用星号 * 代替可变尾部（如：QH-*、PRJ-2026-*）",
        "example_in": "测试车 QH-S9-008 与项目编号 PRJ-2026-AD12 参与出海联调",
        "example_out": "测试车 【已脱敏·敏感词#1】 与项目编号 【已脱敏·敏感词#2】 参与出海联调",
    },
    {
        "rule": "后缀 / 双向星号通配屏蔽",
        "syntax": "支持“*后缀”或“前缀*后缀”（如：*-绝密、标定*参数表），星号自动停在空格或标点前，不会误删整句话",
        "example_in": "附件含底盘控制-绝密及标定V3参数表",
        "example_out": "附件含【已脱敏·敏感词#1】及【已脱敏·敏感词#2】",
    },
    {
        "rule": "系统默认强制保护项",
        "syntax": "无需手工填写，自动识别 17 位车架号、车牌号、身份证号、手机号、邮箱、银行卡号及高精度经纬度坐标",
        "example_in": "联系人 zhang@demo.cn，手机 13812345678，车架号 LSVAA4182N2123456",
        "example_out": "联系人 【已脱敏·电子邮箱#1】，手机 【已脱敏·联系电话#1】，车架号 【已脱敏·车辆识别代号#1】",
    },
]

REDACTION_DEMO_SAMPLE = (
    "启航新能源项目 PRJ-2026-AD08 拟将测试车 QH-S9-008（车架号 LSVAA4182N2123456，"
    "高精度定位 31.230416, 121.473701）采集的数据发送至境外，联系人 zhang@qihang-auto.cn，"
    "电话 13812345678，涉及底盘标定-绝密及激光雷达原始点云。"
)

_WILDCARD_BODY = r"[^\s，。；！？、：（）()【】《》“”\"'<>,;!?]{1,32}"


def normalize_redaction_term(raw: str) -> str:
    """Normalize full-width asterisk and collapse repeated wildcards."""
    clean = (raw or "").strip().replace("＊", "*")
    return re.sub(r"\*{2,}", "*", clean)


def compile_alias_regex(aliases: list[str] | tuple[str, ...]) -> re.Pattern | None:
    """Compile exact aliases and bounded wildcard rules (`QH-*`, `*-绝密`) into one safe regex.

    Exact literals precede wildcard rules; every `*` expands to a bounded non-punctuation token
    (1–32 chars) so a rule can never swallow an entire sentence or trigger catastrophic backtracking.
    """
    exact: list[str] = []
    wild: list[str] = []
    seen: set[str] = set()
    for raw in aliases:
        term = normalize_redaction_term(str(raw or ""))
        if not term or term in seen:
            continue
        seen.add(term)
        if "*" in term:
            non_star = term.replace("*", "").strip()
            if len(non_star) < 2:
                continue
            parts = [re.escape(seg) for seg in term.split("*")]
            wild.append(_WILDCARD_BODY.join(parts))
        else:
            exact.append(re.escape(term))
    exact.sort(key=len, reverse=True)
    wild.sort(key=len, reverse=True)
    combined = exact + wild
    if not combined:
        return None
    return re.compile("|".join(combined), re.I)


@contextmanager
def llm_scope(
    *,
    org_id=None,
    aliases=(),
    session_factory=None,
    has_org_context: bool = False,
    builtin_automotive_pack: bool = True,
    custom_llm_base_url: str | None = None,
    custom_llm_model: str | None = None,
    custom_llm_api_key: str | None = None,
):
    token = egress_context.set(
        EgressContext(
            org_id=org_id,
            aliases=tuple(aliases),
            session_factory=session_factory,
            has_org_context=has_org_context or (org_id is not None),
            builtin_automotive_pack=builtin_automotive_pack,
            custom_llm_base_url=custom_llm_base_url,
            custom_llm_model=custom_llm_model,
            custom_llm_api_key=custom_llm_api_key,
        )
    )
    try:
        yield
    finally:
        egress_context.reset(token)


def org_redaction_aliases(org=None) -> tuple[str, ...]:
    if org is None:
        return ()
    from app.iam.service import strip_trial_org_suffix

    raw_name = (getattr(org, "name", "") or "").strip()
    base_name = strip_trial_org_suffix(raw_name)
    items: list[str] = []
    if raw_name:
        items.append(raw_name)
    if base_name and len(base_name) >= 2 and base_name not in items:
        items.append(base_name)
    if bool(getattr(org, "builtin_redaction_enabled", True)):
        for preset_term in AUTOMOTIVE_DEFAULT_SENSITIVE_TERMS:
            if preset_term not in items:
                items.append(preset_term)
    for term in getattr(org, "llm_redaction_terms", None) or []:
        t = str(term or "").strip()
        if t and t not in items:
            items.append(t)
    return tuple(sorted(items, key=len, reverse=True))


def org_custom_llm_endpoint(org=None) -> tuple[str | None, str | None, str | None]:
    """Return ``(base_url, model, plain_api_key)`` if the organization has enabled its own custom API."""
    if org is None or not bool(getattr(org, "custom_llm_enabled", False)):
        return None, None, None
    base_url = (getattr(org, "custom_llm_base_url", None) or "").strip()
    model = (getattr(org, "custom_llm_model", None) or "").strip()
    enc = getattr(org, "custom_llm_api_key_enc", None)
    if not base_url or not model or not enc:
        return None, None, None
    from app.core.org_llm_crypto import decrypt_api_key

    plain = decrypt_api_key(enc)
    if not plain:
        return None, None, None
    return base_url, model, plain


def bind_egress(session, org=None):
    from sqlalchemy.ext.asyncio import async_sessionmaker

    c_url, c_model, c_key = org_custom_llm_endpoint(org)
    builtin_on = True if org is None else bool(getattr(org, "builtin_redaction_enabled", True))
    egress_context.set(
        EgressContext(
            org_id=org.id if org else None,
            aliases=org_redaction_aliases(org),
            session_factory=async_sessionmaker(session.bind, expire_on_commit=False),
            has_org_context=(org is not None),
            builtin_automotive_pack=builtin_on,
            custom_llm_base_url=c_url,
            custom_llm_model=c_model,
            custom_llm_api_key=c_key,
        )
    )


class Redactor:
    def __init__(self, aliases=(), *, prefix=None):
        self.prefix = prefix or ("__CYSH_SECRET_" + secrets.token_hex(8).upper() + "_")
        self.mapping = {}
        self.counts = Counter()
        self.aliases = sorted(set(a.strip() for a in aliases if a.strip()), key=len, reverse=True)
        self.patterns = [
            ("EMAIL", re.compile(r"(?<![\w.+-])[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}(?![\w-])")),
            ("ID", re.compile(r"(?<!\d)\d{17}[\dXx](?!\w)|(?<!\w)[STFGM]\d{7}[A-Z](?!\w)")),
            (
                "VIN",
                re.compile(
                    r"(?<![A-Za-z0-9_])(?:"
                    r"(?=[A-HJ-NPR-Z0-9]{17}(?![A-Za-z0-9_]))(?=[A-HJ-NPR-Z0-9]*[A-HJ-NPR-Z])(?=[A-HJ-NPR-Z0-9]*\d)[A-HJ-NPR-Z0-9]{17}"
                    r"|(?=[A-Z0-9]{17}(?![A-Za-z0-9_]))(?=(?:[A-Z0-9]*\d){4})[A-Z]{2,6}[A-Z0-9]{11,15}"
                    r")"
                ),
            ),
            (
                "PLATE",
                re.compile(
                    r"[京津沪渝冀豫云辽黑湘皖鲁新苏浙赣鄂桂甘晋蒙陕吉闽贵粤青藏川宁琼]"
                    r"[A-Z][A-Z0-9]{5,6}(?![A-Z0-9])"
                ),
            ),
            (
                "BANK",
                # 银行卡号：连续 16–19 位，或 4 位一组的 4–5 组。不能用“任意数字夹空格或连字符”，
                # 否则表格里的年份区间、条号串（如 1986-1988 1986-1988）会被当成卡号
                re.compile(r"(?<![\d.-])(?:\d{16,19}|\d{4}(?:[ -]\d{4}){3,4})(?![\d.-])"),
            ),
            (
                "PHONE",
                re.compile(
                    r"(?<!\w)(?:\+?86[ -]?)?1[3-9](?:[ -]?\d){9}(?!\w)|"
                    r"(?<!\w)\+\d{1,3}[ -]?(?:\d[ -]?){5,13}\d(?!\w)|"
                    r"(?<!\w)\d{4}[ -]\d{4}(?!\w)"
                ),
            ),
            (
                "IP",
                re.compile(
                    r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])|"
                    r"(?<![\w:])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?![\w:])"
                ),
            ),
            (
                "COORD",
                # 高精度测绘经纬度对（小数点后 >= 5 位，如 31.230416, 121.473701），不误伤普通法条编号
                re.compile(r"(?<![\d.])-?\d{1,2}\.\d{5,9}\s*[,，]\s*-?\d{1,3}\.\d{5,9}(?![\d.])"),
            ),
            (
                "CREDENTIAL",
                re.compile(r"(?<![A-Za-z0-9_-])(?:sk-[A-Za-z0-9_-]{16,}|AKIA[0-9A-Z]{16})(?![A-Za-z0-9_-])"),
            ),
        ]

    def token(self, value, kind):
        existing = next((k for k, v in self.mapping.items() if v == value), None)
        self.counts[kind] += 1
        if existing:
            return existing
        # Alphabetic suffixes avoid numeric-protection transforms in translation.
        n, suffix = len(self.mapping), ""
        while True:
            n, r = divmod(n, 26)
            suffix = chr(65 + r) + suffix
            if not n:
                break
        marker = self.prefix + suffix + "__"
        self.mapping[marker] = value
        return marker

    def redact(self, text):
        # A single substitution over the original avoids re-matching placeholders.
        alias_re = compile_alias_regex(self.aliases)
        rules = [("ORG", alias_re)] if alias_re is not None else []
        rules += self.patterns
        spans = []
        for priority, (kind, pattern) in enumerate(rules):
            for m in pattern.finditer(text):
                if kind == "IP":
                    try:
                        ipaddress.ip_address(m.group())
                    except ValueError:
                        continue
                    # 条号如 5.1.2.2 的写法与 IPv4 相同；各段都很小的是条号，不是地址
                    parts = m.group().split(".")
                    if len(parts) == 4 and all(p.isdigit() and int(p) <= 20 for p in parts):
                        continue
                if kind == "PHONE" and re.fullmatch(r"(?:19|20)\d{2}[ -](?:19|20)\d{2}", m.group()):
                    continue  # 年份区间（1986-1988），不是 8 位电话号码
                spans.append((m.start(), priority, -len(m.group()), m.end(), kind, m.group()))
        end, parts = 0, []
        for start, _, _, stop, kind, value in sorted(spans):
            if start < end:
                continue
            parts.extend((text[end:start], self.token(value, kind)))
            end = stop
        return "".join(parts) + text[end:]

    def restore(self, value):
        if isinstance(value, str):
            for marker, original in self.mapping.items():
                value = value.replace(marker, original)
            own_core = self.prefix.strip("_")
            if (
                self.prefix in value
                or (own_core and re.search(re.escape(own_core), value, re.I))
                or (self.mapping and re.search(r"CYSH_SECRET", value, re.I))
            ):
                raise ValueError("模型返回的隐私占位符损坏，禁止作为原文使用")
            return value
        if isinstance(value, list):
            return [self.restore(v) for v in value]
        if isinstance(value, dict):
            return {(self.restore(k) if isinstance(k, str) else k): self.restore(v) for k, v in value.items()}
        return value

    def tree(self, value):
        if isinstance(value, str):
            return self.redact(value)
        if isinstance(value, list):
            return [self.tree(v) for v in value]
        if isinstance(value, dict):
            return {(self.redact(k) if isinstance(k, str) else k): self.tree(v) for k, v in value.items()}
        return value


def redact(text, aliases=()):
    r = Redactor(aliases)
    return r.redact(text), r.mapping


KIND_LABELS_ZH = {
    "ORG": "企业主体与自定义敏感词",
    "EMAIL": "电子邮箱",
    "ID": "身份证件号",
    "VIN": "车辆识别代号",
    "PLATE": "车牌号",
    "BANK": "银行账户号",
    "PHONE": "联系电话",
    "IP": "网络地址",
    "COORD": "高精度测绘坐标",
    "CREDENTIAL": "通信访问密钥标识",
}


def preview_redaction(text: str, aliases: tuple[str, ...] = ()) -> dict:
    """Run real in-memory redaction + local restoration roundtrip and return a clean Chinese
    display preview (zero internal placeholder tokens, zero external requests)."""
    if not text or not text.strip():
        return {
            "redacted_preview": "",
            "restored_verified": True,
            "total": 0,
            "by_kind": {},
            "labels": [],
        }
    r = Redactor(aliases)
    redacted = r.redact(text)
    restored_ok = r.restore(redacted) == text

    # Map internal markers back to readable Chinese preview tags for UI inspection
    kind_seq: Counter[str] = Counter()
    marker_kind: dict[str, str] = {}
    alias_re = compile_alias_regex(r.aliases)
    rules = [("ORG", alias_re)] if alias_re is not None else []
    rules += r.patterns
    # Reconstruct kind per distinct matched original value deterministically
    val_to_kind: dict[str, str] = {}
    for _priority, (kind, pat) in enumerate(rules):
        for m in pat.finditer(text):
            val = m.group()
            if val not in val_to_kind:
                val_to_kind[val] = kind
    display_text = redacted
    for marker, orig_val in r.mapping.items():
        k = val_to_kind.get(orig_val, "ORG")
        marker_kind[marker] = k
        kind_seq[k] += 1
        tag_label = "自定义敏感词" if k == "ORG" else KIND_LABELS_ZH.get(k, "敏感信息")
        display_text = display_text.replace(marker, f"【已脱敏·{tag_label}#{kind_seq[k]}】")

    by_kind = {k: int(v) for k, v in r.counts.items() if v}
    labels = [f"{KIND_LABELS_ZH.get(k, k)} {v} 处" for k, v in by_kind.items()]
    return {
        "redacted_preview": display_text,
        "restored_verified": restored_ok,
        "total": int(sum(by_kind.values())),
        "by_kind": by_kind,
        "labels": labels,
    }


def summarize_redaction(text: str, aliases: tuple[str, ...] = ()) -> dict:
    """In-memory count-only summary of outbound LLM redaction; never returns plaintext mappings."""
    clean_aliases = {a.strip() for a in aliases if a and a.strip()}
    if not text or not text.strip():
        return {"total": 0, "by_kind": {}, "labels": [], "custom_terms_configured": len(clean_aliases)}
    r = Redactor(aliases)
    r.redact(text)
    by_kind = {k: int(v) for k, v in r.counts.items() if v}
    labels = [f"{KIND_LABELS_ZH.get(k, k)} {v} 处" for k, v in by_kind.items()]
    return {
        "total": int(sum(by_kind.values())),
        "by_kind": by_kind,
        "labels": labels,
        "custom_terms_configured": len(clean_aliases),
    }

