from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from shorts import alerts as alerts_mod
from shorts import hosting as hosting_mod
from shorts.alerts import send_alert, smtp_configured
from shorts.analytics import fetch_instagram_stats, fetch_youtube_stats
from shorts.errors import HostingError, PlatformError, PolicyError, TokenError
from shorts.hosting import GitHubPagesHost, LocalHost, media_name, pages_base_url, parse_repo
from shorts.state import StateStore


# ---------- hosting ----------
def test_pages_urls_and_media_names():
    cfg = SimpleNamespace(get=lambda key, default=None: default)
    assert pages_base_url(cfg, "alice/history") == "https://alice.github.io/history/media"
    assert pages_base_url(cfg, "alice/alice.github.io") == "https://alice.github.io/media"
    assert media_name("2026-12-30", "the-ship") == "2026-12-30-the-ship.mp4"
    assert parse_repo("alice/history") == ("alice", "history")
    with pytest.raises(HostingError):
        parse_repo("no-slash")
    with pytest.raises(HostingError):
        pages_base_url(cfg, "no-slash")


def test_local_host_roundtrip(tmp_path):
    host = LocalHost(tmp_path / "media")
    video = tmp_path / "v.mp4"
    video.write_bytes(b"video-bytes")
    url = host.publish(video, "2026-12-30-x.mp4")
    assert url == "https://example.test/media/2026-12-30-x.mp4"
    assert host.verify_public_url(url)["content_type"] == "video/mp4"
    dest = host.download(url, tmp_path / "copy.mp4")
    assert dest.read_bytes() == b"video-bytes"


def _git_repo(path: Path) -> None:
    path.mkdir(parents=True)
    for args in (["init", "-b", "gh-pages"], ["config", "user.name", "Test"], ["config", "user.email", "test@example.com"]):
        subprocess.run(["git", *args], cwd=path, check=True, capture_output=True)


def test_github_pages_publish_prunes_old_media(cfg, tmp_path):
    cfg.data["hosting"]["repo_dir"] = str(tmp_path / "pages-repo")
    repo = tmp_path / "pages-repo"
    _git_repo(repo)
    host = GitHubPagesHost(cfg, env={"GITHUB_REPOSITORY": "alice/history", "GH_TOKEN": "tok"}, log=lambda *_: None)
    assert host.configured is True
    assert pages_base_url(cfg, "alice/history") == "https://alice.github.io/history/media"
    old = repo / "media" / "2020-01-01-old.mp4"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"old")
    recent = repo / "media" / "2026-12-29-recent.mp4"
    recent.write_bytes(b"recent")

    pushed = []
    host._clone_or_init = lambda askpass: None  # local test repo already exists

    def fake_git(args, *, cwd, askpass):
        if args and args[0] == "push":
            pushed.append(args)
            return
        subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)

    host._git = fake_git
    video = tmp_path / "new.mp4"
    video.write_bytes(b"new-video-bytes")
    url = host.publish(video, "2026-12-30-new.mp4")
    assert url == "https://alice.github.io/history/media/2026-12-30-new.mp4"
    assert (repo / "media" / "2026-12-30-new.mp4").read_bytes() == b"new-video-bytes"
    assert not old.exists()  # older than keep_media_days
    assert recent.exists()
    assert (repo / ".nojekyll").exists()
    assert pushed and pushed[0] == ["push", "origin", "HEAD:gh-pages"]
    # A second publish with the same file does not create an empty commit.
    before = len(pushed)
    host.publish(video, "2026-12-30-new.mp4")
    assert len(pushed) == before


def test_github_pages_verify_requires_video_content_type(cfg, monkeypatch):
    host = GitHubPagesHost(cfg, env={"GITHUB_REPOSITORY": "alice/history", "GH_TOKEN": "tok"}, log=lambda *_: None)

    class Resp:
        def __init__(self, status, ctype, length="123456"):
            self.status_code = status
            self.headers = {"content-type": ctype, "content-length": length}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(hosting_mod.requests, "get", lambda *a, **k: Resp(200, "text/html"))
    with pytest.raises(HostingError) as info:
        host.verify_public_url("https://alice.github.io/history/media/a.mp4", attempts=1, wait_seconds=0)
    assert "video/mp4" in str(info.value) and "Settings > Pages" in str(info.value)

    monkeypatch.setattr(hosting_mod.requests, "get", lambda *a, **k: Resp(200, "video/mp4"))
    ok = host.verify_public_url("https://alice.github.io/history/media/a.mp4", attempts=1, wait_seconds=0)
    assert ok["status"] == 200 and ok["length"] == 123456


# ---------- alerts ----------
def test_alert_without_smtp_is_recorded_only(cfg, state):
    assert smtp_configured(cfg) is False
    assert send_alert(cfg, state, "token", "Token expired", "Please re-run youtube-auth.", log=lambda *_: None) is False
    assert state.data["alerts"][-1]["kind"] == "token"
    assert state.data["last_error"]["message"] == "Please re-run youtube-auth."


def test_alert_with_smtp_sends_email(cfg_factory, monkeypatch):
    cfg = cfg_factory({"ALERT_EMAIL_TO": "owner@example.com", "SMTP_USERNAME": "bot@example.com", "SMTP_PASSWORD": "app-password"})
    state = StateStore(cfg.path("state.path"))
    sent = {}

    class FakeSMTP:
        def __init__(self, host, port, timeout=None):
            sent["host"] = host
            sent["port"] = port

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def starttls(self):
            sent["tls"] = True

        def login(self, user, password):
            sent["login"] = (user, password)

        def send_message(self, msg):
            sent["subject"] = msg["Subject"]
            sent["to"] = msg["To"]
            sent["body"] = msg.get_content()

    monkeypatch.setattr(alerts_mod.smtplib, "SMTP", FakeSMTP)
    assert smtp_configured(cfg) is True
    assert send_alert(cfg, state, "policy", "Uploads paused", "Instagram rejected the Reel.", log=lambda *_: None) is True
    assert sent["login"] == ("bot@example.com", "app-password")
    assert sent["to"] == "owner@example.com"
    assert "Uploads paused" in sent["subject"]
    assert "Instagram rejected the Reel." in sent["body"]


