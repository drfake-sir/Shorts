"""Titles, descriptions, sources and hashtags for publishing."""

from __future__ import annotations

import re
from typing import Any

from .config import Settings
from .models import Script


def clean_title(title: str, max_chars: int = 90) -> str:
    t = re.sub(r"\s+", " ", title or "").strip()
    if len(t) > max_chars:
        cut = t[: max_chars - 1].rsplit(" ", 1)[0].rstrip(" ,:-")
        t = (cut or t[: max_chars - 1]) + "…"
    return t


def hashtags(script: Script, limit: int = 6) -> list[str]:
    out: list[str] = []
    for tag in script.hashtags or []:
        clean = re.sub(r"[^A-Za-z0-9_]", "", str(tag))
        if clean and f"#{clean}" not in out:
            out.append(f"#{clean}")
    if "#Shorts" not in out:
        out.insert(0, "#Shorts")
    for fallback in ("#History", "#Mystery", "#TrueStory"):
        if len(out) >= 3:
            break
        if fallback not in out:
            out.append(fallback)
    return out[:limit]


def youtube_tags(script: Script, max_tags: int = 8) -> list[str]:
    tags = []
    for tag in hashtags(script, limit=max_tags + 2):
        word = tag.lstrip("#")
        if 2 <= len(word) <= 40 and word not in tags:
            tags.append(word)
    return tags[:max_tags]


def description_summary(script: Script) -> str:
    desc = re.sub(r"\s+", " ", (script.description or "")).strip()
    if not desc:
        desc = f"The true story behind {script.topic}: what was found, what was missing, and one leading theory."
    # Never let a model's stray hashtags or URLs corrupt the summary section.
    desc = re.sub(r"https?://\S+", "", desc)
    desc = re.sub(r"#\w+", "", desc).strip()
    return desc


def build_description(script: Script, cfg: Settings, *, limit: int | None = None) -> str:
    summary = description_summary(script)
    lines = [summary, "", "Sources:"]
    for s in script.sources:
        label = f"{s.publisher}: {s.title}" if s.publisher else s.title
        lines.append(f"- {label} — {s.url}")
    lines.extend([
        "",
        "Animated with original code-drawn stickman characters, painted backgrounds and a synthetic voice.",
        " ",
        " ".join(hashtags(script, limit=6)),
    ])
    text = "\n".join(lines)
    cap = int(limit if limit is not None else cfg.get("youtube.description_max_chars", 4500))
    if len(text) > cap:
        # Trim the summary, never the source links, if a model writes too much.
        room = max(40, cap - (len(text) - len(summary)) - 8)
        summary = summary[:room].rsplit(" ", 1)[0].rstrip(",;:") + "…"
        lines[0] = summary
        text = "\n".join(lines)
    return text[:cap]


def instagram_caption(script: Script, cfg: Settings) -> str:
    return build_description(script, cfg, limit=int(cfg.get("instagram.caption_max_chars", 2200)))


def publishing_payload(script: Script, cfg: Settings) -> dict[str, Any]:
    """All viewer-facing metadata in one place, used by publishers and tests."""
    return {
        "title": clean_title(script.title, int(cfg.get("youtube.title_max_chars", 90))),
        "youtube_description": build_description(script, cfg),
        "instagram_caption": instagram_caption(script, cfg),
        "tags": youtube_tags(script, int(cfg.get("youtube.max_tags", 8))),
        "hashtags": hashtags(script, limit=6),
        "made_for_kids": False,
        "disclosure": bool(script.realistic_scenes),
    }
