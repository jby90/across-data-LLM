"""站点调度:基于 PostgreSQL 的到期领取(FOR UPDATE SKIP LOCKED),多 worker 安全,无需额外中间件。"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.ingestion.archive import ArchiveStore
from app.ingestion.fetcher import PoliteFetcher
from app.ingestion.ocr import OcrEngine, release_native_memory
from app.ingestion.pipeline import ingest_site
from app.sources.models import AutoUpdateWindow, RunStatus, SourceSite, TermsStatus

log = logging.getLogger(__name__)

# 领取后先把 next_run_at 推后一个租约期:worker 中途崩溃,租约到期后会被重新领取
LEASE = timedelta(minutes=30)
BACKOFF_BASE = timedelta(minutes=15)

SessionFactory = async_sessionmaker[AsyncSession]


def _now() -> datetime:
    return datetime.now(UTC)


async def is_auto_update_window_active(
    sf: SessionFactory, now: datetime | None = None
) -> tuple[bool, datetime | None]:
    """检查全局后台自动采集与补译 72 小时限时窗口是否处于有效开启期内（默认关闭）。"""
    cur = now or _now()
    async with sf() as s:
        row = await s.get(AutoUpdateWindow, "global")
        if row is None or row.enabled_until is None:
            return False, None
        until = row.enabled_until
        if until.tzinfo is None:
            until = until.replace(tzinfo=UTC)
        return until > cur, until


async def claim_due_site(
    sf: SessionFactory, now: datetime | None = None, *, manual_only: bool = False
) -> tuple[uuid.UUID, str] | None:
    """领取一个到期站点。返回 (站点 id, 触发方式) 或 None。

    当 ``manual_only=True``（全局总开关处于关闭静默状态）时，仅放行管理员手动点选“立即检查”的站点，
    不自动拉起定期巡检。
    """
    now = now or _now()
    async with sf() as s:
        filters = [
            SourceSite.enabled.is_(True),
            SourceSite.terms_status == TermsStatus.APPROVED.value,
            (SourceSite.terms_approval_scope == "production")
            if get_settings().env != "dev"
            else True,
            SourceSite.next_run_at.is_not(None),
            SourceSite.next_run_at <= now,
        ]
        if manual_only:
            filters.append(SourceSite.run_requested.is_(True))
        else:
            filters.append(
                or_(
                    SourceSite.run_requested.is_(True),
                    func.coalesce(SourceSite.config["manual_check_mode"].astext, "false")
                    != "true",
                )
            )
        site = (
            await s.execute(
                select(SourceSite)
                .where(*filters)
                .order_by(SourceSite.next_run_at)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
        ).scalar_one_or_none()
        if site is None:
            return None
        trigger = "manual" if site.run_requested else "schedule"
        site.run_requested = False
        site.next_run_at = now + LEASE
        await s.commit()
        return site.id, trigger


def compute_next_run(
    now: datetime, *, interval_hours: int, status: str | None, consecutive_failures: int
) -> datetime:
    interval = timedelta(hours=interval_hours)
    if status == RunStatus.FAILED.value and consecutive_failures > 0:
        backoff = BACKOFF_BASE * (2 ** (consecutive_failures - 1))
        return now + min(interval, backoff)
    return now + interval


async def run_due_once(
    sf: SessionFactory,
    make_fetcher: Callable[[], PoliteFetcher],
    archive: ArchiveStore,
    *,
    now_fn: Callable[[], datetime] = _now,
    ocr: OcrEngine | None = None,
    respect_auto_window: bool = False,
) -> int:
    """把当前所有到期站点各跑一次,返回运行次数。

    当 ``respect_auto_window=True``（后台常驻模式）且全局 72 小时自动更新窗口未开启或已到期时：
    - 仅执行管理员手动点选的“立即检查”任务；
    - 自动巡检、定时舆情采集、定时周报与后台自动补译全部静默跳过，实现零后台额度消耗。
    """
    runs = 0
    while True:
        auto_active = True
        if respect_auto_window:
            auto_active, _ = await is_auto_update_window_active(sf, now_fn())
        claimed = await claim_due_site(sf, now_fn(), manual_only=not auto_active)
        if claimed is None:
            if not auto_active:
                return runs
            try:
                from app.opinion.collect import run_due_opinion_collect_if_needed

                await run_due_opinion_collect_if_needed(sf, make_fetcher, now=now_fn())
            except Exception:  # noqa: BLE001
                log.exception("舆情定时采集检查异常")
            try:
                from app.opinion.weekly_digest import run_due_digest_if_needed

                await run_due_digest_if_needed(sf, now_fn())
            except Exception:  # noqa: BLE001
                log.exception("周报调度检查异常")
            try:
                from app.knowledge.auto_translate import (
                    run_due_translation_compensator_if_needed,
                )

                await run_due_translation_compensator_if_needed(sf, now=now_fn())
            except Exception:  # noqa: BLE001
                log.exception("自动补译守护检查异常")
            return runs
        site_id, trigger = claimed
        try:
            await ingest_site(sf, make_fetcher(), archive, site_id, trigger=trigger, ocr=ocr)
        except Exception:  # noqa: BLE001 - 单个站点异常不能让调度循环退出
            log.exception("站点运行异常 site=%s", site_id)
        finally:
            release_native_memory()
        runs += 1
        async with sf() as s:
            site = await s.get(SourceSite, site_id)
            if site is not None:
                site.next_run_at = compute_next_run(
                    now_fn(),
                    interval_hours=site.interval_hours,
                    status=site.last_status,
                    consecutive_failures=site.consecutive_failures,
                )
                await s.commit()
