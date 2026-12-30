"""Persistent JSON state that survives wiped GitHub runners."""

from __future__ import annotations

import copy
from datetime import timedelta
from pathlib import Path
from typing import Any, Callable

from .util import atomic_write_json, iso_now, read_json, utc_now

STATE_VERSION = 1


def default_state() -> dict[str, Any]:
    return {
        "version": STATE_VERSION,
        "used_topics": {},
        "rejected_topics": {},
        "videos": [],
        "usage": {"gemini": {}, "cloudflare": {}},
        "slots_claimed": {},
        "gemini_last_call_epoch": 0.0,
        "paused_uploading": False,
        "pause_reason": None,
        "paused_at": None,
        "youtube_verified": False,
        "youtube_verified_at": None,
        "youtube_channel_id": None,
        "instagram_token_refreshed_at": None,
        "instagram_token_checked_at": None,
        "alerts": [],
        "last_error": None,
        "last_success_at": None,
    }


class StateStore:
    def __init__(self, path: Path | str, *, committer: Callable[[str, str], None] | None = None):
        self.path = Path(path)
        self.committer = committer
        loaded = read_json(self.path, default=None)
        if not isinstance(loaded, dict):
            loaded = default_state()
        base = default_state()
        base.update(loaded)
        # Nested usage needs both providers even when an older file had only one.
        base.setdefault("usage", {})
        base["usage"].setdefault("gemini", {})
        base["usage"].setdefault("cloudflare", {})
        self.data: dict[str, Any] = base

    # -- persistence -----------------------------------------------------
    def save(self) -> None:
        # Prune old slot claims and old usage rows to keep the public state small.
        cutoff = (utc_now() - timedelta(days=60)).date().isoformat()
        for key in ("slots_claimed",):
            self.data[key] = {d: v for d, v in (self.data.get(key) or {}).items() if d >= cutoff}
        for provider in ("gemini", "cloudflare"):
            rows = self.data["usage"].get(provider, {})
            self.data["usage"][provider] = {d: v for d, v in rows.items() if d >= cutoff}
        # Keep a bounded history. 90 videos is plenty for weekly stats and retries.
        if len(self.data.get("videos", [])) > 90:
            self.data["videos"] = self.data["videos"][-90:]
        atomic_write_json(self.path, self.data)

    def commit(self, message: str) -> None:
        self.save()
        if self.committer is not None:
            self.committer(str(self.path), message)

    # -- usage -----------------------------------------------------------
    def usage_on(self, provider: str, date_key: str | None = None) -> int:
        key = date_key or utc_now().date().isoformat()
        return int((self.data.get("usage", {}).get(provider, {}) or {}).get(key, 0))

    def add_usage(self, provider: str, units: int = 1, date_key: str | None = None) -> int:
        key = date_key or utc_now().date().isoformat()
        rows = self.data["usage"].setdefault(provider, {})
        rows[key] = int(rows.get(key, 0)) + int(units)
        self.save()
        return rows[key]

    # -- topics ----------------------------------------------------------
    def is_topic_used(self, key: str) -> bool:
        k = key.strip().lower()
        return k in self.data.get("used_topics", {}) or k in self.data.get("rejected_topics", {})

    def mark_topic(self, key: str, title: str, *, status: str = "used", reason: str = "", slug: str = "") -> None:
        k = key.strip().lower()
        if status == "used":
            self.data.setdefault("used_topics", {})[k] = {"title": title, "slug": slug, "date": iso_now()}
        else:
            self.data.setdefault("rejected_topics", {})[k] = {"title": title, "reason": reason, "date": iso_now()}
        self.save()

    def recent_topic_titles(self, limit: int = 40) -> list[str]:
        used = sorted(self.data.get("used_topics", {}).items(), key=lambda kv: kv[1].get("date", ""), reverse=True)
        return [v.get("title", k) for k, v in used[:limit]]

    def all_topic_keys(self) -> set[str]:
        return set(self.data.get("used_topics", {})) | set(self.data.get("rejected_topics", {}))

    # -- slots -----------------------------------------------------------
    def claim_slot(self, date_key: str, slot_label: str) -> bool:
        claimed = self.data.setdefault("slots_claimed", {}).setdefault(date_key, [])
        if slot_label in claimed:
            return False
        claimed.append(slot_label)
        self.save()
        return True

    # -- videos ----------------------------------------------------------
    def find_video(self, slug: str) -> dict[str, Any] | None:
        for v in reversed(self.data.get("videos", [])):
            if v.get("slug") == slug:
                return v
        return None

    def upsert_video(self, record: dict[str, Any]) -> dict[str, Any]:
        videos = self.data.setdefault("videos", [])
        for i, v in enumerate(videos):
            if v.get("slug") == record.get("slug"):
                videos[i] = record
                self.save()
                return record
        videos.append(record)
        self.save()
        return record

    def retryable_videos(self) -> list[dict[str, Any]]:
        """Videos from earlier runs that still need a platform retry."""
        out = []
        for v in reversed(self.data.get("videos", [])):
            if not v.get("publish"):
                continue
            for platform in ("youtube", "instagram"):
                st = (v.get(platform) or {}).get("status")
                if st in {"pending", "failed"}:
                    out.append(v)
                    break
        return out

    # -- pause / alerts ---------------------------------------------------
    def pause_uploading(self, reason: str) -> None:
        if not self.data.get("paused_uploading"):
            self.data["paused_uploading"] = True
            self.data["pause_reason"] = reason
            self.data["paused_at"] = iso_now()
            self.save()

    def resume_uploading(self) -> None:
        self.data["paused_uploading"] = False
        self.data["pause_reason"] = None
        self.data["paused_at"] = None
        self.save()

    def record_alert(self, kind: str, message: str) -> dict[str, Any]:
        alert = {"at": iso_now(), "kind": kind, "message": message[:1000]}
        self.data.setdefault("alerts", []).append(alert)
        self.data["alerts"] = self.data["alerts"][-30:]
        self.data["last_error"] = alert
        self.save()
        return alert

    def snapshot(self) -> dict[str, Any]:
        return copy.deepcopy(self.data)
