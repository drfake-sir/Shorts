from __future__ import annotations

from datetime import datetime, timezone

import pytest

from shorts.config import ConfigError
from shorts.schedule import due_slot, local_day_key, next_slot_labels, published_today, slot_labels_for_day


def test_slot_labels_spread_evenly(cfg):
    assert slot_labels_for_day(cfg, 1) == ["15:00"]
    assert slot_labels_for_day(cfg, 5) == ["10:20", "12:40", "15:00", "17:20", "19:40"]
    assert slot_labels_for_day(cfg) == ["15:00"]
    with pytest.raises(ValueError):
        slot_labels_for_day(cfg, 6)


def test_videos_per_day_bounds(cfg_factory):
    assert cfg_factory({"VIDEOS_PER_DAY": "5"}).videos_per_day == 5
    with pytest.raises(ConfigError):
        cfg_factory({"VIDEOS_PER_DAY": "6"})
    with pytest.raises(ConfigError):
        cfg_factory({"VIDEOS_PER_DAY": "0"})
    with pytest.raises(ConfigError):
        cfg_factory({"VIDEOS_PER_DAY": "two"})


def test_pause_switch(cfg_factory):
    assert cfg_factory({}).paused is False
    assert cfg_factory({"PAUSE_ALL": "true"}).paused is True
    assert cfg_factory({"PAUSE_ALL": "1"}).paused is True
    assert cfg_factory({"PAUSE_ALL": "false"}).paused is False


def test_due_slot_uses_india_time(cfg, state):
    # 09:35 UTC is 15:05 in Asia/Kolkata (UTC+5:30).
    now = datetime(2026, 12, 30, 9, 35, tzinfo=timezone.utc)
    assert local_day_key(cfg, now) == "2026-12-30"
    assert due_slot(cfg, state, now) == ("2026-12-30", "15:00")
    assert due_slot(cfg, state, datetime(2026, 12, 30, 9, 25, tzinfo=timezone.utc)) is None  # 14:55 IST
    assert due_slot(cfg, state, datetime(2026, 12, 30, 12, 31, tzinfo=timezone.utc)) is None  # 18:01 IST, past grace
    # Just before local midnight is still the same India day.
    assert local_day_key(cfg, datetime(2026, 12, 30, 18, 25, tzinfo=timezone.utc)) == "2026-12-30"
    assert local_day_key(cfg, datetime(2026, 12, 30, 18, 35, tzinfo=timezone.utc)) == "2026-12-31"


def test_claiming_slot_prevents_second_post(cfg, state):
    now = datetime(2026, 12, 30, 9, 35, tzinfo=timezone.utc)
    day, label = due_slot(cfg, state, now)
    assert state.claim_slot(day, label) is True
    assert state.claim_slot(day, label) is False
    assert due_slot(cfg, state, now) is None
    rows = next_slot_labels(cfg, state, now)
    assert rows == [{"date": "2026-12-30", "slot": "15:00", "claimed": True}]


def test_published_today_counts_only_real_publishing_records(cfg, state):
    from shorts.util import iso_now

    now = datetime(2026, 12, 30, 9, 35, tzinfo=timezone.utc)
    assert published_today(cfg, state, "2026-12-30") == 0
    state.data["videos"] = [
        {"slug": "dry", "publish": False, "created_at": iso_now(), "youtube": {"status": "not_configured"}},
        {"slug": "live", "publish": True, "created_at": "2026-12-30T09:30:00Z", "youtube": {"status": "uploaded"}, "instagram": {"status": "failed"}},
    ]
    assert published_today(cfg, state, "2026-12-30") == 1