def test_alert_smtp_failure_does_not_crash(cfg_factory, monkeypatch):
    cfg = cfg_factory({"ALERT_EMAIL_TO": "owner@example.com", "SMTP_USERNAME": "bot@example.com", "SMTP_PASSWORD": "bad"})
    state = StateStore(cfg.path("state.path"))

    class BrokenSMTP:
        def __init__(self, *a, **k):
            raise OSError("network down")

    monkeypatch.setattr(alerts_mod.smtplib, "SMTP", BrokenSMTP)
    assert send_alert(cfg, state, "error", "Something broke", "Details.", log=lambda *_: None) is False
    assert state.data["alerts"]


# ---------- analytics ----------
class _Q:
    def __init__(self, result=None, error=None):
        self.result = result
        self.error = error

    def execute(self):
        if self.error:
            raise self.error
        return self.result


class _FakeAnalyticsService:
    def __init__(self, result=None, error=None):
        self.result = result
        self.error = error
        self.kwargs = None

    def reports(self):
        return self

    def query(self, **kwargs):
        self.kwargs = kwargs
        return _Q(self.result, self.error)


class _FakeDataService:
    def __init__(self, items):
        self.items = items

    def videos(self):
        return self

    def list(self, **kwargs):
        return _Q({"items": self.items})


def _yt_state(cfg):
    state = StateStore(cfg.path("state.path"))
    state.data["videos"] = [{
        "slug": "a", "publish": True,
        "youtube": {"status": "uploaded", "video_id": "yt1"},
        "instagram": {"status": "uploaded", "media_id": "m1"},
        "metrics": {},
    }]
    state.save()
    return state


def test_youtube_analytics_parses_retention(cfg):
    state = _yt_state(cfg)
    analytics = _FakeAnalyticsService(result={
        "columnHeaders": [{"name": h} for h in ("video", "views", "estimatedMinutesWatched", "averageViewDuration", "averageViewPercentage", "likes", "comments")],
        "rows": [["yt1", 500, 90.5, 21.0, 61.5, 30, 4]],
    })
    out = fetch_youtube_stats(cfg, state, analytics_service_factory=lambda: analytics, data_service_factory=lambda: (_ for _ in ()).throw(AssertionError("no fallback")), log=lambda *_: None)
    rec = out["yt1"]
    assert rec["views"] == 500 and rec["average_view_percentage"] == 61.5 and rec["likes"] == 30
    assert rec["source"] == "youtube_analytics"
    assert analytics.kwargs["ids"] == "channel==MINE"
    assert analytics.kwargs["metrics"].startswith("views,estimatedMinutesWatched")
    assert analytics.kwargs["filters"] == "video==yt1"
    assert analytics.kwargs["dimensions"] == "video"


def test_youtube_stats_falls_back_to_data_api(cfg):
    state = _yt_state(cfg)
    analytics = _FakeAnalyticsService(error=RuntimeError("API not enabled for this project"))
    data = _FakeDataService([{"id": "yt1", "statistics": {"viewCount": "321", "likeCount": "9", "commentCount": "2"}}])
    out = fetch_youtube_stats(cfg, state, analytics_service_factory=lambda: analytics, data_service_factory=lambda: data, log=lambda *_: None)
    rec = out["yt1"]
    assert rec["views"] == 321 and rec["likes"] == 9 and rec["comments"] == 2
    assert rec["average_view_percentage"] is None
    assert rec["source"] == "youtube_data"


def test_youtube_stats_invalid_grant_raises_token_error(cfg):
    state = _yt_state(cfg)
    analytics = _FakeAnalyticsService(error=RuntimeError("invalid_grant: Token has been expired or revoked"))
    with pytest.raises(TokenError):
        fetch_youtube_stats(cfg, state, analytics_service_factory=lambda: analytics, data_service_factory=lambda: None, log=lambda *_: None)


def test_instagram_stats_collects_available_metrics(cfg):
    state = _yt_state(cfg)

    class FakePublisher:
        access_token = "tok"

        def __init__(self):
            self.calls = []
            self.refreshed = False

        def maybe_refresh_token(self):
            self.refreshed = True

        def _base(self):
            return "https://graph.instagram.com/v27.0"

        def _call(self, method, url, *, params=None, data=None, timeout=90):
            self.calls.append((method, url, params))
            if url.endswith("/m1"):
                return {"like_count": 9, "comments_count": 2, "permalink": "https://www.instagram.com/reel/m1/"}
            if url.endswith("/m1/insights"):
                metric = params["metric"]
                if metric == "shares":
                    raise PlatformError("metric unsupported", code="unsupported", transient=False)
                return {"data": [{"values": [{"value": {"views": 180, "reach": 140, "saved": 6}.get(metric, 1)}]}]}
            raise AssertionError(url)

    pub = FakePublisher()
    out = fetch_instagram_stats(cfg, state, pub, log=lambda *_: None)
    rec = out["m1"]
    assert pub.refreshed is True
    assert rec["likes"] == 9 and rec["comments"] == 2
    assert rec["views"] == 180 and rec["reach"] == 140 and rec["saved"] == 6
    assert rec["shares"] is None
    assert rec["permalink"].endswith("/m1/")
