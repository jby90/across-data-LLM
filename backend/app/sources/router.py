import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Literal
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import and_, not_, or_, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import set_detail
from app.core.db import get_session
from app.iam.deps import Principal, require_platform_admin, require_super_admin
from app.iam.models import Role, User
from app.ingestion.models import Document, DocumentVersion
from app.sources.discover import (
    apply_discovered_sources,
    build_coverage_matrix,
    build_probe_fetcher,
    make_probe_clients,
    probe_and_preview_url,
    smart_discover_sources,
)
from app.sources.models import AutoUpdateWindow, CrawlRun, SourceSite, TermsStatus
from app.sources.permissions import terms_permit_crawl
from app.sources.schemas import (
    AutoUpdateWindowOut,
    AutoUpdateWindowPatch,
    CoverageMatrixOut,
    ManualCheckConfirm,
    ProbePreviewOut,
    ProbePreviewRequest,
    RunOut,
    SiteCreate,
    SiteOut,
    SitePatch,
    SmartApplyOut,
    SmartApplyRequest,
    SmartDiscoverOut,
    SmartDiscoverRequest,
    TermsDecision,
)

router = APIRouter(prefix="/api/admin/sites", tags=["sources"])

_SHARED_CDN_HOSTS = frozenset({"isomer-user-content.by.gov.sg"})
_SITES_CACHE: dict[tuple[str, str], tuple[float, list[SiteOut]]] = {}
_SITES_CACHE_TTL_SEC = 20.0


def invalidate_sites_cache() -> None:
    _SITES_CACHE.clear()
    try:
        from app.iam.cockpit_router import _KB_POSTURE_CACHE

        _KB_POSTURE_CACHE.clear()
    except Exception:  # noqa: BLE001
        pass


def staggered_next_run(site_id: uuid.UUID, interval_hours: int = 168) -> datetime:
    """Spread weekly (168h) site crawls evenly across the window to protect memory."""
    span = max(1, min(interval_hours, 168))
    offset_minutes = (site_id.int % (span * 60))
    return datetime.now(UTC) + timedelta(minutes=offset_minutes)


def _norm_host(url: str | None) -> str:
    if not url:
        return ""
    host = (urlparse(url).hostname or "").lower().strip(".")
    if host.startswith("www."):
        host = host[4:]
    for prefix in ("digital.", "cms.", "assets."):
        if host.startswith(prefix):
            host = host[len(prefix) :]
    if host in _SHARED_CDN_HOSTS:
        return ""
    return host


async def site_document_filter(session: AsyncSession, site_id: uuid.UUID):
    """Build a SQLAlchemy filter matching documents directly under `site_id` or, when `site_id` is
    a portal or deduplicated single-file import with zero direct rows, the matching publisher/domain
    or URL documents in the same country so `/admin/sites` counts and `/admin/documents?site_id=...`
    drill-down agree 1-to-1."""
    site = await session.get(SourceSite, site_id)
    if site is None:
        return Document.site_id == site_id
    direct_cnt = len(
        (
            await session.scalars(select(Document.id).where(Document.site_id == site_id).limit(1))
        ).all()
    )
    if direct_cnt > 0:
        return Document.site_id == site_id
    is_single_import = site.strategy == "DIRECT" and not site.enabled
    if is_single_import:
        return and_(
            Document.country_code == site.country_code,
            or_(Document.site_id == site_id, Document.source_url == site.entry_url),
        )
    host = _norm_host(site.entry_url)
    sibling_sites = (
        await session.scalars(
            select(SourceSite).where(SourceSite.country_code == site.country_code)
        )
    ).all()
    matched_site_ids = {
        st.id
        for st in sibling_sites
        if st.id == site.id
        or st.publisher == site.publisher
        or (host and _norm_host(st.entry_url) == host)
    }
    conds = [Document.site_id.in_(matched_site_ids)]
    if host:
        conds.append(Document.source_url.ilike(f"%{host}%"))
    return and_(Document.country_code == site.country_code, or_(*conds))


async def _get_site(session: AsyncSession, site_id: uuid.UUID) -> SourceSite:
    site = await session.get(SourceSite, site_id)
    if site is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "站点不存在")
    return site


