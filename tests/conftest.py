from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from shorts.config import Settings, load_settings
from shorts.state import StateStore

PROJECT_ROOT = Path(__file__).resolve().parents[1]
FONT = PROJECT_ROOT / "assets" / "fonts" / "Anton-Regular.ttf"


@pytest.fixture
def cfg_factory(tmp_path):
    def make(env: dict[str, str] | None = None) -> Settings:
        shutil.copy(PROJECT_ROOT / "config.yaml", tmp_path / "config.yaml")
        cfg = load_settings(root=tmp_path, env=env or {})
        cfg.data["captions"]["font"] = str(FONT)
        return cfg

    return make


@pytest.fixture
def cfg(cfg_factory) -> Settings:
    return cfg_factory({})


@pytest.fixture
def state(cfg) -> StateStore:
    return StateStore(cfg.path("state.path"))


@pytest.fixture
def example() -> dict:
    return json.loads((PROJECT_ROOT / "examples" / "mary_celeste.json").read_text(encoding="utf-8"))
