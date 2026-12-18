# ruff: noqa: E501
"""新国与缺口部委来源智能发现、联网探活试采预览与四大板块覆盖矩阵。

严格遵循三段式合规闭环：
1. 仅在管理员手动点击时按需触发，绝不接入后台定时巡检；
2. 模型建议的候选门户必须经过公共地址安全校验、非官方域名拦截与 PoliteFetcher 实测探活；
3. 抓取规则须在真实下载页面上完成不入库试采预览，且须经管理员复核来源条款后方能写入正式站点库。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse, urlsplit, urlunsplit

import httpx
from bs4 import BeautifulSoup
from fastapi import HTTPException, Request, status
from sqlalchemy import and_, not_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.analysis.llm import LlmUnavailableError, call_llm_json
from app.audit.service import set_detail
from app.core.config import get_settings
from app.core.jargon import scrub_engineering_jargon
from app.iam.deps import Principal
from app.ingestion.discovery import Candidate, extension_of, extract_links, normalise_url
from app.ingestion.fetcher import BlockedError, FetchError, PoliteFetcher, validate_public_http_url
from app.ingestion.models import NOT_CITABLE_STATUSES, Document, DocumentVersion
from app.ingestion.safety import document_available
from app.knowledge.countries import COUNTRY_NAMES as PILOT_COUNTRY_NAMES
from app.knowledge.countries import DEFAULT_ORIG_NAMES, resolve_country_code
from app.sources.attention import MANUAL_CHECK_INTERVAL_DAYS
from app.sources.models import SourceSite, Strategy, TermsStatus
from app.sources.schemas import (
    CountryCoverageRow,
    CoverageMatrixOut,
    DomainCoverageCell,
    ExpectedLawItem,
    PreviewLinkOut,
    ProbePreviewOut,
    RegulatoryDomain,
    SiteConfig,
    SmartApplyOut,
    SmartApplyRequest,
    SmartApplySkipped,
    SmartDiscoverOut,
    SmartSourceCandidate,
)

log = logging.getLogger(__name__)

FOUR_DOMAINS: tuple[tuple[RegulatoryDomain, str], ...] = (
    ("personal_data", "个人数据保护与跨境传输"),
    ("cybersecurity", "网络安全与关键信息基础设施"),
    ("telecom", "车联网通信与无线电设备"),
    ("vehicle", "车辆准入、自动驾驶与道路交通"),
)
DOMAIN_LABELS: dict[RegulatoryDomain, str] = dict(FOUR_DOMAINS)
VALID_DOMAINS: frozenset[str] = frozenset(DOMAIN_LABELS)
VALID_DOC_TYPES: frozenset[str] = frozenset({"LAW", "REGULATION", "GUIDANCE", "STANDARD", "FORM", "OTHER"})
_LANG_RE = re.compile(r"^[a-z]{2,3}(-[A-Za-z]{2,4})?$")

MAX_CANDIDATES_PER_DISCOVER = 8
MAX_PREVIEW_LINKS = 8
PROBE_MAX_BYTES = 2 * 1024 * 1024
PROBE_TIMEOUT_SECONDS = 12.0

_NON_OFFICIAL_HOST_SUFFIXES: tuple[str, ...] = (
    "wikipedia.org",
    "wikimedia.org",
    "wikidata.org",
    "dlapiperdataprotection.com",
    "dlapiper.com",
    "dataguidance.com",
    "onetrust.com",
    "lexology.com",
    "mondaq.com",
    "iclg.com",
    "linklaters.com",
    "bakermckenzie.com",
    "cliffordchance.com",
    "allenovery.com",
    "aoshearman.com",
    "whitecase.com",
    "dentons.com",
    "hoganlovells.com",
    "freshfields.com",
    "chambers.com",
    "thomsonreuters.com",
    "westlaw.com",
    "lexisnexis.com",
    "iapp.org",
    "gdprhub.eu",
    "medium.com",
    "github.com",
    "gitlab.com",
    "linkedin.com",
    "facebook.com",
    "twitter.com",
    "x.com",
    "youtube.com",
    "reddit.com",
    "scribd.com",
    "slideshare.net",
    "academia.edu",
    "researchgate.net",
    "baidu.com",
    "zhihu.com",
    "csdn.net",
    "jianshu.com",
    "sohu.com",
    "sina.com.cn",
    "163.com",
    "qq.com",
)

_WAF_HINTS: tuple[str, ...] = (
    "cf-browser-verification",
    "just a moment...",
    "attention required! | cloudflare",
    "verify you are human",
    "checking your browser",
    "access denied",
    "request rejected",
    "incapsula incident",
    "akamai ghost",
    "g-recaptcha",
    "hcaptcha",
    "turnstile",
)

_DOMAIN_PUBLISHER_HINTS: dict[RegulatoryDomain, tuple[str, ...]] = {
    "personal_data": (
        "隐私",
        "个人数据",
        "个人信息",
        "数据保护",
        "网信办",
        "privacy",
        "data protection",
        "personal data",
        "pdpc",
        "pdpa",
        "cndp",
        "cnil",
        "inpdp",
        "ico.org",
        "edpb",
        "bfdi",
        "garante",
        "aepd",
        "autoriteitpersoonsgegevens",
        "uodo",
        "imy.se",
        "pipc",
        "ppc.go.jp",
        "oaic",
        "anpd",
        "sdaia",
        "dpa",
        "priv",
    ),
    "cybersecurity": (
        "网络",
        "网安",
        "安全",
        "加密",
        "密码",
        "信息安全",
        "cyber",
        "csa.gov",
        "nca.gov",
        "bsi.bund",
        "anssi",
        "ncsc",
        "enisa",
        "cert",
        "cisa",
        "infosec",
        "security",
        "dgssi",
        "ansi.tn",
    ),
    "telecom": (
        "通信",
        "电信",
        "无线电",
        "频谱",
        "信息通信",
        "工信部",
        "工业和信息化",
        "telecom",
        "telekom",
        "telecomm",
        "spectrum",
        "radio",
        "imda",
        "anrt",
        "ntra",
        "tra.gov",
        "intt",
        "citra",
        "cst.gov",
        "nbtc",
        "mcmc",
        "acma",
        "ofcom",
        "fcc.gov",
        "bnetza",
        "arcep",
        "btk.gov",
        "tdra",
        "cra.gov",
        "anatel",
        "mic.go.jp",
        "msit.go.kr",
        "kominfo",
        "komdigi",
        "icasa",
        "ncc.gov",
        "pta.gov",
        "btrc",
        "moc.gov",
    ),
    "vehicle": (
        "交通",
        "道路",
        "车辆",
        "汽车",
        "机动车",
        "自动驾驶",
        "型式认证",
        "运政",
        "transport",
        "traffic",
        "road",
        "motor",
        "vehicle",
        "automotive",
        "mobility",
        "lta.gov",
        "narsa",
        "attt",
        "kba.de",
        "bmdv",
        "dlt.go.th",
        "saso",
        "tga.gov",
        "mlit.go.jp",
        "molit.go.kr",
        "nhtsa",
        "dot.gov",
        "vca",
        "rdw.nl",
        "dgt.es",
        "jpj.gov",
        "morth",
        "denatran",
        "senatran",
        "unece",
    ),
}

_GENERAL_GAZETTE_HINTS: tuple[str, ...] = (
    "公报",
    "法典",
    "立法",
    "司法部",
    "议会",
    "国会",
    "总统府",
    "联邦法律",
    "国家法律",
    "法令",
    "gazette",
    "legislation",
    "legifrance",
    "mevzuat",
    "ratchakitcha",
    "joradp",
    "pravo.gov",
    "kremlin.ru",
    "pakistancode",
    "eur-lex",
    "boe.es",
    "gesetze-im-internet",
    "sso.agc.gov",
    "normattiva",
    "wetten.overheid",
    "justice",
    "parliament",
    "adala",
    "sgg.gov",
)

_TOPIC_ALIAS_MAP: dict[str, RegulatoryDomain] = {
    "personal_data": "personal_data",
    "data_protection": "personal_data",
    "data_privacy": "personal_data",
    "cross_border_data": "personal_data",
    "automotive_data": "personal_data",
    "cybersecurity": "cybersecurity",
    "vehicle_cybersecurity": "cybersecurity",
    "telecom": "telecom",
    "telecom_radio": "telecom",
    "telecom_access": "telecom",
    "radio_telecom": "telecom",
    "vehicle": "vehicle",
    "vehicle_admission": "vehicle",
    "vehicle_regulation": "vehicle",
    "autonomous_driving": "vehicle",
    "mapping_geospatial": "vehicle",
}

_DOC_DOMAIN_FALLBACK_HINTS: dict[RegulatoryDomain, tuple[str, ...]] = {
    "personal_data": (
        "个人数据",
        "个人信息",
        "隐私",
        "数据保护",
        "信息技术、档案和自由",
        "信息技术与自由",
        "ley estatutaria 1581",
        "ley estatutaria 1266",
        "personal data",
        "privacy",
        "gdpr",
        "pdpa",
        "pdpl",
        "lgpd",
    ),
    "cybersecurity": (
        "网络安全",
        "信息安全",
        "网络与信息系统安全",
        "数据安全",
        "关键信息基础设施",
        "网络犯罪",
        "电子犯罪",
        "安全领域法律",
        "ley 1273",
        "cyber",
        "network security",
        "information security",
        "nis2",
        "critical infrastructure",
    ),
    "telecom": (
        "电信",
        "通信",
        "无线电",
        "频谱",
        "电子通信",
        "型号核准",
        "入网",
        "telecom",
        "radio",
        "spectrum",
        "wireless",
        "electronic communications",
        "type approval",
    ),
    "vehicle": (
        "道路交通",
        "道路运输",
        "机动车",
        "车辆",
        "汽车",
        "自动驾驶",
        "型式认证",
        "智能网联",
        "road traffic",
        "road transport",
        "motor vehicle",
        "autonomous",
        "automotive",
        "tr cu 018",
    ),
}

_LAW_LINK_HINTS: tuple[str, ...] = (
    "law",
    "act",
    "regulation",
    "decree",
    "order",
    "rule",
    "statute",
    "legislation",
    "guideline",
    "circular",
    "directive",
    "ordinance",
    "code",
    "policy",
    "standard",
    "loi",
    "decret",
    "arrete",
    "reglement",
    "gesetz",
    "verordnung",
    "ley",
    "reglamento",
    "decreto",
    "lei",
    "kanun",
    "yonetmelik",
    "закон",
    "постановлен",
    "قانون",
    "مرسوم",
    "نظام",
    "لائحة",
    "قرار",
    "法",
    "条例",
    "办法",
    "规定",
    "标准",
    "指南",
    "公告",
)


@lru_cache(maxsize=1)
def _load_iso_countries() -> dict[str, dict[str, str]]:
    path = Path(__file__).resolve().parent.parent / "analysis" / "iso_countries.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return {
                str(k).upper(): {
                    "zh": str(v.get("zh") or k),
                    "en": str(v.get("en") or k),
                }
                for k, v in raw.items()
                if isinstance(v, dict)
            }
    except OSError:
        log.warning("未能读取国家编码表 %s", path)
    return {}


def resolve_target_country(raw: str) -> tuple[str, str, str]:
    """解析任意国家名称或 ISO 两位代码，返回 (code, name_zh, name_orig)。"""
    cleaned = (raw or "").strip()
    if not cleaned:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "请先选择或输入目标国家名称（或标准两位国家代码）",
        )
    iso = _load_iso_countries()
    upper = cleaned.upper()
    code = ""
    if len(upper) == 2 and upper.isascii() and upper.isalpha():
        if upper in iso or upper in PILOT_COUNTRY_NAMES or upper in DEFAULT_ORIG_NAMES:
            code = upper
        else:
            # 支持未收录进内置词表但合规的标准两位 ISO 扩展代码
            code = upper
    else:
        low = cleaned.casefold()
        for cc, info in iso.items():
            if cleaned == info["zh"] or low == info["en"].casefold():
                code = cc
                break
        if not code:
            cand = resolve_country_code(cleaned)
            if len(cand) == 2 and cand.isascii() and cand.isalpha() and cand != "ZZ":
                code = cand
    if not code or code == "ZZ":
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "未能识别目标国家，请从下拉列表选择或输入标准两位国家代码（例如 CL、SA、NO）",
        )
    if code in PILOT_COUNTRY_NAMES:
        zh, orig = PILOT_COUNTRY_NAMES[code]
    elif code in iso:
        zh = iso[code]["zh"]
        orig = DEFAULT_ORIG_NAMES.get(code) or iso[code]["en"]
    else:
        zh = code
        orig = DEFAULT_ORIG_NAMES.get(code) or code
    return code, zh, orig


def _norm_host(url: str | None) -> str:
    if not url:
        return ""
    host = (urlparse(url).hostname or "").lower().strip(".")
    if host.startswith("www."):
        host = host[4:]
    return host


def is_blocked_non_official_host(url: str) -> bool:
    host = _norm_host(url)
    if not host:
        return True
    return any(host == suf or host.endswith("." + suf) for suf in _NON_OFFICIAL_HOST_SUFFIXES)


def _clean_user_text(raw: str | None, fallback: str = "") -> str:
    txt = scrub_engineering_jargon(raw or "").strip()
    txt = re.sub(r"robots\.txt", "官网访问声明", txt, flags=re.I)
    txt = re.sub(r"\bHTTP\s*(\d{3})\b", r"状态码 \1", txt, flags=re.I)
    txt = re.sub(r"\b(?:WAF|SPA|DOM|CSS|HTML|JS|URL)\b", "", txt, flags=re.I)
    txt = re.sub(r"\s{2,}", " ", txt).strip(" ：:;,，。")
    return txt or fallback


def _infer_doc_domain(doc_topic: str | None, title: str | None, title_zh: str | None) -> RegulatoryDomain | None:
    norm_topic = (doc_topic or "").strip().lower()
    if norm_topic in _TOPIC_ALIAS_MAP:
        return _TOPIC_ALIAS_MAP[norm_topic]
    hay = f"{title_zh or ''} {title or ''}".lower()
    for dom, hints in _DOC_DOMAIN_FALLBACK_HINTS.items():
        if any(h in hay for h in hints):
            return dom
    return None


def _is_general_gazette_site(publisher: str, entry_url: str) -> bool:
    hay = f"{publisher or ''} {entry_url or ''}".lower()
    has_general = any(h in hay for h in _GENERAL_GAZETTE_HINTS)
    has_specific = any(
        any(h in hay for h in hints) for hints in _DOMAIN_PUBLISHER_HINTS.values()
    )
    return has_general and not has_specific


def infer_site_domains(
    site: SourceSite,
    linked_doc_domains: set[RegulatoryDomain] | None = None,
) -> set[RegulatoryDomain]:
    """推断监测站点覆盖的业务板块：若配置已显式标注，则以显式标注为准；否则结合机构名与已收录法规推导。"""
    cfg = site.config if isinstance(site.config, dict) else {}
    explicit = cfg.get("regulatory_domains")
    if isinstance(explicit, list):
        explicit_set: set[RegulatoryDomain] = {d for d in explicit if d in VALID_DOMAINS}
        if explicit_set:
            return explicit_set
    domains: set[RegulatoryDomain] = set()
    hay = f"{site.publisher or ''} {site.entry_url or ''}".lower()
    for dom, hints in _DOMAIN_PUBLISHER_HINTS.items():
        if any(h in hay for h in hints):
            domains.add(dom)
    if linked_doc_domains and not _is_general_gazette_site(site.publisher, site.entry_url):
        domains.update(linked_doc_domains)
    return domains


async def build_coverage_matrix(
    session: AsyncSession,
    *,
    country_code: str | None = None,
) -> CoverageMatrixOut:
    """构建全库（或单国）“国家 × 四大业务板块”来源与法规覆盖矩阵（零模型调用）。"""
    single_file = and_(SourceSite.strategy == "DIRECT", SourceSite.enabled.is_(False))
    site_stmt = select(SourceSite).where(not_(single_file))
    not_citable_doc_ids = {
        row[0]
        for row in (
            await session.execute(
                select(DocumentVersion.document_id, DocumentVersion.legal_status)
                .distinct(DocumentVersion.document_id)
                .order_by(
                    DocumentVersion.document_id,
                    DocumentVersion.version_no.desc(),
                    DocumentVersion.parse_revision.desc(),
                )
            )
        ).all()
        if row[1] in NOT_CITABLE_STATUSES
    }
    doc_stmt = select(
        Document.id,
        Document.country_code,
        Document.site_id,
        Document.title,
        Document.title_zh,
        Document.business_topic,
        Document.source_url,
    ).where(
        Document.relevance.notin_(("irrelevant", "out_of_scope")),
        document_available(),
    )
    if not_citable_doc_ids:
        doc_stmt = doc_stmt.where(Document.id.notin_(not_citable_doc_ids))
    target_cc = country_code.strip().upper() if country_code else None
    if target_cc:
        site_stmt = site_stmt.where(SourceSite.country_code == target_cc)
        doc_stmt = doc_stmt.where(Document.country_code == target_cc)

    monitor_sites = list((await session.scalars(site_stmt)).all())
    doc_rows = (await session.execute(doc_stmt)).all()

    country_codes: set[str] = set()
    if target_cc:
        country_codes.add(target_cc)
    for s in monitor_sites:
        if s.country_code and s.country_code != "ZZ":
            country_codes.add(s.country_code.upper())
    for row in doc_rows:
        cc = (row[1] or "").upper()
        if cc and cc != "ZZ":
            country_codes.add(cc)

    if not country_codes:
        return CoverageMatrixOut(total_countries=0, fully_covered_countries=0, gap_countries=0, rows=[])

    # 按国家汇总站点与文档
    sites_by_cc: dict[str, list[SourceSite]] = {}
    site_host_map: dict[tuple[str, str], list[SourceSite]] = {}
    for s in monitor_sites:
        cc = (s.country_code or "").upper()
        sites_by_cc.setdefault(cc, []).append(s)
        h = _norm_host(s.entry_url)
        if h:
            site_host_map.setdefault((cc, h), []).append(s)

    docs_by_cc: dict[str, list[tuple]] = {}
    site_doc_domains: dict[Any, set[RegulatoryDomain]] = {}
    for row in doc_rows:
        _did, cc_raw, sid, title, title_zh, btopic, src_url = row
        cc = (cc_raw or "").upper()
        if not cc or cc == "ZZ":
            continue
        docs_by_cc.setdefault(cc, []).append(row)
        dom = _infer_doc_domain(btopic, title, title_zh)
        if dom:
            if sid:
                site_doc_domains.setdefault(sid, set()).add(dom)
            h = _norm_host(src_url)
            if h:
                for matched_site in site_host_map.get((cc, h), ()):
                    site_doc_domains.setdefault(matched_site.id, set()).add(dom)

    iso = _load_iso_countries()
    rows: list[CountryCoverageRow] = []
    fully_covered = 0
    for cc in sorted(country_codes):
        cc_sites = [s for s in sites_by_cc.get(cc, []) if s.enabled or s.terms_status != "rejected"]
        cc_docs = docs_by_cc.get(cc, [])
        doc_counts: dict[RegulatoryDomain, int] = {d: 0 for d, _ in FOUR_DOMAINS}
        for row in cc_docs:
            dom = _infer_doc_domain(row[5], row[3], row[4])
            if dom:
                doc_counts[dom] += 1

        site_counts: dict[RegulatoryDomain, int] = {d: 0 for d, _ in FOUR_DOMAINS}
        sample_pubs: dict[RegulatoryDomain, list[str]] = {d: [] for d, _ in FOUR_DOMAINS}
        index_cnt = 0
        manual_cnt = 0
        for s in cc_sites:
            if s.strategy in (Strategy.INDEX_PAGE.value, Strategy.EGAZETTE.value):
                index_cnt += 1
            if bool((s.config or {}).get("manual_check_mode", False)):
                manual_cnt += 1
            s_domains = infer_site_domains(s, site_doc_domains.get(s.id))
            for d in s_domains:
                site_counts[d] += 1
                if s.publisher and s.publisher not in sample_pubs[d] and len(sample_pubs[d]) < 3:
                    sample_pubs[d].append(s.publisher)

        cells: dict[RegulatoryDomain, DomainCoverageCell] = {}
        missing_domains: list[RegulatoryDomain] = []
        covered_cnt = 0
        for dom, label in FOUR_DOMAINS:
            dc = doc_counts[dom]
            sc = site_counts[dom]
            if dc > 0 and sc > 0:
                st = "covered"
                covered_cnt += 1
            elif dc > 0 and sc == 0:
                st = "docs_only"
                covered_cnt += 1
            elif dc == 0 and sc > 0:
                st = "site_only"
            else:
                st = "missing"
                missing_domains.append(dom)
            cells[dom] = DomainCoverageCell(
                domain=dom,
                label=label,
                doc_count=dc,
                site_count=sc,
                status=st,  # type: ignore[arg-type]
                sample_publishers=sample_pubs[dom],
            )
        if not missing_domains and all(cells[d].site_count > 0 for d, _ in FOUR_DOMAINS):
            fully_covered += 1

        if cc in PILOT_COUNTRY_NAMES:
            cname = PILOT_COUNTRY_NAMES[cc][0]
        elif cc in iso:
            cname = iso[cc]["zh"]
        else:
            cname = cc
        rows.append(
            CountryCoverageRow(
                country_code=cc,
                country_name=cname,
                total_docs=len(cc_docs),
                total_monitor_sites=len(cc_sites),
                index_site_count=index_cnt,
                manual_site_count=manual_cnt,
                covered_domains=covered_cnt,
                missing_domains=missing_domains,
                domains=cells,
            )
        )

    rows.sort(key=lambda r: (-len(r.missing_domains), r.total_monitor_sites, r.country_code))
    gap_count = sum(1 for r in rows if r.missing_domains)
    return CoverageMatrixOut(
        total_countries=len(rows),
        fully_covered_countries=fully_covered,
        gap_countries=gap_count,
        rows=rows,
    )


def make_probe_clients() -> tuple[httpx.AsyncClient, httpx.AsyncClient | None]:
    sys_proxies = urllib.request.getproxies()
    proxy_url = (
        os.environ.get("HTTPS_PROXY")
        or os.environ.get("HTTP_PROXY")
        or sys_proxies.get("https")
        or sys_proxies.get("http")
    )
    client = httpx.AsyncClient(timeout=PROBE_TIMEOUT_SECONDS, proxy=proxy_url)
    fallback = (
        httpx.AsyncClient(timeout=PROBE_TIMEOUT_SECONDS, trust_env=False) if proxy_url else None
    )
    return client, fallback


def build_probe_fetcher(
    client: httpx.AsyncClient,
    fallback_client: httpx.AsyncClient | None = None,
) -> PoliteFetcher:
    settings = get_settings()
    return PoliteFetcher(
        client,
        user_agent=settings.crawl_user_agent,
        delay_seconds=0.3,
        max_bytes=PROBE_MAX_BYTES,
        allow_resolved_cidrs=settings.crawl_allow_resolved_cidrs,
        fallback_client=fallback_client,
    )


def _looks_like_waf_or_captcha(html_text: str) -> bool:
    low = html_text[:6000].lower()
    if any(hint in low for hint in _WAF_HINTS):
        return True
    soup = BeautifulSoup(html_text[:8000], "html.parser")
    text_len = len(soup.get_text(" ", strip=True))
    anchors_len = len(soup.find_all("a", href=True))
    if text_len < 120 and anchors_len < 2 and ("<script" in low or "noscript" in low):
        return True
    return False


def _extract_page_link_inventory(
    html_bytes: bytes,
    base_url: str,
    *,
    limit: int = 30,
) -> tuple[str | None, list[dict[str, str]]]:
    """提取真实网页标题与最具代表性的候选项链接，供启发式规则与模型生成真实配置。"""
    soup = BeautifulSoup(html_bytes, "html.parser")
    title_tag = soup.find("title")
    page_title = " ".join(title_tag.get_text(" ", strip=True).split())[:160] if title_tag else None

    base_host = _norm_host(base_url)
    norm_base = normalise_url(base_url)
    seen: set[str] = set()
    items: list[dict[str, str]] = []
    for a in soup.select("a[href]"):
        href = a.get("href")
        if not isinstance(href, str):
            continue
        url = normalise_url(urljoin(base_url, href))
        if not url or url == norm_base or url in seen:
            continue
        ext = extension_of(url)
        if ext in (".css", ".js", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico", ".woff", ".woff2"):
            continue
        text_label = " ".join(a.get_text(" ", strip=True).split())[:140]
        if not text_label and ext not in (".pdf", ".doc", ".docx", ".rtf"):
            continue
        # 计算轻量父容器特征，便于模型产出可靠选择器
        container = ""
        for parent in a.parents:
            if parent is None or getattr(parent, "name", None) in ("body", "html", "[document]"):
                break
            pid = parent.get("id")
            if isinstance(pid, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{1,40}", pid):
                container = f"#{pid} a[href]"
                break
            if parent.name in ("main", "article", "table"):
                container = f"{parent.name} a[href]"
                break
        same_host = _norm_host(url) == base_host
        hay = f"{text_label} {url}".lower()
        score = 0
        if ext in (".pdf", ".doc", ".docx", ".rtf"):
            score += 4
        if any(h in hay for h in _LAW_LINK_HINTS):
            score += 3
        if same_host:
            score += 1
        if len(text_label) >= 12:
            score += 1
        seen.add(url)
        items.append(
            {
                "title": text_label or url.rsplit("/", 1)[-1][:100],
                "url": url,
                "ext": ext,
                "container": container or "a[href]",
                "score": str(score),
            }
        )
    items.sort(key=lambda x: (-int(x["score"]), x["url"]))
    return page_title, items[:limit]


def _heuristic_suggest_config(
    html_bytes: bytes,
    final_url: str,
    base_cfg: SiteConfig,
) -> tuple[SiteConfig, list[Candidate]]:
    """基于真实下载页面自动推导可用且可验证的目录页提取规则。"""
    # 1. 先试用户/模型给定配置
    cands = extract_links(
        html_bytes,
        final_url,
        selector=base_cfg.link_selector,
        extensions=base_cfg.extensions,
        keywords=base_cfg.keywords,
        allow_extensionless_html=base_cfg.allow_extensionless_html,
    )
    if cands:
        return base_cfg, cands

    # 2. 若关键词或选择器过严，放宽到页面真实 PDF/文档链接
    pdf_cands = extract_links(
        html_bytes,
        final_url,
        selector="a[href]",
        extensions=[".pdf", ".doc", ".docx"],
        keywords=base_cfg.keywords,
        allow_extensionless_html=False,
    )
    if pdf_cands:
        updated = base_cfg.model_copy(
            update={
                "link_selector": "a[href]",
                "extensions": [".pdf", ".doc", ".docx"],
                "allow_extensionless_html": False,
            }
        )
        return updated, pdf_cands

    pdf_broad = extract_links(
        html_bytes,
        final_url,
        selector="a[href]",
        extensions=[".pdf"],
        keywords=[],
        allow_extensionless_html=False,
    )
    if pdf_broad:
        updated = base_cfg.model_copy(
            update={
                "link_selector": "a[href]",
                "extensions": [".pdf"],
                "keywords": [],
                "allow_extensionless_html": False,
            }
        )
        return updated, pdf_broad

    # 3. 检查无扩展名或 .html 官方法规详情页链接（仅保留命中国别关键词或法定文种提示的链接）
    html_cands = extract_links(
        html_bytes,
        final_url,
        selector=base_cfg.link_selector or "a[href]",
        extensions=[".pdf", ".html", ".htm"],
        keywords=base_cfg.keywords or list(_LAW_LINK_HINTS[:24]),
        allow_extensionless_html=True,
    )
    if not html_cands and base_cfg.link_selector != "a[href]":
        html_cands = extract_links(
            html_bytes,
            final_url,
            selector="a[href]",
            extensions=[".pdf", ".html", ".htm"],
            keywords=base_cfg.keywords or list(_LAW_LINK_HINTS[:24]),
            allow_extensionless_html=True,
        )
    if html_cands:
        # 仅保留带明确法规标题或同源详情链接，过滤空导航项
        base_host = _norm_host(final_url)
        filtered = [
            c
            for c in html_cands
            if len(c.title) >= 4 and (_norm_host(c.url) == base_host or extension_of(c.url) == ".pdf")
        ]
        if filtered:
            updated = base_cfg.model_copy(
                update={
                    "link_selector": "a[href]",
                    "extensions": [".pdf", ".html", ".htm"],
                    "allow_extensionless_html": True,
                }
            )
            return updated, filtered
    return base_cfg, []


_HUB_CORE_PATH_RE = re.compile(
    r"(?:^|[/\-_])("
    r"legislation|laws?|statutes?|regulations?|regulatory|legal(?:[\-_]framework)?|"
    r"rules|decrees?|acts?|standards?|guidelines?|gazette|directives?|compliance|"
    r"normativa|legislaci[oó]n|leyes|reglamentos?|marco[\-_]legal|legisla[cç][aã]o|leis|"
    r"lois|r[eé]glementation|textes[\-_]juridiques|cadre[\-_]juridique|"
    r"gesetzgebung|gesetze|recht|verordnungen|vorschriften|wetgeving|lagstiftning|"
    r"prawo|ustawy|mevzuat|kanun|leggi|norme|peraturan|undang|"
    r"data[\-_]protection|cybersecurity|telecom(?:munications?)?|type[\-_]approval|road[\-_]traffic"
    r")(?:$|[/\-_])",
    re.IGNORECASE,
)
_HUB_TEXT_HINTS: tuple[str, ...] = (
    "legislation",
    "laws and regulations",
    "laws & regulations",
    "laws",
    "regulations",
    "regulatory",
    "legal framework",
    "statutes",
    "decrees",
    "guidelines",
    "standards",
    "official gazette",
    "normativa",
    "legislación",
    "legislacion",
    "leyes",
    "reglamentos",
    "legislação",
    "legislacao",
    "leis",
    "réglementation",
    "reglementation",
    "lois",
    "textes juridiques",
    "cadre juridique",
    "gesetzgebung",
    "gesetze",
    "rechtsgrundlagen",
    "verordnungen",
    "wetgeving",
    "lagstiftning",
    "mevzuat",
    "законодательство",
    "законы",
    "تشريعات",
    "قوانين",
    "لوائح",
    "أنظمة",
    "法律法规",
    "政策法规",
    "法规",
    "规章",
    "法令",
    "法律",
    "법령",
    "กฎหมาย",
    "peraturan",
    "văn bản",
    "pháp luật",
)
_HUB_NOISE_RE = re.compile(
    r"(?:^|[/\-_?=&\s])("
    r"login|signin|sign[\-_]in|logout|register|account|my[\-_]account|portal[\-_]login|"
    r"search|contact|contact[\-_]us|about|about[\-_]us|careers?|jobs|vacancy|vacancies|"
    r"news|press|media[\-_]center|events?|blog|newsletter|sitemap|cookie|cookies|"
    r"privacy[\-_]policy|terms[\-_]of[\-_]use|disclaimer|accessibility|faq|help|support|"
    r"maintenance|rss|feed|print|share|feedback|survey|gallery|videos?|photos?|"
    r"facebook|twitter|linkedin|youtube|instagram"
    r")(?:$|[/\-_?=&\s.])",
    re.IGNORECASE,
)
_HUB_ALLOWED_EXTS = frozenset({"", ".html", ".htm", ".php", ".aspx", ".jsp"})
_DIRECT_DOC_EXTS = frozenset({".pdf", ".doc", ".docx", ".rtf"})


def _rebuild_migrated_url(orig_url: str, migrated_origin: str) -> str | None:
    """当官方旧域名经重定向迁址至新域名时，安全拼出保留路径的新官方入口。"""
    if not migrated_origin:
        return None
    try:
        clean_origin = validate_public_http_url(migrated_origin)
    except ValueError:
        return None
    if is_blocked_non_official_host(clean_origin):
        return None
    if _norm_host(clean_origin) == _norm_host(orig_url):
        return None
    m_parts = urlsplit(clean_origin)
    o_parts = urlsplit(orig_url)
    rebuilt = urlunsplit((m_parts.scheme, m_parts.netloc, o_parts.path or "/", o_parts.query, ""))
    return normalise_url(rebuilt) or rebuilt


def _same_official_site_family(url_host: str, base_host: str) -> bool:
    if not url_host or not base_host:
        return False
    return (
        url_host == base_host
        or url_host.endswith("." + base_host)
        or base_host.endswith("." + url_host)
    )


def _find_legislation_hub_links(
    html_bytes: bytes,
    base_url: str,
    *,
    domain_keywords: list[str] | None = None,
    max_hubs: int = 3,
) -> list[tuple[str, str]]:
    """从官方法规机构首页/综合页中提取站内“法规/条例/法律库”导航栏目链接，用于 1 层深探。"""
    soup = BeautifulSoup(html_bytes, "html.parser")
    base_host = _norm_host(base_url)
    norm_base = normalise_url(base_url)
    dom_kws = [k.strip().lower() for k in (domain_keywords or []) if len(k.strip()) >= 3][:8]

    seen: set[str] = set()
    scored: list[tuple[int, int, str, str]] = []
    for a in soup.select("a[href]"):
        href = a.get("href")
        if not isinstance(href, str) or not href.strip():
            continue
        url = normalise_url(urljoin(base_url, href))
        if not url or url == norm_base or url in seen:
            continue
        try:
            url = validate_public_http_url(url)
        except ValueError:
            continue
        if is_blocked_non_official_host(url):
            continue
        u_host = _norm_host(url)
        if not _same_official_site_family(u_host, base_host):
            continue
        parts = urlsplit(url)
        path_clean = parts.path.strip("/")
        if not path_clean or len(parts.query) > 40:
            continue
        ext = extension_of(url)
        if ext not in _HUB_ALLOWED_EXTS:
            continue
        segs = [s for s in path_clean.split("/") if s]
        if len(segs) > 4:
            continue

        label = " ".join(a.get_text(" ", strip=True).split())[:80]
        if len(label) < 2:
            continue
        low_path = parts.path.lower()
        low_label = label.lower()
        if _HUB_NOISE_RE.search(low_path) or _HUB_NOISE_RE.search(low_label):
            continue

        score = 0
        if _HUB_CORE_PATH_RE.search(low_path):
            score += 5
        if any(h in low_label for h in _HUB_TEXT_HINTS):
            score += 4
        if dom_kws and any(k in low_label or k in low_path for k in dom_kws):
            score += 2
        if score < 4:
            continue
        if len(segs) <= 2:
            score += 1
        if u_host == base_host:
            score += 1
        seen.add(url)
        scored.append((score, -len(segs), url, label))

    scored.sort(key=lambda item: (-item[0], -item[1], item[2]))
    return [(u, lbl) for _, _, u, lbl in scored[:max_hubs]]


async def _drill_legislation_hubs(
    fetcher: PoliteFetcher,
    html_bytes: bytes,
    landing_url: str,
    cfg: SiteConfig,
    base_matched: list[Candidate],
) -> tuple[str, str, str | None, SiteConfig, list[Candidate], bytes] | None:
    """在官网首页未直接列出法规文件时，遵守 robots 规范向下深探至多 3 个站内法规栏目页。"""
    hubs = _find_legislation_hub_links(
        html_bytes,
        landing_url,
        domain_keywords=cfg.keywords,
        max_hubs=3,
    )
    if not hubs:
        return None

    best: tuple[tuple[int, int], str, str, str | None, SiteConfig, list[Candidate], bytes] | None = None
    for hub_url, hub_label in hubs:
        try:
            hub_res = await fetcher.get(hub_url)
        except (BlockedError, FetchError):
            continue
        hub_content = hub_res.content or b""
        hub_mime = (hub_res.mime or "").lower()
        is_hub_html = "html" in hub_mime or hub_content[:256].lstrip().lower().startswith(
            (b"<!doctype", b"<html")
        )
        if not is_hub_html:
            continue
        hub_html = hub_content.decode("utf-8", errors="replace")
        if _looks_like_waf_or_captcha(hub_html):
            continue
        hub_cfg, hub_matched = _heuristic_suggest_config(hub_content, hub_res.url, cfg)
        if not hub_matched:
            continue
        doc_count = sum(1 for c in hub_matched if extension_of(c.url) in _DIRECT_DOC_EXTS)
        is_strictly_better = (
            not base_matched
            or doc_count >= 1
            or (len(hub_matched) > len(base_matched) and len(hub_matched) >= 2)
        )
        if not is_strictly_better:
            continue
        hub_title, _ = _extract_page_link_inventory(hub_content, hub_res.url, limit=5)
        rank = (doc_count, len(hub_matched))
        if best is None or rank > best[0]:
            best = (rank, hub_res.url, hub_label, hub_title, hub_cfg, hub_matched, hub_content)
        if doc_count >= 2 or len(hub_matched) >= 5:
            break

    if best is None:
        return None
    _, b_url, b_label, b_title, b_cfg, b_matched, b_bytes = best
    return b_url, b_label, b_title, b_cfg, b_matched, b_bytes


async def probe_and_preview_url(
    fetcher: PoliteFetcher,
    entry_url: str,
    *,
    strategy: Strategy = Strategy.INDEX_PAGE,
    config: SiteConfig | None = None,
    auto_suggest: bool = True,
    _allow_root_fallback: bool = True,
    _allow_hub_drill: bool = True,
) -> tuple[ProbePreviewOut, bytes | None]:
    """对单个官方网址执行合规探活与试采预览（零入库），同时返回原始页面字节供可选模型规则精修。"""
    cfg = config.model_copy(deep=True) if config is not None else SiteConfig()
    try:
        norm_entry = validate_public_http_url(entry_url)
    except ValueError as exc:
        return (
            ProbePreviewOut(
                entry_url=entry_url,
                final_url=entry_url,
                reachable=False,
                robots_allowed=False,
                probe_status="blocked",
                probe_summary=_clean_user_text(str(exc), "该地址不符合公网官方访问安全规范，已拦截"),
                recommended_strategy=strategy,
                recommended_manual_mode=True,
                suggested_config=cfg,
            ),
            None,
        )

    pre = await fetcher.preflight(norm_entry)
    if pre.get("target") != "ok":
        target_msg = str(pre.get("target") or "")
        is_blocked = target_msg.startswith("拦截")
        is_dns_timeout = "域名解析临时超时" in target_msg
        if is_dns_timeout:
            return (
                ProbePreviewOut(
                    entry_url=norm_entry,
                    final_url=norm_entry,
                    reachable=False,
                    robots_allowed=False,
                    probe_status="manual_recommended",
                    probe_summary="跨境域名解析临时超时，暂无法确认官网是否失效；请点击「打开官网核验」在浏览器确认，或稍后点击「重新试采预览」",
                    recommended_strategy=strategy,
                    recommended_manual_mode=True,
                    suggested_config=cfg.model_copy(
                        update={
                            "manual_check_mode": True,
                            "manual_check_interval_days": MANUAL_CHECK_INTERVAL_DAYS,
                            "manual_check_reason": "官方网站跨境域名解析不稳定，实行每 30 天人工定期核查",
                        }
                    ),
                ),
                None,
            )
        return (
            ProbePreviewOut(
                entry_url=norm_entry,
                final_url=norm_entry,
                reachable=False,
                robots_allowed=False,
                probe_status="blocked" if is_blocked else "unreachable",
                probe_summary=(
                    "该地址触发安全访问拦截，无法建立监测连接"
                    if is_blocked
                    else "目标域名无法解析或不存在，系统已取消默认勾选；请先核实真实官方域名后再决定是否入库"
                ),
                recommended_strategy=strategy,
                recommended_manual_mode=False,
                suggested_config=cfg,
            ),
            None,
        )

    robots_ok = pre.get("robots") == "允许"
    if not robots_ok:
        robots_detail = str(pre.get("robots_detail") or "")
        migrated_url = _rebuild_migrated_url(norm_entry, str(pre.get("migrated_origin") or ""))
        if migrated_url:
            mig_host = urlsplit(migrated_url).netloc
            return (
                ProbePreviewOut(
                    entry_url=norm_entry,
                    final_url=migrated_url,
                    reachable=False,
                    robots_allowed=False,
                    probe_status="manual_recommended",
                    probe_summary=(
                        f"官网已迁址至 {mig_host}，且启用了自动访问限制；系统已自动识别新域名，"
                        "建议点击「打开官网核验」确认后设为 30 天人工定期核查"
                    ),
                    recommended_strategy=strategy,
                    recommended_manual_mode=True,
                    suggested_config=cfg.model_copy(
                        update={
                            "manual_check_mode": True,
                            "manual_check_interval_days": MANUAL_CHECK_INTERVAL_DAYS,
                            "manual_check_reason": f"官方网站已迁址至 {mig_host} 并设置自动访问限制，实行每 30 天人工定期核查",
                        }
                    ),
                ),
                None,
            )
        is_dead_conn = robots_detail.startswith("网络错误") and any(
            tok in robots_detail for tok in ("ConnectError", "DNS", "gaierror", "NameResolution")
        )
        if is_dead_conn:
            return (
                ProbePreviewOut(
                    entry_url=norm_entry,
                    final_url=norm_entry,
                    reachable=False,
                    robots_allowed=False,
                    probe_status="unreachable",
                    probe_summary="目标域名无法建立连接或域名不存在，系统已取消默认勾选；请先在浏览器核实真实官方域名后再决定是否入库",
                    recommended_strategy=strategy,
                    recommended_manual_mode=False,
                    suggested_config=cfg,
                ),
                None,
            )
        is_timeout = robots_detail.startswith("网络错误")
        return (
            ProbePreviewOut(
                entry_url=norm_entry,
                final_url=norm_entry,
                reachable=False,
                robots_allowed=False,
                probe_status="manual_recommended",
                probe_summary=(
                    "目标官网跨境连接超时（本地浏览器可能仍可访问），建议点击「打开官网核验」确认后设为 30 天人工定期核查"
                    if is_timeout
                    else "官网访问声明限制自动读取或未开放自动巡检，建议设为 30 天人工定期核查（保留官方直达入口）"
                ),
                recommended_strategy=strategy,
                recommended_manual_mode=True,
                suggested_config=cfg.model_copy(
                    update={
                        "manual_check_mode": True,
                        "manual_check_interval_days": MANUAL_CHECK_INTERVAL_DAYS,
                        "manual_check_reason": (
                            "官方网站跨境链路访问不稳定，实行每 30 天人工定期核查"
                            if is_timeout
                            else "官网访问声明限制自动读取，实行每 30 天人工定期核查"
                        ),
                    }
                ),
            ),
            None,
        )

    try:
        res = await fetcher.get(norm_entry)
    except BlockedError:
        return (
            ProbePreviewOut(
                entry_url=norm_entry,
                final_url=norm_entry,
                reachable=False,
                robots_allowed=False,
                probe_status="manual_recommended",
                probe_summary="官网访问声明或安全策略拦截自动读取，建议设为 30 天人工定期核查",
                recommended_strategy=strategy,
                recommended_manual_mode=True,
                suggested_config=cfg.model_copy(
                    update={
                        "manual_check_mode": True,
                        "manual_check_interval_days": MANUAL_CHECK_INTERVAL_DAYS,
                        "manual_check_reason": "官方网站设置自动访问限制，实行每 30 天人工定期核查",
                    }
                ),
            ),
            None,
        )
    except FetchError as exc:
        err_str = str(exc)
        is_not_found = any(code in err_str for code in ("HTTP 404", "HTTP 410"))
        is_conn_dead = any(tok in err_str for tok in ("ConnectError", "DNS", "gaierror"))
        is_waf_status = any(code in err_str for code in ("HTTP 403", "HTTP 429", "HTTP 503", "HTTP 401"))
        if is_not_found and _allow_root_fallback:
            entry_parts = urlsplit(norm_entry)
            if entry_parts.path.strip("/"):
                root_url = f"{entry_parts.scheme}://{entry_parts.netloc}/"
                root_out, root_bytes = await probe_and_preview_url(
                    fetcher,
                    root_url,
                    strategy=strategy,
                    config=cfg,
                    auto_suggest=auto_suggest,
                    _allow_root_fallback=False,
                    _allow_hub_drill=_allow_hub_drill,
                )
                if root_out.probe_status in ("reachable_index", "reachable_direct", "manual_recommended"):
                    if root_out.probe_status == "reachable_index":
                        rec_summary = (
                            f"原推荐子路径已随官网改版失效，已自动回退官网主站并定位法规栏目，"
                            f"试采命中 {root_out.total_matched_links} 条候选法规链接，建议启用“目录页自动巡检”"
                        )
                    elif root_out.probe_status == "reachable_direct":
                        rec_summary = "原推荐子路径已随官网改版失效，已自动切换为可直连的官方主站入口"
                    else:
                        rec_summary = (
                            "原推荐子路径已随官网改版失效，但官网主站可正常访问；"
                            "系统已自动切换为主站入口，建议改填最新法规栏目页或设为 30 天人工定期核查"
                        )
                    return (
                        root_out.model_copy(
                            update={
                                "entry_url": norm_entry,
                                "probe_summary": rec_summary,
                            }
                        ),
                        root_bytes,
                    )
        if is_not_found or is_conn_dead:
            return (
                ProbePreviewOut(
                    entry_url=norm_entry,
                    final_url=norm_entry,
                    reachable=False,
                    robots_allowed=True,
                    probe_status="unreachable",
                    probe_summary=(
                        "目标栏目页面不存在（404），可能已随官网改版失效，请核对最新官方入口后再入库"
                        if is_not_found
                        else "目标域名无法建立连接或域名不存在，请核实真实官方域名后再入库"
                    ),
                    recommended_strategy=strategy,
                    recommended_manual_mode=False,
                    suggested_config=cfg,
                ),
                None,
            )
        return (
            ProbePreviewOut(
                entry_url=norm_entry,
                final_url=norm_entry,
                reachable=False,
                robots_allowed=True,
                probe_status="manual_recommended" if is_waf_status else "unreachable",
                probe_summary=(
                    "官方网站启用访问频率或防爬校验，建议设为 30 天人工定期核查并保留官方直达入口"
                    if is_waf_status
                    else "官方网站当前连接超时或响应异常，请核对地址是否改版，或先设为 30 天人工定期核查"
                ),
                recommended_strategy=strategy,
                recommended_manual_mode=True,
                suggested_config=cfg.model_copy(
                    update={
                        "manual_check_mode": True,
                        "manual_check_interval_days": MANUAL_CHECK_INTERVAL_DAYS,
                        "manual_check_reason": (
                            "官方网站启用防爬访问校验，实行每 30 天人工定期核查"
                            if is_waf_status
                            else "官方网站跨境链路访问不稳定，实行每 30 天人工定期核查"
                        ),
                    }
                ),
            ),
            None,
        )

    content = res.content or b""
    mime = (res.mime or "").lower()
    is_html = "html" in mime or content[:256].lstrip().lower().startswith((b"<!doctype", b"<html"))
    migrated_note = ""
    if _norm_host(res.url) != _norm_host(norm_entry):
        migrated_note = f"（已自动跟随官网迁址至 {urlsplit(res.url).netloc}）"

    if not is_html:
        # 直接指向官方 PDF / Word 等法规文档
        return (
            ProbePreviewOut(
                entry_url=norm_entry,
                final_url=res.url,
                reachable=True,
                robots_allowed=True,
                probe_status="reachable_direct",
                probe_summary=f"官网原件直连正常{migrated_note}，建议采用“单入口直连监测”追踪文件更新",
                recommended_strategy=Strategy.DIRECT,
                recommended_manual_mode=False,
                suggested_config=cfg.model_copy(update={"manual_check_mode": False}),
                preview_links=[PreviewLinkOut(title="官方发布原件直链", url=res.url)],
                total_matched_links=1,
            ),
            None,
        )

    html_text = content.decode("utf-8", errors="replace")
    if _looks_like_waf_or_captcha(html_text):
        return (
            ProbePreviewOut(
                entry_url=norm_entry,
                final_url=res.url,
                reachable=False,
                robots_allowed=True,
                probe_status="manual_recommended",
                probe_summary=f"官网页面存在人机验证或动态加载限制{migrated_note}，建议设为 30 天人工定期核查并保留官方直达入口",
                recommended_strategy=strategy,
                recommended_manual_mode=True,
                suggested_config=cfg.model_copy(
                    update={
                        "manual_check_mode": True,
                        "manual_check_interval_days": MANUAL_CHECK_INTERVAL_DAYS,
                        "manual_check_reason": "官网页面需人机验证或动态检索，实行每 30 天人工定期核查",
                    }
                ),
            ),
            None,
        )

    page_title, _inventory = _extract_page_link_inventory(content, res.url, limit=25)
    if strategy == Strategy.DIRECT and not auto_suggest:
        return (
            ProbePreviewOut(
                entry_url=norm_entry,
                final_url=res.url,
                reachable=True,
                robots_allowed=True,
                probe_status="reachable_direct",
                probe_summary=f"官方网页直连正常{migrated_note}，可按单入口监测页面更新",
                recommended_strategy=Strategy.DIRECT,
                recommended_manual_mode=False,
                suggested_config=cfg.model_copy(update={"manual_check_mode": False}),
                preview_links=[PreviewLinkOut(title=page_title or "官方法规发布页", url=res.url)],
                total_matched_links=1,
                page_title=page_title,
            ),
            content,
        )

    if auto_suggest:
        suggested_cfg, matched = _heuristic_suggest_config(content, res.url, cfg)
    else:
        suggested_cfg = cfg
        matched = extract_links(
            content,
            res.url,
            selector=cfg.link_selector,
            extensions=cfg.extensions,
            keywords=cfg.keywords,
            allow_extensionless_html=cfg.allow_extensionless_html,
        )

    # 若入口页落在部委首页/综合页且无直接法规文档下载链接，自动沿站内法规导航栏目深探 1 层
    has_direct_docs = any(extension_of(c.url) in _DIRECT_DOC_EXTS for c in matched)
    if auto_suggest and _allow_hub_drill and not has_direct_docs and len(matched) <= 3:
        drilled = await _drill_legislation_hubs(fetcher, content, res.url, cfg, matched)
        if drilled is not None:
            hub_url, hub_label, hub_title, hub_cfg, hub_matched, hub_bytes = drilled
            hub_name = (hub_label or hub_title or "法规栏目")[:36]
            preview = [
                PreviewLinkOut(title=c.title or c.url.rsplit("/", 1)[-1][:120], url=c.url)
                for c in hub_matched[:MAX_PREVIEW_LINKS]
            ]
            return (
                ProbePreviewOut(
                    entry_url=norm_entry,
                    final_url=hub_url,
                    reachable=True,
                    robots_allowed=True,
                    probe_status="reachable_index",
                    probe_summary=(
                        f"官网主站连通正常{migrated_note}，已自动沿站内「{hub_name}」栏目深探定位法规列表，"
                        f"试采命中 {len(hub_matched)} 条候选法规链接，建议启用“目录页自动巡检”"
                    ),
                    recommended_strategy=Strategy.INDEX_PAGE,
                    recommended_manual_mode=False,
                    suggested_config=hub_cfg.model_copy(update={"manual_check_mode": False}),
                    preview_links=preview,
                    total_matched_links=len(hub_matched),
                    page_title=hub_title,
                ),
                hub_bytes,
            )

    if matched:
        preview = [
            PreviewLinkOut(title=c.title or c.url.rsplit("/", 1)[-1][:120], url=c.url)
            for c in matched[:MAX_PREVIEW_LINKS]
        ]
        return (
            ProbePreviewOut(
                entry_url=norm_entry,
                final_url=res.url,
                reachable=True,
                robots_allowed=True,
                probe_status="reachable_index",
                probe_summary=f"官网目录页连通正常{migrated_note}，试采命中 {len(matched)} 条候选法规链接，建议启用“目录页自动巡检”",
                recommended_strategy=Strategy.INDEX_PAGE,
                recommended_manual_mode=False,
                suggested_config=suggested_cfg.model_copy(update={"manual_check_mode": False}),
                preview_links=preview,
                total_matched_links=len(matched),
                page_title=page_title,
            ),
            content,
        )

    return (
        ProbePreviewOut(
            entry_url=norm_entry,
            final_url=res.url,
            reachable=True,
            robots_allowed=True,
            probe_status="manual_recommended",
            probe_summary=f"官网可访问{migrated_note}，但该页为动态检索表单或暂未识别出直接法规文件链接；可改填具体法规列表页网址重试，或先设为 30 天人工定期核查",
            recommended_strategy=Strategy.DIRECT,
            recommended_manual_mode=True,
            suggested_config=cfg.model_copy(
                update={
                    "manual_check_mode": True,
                    "manual_check_interval_days": MANUAL_CHECK_INTERVAL_DAYS,
                    "manual_check_reason": "官方法规门户需表单检索获取正文，实行每 30 天人工定期核查",
                }
            ),
            preview_links=[],
            total_matched_links=0,
            page_title=page_title,
        ),
        content,
    )


_DISCOVER_SYSTEM_PROMPT = """你是汽车数据跨境与智能网联汽车海外准入法规专家，协助平台管理员为目标国家梳理官方监测来源与核心法规清单。

