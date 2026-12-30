from __future__ import annotations

import copy
import json

import pytest

from shorts import scriptgen as scriptgen_mod
from shorts.errors import ScriptRejected
from shorts.llm import SYSTEM_FACT_CHECKER, SYSTEM_SCRIPT_WRITER, SYSTEM_TOPIC_PICKER
from shorts.metadata import publishing_payload
from shorts.models import Script, Source
from shorts.research import ResearchResult
from shorts.scriptgen import ScriptGenerator, guidance_text
from shorts.state import StateStore
from shorts.validation import validate_fact_check, validate_script_shape, variety_violations
from shorts.llm import parse_json_response


def good_check():
    return {
        "approved": True,
        "made_for_kids": False,
        "theory_language_ok": True,
        "loop_ok": True,
        "title_clickbait": False,
        "hook": 9, "clarity": 9, "safety": 10, "originality": 9, "factual": 10,
        "unsupported_claims": [], "uncertain_claims": [], "policy_flags": [],
        "banned_topics": [], "invented_quotes": [],
        "claims": [
            {"claim": "Ten people were aboard.", "status": "supported"},
            {"claim": "The ship was found in December 1872.", "status": "supported"},
            {"claim": "A lifeboat was missing.", "status": "supported"},
        ],
        "notes": "All checked claims are supported by the supplied sources.",
    }


class FakeResearch:
    def __init__(self, example):
        self.example = example
        self.calls = []

    def collect(self, candidate):
        self.calls.append(candidate["title"])
        topic = candidate["title"]
        slug = topic.lower().replace(" ", "-")
        sources = [
            Source("S1", topic, f"https://en.wikipedia.org/wiki/{slug}", "Wikipedia", "2026-12-30", f"{topic} is a real documented historical mystery."),
            Source("S2", topic, f"https://www.britannica.com/topic/{slug}", "Encyclopaedia Britannica", "2026-12-30", f"Encyclopaedia Britannica describes {topic} and its leading theories."),
        ]
        return ResearchResult(topic=topic, topic_key=topic.lower(), wikipedia_title=topic, wikipedia_url=sources[0].url, sources=sources, wikipedia_chars=500)


class FakeLLM:
    def __init__(self, example, topics=None, fact_checks=None):
        self.example = example
        self.topics = topics or [{"title": "Mary Celeste", "category": "maritime_mystery", "angle": "A ship found with no one aboard."}]
        self.fact_checks = list(fact_checks or [good_check()])
        self.calls = []

    def generate_json(self, prompt, *, system, purpose, **kwargs):
        self.calls.append({"purpose": purpose, "system": system, "prompt": prompt})
        if purpose == "topic_candidates":
            return {"topics": self.topics}
        if purpose == "script":
            data = copy.deepcopy(self.example)
            data.pop("sources", None)
            return data
        if purpose == "fact_check":
            return self.fact_checks.pop(0) if len(self.fact_checks) > 1 else self.fact_checks[0]
        raise AssertionError(purpose)


def test_hand_script_passes_all_shape_checks(cfg, example):
    errors, _warnings = validate_script_shape(example, cfg)
    assert errors == []
    errors, _ = validate_fact_check(good_check(), cfg)
    assert errors == []


def test_fact_check_strictness(cfg):
    bad = good_check()
    bad["unsupported_claims"] = ["The crew was kidnapped by pirates."]
    errors, _ = validate_fact_check(bad, cfg)
    assert any("Unsupported claims" in e for e in errors)

    low = good_check()
    low["factual"] = 8
    errors, _ = validate_fact_check(low, cfg)
    assert any("Factual score" in e for e in errors)

    theory = good_check()
    theory["theory_language_ok"] = False
    errors, _ = validate_fact_check(theory, cfg)
    assert any("Theories" in e for e in errors)

    no_claims = good_check()
    no_claims["claims"] = no_claims["claims"][:2]
    errors, _ = validate_fact_check(no_claims, cfg)
    assert any("three checked claims" in e for e in errors)


def test_variety_requires_all_five_changes(example):
    recent = [{"opening_scene": "ship_deck", "opening_palette": "storm_grey", "opening_camera": "crash_zoom", "narrative_structure": "scene_then_theory", "hook_style": "shocking_fact"}]
    violations = variety_violations(example, recent)
    assert len(violations) == 5
    changed = copy.deepcopy(example)
    changed["hook_style"] = "direct_question"
    assert len(variety_violations(changed, recent)) == 4