async def _attach_doc_summaries(session: AsyncSession, sites: list[SourceSite]) -> list[SiteOut]:
    if not sites:
        return []
    countries = {s.country_code for s in sites if s.country_code}
    all_country_sites = (
        list(
            (
                await session.scalars(
                    select(SourceSite).where(SourceSite.country_code.in_(countries))
                )
            ).all()
        )
        if countries
        else list(sites)
    )
    from app.ingestion.safety import document_available

    site_map = {st.id: st for st in all_country_sites}
    rows = (
        await session.execute(
            select(
                Document.id,
                Document.country_code,
                Document.site_id,
                Document.source_url,
                Document.title,
                Document.title_zh,
                Document.document_type,
                Document.discovered_at,
            )
            .where(
                Document.country_code.in_(countries),
                Document.relevance.notin_(("irrelevant", "out_of_scope")),
                document_available(),
            )
            .order_by(Document.discovered_at.desc(), Document.id)
        )
    ).all()

    by_site: dict[uuid.UUID, list[tuple]] = {}
    by_url: dict[tuple[str, str], list[tuple]] = {}
    by_pub: dict[tuple[str, str], list[tuple]] = {}
    by_host: dict[tuple[str, str], list[tuple]] = {}

    for row in rows:
        _did, cc, sid, src_url, _title, _title_zh, _dtype, _disc = row
        by_site.setdefault(sid, []).append(row)
        if src_url:
            by_url.setdefault((cc, src_url), []).append(row)
        owner_site = site_map.get(sid)
        if owner_site and owner_site.publisher:
            by_pub.setdefault((cc, owner_site.publisher), []).append(row)
        for h in {_norm_host(src_url), _norm_host(owner_site.entry_url if owner_site else None)}:
            if h:
                by_host.setdefault((cc, h), []).append(row)

    def _summarize(doc_rows: list[tuple], default_dtype: str | None):
        seen_ids = set()
        titles: list[str] = []
        dtypes: list[str] = []
        latest_dt: datetime | None = None
        for did, _cc, _sid, _url, title, title_zh, doc_type, discovered_at in doc_rows:
            if did in seen_ids:
                continue
            seen_ids.add(did)
            display_title = (title_zh or title or "").strip() or title
            if display_title and len(titles) < 3 and display_title not in titles:
                titles.append(display_title)
            norm_dtype = str(doc_type or "").strip().upper()
            if norm_dtype and norm_dtype != "OTHER" and norm_dtype not in dtypes:
                dtypes.append(norm_dtype)
            if discovered_at and (latest_dt is None or discovered_at > latest_dt):
                latest_dt = discovered_at
        norm_default = str(default_dtype or "").strip().upper()
        if not dtypes and norm_default:
            dtypes = [norm_default]
        return len(seen_ids), titles, dtypes, latest_dt

    from app.sources.attention import is_global_auto_window_active

    auto_active = await is_global_auto_window_active(session, datetime.now(UTC))
    out: list[SiteOut] = []
    for s in sites:
        item = SiteOut.model_validate(s)
        item.auto_window_active = auto_active
        matched = list(by_site.get(s.id, []))
        if not matched:
            is_single_import = s.strategy == "DIRECT" and not s.enabled
            if is_single_import:
                matched = list(by_url.get((s.country_code, s.entry_url), []))
            else:
                host = _norm_host(s.entry_url)
                matched = list(by_pub.get((s.country_code, s.publisher), []))
                if host:
                    matched = matched + list(by_host.get((s.country_code, host), []))
        cnt, s_titles, s_dtypes, s_latest = _summarize(matched, s.document_type)
        item.document_count = cnt
        item.sample_titles = s_titles
        item.doc_types = s_dtypes
        item.latest_discovered_at = s_latest
        out.append(item)
    return out


def _serialize_auto_window(
    row: AutoUpdateWindow | None, *, can_manage: bool, now: datetime | None = None
) -> AutoUpdateWindowOut:
    cur = now or datetime.now(UTC)
    until = row.enabled_until if row is not None else None
    if until is not None and until.tzinfo is None:
        until = until.replace(tzinfo=UTC)
    active = bool(until is not None and until > cur)
    remaining = max(0, int((until - cur).total_seconds())) if active and until is not None else 0
    return AutoUpdateWindowOut(
        active=active,
        enabled_until=until if active else None,
        remaining_seconds=remaining,
        duration_hours=(row.duration_hours if row is not None else 72),
        updated_by_name=row.updated_by_name if row is not None else None,
        updated_at=row.updated_at if row is not None else None,
        can_manage=can_manage,
    )


@router.get(
    "/auto-update-window",
    response_model=AutoUpdateWindowOut,
    summary="查询全局后台自动采集与补译限时窗口状态",
)
async def get_auto_update_window(
    p: Principal = Depends(require_platform_admin),
    session: AsyncSession = Depends(get_session),
) -> AutoUpdateWindowOut:
    row = await session.get(AutoUpdateWindow, "global")
    return _serialize_auto_window(row, can_manage=(p.role == Role.PLATFORM_ADMIN))