请严格围绕车企出海的四大核心业务板块进行分析：
1. personal_data（个人数据保护与跨境传输）
2. cybersecurity（网络安全与关键信息基础设施）
3. telecom（车联网通信、无线电设备型式核准与频谱监管）
4. vehicle（车辆型式认证、道路交通、智能网联与自动驾驶监管）

硬性合规与真实性准则（必须严格遵守）：
1. 只推荐目标国家的【官方政府部委、法定监管机构、议会立法库或官方政府公报网站】，严禁推荐任何律所网站、维基百科、商业数据库、咨询博客或第三方聚合站。
2. 网址必须使用该监管机构真实稳定存在的官方域名与法规栏目页（如果对深层子路径不确定，请给该机构稳定的法规总目录页或主站域名，切勿臆造复杂参数链接）。
3. 结合输入中“平台现有站点与已收录法规”，优先补齐缺失板块的主管机关与核心法规，不要重复推荐已经建站的完全相同网址。
4. 每个候选来源给出准确的原文语言代码（如 en / ar / fr / de / th / tr / ru / es / pt / ja / ko / zh）、主要文种（LAW / REGULATION / GUIDANCE / STANDARD）和适合该门户检索的精简关键词（原文+英文，3~8 个）。
5. 请严格输出以下结构的 JSON 对象：
{
  "sources": [
    {
      "domain": "personal_data|cybersecurity|telecom|vehicle",
      "regulatory_domains": ["telecom"],
      "publisher_zh": "中文官方机构全称（可附简称）",
      "publisher_orig": "当地官方名称或英文官称",
      "entry_url": "https://官方稳定法规目录或门户网址",
      "terms_url": "https://可选使用条款页或空字符串",
      "language": "en",
      "document_type": "LAW|REGULATION|GUIDANCE|STANDARD",
      "keywords": ["关键词1", "keyword2"],
      "expected_core_laws": ["该机构主管的代表性核心法规1（中文名及原名）"],
      "rationale_zh": "一句话说明为什么车企出海该国需要监测此机构"
    }
  ],
  "expected_laws": [
    {
      "domain": "personal_data|cybersecurity|telecom|vehicle",
      "law_name_zh": "法规中文名",
      "law_name_orig": "法规原名或英文官称",
      "authority_zh": "主管机关中文名"
    }
  ]
}"""


_CONFIG_SYNTH_SYSTEM_PROMPT = """你是官方法规网页结构分析助手。下面提供若干个已实际连通的官方网页标题及页面上真实提取到的前 25 条链接样本（含链接文本、完整地址、文件扩展名与父容器特征）。