def test_generator_sets_own_sources_flags_and_uses_feedback(cfg, example):
    llm = FakeLLM(example)
    research = FakeResearch(example)
    state = StateStore(cfg.path("state.path"))
    feedback = {"tips": ["Recent viewers held longer on hook style 'contradiction'. Keep all hard rules."]}
    gen = ScriptGenerator(cfg, llm, research, state, feedback=feedback, log=lambda *_: None)
    script = gen.generate()
    assert isinstance(script, Script)
    assert script.approved is True
    assert script.made_for_kids is False
    assert script.topic == "Mary Celeste"
    assert [s.publisher for s in script.sources] == ["Wikipedia", "Encyclopaedia Britannica"]
    assert script.sources[0].url.startswith("https://en.wikipedia.org/")
    assert state.is_topic_used("mary celeste") is True
    assert [c["purpose"] for c in llm.calls] == ["topic_candidates", "script", "fact_check"]
    script_prompt = llm.calls[1]["prompt"]
    assert "held longer on hook style" in script_prompt
    assert "must differ in all five" in script_prompt
    # Fact check is a separate call with a different system prompt.
    assert llm.calls[2]["system"] == SYSTEM_FACT_CHECKER
    assert llm.calls[1]["system"] == SYSTEM_SCRIPT_WRITER
    assert llm.calls[0]["system"] == SYSTEM_TOPIC_PICKER
    assert "Mary Celeste is a real documented" in llm.calls[1]["prompt"]


def test_generator_rejects_bad_fact_check_then_approves_clean_topic(cfg, example):
    bad = good_check()
    bad["unsupported_claims"] = ["An invented claim."]
    llm = FakeLLM(example, topics=[
        {"title": "First Bad Topic", "category": "discovery"},
        {"title": "Voynich Manuscript", "category": "codes_ciphers", "angle": "An unreadable book."},
    ], fact_checks=[bad, good_check()])
    state = StateStore(cfg.path("state.path"))
    gen = ScriptGenerator(cfg, llm, FakeResearch(example), state, log=lambda *_: None)
    script = gen.generate()
    assert script.topic == "Voynich Manuscript"
    assert state.is_topic_used("first bad topic") is True
    assert "first bad topic" in state.data["rejected_topics"]
    used = state.data["used_topics"]
    assert "first bad topic" not in used
    assert "voynich manuscript" in used
    assert [c["purpose"] for c in llm.calls].count("script") == 2
    assert [c["purpose"] for c in llm.calls].count("fact_check") == 2


def test_generator_stops_after_three_rejections(cfg, example):
    bad = good_check()
    bad["approved"] = False
    topics = [{"title": f"Bad Topic {i}", "category": "discovery"} for i in range(1, 5)]
    llm = FakeLLM(example, topics=topics, fact_checks=[bad])
    state = StateStore(cfg.path("state.path"))
    gen = ScriptGenerator(cfg, llm, FakeResearch(example), state, log=lambda *_: None)
    with pytest.raises(ScriptRejected) as info:
        gen.generate()
    assert "No script passed all checks" in str(info.value)
    assert [c["purpose"] for c in llm.calls].count("script") == 3
    assert len(state.data["used_topics"]) == 0
    assert len(state.data["rejected_topics"]) == 3


def test_guidance_text_never_removes_rules(cfg):
    text = guidance_text({"tips": ["Prefer maritime themes.", "Still change all five style dimensions and never repeat a topic."]})
    assert "Prefer maritime" in text
    assert "never repeat a topic" in text


def test_generated_metadata_has_sources_and_disclosure(cfg, example):
    script = Script.from_dict(example)
    payload = publishing_payload(script, cfg)
    assert payload["title"] and len(payload["title"]) <= 90
    assert "Sources:" in payload["youtube_description"]
    assert "en.wikipedia.org/wiki/Mary_Celeste" in payload["youtube_description"]
    assert "#Shorts" in payload["youtube_description"]
    assert payload["made_for_kids"] is False
    assert payload["disclosure"] is False  # stylized code-drawn art, no FLUX
    assert payload["instagram_caption"].count("#") >= 3


def test_parse_json_response_handles_fences_and_garbage():
    assert parse_json_response('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_json_response('Here is JSON: {"a": 2} thanks') == {"a": 2}
    with pytest.raises(Exception):
        parse_json_response("not json at all")
