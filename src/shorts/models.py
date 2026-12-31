"""Data models shared by the pipeline."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class Character:
    costume: str = "everyday"
    x: float = 0.5
    feet_y: float = 0.66
    height: float = 0.28
    expression: str = "neutral"
    pose: str = "down"
    facing: int = 1
    role: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "Character":
        data = dict(data or {})
        allowed = {f for f in cls.__dataclass_fields__}
        clean = {k: v for k, v in data.items() if k in allowed}
        if "facing" in clean:
            clean["facing"] = 1 if clean["facing"] != -1 and str(clean["facing"]).lower() not in {"-1", "left"} else -1
        return cls(**clean)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Beat:
    index: int
    narration: str
    label: str = ""
    scene_type: str = "ship_deck"
    camera: str = "push_in"
    palette: str = "storm_grey"
    characters: list[Character] = field(default_factory=list)
    prompt: str = ""
    start: float = 0.0
    end: float = 0.0
    duration: float = 0.0

    @classmethod
    def from_dict(cls, data: dict[str, Any], index: int = 0) -> "Beat":
        return cls(
            index=int(data.get("index", index)),
            narration=str(data.get("narration", "")).strip(),
            label=str(data.get("label", "")).strip(),
            scene_type=str(data.get("scene_type", "ship_deck")).strip(),
            camera=str(data.get("camera", "push_in")).strip(),
            palette=str(data.get("palette", "storm_grey")).strip(),
            characters=[Character.from_dict(c) for c in data.get("characters", []) or []],
            prompt=str(data.get("prompt", "")).strip(),
            start=float(data.get("start", 0.0)),
            end=float(data.get("end", 0.0)),
            duration=float(data.get("duration", 0.0)),
        )

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["characters"] = [c.to_dict() for c in self.characters]
        return d


@dataclass
class Source:
    id: str
    title: str
    url: str
    publisher: str = ""
    accessed: str = ""
    excerpt: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Source":
        return cls(
            id=str(data.get("id", "")),
            title=str(data.get("title", "")),
            url=str(data.get("url", "")),
            publisher=str(data.get("publisher", "")),
            accessed=str(data.get("accessed", "")),
            excerpt=str(data.get("excerpt", "")),
        )

    def to_dict(self, include_excerpt: bool = True) -> dict[str, Any]:
        d = asdict(self)
        if not include_excerpt:
            d.pop("excerpt", None)
        return d


@dataclass
class Script:
    slug: str
    title: str
    topic: str
    topic_key: str
    topic_category: str
    hook_style: str
    narrative_structure: str
    opening_scene: str
    camera_style: str
    language: str
    made_for_kids: bool
    age_range: str
    estimated_seconds: float
    beats: list[Beat]
    sources: list[Source]
    hashtags: list[str] = field(default_factory=list)
    description: str = ""
    realistic_scenes: bool = False
    disclosure_note: str = ""
    loop_back: bool = True
    created_at: str = ""
    approved: bool = False
    check: dict[str, Any] = field(default_factory=dict)
    generator: str = ""
    model: str = ""
    audio_provider: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any], *, source_fallback: str = "") -> "Script":
        beats = [Beat.from_dict(b, i) for i, b in enumerate(data.get("beats") or data.get("scenes") or [])]
        sources = [Source.from_dict(s) for s in (data.get("sources") or []) if isinstance(s, dict)]
        topic = str(data.get("topic") or "Untitled").strip()
        return cls(
            slug=str(data.get("slug") or "").strip(),
            title=str(data.get("title") or "").strip(),
            topic=topic,
            topic_key=str(data.get("topic_key") or "").strip(),
            topic_category=str(data.get("topic_category") or "history").strip(),
            hook_style=str(data.get("hook_style") or "shocking_fact").strip(),
            narrative_structure=str(data.get("narrative_structure") or "mystery_reveal").strip(),
            opening_scene=str(data.get("opening_scene") or (beats[0].scene_type if beats else "")).strip(),
            camera_style=str(data.get("camera_style") or "mixed").strip(),
            language=str(data.get("language") or "en").strip(),
            made_for_kids=bool(data.get("made_for_kids", False)),
            age_range=str(data.get("age_range") or "13+").strip(),
            estimated_seconds=float(data.get("estimated_seconds") or 0.0),
            beats=beats,
            sources=sources,
            hashtags=[str(h) for h in (data.get("hashtags") or [])],
            description=str(data.get("description") or "").strip(),
            realistic_scenes=bool(data.get("realistic_scenes", False)),
            disclosure_note=str(data.get("disclosure_note") or "").strip(),
            loop_back=bool(data.get("loop_back", True)),
            created_at=str(data.get("created_at") or "").strip(),
            approved=bool(data.get("approved", False)),
            check=dict(data.get("check") or {}),
            generator=str(data.get("generator") or "").strip(),
            model=str(data.get("model") or "").strip(),
            audio_provider=str(data.get("audio_provider") or "").strip(),
            extra={k: v for k, v in data.items() if k not in {
                "slug", "title", "topic", "topic_key", "topic_category", "hook_style", "narrative_structure",
                "opening_scene", "camera_style", "language", "made_for_kids", "age_range", "estimated_seconds",
                "beats", "scenes", "sources", "hashtags", "description", "realistic_scenes", "disclosure_note",
                "loop_back", "created_at", "approved", "check", "generator", "model", "audio_provider",
            }},
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "slug": self.slug,
            "title": self.title,
            "topic": self.topic,
            "topic_key": self.topic_key,
            "topic_category": self.topic_category,
            "hook_style": self.hook_style,
            "narrative_structure": self.narrative_structure,
            "opening_scene": self.opening_scene,
            "camera_style": self.camera_style,
            "language": self.language,
            "made_for_kids": self.made_for_kids,
            "age_range": self.age_range,
            "estimated_seconds": self.estimated_seconds,
            "beats": [b.to_dict() for b in self.beats],
            "sources": [s.to_dict() for s in self.sources],
            "hashtags": list(self.hashtags),
            "description": self.description,
            "realistic_scenes": self.realistic_scenes,
            "disclosure_note": self.disclosure_note,
            "loop_back": self.loop_back,
            "created_at": self.created_at,
            "approved": self.approved,
            "check": dict(self.check),
            "generator": self.generator,
            "model": self.model,
            "audio_provider": self.audio_provider,
        }

    @property
    def total_duration(self) -> float:
        return max((b.end for b in self.beats), default=0.0)


@dataclass
class CaptionChunk:
    text: str
    start: float
    end: float
    beat_index: int
    words: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
