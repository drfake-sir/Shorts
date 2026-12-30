from __future__ import annotations

import copy

import pytest

from shorts.errors import HostingError, PlatformError, PolicyError, RateLimitError, TokenError
from shorts.models import Script
from shorts.pipeline import Pipeline
from shorts.state import StateStore


class FakeGenerator:
    def __init__(self, script, error=None):
        self.script = script
        self.error = error
        self.calls = 0

    def generate(self):
        self.calls += 1
        if self.error:
            raise self.error
        return self.script


class FakeRenderer:
    def __init__(self, *, flux=False, error=None):
        self.calls = []
        self.flux = flux
        self.error = error

    def __call__(self, script, cfg, *, use_ai_backgrounds=False, state=None, log=print):
        self.calls.append({"slug": script.slug, "use_ai": use_ai_backgrounds})
        if self.error:
            raise self.error
        out = cfg.path("render.outputs_dir") / f"{script.slug}.mp4"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"x" * 4096)

        class Report:
            ok = True

            def to_dict(self):
                return {"ok": True, "checks": ["probe", "audio", "captions"]}

        manifest = {
            "backgrounds": [{"source": "cloudflare_flux" if self.flux else "procedural"}],
            "audio": {"provider": "edge"},
            "captions_count": 4,
            "target_duration": 34.0,
        }
        return out, Report(), manifest


class FakeYouTube:
    def __init__(self, configured=True, errors=None):
        self.configured = configured
        self.errors = list(errors or [])
        self.upload_calls = []
        self.test_error = None

    def upload(self, video_path, payload):
        self.upload_calls.append({"path": str(video_path), "payload": copy.deepcopy(payload)})
        if self.errors:
            raise self.errors.pop(0)
        return {"video_id": f"yt{len(self.upload_calls)}", "url": f"https://www.youtube.com/shorts/yt{len(self.upload_calls)}", "privacy_status": "public", "uploaded_at": "2026-12-30T10:00:00Z"}

    def run_public_test(self, out_dir):
        if self.test_error:
            raise self.test_error
        return {"verified": True, "deleted_test_video_id": "test1"}


class FakeInstagram:
    def __init__(self, configured=True, errors=None):
        self.configured = configured
        self.errors = list(errors or [])
        self.calls = []

    def publish_reel(self, video_url, caption, *, disclosure):
        self.calls.append({"url": video_url, "caption": caption, "disclosure": disclosure})
        if self.errors:
            raise self.errors.pop(0)
        return {"media_id": f"ig{len(self.calls)}", "container_id": "c1", "url": f"https://www.instagram.com/reel/ig{len(self.calls)}/"}


class FakeHost:
    def __init__(self, configured=True, fail_publish=False):
        self.configured = configured
        self.fail_publish = fail_publish
        self.publish_calls = []
        self.verify_calls = []
        self.prune_calls = 0

    def publish(self, video_path, remote_name):
        self.publish_calls.append(remote_name)
        if self.fail_publish:
            raise HostingError("Pages is not enabled for the gh-pages branch.")
        return f"https://alice.github.io/history/media/{remote_name}"

    def verify_public_url(self, url, *, attempts=12, wait_seconds=8):
        self.verify_calls.append({"url": url, "attempts": attempts, "wait": wait_seconds})
        return {"url": url, "status": 200, "content_type": "video/mp4"}

    def download(self, url, dest):
        from pathlib import Path

        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"x" * 4096)
        return dest

    def prune(self):
        self.prune_calls += 1
        return False


class Alerts:
    def __init__(self):
        self.items = []

    def __call__(self, cfg, state, kind, subject, message, *, log=print):
        self.items.append({"kind": kind, "subject": subject, "message": message})
        return False


def make_script(example, slug="test-video"):
    data = copy.deepcopy(example)
    data["slug"] = slug
    data["title"] = "The Test Video That Nobody Explained"
    data["topic"] = "Test Mystery"
    data["topic_key"] = "test mystery"
    return Script.from_dict(data)