@router.post(
    "/auto-update-window",
    response_model=AutoUpdateWindowOut,
    summary="启停全局后台自动采集与补译限时窗口（默认关闭，开启最长 72 小时自动恢复关闭）",
)
async def set_auto_update_window(
    body: AutoUpdateWindowPatch,
    request: Request,
    p: Principal = Depends(require_super_admin),
    session: AsyncSession = Depends(get_session),
) -> AutoUpdateWindowOut:
    now = datetime.now(UTC)
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended('auto_update_window:global', 0))")
    )
    row = await session.get(AutoUpdateWindow, "global")
    was_active = bool(
        row is not None
        and row.enabled_until is not None
        and (
            row.enabled_until
            if row.enabled_until.tzinfo is not None
            else row.enabled_until.replace(tzinfo=UTC)
        )
        > now
    )
    actor = await session.get(User, p.user_id)
    actor_name = (actor.display_name if actor and actor.display_name else None) or "超级管理员"
    if row is None:
        row = AutoUpdateWindow(key="global")
        session.add(row)
    if body.enabled:
        row.enabled_until = now + timedelta(hours=body.hours)
        row.duration_hours = body.hours
        summary = f"临时开启后台自动采集与补译（限时 {body.hours} 小时，到期自动恢复关闭）"
    else:
        row.enabled_until = None
        summary = "关闭后台自动采集与补译，切换为静默保护状态"
    row.updated_by = p.user_id
    row.updated_by_name = actor_name
    row.updated_at = now
    set_detail(
        request,
        summary=summary,
        before={"active": was_active},
        after={
            "active": body.enabled,
            "duration_hours": body.hours if body.enabled else 0,
            "enabled_until": row.enabled_until.isoformat() if row.enabled_until else None,
        },
    )
    await session.commit()
    invalidate_sites_cache()
    return _serialize_auto_window(row, can_manage=True, now=now)


@router.get("", response_model=list[SiteOut], summary="站点列表")
async def list_sites(
    country_code: str | None = None,
    scope: Literal["monitor", "imports", "all"] = "monitor",
    _: Principal = Depends(require_platform_admin),
    session: AsyncSession = Depends(get_session),
):
    """monitor：入口页与已启用的采集站点（默认每周一次错峰定期巡检）；imports：人工导入单份文件时留下的记录
    （一份文件一条，不会被定期采集）；all：全部。"""
    cache_key = ((country_code or "").upper(), scope)
    cached = _SITES_CACHE.get(cache_key)
    if cached and (time.monotonic() - cached[0]) < _SITES_CACHE_TTL_SEC:
        return cached[1]
    stmt = select(SourceSite).order_by(
        SourceSite.country_code, SourceSite.publisher, SourceSite.entry_url
    )
    single_file = and_(SourceSite.strategy == "DIRECT", SourceSite.enabled.is_(False))
    if scope == "monitor":
        stmt = stmt.where(not_(single_file))
    elif scope == "imports":
        stmt = stmt.where(single_file)
    if country_code:
        stmt = stmt.where(SourceSite.country_code == country_code.upper())
    sites = list((await session.execute(stmt)).scalars().all())
    res = await _attach_doc_summaries(session, sites)
    if len(_SITES_CACHE) >= 32:
        _SITES_CACHE.clear()
    _SITES_CACHE[cache_key] = (time.monotonic(), res)
    return res


@router.post("", response_model=SiteOut, status_code=201, summary="新增站点(默认停用、条款待确认)")
async def create_site(
    body: SiteCreate,
    _: Principal = Depends(require_platform_admin),
    session: AsyncSession = Depends(get_session),
):
    site = SourceSite(
        country_code=body.country_code,
        publisher=body.publisher.strip(),
        language=body.language,
        document_type=body.document_type,
        entry_url=body.entry_url,
        strategy=body.strategy.value,
        config=body.config.model_dump(),
        interval_hours=body.interval_hours,
        terms_url=body.terms_url,
    )
    session.add(site)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "该国家下已存在相同入口地址的站点") from None
    invalidate_sites_cache()
    return (await _attach_doc_summaries(session, [site]))[0]


@router.get(
    "/coverage-matrix",
    response_model=CoverageMatrixOut,
    summary="国家 × 四大业务板块官方来源与法规覆盖矩阵",
)
async def get_coverage_matrix(
    country_code: str | None = None,
    _: Principal = Depends(require_platform_admin),
    session: AsyncSession = Depends(get_session),
) -> CoverageMatrixOut:
    cc = (country_code or "").strip().upper() or None
    if cc is not None and (len(cc) != 2 or not cc.isascii() or not cc.isalpha()):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "国家代码格式不正确，应为两位字母",
        )
    return await build_coverage_matrix(session, country_code=cc)


