from __future__ import annotations

import json

from shorts.analytics import update_state_metrics
from shorts.captions import chunk_words
from shorts.feedback import build_feedback, video_holding_score
from shorts.render import caption_layout
from shorts.state import StateStore
from shorts.util import iso_now


def test_chunks_are_short_and_balanced():
    text = "Ten people are missing: seven crew, the captain, his wife, and their little girl."
    chunks = chunk_words(text, max_words=4, min_words=2)
    assert all(1 <= len(c.split()) <= 4 for c in chunks)
    assert all(len(c.split()) >= 2 for c in chunks)
    assert " ".join(chunks) == text
    # No single-word chunk when the text can be balanced.
    other = chunk_words("The small lifeboat is gone.", max_words=4, min_words=2)
    assert other == ["The small lifeboat", "is gone."]


def test_caption_layout_respects_safe_area(cfg):
    # Realistic caption chunks are at most 4 words (chunk_words enforces this).
    for text in ("Ten people vanished.", "Their ship kept sailing.", "something else? Because...", "small lifeboat is gone.", "the captain fear an"):
        placements, ink_box = caption_layout(text, cfg, 1080, 1920)
        assert placements and len(ink_box) == 4
        left, top, right, bottom = ink_box
        assert left >= 56 - 0.5
        assert right <= 920 + 0.5
        assert top >= 1300 - 0.5
        assert bottom <= 1620 + 0.5
        # Short lines stay on one line.
        if text in ("Ten people vanished.", "Their ship kept sailing."):
            assert len(placements) == 1


def test_holding_score_prefers_youtube_view_percentage():
    score, basis = video_holding_score({"youtube": {"average_view_percentage": 62.0, "views": 1000}})
    assert basis == "youtube_average_view_percentage"
    assert abs(score - 0.62) < 1e-6
    proxy, pbasis = video_holding_score({"youtube": {"views": 1000, "likes": 50, "comments": 5}})
    assert pbasis == "views_engagement_proxy"
    assert 0 < proxy <= 1
    assert video_holding_score({}) == (None, "no_usable_data")


def _video(slug, hook, score, views=1000):
    return {
        "slug": slug,
        "features": {
            "topic_category": "maritime_mystery", "hook_style": hook, "opening_scene": "ship_deck",
            "narrative_structure": "scene_then_theory", "opening_palette": "storm_grey", "opening_camera": "crash_zoom",
        },
        "metrics": {"youtube": {"average_view_percentage": score, "views": views, "likes": 10, "comments": 1}},
    }


def test_feedback_prefers_retained_style_but_keeps_hard_rules(cfg, state):
    state.data["videos"] = [
        _video("a", "shocking_fact", 60.0),
        _video("b", "shocking_fact", 70.0),
        _video("c", "direct_question", 30.0),
        _video("d", "direct_question", 40.0),
    ]
    fb = build_feedback(cfg, state, log=lambda *_: None)
    assert fb["videos_with_metrics"] == 4
    assert fb["preferred"]["hook_style"][0] == {"value": "shocking_fact", "mean_score": 0.65, "n": 2}
    joined = " ".join(fb["tips"])
    assert "shocking fact" in joined
    assert "change all five style dimensions" in joined
    assert "hard rules" in joined.lower()
    assert "note" in fb and "never changed" in fb["note"]
    saved = json.loads(cfg.path("state.feedback_path").read_text())
    assert saved["preferred"]["hook_style"][0]["value"] == "shocking_fact"


def test_feedback_small_sample_is_only_a_hint(cfg, state):
    state.data["videos"] = [_video("a", "shocking_fact", 60.0)]
    fb = build_feedback(cfg, state, log=lambda *_: None)
    assert fb["videos_with_metrics"] == 1
    assert all(not rows for rows in fb["preferred"].values())
    assert "Not enough comparable viewer data yet" in fb["tips"][0]


def test_update_state_metrics_merges_platform_stats(cfg, state):
    state.data["videos"] = [{
        "slug": "a", "publish": True,
        "youtube": {"status": "uploaded", "video_id": "yt1"},
        "instagram": {"status": "uploaded", "media_id": "ig1"},
        "metrics": {},
    }]
    count = update_state_metrics(
        cfg, state,
        {"yt1": {"views": 120, "likes": 7, "comments": 2, "average_view_percentage": 55.0, "source": "youtube_analytics"}},
        {"ig1": {"views": 80, "likes": 4, "source": "instagram"}},
    )
    assert count == 1
    v = state.data["videos"][0]
    assert v["metrics"]["youtube"]["views"] == 120
    assert v["metrics"]["youtube"]["average_view_percentage"] == 55.0
    assert v["metrics"]["instagram"]["views"] == 80
    assert "fetched_at" in v["metrics"]["youtube"]
    # Persisted to disk, so the next wiped runner still has it.
    assert StateStore(cfg.path("state.path")).data["videos"][0]["metrics"]["youtube"]["views"] == 120