def build(cfg, example, *, script=None, yt=None, ig=None, host=None, renderer=None, generator=None):
    state = StateStore(cfg.path("state.path"))
    gen = generator or FakeGenerator(script or make_script(example))
    renderer = renderer or FakeRenderer()
    yt = yt if yt is not None else FakeYouTube()
    ig = ig if ig is not None else FakeInstagram()
    host = host if host is not None else FakeHost()
    alerts = Alerts()
    pipe = Pipeline(cfg, state, generator=gen, renderer=renderer, youtube=yt, instagram=ig, host=host, alert_fn=alerts, log=lambda *_: None)
    return pipe, state, gen, renderer, yt, ig, host, alerts


def test_dry_run_renders_without_hosting_or_uploading(cfg, example):
    pipe, state, gen, renderer, yt, ig, host, alerts = build(cfg, example)
    assert pipe.run_daily(dry_run=True) == 0
    assert gen.calls == 1 and len(renderer.calls) == 1
    assert host.publish_calls == [] and host.verify_calls == []
    assert yt.upload_calls == [] and ig.calls == []
    assert alerts.items == []
    rec = state.data["videos"][0]
    assert rec["publish"] is False and rec["status"] == "rendered"
    assert rec["youtube"]["status"] == "not_configured" and rec["instagram"]["status"] == "not_configured"
    assert rec["hosting"]["status"] == "not_needed"
    # Source excerpts are not copied into public state.
    assert all("excerpt" not in s for s in rec["script"]["sources"])
    assert rec["script"]["sources"][0]["url"].startswith("https://en.wikipedia.org/")


def test_real_run_publishes_both_platforms_once(cfg, example):
    pipe, state, gen, renderer, yt, ig, host, alerts = build(cfg, example)
    assert pipe.run_daily(manual=True) == 0
    assert len(yt.upload_calls) == 1 and len(ig.calls) == 1
    assert len(host.publish_calls) == 1
    rec = state.data["videos"][0]
    assert rec["status"] == "published"
    assert rec["youtube"]["status"] == "uploaded" and rec["youtube"]["video_id"] == "yt1"
    assert rec["instagram"]["status"] == "uploaded" and rec["instagram"]["media_id"] == "ig1"
    assert rec["media_url"].startswith("https://alice.github.io/history/media/")
    # Disclosure: stylized YouTube art is not labelled as realistic; Instagram gets the AI label.
    assert yt.upload_calls[0]["payload"]["disclosure"] is False
    assert ig.calls[0]["disclosure"] is True
    assert "Sources:" in ig.calls[0]["caption"]
    assert alerts.items == []
    # A second manual run on the same day does nothing.
    assert pipe.run_daily(manual=True) == 0
    assert gen.calls == 1 and len(yt.upload_calls) == 1 and len(ig.calls) == 1


def test_flux_background_sets_youtube_disclosure(cfg, example):
    pipe, state, gen, renderer, yt, ig, host, alerts = build(cfg, example, renderer=FakeRenderer(flux=True))
    assert pipe.run_daily(manual=True) == 0
    assert yt.upload_calls[0]["payload"]["disclosure"] is True
    assert state.data["videos"][0]["backgrounds_used_flux"] is True


def test_youtube_temporary_failure_does_not_block_instagram_and_retry_does_not_duplicate(cfg, example):
    yt = FakeYouTube(errors=[PlatformError("YouTube timed out", code="timeout", transient=True)])
    pipe, state, gen, renderer, yt, ig, host, alerts = build(cfg, example, yt=yt)
    assert pipe.run_daily(manual=True) == 0  # deferred retry, no alert yet
    rec = state.data["videos"][0]
    assert rec["youtube"]["status"] == "failed" and rec["instagram"]["status"] == "uploaded"
    assert rec["status"] == "partial"
    assert alerts.items == []
    assert len(ig.calls) == 1
    # Next run retries only YouTube. Instagram must not be posted twice.
    assert pipe.run_daily(manual=True) == 0
    rec = state.data["videos"][0]
    assert rec["status"] == "published"
    assert len(yt.upload_calls) == 2
    assert len(ig.calls) == 1
    assert gen.calls == 1


