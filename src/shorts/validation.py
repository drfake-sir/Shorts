"""Deterministic script checks. These run before and after the independent fact-check."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse

from .art import COSTUME_NAMES, EXPRESSIONS, POSES
from .backgrounds import CAMERAS, PALETTE_NAMES, SCENE_TYPES
from .config import Settings

TOPIC_CATEGORIES = [
    "maritime_mystery", "disappearance", "archaeology", "espionage", "invention", "exploration",
    "natural_mystery", "codes_ciphers", "lost_objects", "architecture", "aviation", "science_mystery",
    "royal_history", "unsolved_historical_event", "surprising_true_story",
]
HOOK_STYLES = ["shocking_fact", "unexpected_number", "direct_question", "contradiction", "small_detail", "countdown"]
NARRATIVE_STRUCTURES = ["scene_then_theory", "timeline_reveal", "clue_by_clue", "before_and_after", "three_possibilities", "minute_by_minute", "object_focus"]
CAMERA_STYLES = ["slow_push", "sweeping_pans", "crash_zooms", "tilt_reveals", "mixed_zoom_pan"]

# Graphic, hateful, sexual, medical-advice, financial-promotion, legal-advice and
# clearly clickbait/supernatural terms. Matched on word boundaries in the script.
BANNED_TERMS = [
    # gore and graphic violence
    "gore", "gory", "blood", "bloody", "corpse", "corpses", "decapitate", "decapitated", "behead", "beheaded",
    "dismember", "dismembered", "mutilate", "mutilated", "torture", "tortured", "slaughter", "slaughtered",
    "massacre", "genocide", "suicide", "cannibal", "cannibalism", "autopsy", "entrails", "guts", "murder", "murdered",
    "serial killer", "rape", "raped", "sexual", "nude", "naked", "porn", "abortion",
    # hate
    "nigger", "faggot", "retard", "kike", "chink", "spic", "tranny", "white power", "heil hitler",
    # medical / legal / financial advice or promotion
    "cure cancer", "cures cancer", "medical advice", "legal advice", "financial advice", "buy stock", "invest in",
    "get rich", "miracle cure", "dosage", "prescription",
    # pseudo-fact and clickbait
    "aliens", "alien", "conspiracy", "proves", "proven fact", "you won't believe", "you wont believe", "shocking truth",
    "doctors hate", "must see", "they don't want you to know", "they dont want you to know", "gone wrong", "insane",
    # children-directed framing
    "for kids", "for children", "kids video", "fun for the whole family",
]
_BANNED_RE = re.compile(r"(?<![a-z0-9])(" + "|".join(re.escape(t) for t in BANNED_TERMS) + r")(?![a-z0-9])", re.I)
_CLICKBAIT_TITLE_RE = re.compile(r"(?i)(you won'?t believe|shocking|insane|must see|gone wrong|they don'?t want you to know|\?\?\?|!!!)")
_ALLCAPS_TITLE_RE = re.compile(r"^[A-Z0-9\s!?.,:'-]{18,}$")
_LOOP_END_RE = re.compile(r"(?i)(because|until|then|so|but|when|yet|again)\s*(\.\.\.|…)?\s*$")
_FUTURE_YEAR_RE = re.compile(r"\b(20(?:0[1-9]|1[0-9]|2[0-9]))\b|(203\d)")


def estimate_duration(total_words: int, beat_count: int, cfg: Settings) -> float:
    # Calibrated to the Edge voice at +8%: about 2.45 spoken words per second.
    gap = float(cfg.get("voice.gap_seconds", 0.18))
    tail = float(cfg.get("voice.tail_seconds", 0.55))
    return round(total_words / 2.45 + max(0, beat_count - 1) * gap + tail, 2)


def safety_screen(text: str) -> list[str]:
    return sorted({m.group(0).lower() for m in _BANNED_RE.finditer(text or "")})


def _norm_hashtags(tags: Any) -> list[str]:
    out: list[str] = []
    for tag in tags or []:
        t = re.sub(r"[^A-Za-z0-9_]", "", str(tag))
        if t and f"#{t}" not in out:
            out.append(f"#{t}")
    return out


def validate_script_shape(data: dict[str, Any], cfg: Settings) -> tuple[list[str], list[str]]:
    """Return (errors, warnings). Errors reject the script."""
    errors: list[str] = []
    warnings: list[str] = []
    if not isinstance(data, dict):
        return ["Script is not a JSON object."], []

    # Core metadata.
    title = str(data.get("title") or "").strip()
    if not (12 <= len(title) <= int(cfg.get("youtube.title_max_chars", 90))):
        errors.append("Title must be 12-90 characters.")
    if _CLICKBAIT_TITLE_RE.search(title) or _ALLCAPS_TITLE_RE.match(title):
        errors.append("Title looks like clickbait or shouting.")
    if not str(data.get("topic") or "").strip():
        errors.append("Missing topic.")
    if str(data.get("language") or "en").lower() not in {"en", "en-us", "en-gb"}:
        errors.append("Language must be English.")
    if data.get("made_for_kids") is not False:
        errors.append("made_for_kids must be false.")
    if str(data.get("age_range") or "").strip().lower() in {"kids", "children", "child", "under 13", "all ages", "kids and family"}:
        errors.append("Audience must not be children.")
    if data.get("loop_back") is not True:
        errors.append("loop_back must be true.")

    # Sources: Wikipedia plus at least one independent reliable publisher.
    sources = data.get("sources") or []
    if not isinstance(sources, list) or len(sources) < 2:
        errors.append("At least two sources are required (Wikipedia plus one other).")
    else:
        hosts = []
        for s in sources:
            try:
                u = urlparse(str((s or {}).get("url") or ""))
                hosts.append((u.hostname or "").lower())
            except Exception:  # noqa: BLE001
                hosts.append("")
        if not any(h.endswith("wikipedia.org") for h in hosts):
            errors.append("One source must be Wikipedia.")
        allow = [str(d).lower() for d in cfg.get("research.second_source_domains", [])]
        if not any(h and any(h == d or h.endswith("." + d) for d in allow) for h in hosts):
            errors.append("One source must be an independent publisher from the approved list.")
        if len({h for h in hosts if h}) < 2:
            errors.append("Sources must be on different sites.")

    # Beats.
    beats = data.get("beats") or data.get("scenes") or []
    lo_b, hi_b = int(cfg.get("content.min_beats", 5)), int(cfg.get("content.max_beats", 6))
    if not (lo_b <= len(beats) <= hi_b):
        errors.append(f"Need {lo_b}-{hi_b} beats, got {len(beats)}.")
    total_words = 0
    scene_types: list[str] = []
    palettes: list[str] = []
    cameras: list[str] = []
    prompts: list[str] = []
    max_hook = int(cfg.get("content.max_hook_words", 8))
    for i, b in enumerate(beats):
        if not isinstance(b, dict):
            errors.append(f"Beat {i + 1} is not an object.")
            continue
        narration = str(b.get("narration") or "").strip()
        words = narration.split()
        total_words += len(words)
        if not (6 <= len(words) <= 26):
            errors.append(f"Beat {i + 1} has {len(words)} words; keep beats to 6-26 words.")
        if i == 0 and len(words) > max_hook:
            errors.append(f"Hook has {len(words)} words; maximum is {max_hook}.")
        if i == 0 and len(words) < 4:
            errors.append("Hook is too short to state a fact.")
        if '"' in narration or "“" in narration or "”" in narration:
            errors.append(f"Beat {i + 1} contains a quotation; invented or unverified quotes are not allowed.")
        if i == len(beats) - 1 and not _LOOP_END_RE.search(narration):
            errors.append("Last beat must end with a loop phrase such as 'Because...' or 'Until...'.")
        scene = str(b.get("scene_type") or "")
        camera = str(b.get("camera") or "")
        palette = str(b.get("palette") or "")
        if scene not in SCENE_TYPES:
            errors.append(f"Beat {i + 1} has unknown scene_type '{scene}'.")
        if camera not in CAMERAS:
            errors.append(f"Beat {i + 1} has unknown camera '{camera}'.")
        if palette not in PALETTE_NAMES:
            errors.append(f"Beat {i + 1} has unknown palette '{palette}'.")
        scene_types.append(scene)
        cameras.append(camera)
        palettes.append(palette)
        prompts.append(str(b.get("prompt") or "").strip())
        label = str(b.get("label") or "").strip()
        if not (2 <= len(label) <= 28):
            errors.append(f"Beat {i + 1} label must be 2-28 characters.")
        if not str(b.get("prompt") or "").strip():
            errors.append(f"Beat {i + 1} needs a background prompt.")
        chars = b.get("characters") or []
        if len(chars) > 4:
            errors.append(f"Beat {i + 1} has more than 4 characters.")
        for j, c in enumerate(chars):
            if not isinstance(c, dict):
                errors.append(f"Beat {i + 1} character {j + 1} is not an object.")
                continue
            if c.get("costume") not in COSTUME_NAMES:
                errors.append(f"Beat {i + 1} character {j + 1} has unknown costume '{c.get('costume')}'.")
            if c.get("expression", "neutral") not in EXPRESSIONS:
                errors.append(f"Beat {i + 1} character {j + 1} has unknown expression.")
            if c.get("pose", "down") not in POSES:
                errors.append(f"Beat {i + 1} character {j + 1} has unknown pose.")
            try:
                x, fy, hh = float(c.get("x", 0.5)), float(c.get("feet_y", 0.66)), float(c.get("height", 0.27))
                if not (0.06 <= x <= 0.94) or not (0.55 <= fy <= 0.70) or not (0.14 <= hh <= 0.34):
                    errors.append(f"Beat {i + 1} character {j + 1} position is out of range.")
            except (TypeError, ValueError):
                errors.append(f"Beat {i + 1} character {j + 1} position is not numeric.")
        # Characters must not overlap the caption strip.
        for j, c in enumerate(chars):
            try:
                bottom = float(c.get("feet_y", 0.66))
                if bottom > 0.70:
                    errors.append(f"Beat {i + 1} character {j + 1} stands too low and would cover captions.")
            except (TypeError, ValueError):
                pass

    lo_w, hi_w = int(cfg.get("content.min_words", 82)), int(cfg.get("content.max_words", 112))
    if not (lo_w <= total_words <= hi_w):
        errors.append(f"Script has {total_words} words; need {lo_w}-{hi_w}.")
    if beats:
        est = estimate_duration(total_words, len(beats), cfg)
        data["estimated_seconds"] = est
        lo_s, hi_s = float(cfg.get("content.min_seconds", 30)), float(cfg.get("content.max_seconds", 40))
        if not (lo_s <= est <= hi_s):
            errors.append(f"Estimated duration {est}s is outside {lo_s:g}-{hi_s:g}s.")
    if len(beats) >= 2:
        for i in range(1, len(beats)):
            if beats[i].get("scene_type") == beats[i - 1].get("scene_type"):
                errors.append(f"Beats {i} and {i + 1} use the same scene; change the picture.")
            if beats[i].get("palette") == beats[i - 1].get("palette"):
                errors.append(f"Beats {i} and {i + 1} use the same palette; vary colours.")
    if len(beats) >= 4:
        if len(set(scene_types)) < 4:
            errors.append("Use at least four different scene types.")
        if len(set(palettes)) < 4:
            errors.append("Use at least four different palettes.")
        if len(set(cameras)) < 4:
            errors.append("Use at least four different camera moves.")

    # Text safety on everything a viewer or the platforms will read.
    visible_text = " ".join(
        [title, str(data.get("description") or ""), " ".join(data.get("hashtags") or [])]
        + [str(b.get("narration") or "") for b in beats if isinstance(b, dict)]
        + [str(b.get("label") or "") for b in beats if isinstance(b, dict)]
    )
    banned = safety_screen(visible_text)
    if banned:
        errors.append("Banned or risky terms found: " + ", ".join(banned[:8]))
    if _FUTURE_YEAR_RE.search(title + " " + " ".join(str(b.get("narration") or "") for b in beats if isinstance(b, dict))):
        errors.append("Script mentions a year after 2000; keep stories to settled history and out of current affairs.")

    description = str(data.get("description") or "").strip()
    if not (25 <= len(description) <= 700):
        errors.append("Description summary must be 25-600 characters.")
    tags = _norm_hashtags(data.get("hashtags"))
    if not (3 <= len(tags) <= 6):
        errors.append("Use 3-6 relevant hashtags.")
    if "#Shorts" not in tags:
        warnings.append("#Shorts is recommended in hashtags.")
    data["hashtags"] = tags
    if not str(data.get("slug") or "").strip():
        data["slug"] = slug_from_topic(str(data.get("topic") or title))
    if not str(data.get("topic_key") or "").strip():
        data["topic_key"] = str(data.get("topic") or title).strip().lower()
    for key in ("topic_category", "hook_style", "narrative_structure", "opening_scene", "camera_style"):
        if not str(data.get(key) or "").strip():
            errors.append(f"Missing feature: {key}.")
    if str(data.get("topic_category") or "") not in TOPIC_CATEGORIES:
        errors.append(f"Unknown topic_category '{data.get('topic_category')}'.")
    if str(data.get("hook_style") or "") not in HOOK_STYLES:
        errors.append(f"Unknown hook_style '{data.get('hook_style')}'.")
    if str(data.get("narrative_structure") or "") not in NARRATIVE_STRUCTURES:
        errors.append(f"Unknown narrative_structure '{data.get('narrative_structure')}'.")
    if str(data.get("camera_style") or "") not in CAMERA_STYLES:
        errors.append(f"Unknown camera_style '{data.get('camera_style')}'.")
    if beats and str(data.get("opening_scene") or "") != str(beats[0].get("scene_type") or ""):
        errors.append("opening_scene must match the first beat's scene_type.")
    return errors, warnings


def slug_from_topic(topic: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", topic.lower()).strip("-")
    return s[:60].rstrip("-") or "history-mystery"


def script_features(data: dict[str, Any]) -> dict[str, Any]:
    beats = data.get("beats") or []
    first = beats[0] if beats else {}
    return {
        "topic_category": data.get("topic_category", ""),
        "narrative_structure": data.get("narrative_structure", ""),
        "hook_style": data.get("hook_style", ""),
        "opening_scene": data.get("opening_scene", first.get("scene_type", "")),
        "opening_palette": first.get("palette", ""),
        "opening_camera": first.get("camera", ""),
        "camera_style": data.get("camera_style", ""),
    }


def variety_violations(data: dict[str, Any], recent_features: list[dict[str, Any]]) -> list[str]:
    """Compare with the most recent video(s). Every listed dimension must change."""
    if not recent_features:
        return []
    cur = script_features(data)
    prev = recent_features[0] or {}
    violations = []
    for dim in ("opening_scene", "opening_palette", "opening_camera", "narrative_structure", "hook_style"):
        if cur.get(dim) and prev.get(dim) and cur.get(dim) == prev.get(dim):
            violations.append(f"{dim} repeats the previous video ('{cur[dim]}').")
    return violations


def validate_fact_check(check: Any, cfg: Settings) -> tuple[list[str], dict[str, float]]:
    """Strict check of the fact-checker's structured result."""
    errors: list[str] = []
    if not isinstance(check, dict):
        return ["Fact-check response is not an object."], {}
    thresholds = cfg.get("checking.thresholds", {}) or {}
    scores: dict[str, float] = {}
    for key in ("hook", "clarity", "safety", "originality", "factual"):
        raw = check.get(key)
        if not isinstance(raw, (int, float)):
            errors.append(f"Fact-check is missing a numeric '{key}' score.")
            continue
        scores[key] = float(raw)
        need = float(thresholds.get(key, 0))
        if scores[key] < need:
            errors.append(f"{key.capitalize()} score {scores[key]:g} is below {need:g}.")
    if check.get("approved") is not True:
        errors.append("Fact-checker did not approve the script.")
    if check.get("made_for_kids") is not False:
        errors.append("Script is flagged as made for children (or the field is unclear).")
    if check.get("theory_language_ok") is not True:
        errors.append("Theories are not clearly worded as theories.")
    if check.get("loop_ok") is not True:
        errors.append("Last line does not loop into the first.")
    if check.get("title_clickbait") is not False:
        errors.append("Title is misleading or clickbait (or unclear).")
    for list_key in ("unsupported_claims", "uncertain_claims", "policy_flags", "banned_topics", "invented_quotes"):
        vals = check.get(list_key) or []
        if not isinstance(vals, list):
            errors.append(f"Fact-check field '{list_key}' must be a list.")
        elif vals:
            errors.append(f"{list_key.replace('_', ' ').capitalize()}: " + "; ".join(str(v)[:160] for v in vals[:4]))
    claims = check.get("claims")
    if not isinstance(claims, list) or len(claims) < 3:
        errors.append("Fact-check must list at least three checked claims with supported status.")
    else:
        for c in claims:
            if not isinstance(c, dict):
                errors.append("A checked claim is not an object.")
                continue
            status = str(c.get("status", "")).strip().lower()
            if status != "supported":
                errors.append(f"Claim is not fully supported ({status or 'no status'}): {str(c.get('claim', ''))[:140]}")
    return errors, scores


def fact_check_summary(check: dict[str, Any]) -> dict[str, Any]:
    """Small, safe-to-store summary of the fact-check call."""
    return {
        "approved": bool(check.get("approved")),
        "scores": {k: check.get(k) for k in ("hook", "clarity", "safety", "originality", "factual")},
        "claims_count": len(check.get("claims") or []),
        "claims_supported": sum(1 for c in (check.get("claims") or []) if isinstance(c, dict) and str(c.get("status", "")).lower() == "supported"),
        "notes": str(check.get("notes") or "")[:900],
        "checked_at": check.get("checked_at", ""),
    }
