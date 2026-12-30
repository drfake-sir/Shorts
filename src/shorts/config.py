"""Configuration loading with safe environment overrides."""

from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import Any

import yaml

from .util import env_bool

ROOT = Path(__file__).resolve().parents[2]


class ConfigError(ValueError):
    pass


class Settings:
    """Read-only view over config.yaml plus a few environment overrides."""

    def __init__(self, data: dict[str, Any], *, root: Path | None = None, env: dict[str, str] | None = None):
        self.root = Path(root) if root else ROOT
        self._env = dict(os.environ if env is None else env)
        self.data = copy.deepcopy(data)
        self._apply_env()

    def _apply_env(self) -> None:
        env = self._env
        if "VIDEOS_PER_DAY" in env and env["VIDEOS_PER_DAY"] != "":
            try:
                value = int(env["VIDEOS_PER_DAY"])
            except ValueError as exc:
                raise ConfigError("VIDEOS_PER_DAY must be a whole number from 1 to 5.") from exc
            maximum = int(self.data["schedule"].get("max_videos_per_day", 5))
            if value < 1 or value > maximum:
                raise ConfigError(f"VIDEOS_PER_DAY must be from 1 to {maximum}. Got {value}.")
            self.data["schedule"]["videos_per_day"] = value
        if env_bool("PAUSE_ALL", False, ) or str(env.get("PAUSE_ALL", "")).strip().lower() in {"1", "true", "yes", "on"}:
            self.data["paused"] = True
        if env.get("VOICE_PROVIDER"):
            provider = env["VOICE_PROVIDER"].strip().lower()
            if provider not in {"auto", "edge", "piper"}:
                raise ConfigError("VOICE_PROVIDER must be auto, edge or piper.")
            self.data["voice"]["provider"] = provider
        if env.get("CAPTION_ALIGNER"):
            aligner = env["CAPTION_ALIGNER"].strip().lower()
            if aligner not in {"whisper", "proportional"}:
                raise ConfigError("CAPTION_ALIGNER must be whisper or proportional.")
            self.data["captions"]["aligner"] = aligner
        if env.get("HOSTING_PUBLIC_BASE_URL"):
            self.data["hosting"]["public_base_url"] = env["HOSTING_PUBLIC_BASE_URL"].strip().rstrip("/")
        for key, path in {
            "YOUTUBE_PRIVACY_STATUS": ("youtube", "privacy_status"),
            "INSTAGRAM_GRAPH_VERSION": ("instagram", "graph_version"),
            "INSTAGRAM_API_STYLE": ("instagram", "api_style"),
        }.items():
            if env.get(key):
                self.data[path[0]][path[1]] = env[key].strip()
        if env.get("CLOUDFLARE_IMAGES") is not None and env["CLOUDFLARE_IMAGES"].strip() != "":
            self.data["cloudflare"]["enabled"] = env_bool("CLOUDFLARE_IMAGES", True)

    def get(self, dotted: str, default: Any = None) -> Any:
        cur: Any = self.data
        for part in dotted.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        return cur

    def path(self, dotted: str, default: str | None = None) -> Path:
        value = self.get(dotted, default)
        if value is None:
            raise ConfigError(f"Missing path setting: {dotted}")
        p = Path(str(value))
        return p if p.is_absolute() else self.root / p

    @property
    def paused(self) -> bool:
        return bool(self.data.get("paused", False))

    @property
    def videos_per_day(self) -> int:
        return int(self.get("schedule.videos_per_day", 1))

    @property
    def env(self) -> dict[str, str]:
        return self._env


def load_settings(path: Path | str | None = None, *, env: dict[str, str] | None = None, root: Path | None = None) -> Settings:
    base = Path(root) if root else ROOT
    cfg_path = Path(path) if path else base / "config.yaml"
    if not cfg_path.is_absolute():
        cfg_path = base / cfg_path
    if not cfg_path.exists():
        raise ConfigError(f"Missing config file: {cfg_path}")
    with cfg_path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    return Settings(data, root=base, env=env)