def test_instagram_rate_limit_retries_only_instagram(cfg, example):
    ig = FakeInstagram(errors=[RateLimitError("Instagram rate limit", code="4")])
    pipe, state, gen, renderer, yt, ig, host, alerts = build(cfg, example, ig=ig)
    assert pipe.run_daily(manual=True) == 0
    rec = state.data["videos"][0]
    assert rec["youtube"]["status"] == "uploaded" and rec["instagram"]["status"] == "failed"
    assert rec["status"] == "partial"
    assert alerts.items == []
    # Hosted URL is re-checked before the Instagram retry.
    assert pipe.run_daily(manual=True) == 0
    rec = state.data["videos"][0]
    assert rec["status"] == "published"
    assert len(yt.upload_calls) == 1
    assert len(ig.calls) == 2
    assert gen.calls == 1


def test_youtube_policy_error_pauses_all_uploads_and_alerts(cfg, example):
    yt = FakeYouTube(errors=[PolicyError("YouTube forced this upload to private.", code="forced_private")])
    pipe, state, gen, renderer, yt, ig, host, alerts = build(cfg, example, yt=yt)
    assert pipe.run_daily(manual=True) == 2
    rec = state.data["videos"][0]
    assert state.data["paused_uploading"] is True
    assert "policy" in state.data["pause_reason"].lower()
    assert rec["youtube"]["status"] == "blocked"
    assert rec["instagram"]["status"] == "pending"  # never attempted after the policy stop
    assert ig.calls == []
    assert len(alerts.items) == 1 and alerts.items[0]["kind"] == "policy"
    # While paused, a new scheduled run generates nothing.
    assert pipe.run_daily(manual=True) == 0
    assert gen.calls == 1 and len(yt.upload_calls) == 1 and ig.calls == []


def test_token_error_alerts_but_other_platform_still_publishes(cfg, example):
    yt = FakeYouTube(errors=[TokenError("YouTube token expired. Run youtube-auth again.", code="invalid_grant")])
    pipe, state, gen, renderer, yt, ig, host, alerts = build(cfg, example, yt=yt)
    assert pipe.run_daily(manual=True) == 1
    rec = state.data["videos"][0]
    assert state.data["paused_uploading"] is False
    assert rec["youtube"]["status"] == "failed" and rec["instagram"]["status"] == "uploaded"
    assert rec["status"] == "partial"
    assert len(ig.calls) == 1
    assert [a["kind"] for a in alerts.items] == ["token"]
    assert "token expired" in alerts.items[0]["message"]


def test_instagram_failure_still_publishes_youtube(cfg, example):
    ig = FakeInstagram(errors=[PlatformError("Instagram server error", code="500", transient=True)])
    pipe, state, gen, renderer, yt, ig, host, alerts = build(cfg, example, ig=ig)
    pipe.run_daily(manual=True)
    rec = state.data["videos"][0]
    assert rec["youtube"]["status"] == "uploaded"
    assert rec["instagram"]["status"] == "failed"
    assert rec["status"] == "partial"
    assert len(yt.upload_calls) == 1


def test_hosting_failure_alerts_and_still_uploads_youtube(cfg, example):
    host = FakeHost(fail_publish=True)
    pipe, state, gen, renderer, yt, ig, host, alerts = build(cfg, example, host=host)
    assert pipe.run_daily(manual=True) == 1
    rec = state.data["videos"][0]
    assert rec["youtube"]["status"] == "uploaded"
    assert rec["instagram"]["status"] == "failed"
    assert rec["instagram"]["last_error_code"] == "hosting_unavailable"
    assert rec["status"] == "partial"
    assert ig.calls == []
    assert any(a["subject"] == "Public video hosting failed" for a in alerts.items)


def test_no_platform_connected_fails_before_generating(cfg, example):
    pipe, state, gen, renderer, yt, ig, host, alerts = build(cfg, example, yt=FakeYouTube(configured=False), ig=FakeInstagram(configured=False))
    assert pipe.run_daily(manual=True) == 1
    assert gen.calls == 0 and renderer.calls == []
    assert "Neither YouTube nor Instagram is connected" in alerts.items[0]["message"]


