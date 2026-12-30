"""Weekly viewer feedback: favour holding power while keeping style variety."""

from __future__ import annotations

import statistics
from typing import Any

from .config import Settings
from .state import StateStore
from .util import atomic_write_json, iso_now

DIMENSIONS = ["topic_category", "hook_style", "opening_scene", "narrative_structure", "opening_palette", "opening_camera"]


def video_holding_score(metrics: dict[str, Any]) -> tuple[float | None, str]:
    """Prefer YouTube average view percentage. Otherwise use a views/engagement proxy."""
    yt = metrics.get("youtube") or {}
    avp = yt.get("average_view_percentage")
    if isinstance(avp, (int, float)) and avp > 0:
        return float(avp) / 100.0, "youtube_average_view_percentage"
    ig = metrics.get("instagram") or {}
    views = yt.get("views") if yt.get("views") is not None else ig.get("views")
    likes = (yt.get("likes") or 0) + (ig.get("likes") or 0)
    comments = (yt.get("comments") or 0) + (ig.get("comments") or 0)
    if isinstance(views, (int, float)) and views > 0:
        engagement = (likes + 2 * comments) / max(1, views)
        # A bounded proxy, not a retention claim. It only ranks videos within this channel.
        return min(1.0, 0.25 + 0.20 * (views ** 0.25) + engagement), "views_engagement_proxy"
    return None, "no_usable_data"


def build_feedback(cfg: Settings, state: StateStore, *, log=print) -> dict[str, Any]:
    """Analyse published videos with metrics and write state/feedback.json."""
    min_sample = int(cfg.get("analytics.min_sample_for_preference", 2))
    rows: list[dict[str, Any]] = []
    for v in state.data.get("videos", []):
        metrics = v.get("metrics") or {}
        if not metrics:
            continue
        score, basis = video_holding_score(metrics)
        if score is None:
            continue
        rows.append({"slug": v.get("slug"), "features": v.get("features") or {}, "score": round(float(score), 4), "basis": basis, "metrics": metrics})
    baseline = round(statistics.median([r["score"] for r in rows]), 4) if rows else None
    preferred: dict[str, list[dict[str, Any]]] = {}
    for dim in DIMENSIONS:
        groups: dict[str, list[float]] = {}
        for r in rows:
            val = (r.get("features") or {}).get(dim)
            if val:
                groups.setdefault(str(val), []).append(r["score"])
        ranked = []
        for value, scores in groups.items():
            if len(scores) >= min_sample:
                ranked.append({"value": value, "mean_score": round(sum(scores) / len(scores), 4), "n": len(scores)})
        ranked.sort(key=lambda x: (-x["mean_score"], -x["n"], x["value"]))
        preferred[dim] = ranked[:3]
    tips: list[str] = []
    if len(rows) < 3 or not any(preferred.values()):
        tips.append("Not enough comparable viewer data yet. Keep testing different topics and openings.")
    else:
        bits = []
        for dim in ("topic_category", "hook_style", "opening_scene"):
            if preferred.get(dim):
                top = preferred[dim][0]
                bits.append(f"{dim.replace('_', ' ')} '{str(top['value']).replace('_', ' ')}'")
        if bits:
            tips.append("Recent viewers held longer on " + ", ".join(bits) + ". Favour these softly when it fits the facts.")
        tips.append("Still change all five style dimensions from the previous video and never repeat a topic. All hard rules stay unchanged.")
        if len(rows) < 6:
            tips.append("Sample is small; treat this as a weak hint only.")
    basis_used = sorted({r["basis"] for r in rows})
    feedback = {
        "generated_at": iso_now(),
        "videos_with_metrics": len(rows),
        "videos_analysed": len(rows),
        "baseline_score": baseline,
        "basis": basis_used,
        "preferred": preferred,
        "tips": tips,
        "rows": [{"slug": r["slug"], "score": r["score"], "basis": r["basis"]} for r in rows[-30:]],
        "note": "Soft guidance only. Hard safety, fact-check, no-repeat and variety rules are never changed by stats.",
    }
    atomic_write_json(cfg.path("state.feedback_path", "state/feedback.json"), feedback)
    log(f"Feedback: analysed {len(rows)} videos with metrics; baseline {baseline}.")
    return feedback


def load_feedback(cfg: Settings) -> dict[str, Any] | None:
    import json
    from pathlib import Path

    path = Path(cfg.get("state.feedback_path", "state/feedback.json"))
    if not path.is_absolute():
        path = cfg.root / path
    if not path.exists():
        return None
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except Exception:  # noqa: BLE001
        return None
