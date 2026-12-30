"""YouTube and Instagram stats collection for the weekly improvement job."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from .config import Settings
from .errors import PlatformError, PolicyError, TokenError
from .state import StateStore
from .util import utc_now


def _num(value: Any) -> float | int | None:
    if value is None:
        return None
    try:
        f = float(value)
        return int(f) if f.is_integer() else f
    except (TypeError, ValueError):
        return None


def fetch_youtube_stats(cfg: Settings, state: StateStore, *, analytics_service_factory=None, data_service_factory=None, log=print) -> dict[str, dict[str, Any]]:
    """Return statistics keyed by YouTube video id.

    Tries YouTube Analytics first (retention, watch percentage). If that API is
    not enabled, falls back to Data API statistics (views, likes, comments).
    """
    ids_by_video: dict[str, str] = {}
    for v in state.data.get("videos", []):
        vid = (v.get("youtube") or {}).get("video_id")
        if vid and (v.get("youtube") or {}).get("status") == "uploaded":
            ids_by_video[v["slug"]] = str(vid)
    if not ids_by_video:
        return {}
    ids = list(dict.fromkeys(ids_by_video.values()))
    days = int(cfg.get("analytics.lookback_days", 28))
    end = utc_now().date()
    start = end - timedelta(days=days)
    out: dict[str, dict[str, Any]] = {}

    if cfg.get("analytics.youtube_analytics", True) and analytics_service_factory is not None:
        try:
            service = analytics_service_factory()
            report = service.reports().query(
                ids="channel==MINE",
                startDate=start.isoformat(),
                endDate=end.isoformat(),
                metrics="views,estimatedMinutesWatched,averageViewDuration,averageViewPercentage,likes,comments",
                dimensions="video",
                filters="video==" + ",".join(ids),
                sort="-views",
            ).execute()
            headers = [h.get("name") for h in (report.get("columnHeaders") or [])]
            for row in report.get("rows") or []:
                rec = dict(zip(headers, row))
                vid = str(rec.get("video") or "")
                if not vid:
                    continue
                out[vid] = {
                    "views": _num(rec.get("views")),
                    "estimated_minutes_watched": _num(rec.get("estimatedMinutesWatched")),
                    "average_view_duration": _num(rec.get("averageViewDuration")),
                    "average_view_percentage": _num(rec.get("averageViewPercentage")),
                    "likes": _num(rec.get("likes")),
                    "comments": _num(rec.get("comments")),
                    "source": "youtube_analytics",
                }
        except TokenError:
            raise
        except Exception as exc:  # noqa: BLE001
            msg = str(exc).lower()
            log(f"YouTube Analytics unavailable ({type(exc).__name__}); using Data API stats instead.")
            if any(k in msg for k in ("invalid_grant", "401", "unauthorized")):
                raise TokenError("YouTube Analytics authorization failed. Re-run the youtube-auth helper so the token includes yt-analytics.readonly.", code="analytics_auth") from exc

    missing = [vid for vid in ids if vid not in out]
    if missing and data_service_factory is not None:
        try:
            service = data_service_factory()
            resp = service.videos().list(part="statistics", id=",".join(missing)).execute()
            for item in resp.get("items") or []:
                vid = str(item.get("id") or "")
                st = item.get("statistics") or {}
                out[vid] = {
                    "views": _num(st.get("viewCount")),
                    "likes": _num(st.get("likeCount")),
                    "comments": _num(st.get("commentCount")),
                    "estimated_minutes_watched": None,
                    "average_view_duration": None,
                    "average_view_percentage": None,
                    "source": "youtube_data",
                }
        except TokenError:
            raise
        except Exception as exc:  # noqa: BLE001
            if any(k in str(exc).lower() for k in ("invalid_grant", "401", "unauthorized")):
                raise TokenError("YouTube Data API authorization failed. Re-run the youtube-auth helper.", code="analytics_auth") from exc
            log(f"YouTube Data API stats unavailable ({type(exc).__name__}).")
    return out


def _ig_metric(publisher: Any, media_id: str, metric: str) -> Any:
    payload = publisher._call("GET", f"{publisher._base()}/{media_id}/insights", params={"metric": metric, "access_token": publisher.access_token})
    rows = payload.get("data") or []
    if rows and isinstance(rows[0], dict):
        values = rows[0].get("values") or []
        if values and isinstance(values[0], dict):
            return _num(values[0].get("value"))
    return None


def fetch_instagram_stats(cfg: Settings, state: StateStore, publisher: Any, *, log=print) -> dict[str, dict[str, Any]]:
    """Return Instagram stats keyed by published media id. Missing metrics are None."""
    items: list[tuple[str, str]] = []
    for v in state.data.get("videos", []):
        ig = v.get("instagram") or {}
        mid = ig.get("media_id")
        if mid and ig.get("status") == "uploaded":
            items.append((v["slug"], str(mid)))
    if not items:
        return {}
    try:
        publisher.maybe_refresh_token()
    except PlatformError as exc:
        log(f"Instagram token refresh warning during stats: {exc}")
    out: dict[str, dict[str, Any]] = {}
    for _slug, media_id in items:
        rec: dict[str, Any] = {"source": "instagram", "views": None, "reach": None, "likes": None, "comments": None, "shares": None, "saved": None}
        try:
            detail = publisher._call("GET", f"{publisher._base()}/{media_id}", params={"fields": "like_count,comments_count,media_product_type,permalink", "access_token": publisher.access_token})
            rec["likes"] = _num(detail.get("like_count"))
            rec["comments"] = _num(detail.get("comments_count"))
            rec["permalink"] = detail.get("permalink")
        except TokenError:
            raise
        except PlatformError as exc:
            log(f"Instagram media fields unavailable for {media_id}: {exc}")
        for metric, key in (("views", "views"), ("plays", "views"), ("reach", "reach"), ("shares", "shares"), ("saved", "saved")):
            if rec.get(key) is not None:
                continue
            try:
                rec[key] = _ig_metric(publisher, media_id, metric)
            except TokenError:
                raise
            except PlatformError:
                pass
        out[media_id] = rec
    return out


def update_state_metrics(cfg: Settings, state: StateStore, yt: dict[str, dict[str, Any]], ig: dict[str, dict[str, Any]]) -> int:
    """Merge fresh stats into state.videos records. Returns count of videos updated."""
    updated = 0
    for v in state.data.get("videos", []):
        changed = False
        yt_id = (v.get("youtube") or {}).get("video_id")
        if yt_id and str(yt_id) in yt:
            v.setdefault("metrics", {})["youtube"] = {**yt[str(yt_id)], "fetched_at": utc_now().isoformat().replace("+00:00", "Z")}
            changed = True
        ig_id = (v.get("instagram") or {}).get("media_id")
        if ig_id and str(ig_id) in ig:
            v.setdefault("metrics", {})["instagram"] = {**ig[str(ig_id)], "fetched_at": utc_now().isoformat().replace("+00:00", "Z")}
            changed = True
        if changed:
            updated += 1
    state.save()
    return updated