def test_pause_switch_does_everything_nothing(cfg_factory, example):
    cfg = cfg_factory({"PAUSE_ALL": "true"})
    pipe, state, gen, renderer, yt, ig, host, alerts = build(cfg, example)
    assert pipe.run_daily(manual=True) == 0
    assert gen.calls == 0 and yt.upload_calls == [] and alerts.items == []


def test_render_failure_alerts_and_uploads_nothing(cfg, example):
    pipe, state, gen, renderer, yt, ig, host, alerts = build(cfg, example, renderer=FakeRenderer(error=RuntimeError("quality check failed: frozen frames")))
    assert pipe.run_daily(manual=True) == 1
    assert yt.upload_calls == [] and ig.calls == []
    assert state.data["videos"] == []
    assert alerts.items[0]["kind"] == "error"
    assert "frozen frames" in alerts.items[0]["message"]


def test_youtube_test_policy_error_pauses_and_alerts(cfg, example):
    yt = FakeYouTube()
    yt.test_error = PolicyError("YouTube forced the test private.", code="forced_private", details={"video_id": "p1"})
    pipe, state, gen, renderer, yt, ig, host, alerts = build(cfg, example, yt=yt)
    assert pipe.run_youtube_test() == 2
    assert state.data["paused_uploading"] is True
    assert alerts.items[0]["kind"] == "policy"
    assert "forced the test private" in alerts.items[0]["message"]


def test_youtube_test_token_error_alerts_without_pausing(cfg, example):
    yt = FakeYouTube()
    yt.test_error = TokenError("Refresh token is expired.", code="invalid_grant")
    pipe, state, gen, renderer, yt, ig, host, alerts = build(cfg, example, yt=yt)
    assert pipe.run_youtube_test() == 1
    assert state.data["paused_uploading"] is False
    assert alerts.items[0]["kind"] == "token"


class _Query:
    def __init__(self, result):
        self.result = result

    def execute(self):
        return self.result


class _FakeAnalytics:
    def reports(self):
        return self

    def query(self, **kwargs):
        return _Query({
            "columnHeaders": [{"name": h} for h in ("video", "views", "estimatedMinutesWatched", "averageViewDuration", "averageViewPercentage", "likes", "comments")],
            "rows": [["yt-old", 250, 40.5, 18.0, 58.0, 12, 3]],
        })


def test_weekly_collects_stats_updates_feedback_and_prunes(cfg, example):
    cfg = cfg_factory_env(cfg, [])
    state = StateStore(cfg.path("state.path"))
    state.data["videos"] = [{
        "slug": "old-video", "title": "Old Video Title", "publish": True, "status": "published",
        "features": {"topic_category": "maritime_mystery", "hook_style": "shocking_fact", "opening_scene": "ship_deck", "narrative_structure": "scene_then_theory", "opening_palette": "storm_grey", "opening_camera": "crash_zoom"},
        "youtube": {"status": "uploaded", "video_id": "yt-old"},
        "instagram": {"status": "not_configured"},
        "metrics": {},
        "script": example,
    }]
    state.save()
    host = FakeHost()
    pipe = Pipeline(
        cfg, state, generator=FakeGenerator(make_script(example)), renderer=FakeRenderer(),
        youtube=FakeYouTube(configured=False), instagram=FakeInstagram(configured=False), host=host,
        alert_fn=Alerts(), log=lambda *_: None,
        analytics_service_factory=lambda: _FakeAnalytics(),
        data_service_factory=lambda: (_ for _ in ()).throw(AssertionError("data API should not be needed")),
    )
    assert pipe.run_weekly() == 0
    rec = state.data["videos"][0]
    assert rec["metrics"]["youtube"]["views"] == 250
    assert rec["metrics"]["youtube"]["average_view_percentage"] == 58.0
    assert rec["metrics"]["youtube"]["source"] == "youtube_analytics"
    assert cfg.path("state.feedback_path").exists()
    import json
    fb = json.loads(cfg.path("state.feedback_path").read_text())
    assert fb["videos_with_metrics"] == 1
    # One video is below the minimum sample of 2, so no style preference is claimed.
    assert all(not rows for rows in fb["preferred"].values())
    assert "Not enough comparable viewer data yet" in fb["tips"][0]
    assert host.prune_calls == 1


def cfg_factory_env(cfg, _unused):
    return cfg
