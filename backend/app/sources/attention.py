"""Which monitored sites need the platform administrator's attention, and why.

A blocked or failing site is retried automatically (see the scheduler's back-off); a reminder is
raised only when retrying has not helped, so people are asked to act only when the system cannot.
For official portals whose robots.txt or firewall blocks automated crawlers, administrators may
enable 30-day manual check mode: no false alarm during the 30-day window, and an automatic reminder
as soon as the 30-day check cycle becomes due.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

FAILURES_BEFORE_REMINDER = 3  # 自动退避重试这么多次仍失败，才提醒管理员
MANUAL_CHECK_INTERVAL_DAYS = 30  # 防爬受限官方网站默认每 30 天提醒人工核查一次


def parse_manual_checked_at(val: datetime | str | None) -> datetime | None:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val if val.tzinfo is not None else val.replace(tzinfo=UTC)
    raw = str(val).strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
    except ValueError:
        return None


def manual_check_state(
    config: dict[str, Any] | None, now: datetime
) -> tuple[bool, int, datetime | None, datetime | None, bool]:
    """Return ``(is_manual, interval_days, checked_at, next_due_at, is_due)``."""
    cfg = config or {}
    is_manual = bool(cfg.get("manual_check_mode", False))
    try:
        raw_iv = int(cfg.get("manual_check_interval_days") or MANUAL_CHECK_INTERVAL_DAYS)
        interval_days = max(1, min(365, raw_iv))
    except (TypeError, ValueError):
        interval_days = MANUAL_CHECK_INTERVAL_DAYS
    if not is_manual:
        return False, interval_days, None, None, False
    checked_dt = parse_manual_checked_at(cfg.get("manual_checked_at"))
    if checked_dt is None:
        return True, interval_days, None, now, True
    next_due = checked_dt + timedelta(days=interval_days)
    return True, interval_days, checked_dt, next_due, now >= next_due


def attention_of(
    *,
    enabled: bool,
    terms_status: str,
    consecutive_failures: int,
    last_run_at: datetime | None,
    interval_hours: int,
    now: datetime,
    manual_check_mode: bool = False,
    manual_checked_at: datetime | str | None = None,
    manual_check_interval_days: int = MANUAL_CHECK_INTERVAL_DAYS,
    auto_window_active: bool = True,
    can_crawl: bool = True,
) -> str | None:
    """A short sentence for the administrator, or None when nothing needs doing."""
    if terms_status == "rejected":
        return None  # 已明确不采集
    if terms_status != "approved":
        return "已登记，待审核该站点的使用条款后启用定期监测"
    if not enabled:
        return None  # 管理员主动停用
    if not can_crawl:
        return "来源使用条款尚未在生产环境确认，请确认条款后启用检查"
    if manual_check_mode:
        interval_days = max(1, int(manual_check_interval_days or MANUAL_CHECK_INTERVAL_DAYS))
        checked_dt = parse_manual_checked_at(manual_checked_at)
        if checked_dt is None or now - checked_dt >= timedelta(days=interval_days):
            return (
                f"距上次人工核查已满 {interval_days} 天，"
                "请打开官方门户核对是否有新规发布并点击确认"
            )
        return None
    if consecutive_failures >= FAILURES_BEFORE_REMINDER:
        return (
            f"已自动重试 {consecutive_failures} 次仍无法读取，"
            "请检查站点是否改版，或在可访问该站点的网络环境下重试"
        )
    if (
        auto_window_active
        and last_run_at is not None
        and now - last_run_at > timedelta(hours=2 * interval_hours)
    ):
        return "超过两个监测周期没有成功更新"
    return None


async def is_global_auto_window_active(session: Any, now: datetime) -> bool:
    """Return True if the global 72h background auto-collection window is currently open."""
    from app.sources.models import AutoUpdateWindow

    row = await session.get(AutoUpdateWindow, "global")
    if row is None or row.enabled_until is None:
        return False
    until = row.enabled_until
    if until.tzinfo is None:
        until = until.replace(tzinfo=UTC)
    return until > now


def site_attention_of(
    site: Any, now: datetime, *, auto_window_active: bool = True
) -> str | None:
    """Evaluate ``attention_of`` directly from a ``SourceSite`` row and its ``config``."""
    from app.sources.permissions import terms_permit_crawl

    cfg = getattr(site, "config", None) or {}
    iv_days = int(cfg.get("manual_check_interval_days") or MANUAL_CHECK_INTERVAL_DAYS)
    return attention_of(
        enabled=bool(site.enabled),
        terms_status=str(site.terms_status or ""),
        consecutive_failures=int(site.consecutive_failures or 0),
        last_run_at=site.last_run_at,
        interval_hours=int(site.interval_hours or 168),
        now=now,
        manual_check_mode=bool(cfg.get("manual_check_mode", False)),
        manual_checked_at=cfg.get("manual_checked_at"),
        manual_check_interval_days=iv_days,
        auto_window_active=auto_window_active,
        can_crawl=terms_permit_crawl(site),
    )