@router.post(
    "/probe-preview",
    response_model=ProbePreviewOut,
    summary="单站点联网探活与试采预览（不入正式库）",
)
async def preview_source_probe(
    body: ProbePreviewRequest,
    _: Principal = Depends(require_platform_admin),
) -> ProbePreviewOut:
    client, fallback = make_probe_clients()
    try:
        fetcher = build_probe_fetcher(client, fallback)
        out, _ = await probe_and_preview_url(
            fetcher,
            body.entry_url,
            strategy=body.strategy,
            config=body.config,
            auto_suggest=body.auto_suggest,
        )
        return out
    finally:
        await client.aclose()
        if fallback is not None:
            await fallback.aclose()


@router.post(
    "/smart-discover",
    response_model=SmartDiscoverOut,
    summary="按需智能分析目标国家官方来源、联网探活并生成抓取配置草案（不入库）",
)
async def run_smart_discover(
    body: SmartDiscoverRequest,
    _: Principal = Depends(require_platform_admin),
    session: AsyncSession = Depends(get_session),
) -> SmartDiscoverOut:
    return await smart_discover_sources(
        session,
        country_input=body.country,
        domains=body.domains,
        only_missing=body.only_missing,
        probe_live=body.probe_live,
    )


@router.post(
    "/smart-apply",
    response_model=SmartApplyOut,
    status_code=201,
    summary="确认条款并批量登记智能发现的官方监测站点",
)
async def apply_smart_discover(
    body: SmartApplyRequest,
    request: Request,
    p: Principal = Depends(require_platform_admin),
    session: AsyncSession = Depends(get_session),
) -> SmartApplyOut:
    return await apply_discovered_sources(
        session,
        request=request,
        principal=p,
        body=body,
    )


@router.get("/{site_id}", response_model=SiteOut, summary="站点详情")
async def get_site(
    site_id: uuid.UUID,
    _: Principal = Depends(require_platform_admin),
    session: AsyncSession = Depends(get_session),
):
    site = await _get_site(session, site_id)
    return (await _attach_doc_summaries(session, [site]))[0]


@router.patch("/{site_id}", response_model=SiteOut, summary="修改站点(入口地址不可改,需新建)")
async def patch_site(
    site_id: uuid.UUID,
    body: SitePatch,
    _: Principal = Depends(require_platform_admin),
    session: AsyncSession = Depends(get_session),
):
    site = await _get_site(session, site_id)
    data = body.model_dump(exclude_unset=True)
    if data.get("enabled") and not terms_permit_crawl(site):
        raise HTTPException(status.HTTP_409_CONFLICT, "来源使用条款未确认,不能启用")
    if "config" in data and body.config is not None:
        site.config = body.config.model_dump()
    for key in ("publisher", "interval_hours", "terms_url"):
        if key in data and data[key] is not None:
            setattr(site, key, data[key])
    if "enabled" in data and data["enabled"] is not None:
        site.enabled = data["enabled"]
        if site.enabled and site.next_run_at is None:
            site.next_run_at = staggered_next_run(site.id, site.interval_hours or 168)
    await session.commit()
    invalidate_sites_cache()
    return (await _attach_doc_summaries(session, [site]))[0]


@router.post("/{site_id}/terms", response_model=SiteOut, summary="确认/否决来源使用条款")
async def decide_terms(
    site_id: uuid.UUID,
    body: TermsDecision,
    p: Principal = Depends(require_platform_admin),
    session: AsyncSession = Depends(get_session),
):
    site = await _get_site(session, site_id)
    from app.knowledge.history import snapshot

    snapshot(session, site, "before_source_terms_decision", p.user_id)
    site.terms_status = body.status
    site.terms_approval_scope = body.approval_scope
    site.terms_note = body.note.strip()
    site.terms_decided_by = p.user_id
    site.terms_decided_at = datetime.now(UTC)
    snapshot(session, site, "after_source_terms_decision", p.user_id)
    if body.status != TermsStatus.APPROVED.value:
        site.enabled = False  # 条款被否决:立即停用
    await session.commit()
    invalidate_sites_cache()
    return (await _attach_doc_summaries(session, [site]))[0]


