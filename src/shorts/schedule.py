"""India-time posting slots, spread through the day."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from .config import Settings
from .state import StateStore
from .util import utc_now


def get_tz(cfg: Settings) -> ZoneInfo:
    return ZoneInfo(str(cfg.get("schedule.timezone", "Asia/Kolkata")))


def slot_labels_for_day(cfg: Settings, count: int | None = None) -> list[str]:
    """Evenly spaced local times strictly inside (start, end). Default count is VIDEOS_PER_DAY."""
    n = max(1, int(count if count is not None else cfg.videos_per_day))
    max_n = int(cfg.get("schedule.max_videos_per_day", 5))
    if n > max_n:
        raise ValueError(f"videos per day cannot exceed {max_n}")
    start = int(cfg.get("schedule.active_start_hour", 8)) * 60
    end = int(cfg.get("schedule.active_end_hour", 22)) * 60
    if end <= start:
        raise ValueError("schedule.active_end_hour must be after active_start_hour")
    labels = []
    for k in range(n):
        minutes = start + round((k + 1) * (end - start) / (n + 1))
        minutes = max(0, min(23 * 60 + 59, minutes))
        labels.append(f"{minutes // 60:02d}:{minutes % 60:02d}")
    return labels


def _minutes(label: str) -> int:
    h, m = label.split(":", 1)
    return int(h) * 60 + int(m)


def due_slot(cfg: Settings, state: StateStore, now_utc: datetime | None = None) -> tuple[str, str] | None:
    """Return (local_date, slot_label) for the earliest unclaimed due slot, or None."""
    now = now_utc or utc_now()
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    tz = get_tz(cfg)
    local = now.astimezone(tz)
    day_key = local.date().isoformat()
    claimed = set((state.data.get("slots_claimed") or {}).get(day_key, []))
    grace = int(cfg.get("schedule.late_grace_minutes", 180))
    midnight = datetime(local.year, local.month, local.day, tzinfo=tz)
    now_min = local.hour * 60 + local.minute
    for label in slot_labels_for_day(cfg):
        if label in claimed:
            continue
        slot_min = _minutes(label)
        if slot_min <= now_min <= slot_min + grace:
            return day_key, label
    return None


def next_slot_labels(cfg: Settings, state: StateStore, now_utc: datetime | None = None) -> list[dict[str, str]]:
    now = now_utc or utc_now()
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    tz = get_tz(cfg)
    local = now.astimezone(tz)
    day_key = local.date().isoformat()
    claimed = set((state.data.get("slots_claimed") or {}).get(day_key, []))
    return [{"date": day_key, "slot": s, "claimed": s in claimed} for s in slot_labels_for_day(cfg)]


def local_day_key(cfg: Settings, when_utc: str | datetime | None = None) -> str:
    tz = get_tz(cfg)
    if when_utc is None:
        dt = utc_now()
    elif isinstance(when_utc, str):
        dt = datetime.fromisoformat(when_utc.replace("Z", "+00:00"))
    else:
        dt = when_utc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(tz).date().isoformat()


def published_today(cfg: Settings, state: StateStore, day_key: str | None = None) -> int:
    """Count real publishing records created today in India time."""
    today = day_key or local_day_key(cfg)
    count = 0
    for v in state.data.get("videos", []):
        if not v.get("publish"):
            continue
        if local_day_key(cfg, v.get("created_at")) == today:
            yt = (v.get("youtube") or {}).get("status")
            ig = (v.get("instagram") or {}).get("status")
            if yt in {"uploaded", "failed", "pending"} or ig in {"uploaded", "failed", "pending"}:
                count += 1
    return count