请逐一分析每个真实页面，为适合目录页自动巡检的页面给出准确、克制的抓取配置：
- 如果页面中存在明确的法规 PDF/Word 下载链接或清晰的法规详情页链接：设 strategy="INDEX_PAGE"；
  * link_selector 必须从样本中真实出现的容器特征中选择（不确定时直接用 "a[href]"）；
  * 如果法规链接是无扩展名的网页路径（如 /laws/12345），设 allow_extensionless_html=true，extensions=[".pdf", ".html"]；否则如果是 PDF 列表页，设 allow_extensionless_html=false，extensions=[".pdf"]；
  * keywords 给出能命中样本中真实法规链接的 2~6 个词（留空 [] 表示页面本身就是专项法规列表页、无需关键词过滤）。
- 如果样本里几乎全是首页导航、新闻宣传或搜索入口，没有直接法规链接：设 strategy="DIRECT"，recommend_manual=true，并在 reason_zh 中用通俗中文说明需进入站内检索。

严格输出 JSON 对象：
{
  "configs": [
    {
      "index": 0,
      "strategy": "INDEX_PAGE|DIRECT",
      "recommend_manual": false,
      "link_selector": "a[href]",
      "extensions": [".pdf"],
      "allow_extensionless_html": false,
      "keywords": [],
      "reason_zh": "简洁中文说明"
    }
  ]
}"""


async def _refine_reachable_configs_with_llm(
    reachable_samples: list[dict[str, Any]],
) -> dict[int, dict[str, Any]]:
    """把同一批实测连通的真实网页链接样本合并为单次模型调用，基于真实网页生成抓取配置。"""
    if not reachable_samples:
        return {}
    payload_items = []
    for item in reachable_samples:
        payload_items.append(
            {
                "index": item["index"],
                "domain": item["domain"],
                "publisher": item["publisher"],
                "final_url": item["final_url"],
                "page_title": item["page_title"] or "",
                "sample_links": [
                    {
                        "title": ln["title"][:100],
                        "url": ln["url"][:180],
                        "ext": ln["ext"],
                        "container": ln["container"],
                    }
                    for ln in item["inventory"][:20]
                ],
            }
        )
    try:
        res = await call_llm_json(
            [
                {"role": "system", "content": _CONFIG_SYNTH_SYSTEM_PROMPT},
                {"role": "user", "content": json.dumps({"pages": payload_items}, ensure_ascii=False)},
            ],
            temperature=0.0,
            max_tokens=3000,
            purpose="source_config_synthesis",
        )
    except LlmUnavailableError:
        return {}
    out: dict[int, dict[str, Any]] = {}
    raw_configs = (res.data or {}).get("configs") if isinstance(res.data, dict) else None
    if isinstance(raw_configs, list):
        for cfg in raw_configs:
            if isinstance(cfg, dict) and isinstance(cfg.get("index"), int):
                out[cfg["index"]] = cfg
    return out


async def smart_discover_sources(
    session: AsyncSession,
    *,
    country_input: str,
    domains: list[RegulatoryDomain] | None = None,
    only_missing: bool = False,
    probe_live: bool = True,
    fetcher_factory: Callable[[], PoliteFetcher] | None = None,
) -> SmartDiscoverOut:
    """按需触发：模型梳理官方部委来源 + 合规域名把关 + 真实页面探活与试采预览（零写库）。"""
    cc, cname_zh, cname_orig = resolve_target_country(country_input)
    matrix = await build_coverage_matrix(session, country_code=cc)
    if matrix.rows:
        existing_cov = matrix.rows[0]
    else:
        existing_cov = CountryCoverageRow(
            country_code=cc,
            country_name=cname_zh,
            total_docs=0,
            total_monitor_sites=0,
            index_site_count=0,
            manual_site_count=0,
            covered_domains=0,
            missing_domains=[d for d, _ in FOUR_DOMAINS],
            domains={
                d: DomainCoverageCell(domain=d, label=lbl, doc_count=0, site_count=0, status="missing")
                for d, lbl in FOUR_DOMAINS
            },
        )

    target_domains: list[RegulatoryDomain] = list(domains) if domains else [d for d, _ in FOUR_DOMAINS]
    if only_missing:
        gap_doms = [
            d
            for d in target_domains
            if existing_cov.domains[d].status in ("missing", "docs_only")
        ]
        if gap_doms:
            target_domains = gap_doms

    # 读取现有监控站点与在库代表法规，给模型精确上下文避免重复
    single_file = and_(SourceSite.strategy == "DIRECT", SourceSite.enabled.is_(False))
    existing_sites = list(
        (
            await session.scalars(
                select(SourceSite).where(SourceSite.country_code == cc, not_(single_file))
            )
        ).all()
    )
    not_citable_ids = {
        row[0]
        for row in (
            await session.execute(
                select(DocumentVersion.document_id, DocumentVersion.legal_status)
                .join(Document, Document.id == DocumentVersion.document_id)
                .where(Document.country_code == cc)
                .distinct(DocumentVersion.document_id)
                .order_by(
                    DocumentVersion.document_id,
                    DocumentVersion.version_no.desc(),
                    DocumentVersion.parse_revision.desc(),
                )
            )
        ).all()
        if row[1] in NOT_CITABLE_STATUSES
    }
    existing_docs_stmt = (
        select(Document.title, Document.title_zh, Document.business_topic)
        .where(
            Document.country_code == cc,
            Document.relevance.notin_(("irrelevant", "out_of_scope")),
            document_available(),
        )
        .limit(40)
    )
    if not_citable_ids:
        existing_docs_stmt = existing_docs_stmt.where(Document.id.notin_(not_citable_ids))
    existing_docs = (await session.execute(existing_docs_stmt)).all()

    existing_urls = {normalise_url(s.entry_url) or s.entry_url.strip() for s in existing_sites}
    existing_hosts = {_norm_host(s.entry_url) for s in existing_sites if _norm_host(s.entry_url)}

    user_context = {
        "country_code": cc,
        "country_name_zh": cname_zh,
        "country_name_orig": cname_orig,
        "focus_domains": [{"code": d, "label": DOMAIN_LABELS[d]} for d in target_domains],
        "existing_monitor_sites": [
            {"publisher": s.publisher, "entry_url": s.entry_url, "strategy": s.strategy}
            for s in existing_sites[:20]
        ],
        "existing_in_force_laws": [
            f"[{r[2] or 'other'}] {r[1] or r[0]}"[:120] for r in existing_docs
        ],
    }

    try:
        llm_res = await call_llm_json(
            [
                {"role": "system", "content": _DISCOVER_SYSTEM_PROMPT},
                {"role": "user", "content": json.dumps(user_context, ensure_ascii=False)},
            ],
            temperature=0.1,
            max_tokens=4500,
            purpose="source_discovery",
        )
    except LlmUnavailableError as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            _clean_user_text(str(exc), "智能分析服务当前暂不可用，请稍后重试或改用手动新增官方站点"),
        ) from None

    raw_data = llm_res.data if isinstance(llm_res.data, dict) else {}
    raw_sources = raw_data.get("sources") if isinstance(raw_data.get("sources"), list) else []
    raw_laws = raw_data.get("expected_laws") if isinstance(raw_data.get("expected_laws"), list) else []

    # 匹配库内已有核心法规
    existing_doc_blob = " ".join(f"{r[0] or ''} {r[1] or ''}".lower() for r in existing_docs)
    expected_laws: list[ExpectedLawItem] = []
    for item in raw_laws[:16]:
        if not isinstance(item, dict):
            continue
        dom_raw = str(item.get("domain") or "").strip()
        if dom_raw not in VALID_DOMAINS:
            continue
        l_zh = _clean_user_text(str(item.get("law_name_zh") or ""))[:160]
        l_orig = _clean_user_text(str(item.get("law_name_orig") or ""))[:200]
        if not l_zh and not l_orig:
            continue
        core_zh = re.sub(r"^(?:佛历|公元|西元)?\s*\d{2,4}\s*年(?:第[^号]{1,12}号)?", "", l_zh).strip()
        tokens = [
            tok
            for tok in re.split(r"[\s《》()（）\-/,，]+", f"{core_zh} {l_orig}".lower())
            if len(tok) >= 4
        ]
        in_lib = bool(
            (core_zh and len(core_zh) >= 4 and core_zh.lower() in existing_doc_blob)
            or (l_zh and len(l_zh) >= 4 and l_zh.lower() in existing_doc_blob)
            or (l_orig and len(l_orig) >= 6 and l_orig.lower() in existing_doc_blob)
            or (len(tokens) >= 2 and sum(1 for t in tokens[:4] if t in existing_doc_blob) >= 2)
        )
        expected_laws.append(
            ExpectedLawItem(
                domain=dom_raw,  # type: ignore[arg-type]
                domain_label=DOMAIN_LABELS[dom_raw],  # type: ignore[index]
                law_name_zh=l_zh or l_orig,
                law_name_orig=l_orig,
                authority_zh=_clean_user_text(str(item.get("authority_zh") or ""))[:120],
                already_in_library=in_lib,
            )
        )

    # 第一道确定性门禁：公网 URL 校验 + 非官方域名拦截 + 去重
    drafts: list[dict[str, Any]] = []
    seen_draft_urls: set[str] = set()
    for src in raw_sources:
        if len(drafts) >= MAX_CANDIDATES_PER_DISCOVER:
            break
        if not isinstance(src, dict):
            continue
        raw_url = str(src.get("entry_url") or "").strip()
        if not raw_url:
            continue
        try:
            clean_url = validate_public_http_url(raw_url)
        except ValueError:
            continue
        norm_u = normalise_url(clean_url) or clean_url
        if norm_u in seen_draft_urls:
            continue
        seen_draft_urls.add(norm_u)

        dom_raw = str(src.get("domain") or "").strip()
        if dom_raw not in VALID_DOMAINS:
            dom_raw = target_domains[0]
        reg_doms: list[RegulatoryDomain] = [dom_raw]  # type: ignore[list-item]
        for rd in src.get("regulatory_domains") or []:
            if isinstance(rd, str) and rd in VALID_DOMAINS and rd not in reg_doms:
                reg_doms.append(rd)  # type: ignore[arg-type]

        lang_raw = str(src.get("language") or "en").strip().lower()
        if not _LANG_RE.match(lang_raw):
            lang_raw = "en"
        dtype_raw = str(src.get("document_type") or "LAW").strip().upper()
        if dtype_raw not in VALID_DOC_TYPES:
            dtype_raw = "LAW"

        terms_raw = str(src.get("terms_url") or "").strip() or None
        if terms_raw:
            try:
                terms_raw = validate_public_http_url(terms_raw)
            except ValueError:
                terms_raw = None

        kws = [
            _clean_user_text(str(k))[:40]
            for k in (src.get("keywords") or [])
            if isinstance(k, str) and k.strip()
        ][:10]
        kws = [k for k in kws if k]

        pub_zh = _clean_user_text(str(src.get("publisher_zh") or ""))[:220]
        pub_orig = _clean_user_text(str(src.get("publisher_orig") or ""))[:220]
        publisher = pub_zh or pub_orig or _norm_host(norm_u)

        # 合并多职能主管部委的明确板块信号（如“交通与电信部”同时涵盖 telecom 与 vehicle，避免宽泛词误伤）
        pub_blob = f"{publisher} {pub_orig}".lower()
        multidomain_hints: dict[RegulatoryDomain, tuple[str, ...]] = {
            "personal_data": ("个人数据", "个人信息", "数据保护", "隐私保护", "data protection", "personal data"),
            "cybersecurity": ("网络安全", "网信", "信息安全", "cybersecurity", "cyber security", "ciberseguridad"),
            "telecom": ("电信", "通信", "无线电", "频谱", "telecom", "telekom", "telecomm", "communications"),
            "vehicle": ("交通", "车辆", "汽车", "机动车", "自动驾驶", "transport", "vehicle", "motor", "road traffic"),
        }
        for dom_key, hints in multidomain_hints.items():
            if dom_key not in reg_doms and any(h in pub_blob for h in hints):
                reg_doms.append(dom_key)

        core_laws = [
            _clean_user_text(str(x))[:180]
            for x in (src.get("expected_core_laws") or [])
            if isinstance(x, str) and x.strip()
        ][:6]

        already = norm_u in existing_urls or (
            _norm_host(norm_u) in existing_hosts and len(urlsplit(norm_u).path.strip("/")) <= 3
        )
        non_official = is_blocked_non_official_host(norm_u)
        drafts.append(
            {
                "domain": dom_raw,
                "regulatory_domains": reg_doms,
                "publisher": publisher,
                "publisher_orig": pub_orig,
                "entry_url": norm_u,
                "terms_url": terms_raw,
                "language": lang_raw,
                "document_type": dtype_raw,
                "keywords": kws,
                "expected_core_laws": core_laws,
                "rationale": _clean_user_text(str(src.get("rationale_zh") or ""))[:300],
                "already_exists": already,
                "non_official": non_official,
            }
        )

    # 第二道门禁：联网合规探活 + 真实页面配置精修 + 不入库试采预览
    probe_results: dict[int, tuple[ProbePreviewOut, bytes | None]] = {}
    if probe_live and drafts:
        sem = asyncio.Semaphore(4)
        client: httpx.AsyncClient | None = None
        fallback: httpx.AsyncClient | None = None
        if fetcher_factory is None:
            client, fallback = make_probe_clients()

        async def _probe_one(idx: int, d: dict[str, Any]) -> None:
            if d["non_official"]:
                return
            async with sem:
                fetcher = (
                    fetcher_factory()
                    if fetcher_factory is not None
                    else build_probe_fetcher(client, fallback)  # type: ignore[arg-type]
                )
                init_cfg = SiteConfig(
                    keywords=d["keywords"],
                    extensions=[".pdf"],
                    regulatory_domains=d["regulatory_domains"],
                    country_name_zh=cname_zh,
                    country_name_orig=cname_orig,
                )
                probe_results[idx] = await probe_and_preview_url(
                    fetcher,
                    d["entry_url"],
                    strategy=Strategy.INDEX_PAGE,
                    config=init_cfg,
                    auto_suggest=True,
                )

        try:
            await asyncio.gather(*(_probe_one(i, d) for i, d in enumerate(drafts)))
        finally:
            if client is not None:
                await client.aclose()
            if fallback is not None:
                await fallback.aclose()

        # 对真实连通的 HTML 页面做一次合并精修，再立即用 extract_links 实测验证
        reachable_samples: list[dict[str, Any]] = []
        for idx, (pr, html_bytes) in probe_results.items():
            if pr.reachable and html_bytes:
                p_title, inv = _extract_page_link_inventory(html_bytes, pr.final_url, limit=25)
                if inv:
                    reachable_samples.append(
                        {
                            "index": idx,
                            "domain": drafts[idx]["domain"],
                            "publisher": drafts[idx]["publisher"],
                            "final_url": pr.final_url,
                            "page_title": p_title,
                            "inventory": inv,
                            "html_bytes": html_bytes,
                        }
                    )
        refined_map = await _refine_reachable_configs_with_llm(reachable_samples)
        for sample in reachable_samples:
            idx = sample["index"]
            refined = refined_map.get(idx)
            if not refined:
                continue
            pr, html_bytes = probe_results[idx]
            if not html_bytes:
                continue
            r_strategy = str(refined.get("strategy") or "").upper()
            r_manual = bool(refined.get("recommend_manual", False))
            reason = _clean_user_text(str(refined.get("reason_zh") or ""))
            if r_manual or r_strategy == "DIRECT":
                # 模型审阅真实链接样本后确认该页仅为首页导航/维护页/新闻，降级为 30 天人工核查，避免误配噪声爬虫
                summary = "官网可连通，但当前页主要为首页导航或新闻资讯，暂未发现直接法规列表；建议改填具体法规栏目页或先设为 30 天人工定期核查"
                if reason:
                    summary = f"官网可连通，但暂不适合自动目录巡检（{reason[:90]}），建议改填具体法规栏目页或先设为 30 天人工定期核查"
                new_cfg = pr.suggested_config.model_copy(
                    update={
                        "manual_check_mode": True,
                        "manual_check_interval_days": MANUAL_CHECK_INTERVAL_DAYS,
                        "manual_check_reason": (
                            f"官方网站当前页不含直接法规文件列表（{reason[:120]}），实行每 30 天人工定期核查"
                            if reason
                            else "官方网站当前页需站内检索获取法规正文，实行每 30 天人工定期核查"
                        )[:500],
                    }
                )
                probe_results[idx] = (
                    pr.model_copy(
                        update={
                            "probe_status": "manual_recommended",
                            "probe_summary": summary,
                            "recommended_strategy": Strategy.DIRECT,
                            "recommended_manual_mode": True,
                            "suggested_config": new_cfg,
                            "preview_links": [],
                            "total_matched_links": 0,
                        }
                    ),
                    html_bytes,
                )
            elif r_strategy == "INDEX_PAGE" and not r_manual:
                raw_exts = refined.get("extensions") or [".pdf"]
                clean_exts = [
                    str(e).lower().strip()
                    for e in raw_exts
                    if isinstance(e, str) and re.fullmatch(r"\.[a-z0-9]{1,8}", e.lower().strip())
                ] or [".pdf"]
                raw_kws = [
                    str(k).strip()[:40]
                    for k in (refined.get("keywords") or [])
                    if isinstance(k, str) and k.strip()
                ][:10]
                sel = str(refined.get("link_selector") or "a[href]").strip()[:200] or "a[href]"
                allow_extless = bool(refined.get("allow_extensionless_html", False))
                matched = extract_links(
                    html_bytes,
                    pr.final_url,
                    selector=sel,
                    extensions=clean_exts,
                    keywords=raw_kws,
                    allow_extensionless_html=allow_extless,
                )
                # 仅当模型基于真实页面给出的规则确实能试采出真实链接时，才采纳该配置
                if matched:
                    new_cfg = pr.suggested_config.model_copy(
                        update={
                            "link_selector": sel,
                            "extensions": clean_exts,
                            "keywords": raw_kws,
                            "allow_extensionless_html": allow_extless,
                            "manual_check_mode": False,
                        }
                    )
                    summary = f"官网目录页连通正常，试采命中 {len(matched)} 条真实法规链接"
                    if reason:
                        summary = f"{summary}（{reason[:90]}）"
                    probe_results[idx] = (
                        pr.model_copy(
                            update={
                                "probe_status": "reachable_index",
                                "probe_summary": summary,
                                "recommended_strategy": Strategy.INDEX_PAGE,
                                "recommended_manual_mode": False,
                                "suggested_config": new_cfg,
                                "preview_links": [
                                    PreviewLinkOut(
                                        title=c.title or c.url.rsplit("/", 1)[-1][:120], url=c.url
                                    )
                                    for c in matched[:MAX_PREVIEW_LINKS]
                                ],
                                "total_matched_links": len(matched),
                            }
                        ),
                        html_bytes,
                    )

    candidates: list[SmartSourceCandidate] = []
    for idx, d in enumerate(drafts):
        base_cfg = SiteConfig(
            keywords=d["keywords"],
            extensions=[".pdf"],
            regulatory_domains=d["regulatory_domains"],
            country_name_zh=cname_zh,
            country_name_orig=cname_orig,
        )
        if d["non_official"]:
            candidates.append(
                SmartSourceCandidate(
                    domain=d["domain"],
                    domain_label=DOMAIN_LABELS[d["domain"]],
                    regulatory_domains=d["regulatory_domains"],
                    publisher=d["publisher"],
                    publisher_orig=d["publisher_orig"],
                    entry_url=d["entry_url"],
                    final_url=d["entry_url"],
                    terms_url=d["terms_url"],
                    language=d["language"],
                    document_type=d["document_type"],
                    strategy=Strategy.DIRECT,
                    config=base_cfg,
                    recommended_manual_mode=True,
                    probe_status="rejected_non_official",
                    probe_summary="非官方发布机构域名，已自动拦截，不允许入库",
                    expected_core_laws=d["expected_core_laws"],
                    rationale=d["rationale"],
                    already_exists=d["already_exists"],
                    selected_by_default=False,
                )
            )
            continue

        if idx in probe_results:
            pr, _ = probe_results[idx]
            cfg = pr.suggested_config.model_copy(
                update={
                    "regulatory_domains": d["regulatory_domains"],
                    "country_name_zh": cname_zh,
                    "country_name_orig": cname_orig,
                }
            )
            selected = (
                not d["already_exists"]
                and pr.probe_status in ("reachable_index", "reachable_direct", "manual_recommended")
            )
            candidates.append(
                SmartSourceCandidate(
                    domain=d["domain"],
                    domain_label=DOMAIN_LABELS[d["domain"]],
                    regulatory_domains=d["regulatory_domains"],
                    publisher=d["publisher"],
                    publisher_orig=d["publisher_orig"],
                    entry_url=d["entry_url"],
                    final_url=pr.final_url,
                    terms_url=d["terms_url"],
                    language=d["language"],
                    document_type=d["document_type"],
                    strategy=pr.recommended_strategy,
                    config=cfg,
                    recommended_manual_mode=pr.recommended_manual_mode,
                    probe_status=(
                        "unreachable" if pr.probe_status == "blocked" else pr.probe_status
                    ),
                    probe_summary=pr.probe_summary,
                    preview_links=pr.preview_links,
                    total_matched_links=pr.total_matched_links,
                    expected_core_laws=d["expected_core_laws"],
                    rationale=d["rationale"],
                    already_exists=d["already_exists"],
                    selected_by_default=selected,
                )
            )
        else:
            candidates.append(
                SmartSourceCandidate(
                    domain=d["domain"],
                    domain_label=DOMAIN_LABELS[d["domain"]],
                    regulatory_domains=d["regulatory_domains"],
                    publisher=d["publisher"],
                    publisher_orig=d["publisher_orig"],
                    entry_url=d["entry_url"],
                    final_url=d["entry_url"],
                    terms_url=d["terms_url"],
                    language=d["language"],
                    document_type=d["document_type"],
                    strategy=Strategy.INDEX_PAGE,
                    config=base_cfg,
                    recommended_manual_mode=False,
                    probe_status="not_probed",
                    probe_summary="未执行实时联网探活，请保存前点击试采预览核验官网链接",
                    expected_core_laws=d["expected_core_laws"],
                    rationale=d["rationale"],
                    already_exists=d["already_exists"],
                    selected_by_default=not d["already_exists"],
                )
            )

    return SmartDiscoverOut(
        country_code=cc,
        country_name_zh=cname_zh,
        country_name_orig=cname_orig,
        existing_coverage=existing_cov,
        candidates=candidates,
        expected_laws=expected_laws,
        notice=(
            "以上配置草案尚未写入正式监测库，请结合试采预览结果核验官网入口及来源使用条款后一键确认入库；"
            "如遇特殊门户或需单篇补录，随时可通过「新增官方站点」手动录入或「法规入库」单篇上传兜底。"
        ),
    )


async def apply_discovered_sources(
    session: AsyncSession,
    *,
    request: Request,
    principal: Principal,
    body: SmartApplyRequest,
) -> SmartApplyOut:
    """将管理员核验确认后的官方来源配置批量写入监测库（并发幂等锁 + 不可变历史留痕）。"""
    from app.knowledge.history import snapshot
    from app.sources.router import _attach_doc_summaries, invalidate_sites_cache, staggered_next_run

    cc = body.country_code.upper()
    if body.enable_immediately and not body.terms_confirmed:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "请先勾选确认来源使用条款后再立即启用监测；或取消立即启用，先以待确认草案入库",
        )
    note_txt = body.terms_note.strip()
    if body.terms_confirmed and not note_txt:
        note_txt = "管理员经智能发现与试采预览核验官方公开法规发布门户，确认使用条款合规并启用监测"

    now = datetime.now(UTC)
    created_sites: list[SourceSite] = []
    skipped: list[SmartApplySkipped] = []

    for item in body.items:
        norm_url = normalise_url(item.entry_url) or item.entry_url.strip()
        if is_blocked_non_official_host(norm_url):
            skipped.append(
                SmartApplySkipped(
                    publisher=item.publisher,
                    entry_url=norm_url,
                    reason="非官方发布机构域名，已拦截未入库",
                )
            )
            continue

        lock_key = f"source_site:{cc}:{norm_url}"
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
            {"k": lock_key},
        )
        existing = (
            await session.execute(
                select(SourceSite).where(
                    SourceSite.country_code == cc,
                    SourceSite.entry_url == norm_url,
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            # 若已存在站点缺少业务板块标签，温和补齐标签而不覆盖原配置
            ex_cfg = dict(existing.config or {})
            ex_doms = list(ex_cfg.get("regulatory_domains") or [])
            added_doms = [d for d in item.config.regulatory_domains if d not in ex_doms]
            if added_doms:
                ex_cfg["regulatory_domains"] = ex_doms + added_doms
                existing.config = ex_cfg
            skipped.append(
                SmartApplySkipped(
                    publisher=item.publisher,
                    entry_url=norm_url,
                    reason="该国家下已存在相同官方入口站点，已自动跳过避免重复",
                )
            )
            continue

        cfg_dict = item.config.model_dump()
        if body.country_name_zh and not cfg_dict.get("country_name_zh"):
            cfg_dict["country_name_zh"] = body.country_name_zh.strip()
        if body.country_name_orig and not cfg_dict.get("country_name_orig"):
            cfg_dict["country_name_orig"] = body.country_name_orig.strip()

        if item.manual_check_mode:
            cfg_dict["manual_check_mode"] = True
            cfg_dict["manual_check_interval_days"] = (
                int(cfg_dict.get("manual_check_interval_days") or MANUAL_CHECK_INTERVAL_DAYS)
            )
            cfg_dict["manual_checked_at"] = now.isoformat()
            cfg_dict["manual_check_reason"] = (
                (item.manual_check_reason or "").strip()
                or str(cfg_dict.get("manual_check_reason") or "").strip()
                or "官方网站设置自动访问限制或需站内检索，实行每 30 天人工定期核查"
            )[:500]
        else:
            cfg_dict["manual_check_mode"] = False

        site = SourceSite(
            country_code=cc,
            publisher=item.publisher.strip(),
            language=item.language,
            document_type=item.document_type,
            entry_url=norm_url,
            strategy=item.strategy.value,
            config=cfg_dict,
            interval_hours=item.interval_hours,
            terms_url=item.terms_url,
            enabled=bool(body.terms_confirmed and body.enable_immediately),
            terms_status=(
                TermsStatus.APPROVED.value if body.terms_confirmed else TermsStatus.PENDING.value
            ),
            terms_approval_scope="production" if body.terms_confirmed else "legacy",
            terms_note=note_txt if body.terms_confirmed else None,
            terms_decided_by=principal.user_id if body.terms_confirmed else None,
            terms_decided_at=now if body.terms_confirmed else None,
            last_status="success" if (item.manual_check_mode and body.terms_confirmed) else None,
        )
        session.add(site)
        await session.flush()
        if site.enabled and not item.manual_check_mode:
            site.next_run_at = staggered_next_run(site.id, site.interval_hours or 168)
        snapshot(session, site, "smart_source_discovery_apply", principal.user_id)
        created_sites.append(site)

    set_detail(
        request,
        summary=f"智能发现批量登记 {cc} 官方监测站点：新增 {len(created_sites)} 个，跳过 {len(skipped)} 个",
        after={
            "country_code": cc,
            "created_count": len(created_sites),
            "skipped_count": len(skipped),
            "terms_confirmed": body.terms_confirmed,
            "publishers": [s.publisher for s in created_sites],
        },
    )
    await session.commit()
    invalidate_sites_cache()
    attached = await _attach_doc_summaries(session, created_sites)
    return SmartApplyOut(
        created=attached,
        skipped=skipped,
        summary=f"已成功登记 {len(attached)} 个官方监测站点"
        + (f"，另有 {len(skipped)} 项已跳过" if skipped else ""),
    )