@router.post(
    "/{site_id}/manual-check",
    response_model=SiteOut,
    summary="确认完成防爬官网人工定期核查或切换自动/人工核查模式",
)
async def confirm_manual_check(
    site_id: uuid.UUID,
    body: ManualCheckConfirm,
    request: Request,
    p: Principal = Depends(require_platform_admin),
    session: AsyncSession = Depends(get_session),
) -> SiteOut:
    site = await _get_site(session, site_id)
    if body.enabled_manual_mode and site.terms_status != TermsStatus.APPROVED.value:
        raise HTTPException(status.HTTP_409_CONFLICT, "来源使用条款未确认，不能启用人工定期核查")
    from app.knowledge.history import snapshot

    now = datetime.now(UTC)
    before_cfg = dict(site.config or {})
    snapshot(session, site, "before_source_manual_check", p.user_id)
    next_cfg = dict(site.config or {})
    if body.enabled_manual_mode:
        next_cfg["manual_check_mode"] = True
        next_cfg["manual_check_interval_days"] = body.interval_days
        next_cfg["manual_checked_at"] = now.isoformat()
        reason_txt = (
            (body.note or "").strip()
            or str(next_cfg.get("manual_check_reason") or "").strip()
            or "官方网站设置自动访问限制，实行每 30 天人工定期核查"
        )
        next_cfg["manual_check_reason"] = reason_txt[:500]
        site.config = next_cfg
        site.enabled = True
        site.run_requested = False
        site.consecutive_failures = 0
        site.last_status = "success"
        # Clear stale revisit block notes on already-parsed documents under this site
        parsed_docs_subq = (
            select(DocumentVersion.document_id)
            .where(DocumentVersion.state == "parsed")
            .distinct()
        )
        doc_filter = await site_document_filter(session, site_id)
        await session.execute(
            update(Document)
            .where(
                doc_filter,
                Document.id.in_(parsed_docs_subq),
                Document.last_error.is_not(None),
            )
            .values(last_error=None)
        )
        summary = f"确认官方站点“{site.publisher}”完成人工定期核查（周期 {body.interval_days} 天）"
    else:
        next_cfg["manual_check_mode"] = False
        site.config = next_cfg
        if site.enabled:
            site.next_run_at = staggered_next_run(site.id, site.interval_hours or 168)
        summary = f"恢复官方站点“{site.publisher}”为后台自动巡检模式"
    snapshot(session, site, "after_source_manual_check", p.user_id)
    set_detail(
        request,
        summary=summary,
        before={"manual_check_mode": before_cfg.get("manual_check_mode", False)},
        after={
            "manual_check_mode": next_cfg.get("manual_check_mode", False),
            "manual_checked_at": next_cfg.get("manual_checked_at"),
            "interval_days": next_cfg.get("manual_check_interval_days"),
        },
    )
    await session.commit()
    invalidate_sites_cache()
    return (await _attach_doc_summaries(session, [site]))[0]


@router.post("/{site_id}/run", status_code=202, summary="请求立即抓取(由 worker 执行)")
async def run_now(
    site_id: uuid.UUID,
    _: Principal = Depends(require_platform_admin),
    session: AsyncSession = Depends(get_session),
):
    site = await _get_site(session, site_id)
    if not terms_permit_crawl(site):
        raise HTTPException(status.HTTP_409_CONFLICT, "来源使用条款未确认,不能抓取")
    if not site.enabled:
        raise HTTPException(status.HTTP_409_CONFLICT, "站点已停用")
    site.run_requested = True
    site.next_run_at = datetime.now(UTC)
    await session.commit()
    invalidate_sites_cache()
    return Response(status_code=status.HTTP_202_ACCEPTED)


@router.get("/{site_id}/runs", response_model=list[RunOut], summary="运行记录")
async def list_runs(
    site_id: uuid.UUID,
    _: Principal = Depends(require_platform_admin),
    session: AsyncSession = Depends(get_session),
):
    await _get_site(session, site_id)
    stmt = (
        select(CrawlRun)
        .where(CrawlRun.site_id == site_id)
        .order_by(CrawlRun.started_at.desc())
        .limit(50)
    )
    return (await session.execute(stmt)).scalars().all()


@router.delete("/{site_id}", status_code=status.HTTP_200_OK, summary="删除站点及关联抓取记录")
async def delete_site(
    site_id: uuid.UUID,
    _: Principal = Depends(require_platform_admin),
    session: AsyncSession = Depends(get_session),
) -> dict[str, str]:
    site = await _get_site(session, site_id)
    has_docs = await session.scalar(select(Document.id).where(Document.site_id == site_id).limit(1))
    if has_docs is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "该站点下已有入库归档法规与采集存证记录，为保障法规溯源链完整，请停用站点而非直接删除",
        )
    await session.delete(site)
    await session.commit()
    invalidate_sites_cache()
    return {"deleted_site_id": str(site_id), "country_code": site.country_code}
