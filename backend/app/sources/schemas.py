import re
import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_validator

from app.ingestion.fetcher import validate_public_http_url
from app.sources.attention import MANUAL_CHECK_INTERVAL_DAYS, attention_of, manual_check_state
from app.sources.models import Strategy

DocumentType = Literal["LAW", "REGULATION", "GUIDANCE", "STANDARD", "FORM", "OTHER"]
RegulatoryDomain = Literal["personal_data", "cybersecurity", "vehicle", "telecom"]
_LANG = re.compile(r"^[a-z]{2,3}(-[A-Za-z]{2,4})?$")


def _clean_no_nul(v: str | None) -> str | None:
    if v is None:
        return None
    if "\x00" in v:
        raise ValueError("输入内容包含不支持的控制字符")
    return v


class SiteConfig(BaseModel):
    """采集规则。只允许这些键,避免把任意内容塞进配置。"""

    model_config = ConfigDict(extra="forbid")

    keywords: list[str] = Field(default_factory=list, max_length=50)
    extensions: list[str] = Field(default_factory=lambda: [".pdf"], max_length=10)
    link_selector: str = Field(default="a[href]", max_length=200)
    next_selector: str | None = Field(default=None, max_length=200)
    max_pages: int = Field(default=1, ge=1, le=20)
    max_candidates: int = Field(default=200, ge=1, le=500)
    allow_extensionless_html: bool = False
    regulatory_domains: list[RegulatoryDomain] = Field(default_factory=list, max_length=4)
    country_name_zh: str | None = Field(default=None, max_length=80)
    country_name_orig: str | None = Field(default=None, max_length=120)
    manual_check_mode: bool = False
    manual_check_interval_days: int = Field(default=MANUAL_CHECK_INTERVAL_DAYS, ge=1, le=365)
    manual_checked_at: str | None = Field(default=None, max_length=64)
    manual_check_reason: str | None = Field(default=None, max_length=500)

    @field_validator("extensions")
    @classmethod
    def _ext(cls, v: list[str]) -> list[str]:
        out = []
        for e in v:
            e = e.lower().strip()
            if not re.fullmatch(r"\.[a-z0-9]{1,8}", e):
                raise ValueError(f"扩展名不合法: {e}")
            out.append(e)
        return out

    @field_validator("regulatory_domains")
    @classmethod
    def _dedupe_domains(cls, v: list[RegulatoryDomain]) -> list[RegulatoryDomain]:
        seen: list[RegulatoryDomain] = []
        for d in v:
            if d not in seen:
                seen.append(d)
        return seen

    @field_validator(
        "link_selector",
        "next_selector",
        "country_name_zh",
        "country_name_orig",
        "manual_check_reason",
    )
    @classmethod
    def _no_nul(cls, v: str | None) -> str | None:
        return _clean_no_nul(v)


def _check_url(v: str) -> str:
    try:
        return validate_public_http_url(v)
    except ValueError as e:
        raise ValueError(str(e)) from None


class SiteCreate(BaseModel):
    country_code: str = Field(pattern=r"^[A-Z]{2}$")
    publisher: str = Field(min_length=1, max_length=255)
    language: str = Field(max_length=8)
    document_type: DocumentType
    entry_url: str = Field(max_length=1024)
    strategy: Strategy = Strategy.INDEX_PAGE
    config: SiteConfig = Field(default_factory=SiteConfig)
    interval_hours: int = Field(default=168, ge=1, le=24 * 90)
    terms_url: str | None = Field(default=None, max_length=1024)

    @field_validator("language")
    @classmethod
    def _lang(cls, v: str) -> str:
        if not _LANG.match(v):
            raise ValueError("语言代码不合法,例如 en / ar / fr / zh")
        return v

    @field_validator("entry_url")
    @classmethod
    def _entry(cls, v: str) -> str:
        return _check_url(v)

    @field_validator("terms_url")
    @classmethod
    def _terms(cls, v: str | None) -> str | None:
        return _check_url(v) if v else v


class SitePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    publisher: str | None = Field(default=None, min_length=1, max_length=255)
    config: SiteConfig | None = None
    interval_hours: int | None = Field(default=None, ge=1, le=24 * 90)
    enabled: bool | None = None
    terms_url: str | None = Field(default=None, max_length=1024)

    @field_validator("terms_url")
    @classmethod
    def _terms(cls, v: str | None) -> str | None:
        return _check_url(v) if v else v


class TermsDecision(BaseModel):
    status: Literal["approved", "rejected"]
    approval_scope: Literal["development", "production"] = "development"
    note: str = Field(min_length=1, max_length=2000)  # 必须写明依据,留痕


class ManualCheckConfirm(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled_manual_mode: bool = True
    interval_days: int = Field(default=MANUAL_CHECK_INTERVAL_DAYS, ge=1, le=365)
    note: str | None = Field(default=None, max_length=500)


class AutoUpdateWindowPatch(BaseModel):
    """管理员启停全局后台自动采集与补译限时窗口（单次最长 72 小时，到期自动恢复关闭）。"""

    model_config = ConfigDict(extra="forbid")

    enabled: bool
    hours: int = Field(default=72, ge=1, le=72)


class AutoUpdateWindowOut(BaseModel):
    active: bool
    enabled_until: datetime | None = None
    remaining_seconds: int = 0
    duration_hours: int = 72
    updated_by_name: str | None = None
    updated_at: datetime | None = None
    can_manage: bool = False


class SiteOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    country_code: str
    publisher: str
    language: str
    document_type: str
    entry_url: str
    strategy: str
    config: dict[str, Any]
    enabled: bool
    interval_hours: int
    next_run_at: datetime | None
    last_run_at: datetime | None
    last_status: str | None
    consecutive_failures: int
    terms_status: str
    terms_url: str | None
    terms_note: str | None
    terms_approval_scope: str = "legacy"
    terms_decided_by: uuid.UUID | None
    terms_decided_at: datetime | None
    document_count: int = 0
    sample_titles: list[str] = Field(default_factory=list)
    doc_types: list[str] = Field(default_factory=list)
    latest_discovered_at: datetime | None = None
    auto_window_active: bool = Field(default=True, exclude=True)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def can_crawl(self) -> bool:
        from app.sources.permissions import terms_permit_crawl

        return terms_permit_crawl(self)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def attention(self) -> str | None:
        cfg = self.config or {}
        return attention_of(
            enabled=self.enabled,
            terms_status=self.terms_status,
            consecutive_failures=self.consecutive_failures,
            last_run_at=self.last_run_at,
            interval_hours=self.interval_hours,
            now=datetime.now(UTC),
            manual_check_mode=bool(cfg.get("manual_check_mode", False)),
            manual_checked_at=cfg.get("manual_checked_at"),
            manual_check_interval_days=int(
                cfg.get("manual_check_interval_days") or MANUAL_CHECK_INTERVAL_DAYS
            ),
            auto_window_active=self.auto_window_active,
            can_crawl=self.can_crawl,
        )

    @computed_field  # type: ignore[prop-decorator]
    @property
    def manual_check_mode(self) -> bool:
        return bool((self.config or {}).get("manual_check_mode", False))

    @computed_field  # type: ignore[prop-decorator]
    @property
    def manual_checked_at(self) -> datetime | None:
        return manual_check_state(self.config, datetime.now(UTC))[2]

    @computed_field  # type: ignore[prop-decorator]
    @property
    def manual_next_due_at(self) -> datetime | None:
        return manual_check_state(self.config, datetime.now(UTC))[3]

    @computed_field  # type: ignore[prop-decorator]
    @property
    def manual_due(self) -> bool:
        if not self.enabled or self.terms_status != "approved":
            return False
        return manual_check_state(self.config, datetime.now(UTC))[4]


class RunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    trigger: str
    started_at: datetime
    finished_at: datetime | None
    status: str
    pages_read: int
    links_found: int
    documents_new: int
    versions_new: int
    errors: int
    message: str | None

    @field_validator("message", mode="after")
    @classmethod
    def _scrub_run_msg(cls, v: str | None) -> str | None:
        from app.ingestion.router import clean_admin_process_text

        return clean_admin_process_text(v)


class DomainCoverageCell(BaseModel):
    domain: RegulatoryDomain
    label: str
    doc_count: int = 0
    site_count: int = 0
    status: Literal["covered", "docs_only", "site_only", "missing"]
    sample_publishers: list[str] = Field(default_factory=list)


class CountryCoverageRow(BaseModel):
    country_code: str
    country_name: str
    total_docs: int = 0
    total_monitor_sites: int = 0
    index_site_count: int = 0
    manual_site_count: int = 0
    covered_domains: int = 0
    missing_domains: list[RegulatoryDomain] = Field(default_factory=list)
    domains: dict[RegulatoryDomain, DomainCoverageCell]


class CoverageMatrixOut(BaseModel):
    total_countries: int = 0
    fully_covered_countries: int = 0
    gap_countries: int = 0
    rows: list[CountryCoverageRow] = Field(default_factory=list)


class PreviewLinkOut(BaseModel):
    title: str
    url: str


class ProbePreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entry_url: str = Field(min_length=8, max_length=1024)
    strategy: Strategy = Strategy.INDEX_PAGE
    config: SiteConfig = Field(default_factory=SiteConfig)
    auto_suggest: bool = False

    @field_validator("entry_url")
    @classmethod
    def _entry_url(cls, v: str) -> str:
        _clean_no_nul(v)
        return _check_url(v)


class ProbePreviewOut(BaseModel):
    entry_url: str
    final_url: str
    reachable: bool = False
    robots_allowed: bool = False
    probe_status: Literal[
        "reachable_index",
        "reachable_direct",
        "manual_recommended",
        "unreachable",
        "blocked",
    ]
    probe_summary: str
    recommended_strategy: Strategy = Strategy.INDEX_PAGE
    recommended_manual_mode: bool = False
    suggested_config: SiteConfig
    preview_links: list[PreviewLinkOut] = Field(default_factory=list)
    total_matched_links: int = 0
    page_title: str | None = None


class SmartDiscoverRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    country: str = Field(min_length=1, max_length=80)
    domains: list[RegulatoryDomain] = Field(default_factory=list, max_length=4)
    only_missing: bool = False
    probe_live: bool = True

    @field_validator("country")
    @classmethod
    def _country_clean(cls, v: str) -> str:
        _clean_no_nul(v)
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("请填写目标国家名称或两字母国家代码")
        return cleaned


class ExpectedLawItem(BaseModel):
    domain: RegulatoryDomain
    domain_label: str
    law_name_zh: str
    law_name_orig: str = ""
    authority_zh: str = ""
    already_in_library: bool = False


class SmartSourceCandidate(BaseModel):
    domain: RegulatoryDomain
    domain_label: str
    regulatory_domains: list[RegulatoryDomain] = Field(default_factory=list)
    publisher: str
    publisher_orig: str = ""
    entry_url: str
    final_url: str
    terms_url: str | None = None
    language: str = "en"
    document_type: DocumentType = "LAW"
    strategy: Strategy = Strategy.INDEX_PAGE
    config: SiteConfig = Field(default_factory=SiteConfig)
    recommended_manual_mode: bool = False
    probe_status: Literal[
        "reachable_index",
        "reachable_direct",
        "manual_recommended",
        "unreachable",
        "rejected_non_official",
        "not_probed",
    ]
    probe_summary: str
    preview_links: list[PreviewLinkOut] = Field(default_factory=list)
    total_matched_links: int = 0
    expected_core_laws: list[str] = Field(default_factory=list)
    rationale: str = ""
    already_exists: bool = False
    selected_by_default: bool = True


class SmartDiscoverOut(BaseModel):
    country_code: str
    country_name_zh: str
    country_name_orig: str
    existing_coverage: CountryCoverageRow
    candidates: list[SmartSourceCandidate] = Field(default_factory=list)
    expected_laws: list[ExpectedLawItem] = Field(default_factory=list)
    notice: str


class SmartApplyItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    publisher: str = Field(min_length=1, max_length=255)
    language: str = Field(max_length=8)
    document_type: DocumentType = "LAW"
    entry_url: str = Field(max_length=1024)
    strategy: Strategy = Strategy.INDEX_PAGE
    config: SiteConfig = Field(default_factory=SiteConfig)
    interval_hours: int = Field(default=168, ge=1, le=24 * 90)
    terms_url: str | None = Field(default=None, max_length=1024)
    manual_check_mode: bool = False
    manual_check_reason: str | None = Field(default=None, max_length=500)

    @field_validator("publisher", "manual_check_reason")
    @classmethod
    def _clean_text(cls, v: str | None) -> str | None:
        return _clean_no_nul(v)

    @field_validator("language")
    @classmethod
    def _lang(cls, v: str) -> str:
        if not _LANG.match(v):
            raise ValueError("语言代码不合法，例如 en / ar / fr / zh")
        return v

    @field_validator("entry_url")
    @classmethod
    def _entry(cls, v: str) -> str:
        _clean_no_nul(v)
        return _check_url(v)

    @field_validator("terms_url")
    @classmethod
    def _terms(cls, v: str | None) -> str | None:
        if not v:
            return None
        _clean_no_nul(v)
        return _check_url(v)


class SmartApplyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    country_code: str = Field(pattern=r"^[A-Z]{2}$")
    country_name_zh: str | None = Field(default=None, max_length=80)
    country_name_orig: str | None = Field(default=None, max_length=120)
    terms_confirmed: bool = False
    terms_note: str = Field(default="", max_length=2000)
    enable_immediately: bool = True
    items: list[SmartApplyItem] = Field(min_length=1, max_length=20)

    @field_validator("country_name_zh", "country_name_orig", "terms_note")
    @classmethod
    def _clean_fields(cls, v: str | None) -> str | None:
        return _clean_no_nul(v)


class SmartApplySkipped(BaseModel):
    publisher: str
    entry_url: str
    reason: str


class SmartApplyOut(BaseModel):
    created: list[SiteOut] = Field(default_factory=list)
    skipped: list[SmartApplySkipped] = Field(default_factory=list)
    summary: str
