from __future__ import annotations

import base64

import pytest

from shorts import instagram as ig_mod
from shorts.config import Settings
from shorts.errors import PlatformError, PolicyError, RateLimitError, TokenError
from shorts.instagram import InstagramPublisher, update_github_secret
from shorts.metadata import publishing_payload
from shorts.models import Script
from shorts.state import StateStore
from shorts.util import iso_now
from shorts.youtube import YouTubePublisher, build_video_body, upload_video


# ---------- YouTube fakes ----------
class _Req:
    def __init__(self, result=None):
        self.result = result

    def execute(self):
        return self.result

    def next_chunk(self):
        return None, self.result


class _Videos:
    def __init__(self, service):
        self.s = service

    def insert(self, **kwargs):
        self.s.calls.append(("insert", kwargs))
        return _Req({"id": self.s.new_id})

    def list(self, **kwargs):
        self.s.calls.append(("list", kwargs))
        return _Req({"items": [{"id": self.s.new_id, "status": {"privacyStatus": self.s.actual_privacy}}]})

    def delete(self, **kwargs):
        self.s.calls.append(("delete", kwargs))
        return _Req({})


class FakeYouTubeService:
    def __init__(self, privacy="public", new_id="vid123"):
        self.calls = []
        self.actual_privacy = privacy
        self.new_id = new_id

    def videos(self):
        return _Videos(self)


def test_youtube_body_has_required_fields(cfg, example):
    payload = publishing_payload(Script.from_dict(example), cfg)
    payload["disclosure"] = True
    body = build_video_body(payload, cfg, privacy_status="private")
    assert body["snippet"]["title"] == payload["title"]
    assert body["snippet"]["categoryId"] == "27"
    assert body["snippet"]["defaultLanguage"] == "en"
    assert body["status"]["privacyStatus"] == "private"
    assert body["status"]["selfDeclaredMadeForKids"] is False
    assert body["status"]["containsSyntheticMedia"] is True
    assert body["status"]["license"] == "youtube"
    assert body["status"]["embeddable"] is True
    with pytest.raises(Exception):
        build_video_body(payload, cfg, privacy_status="friends")


def test_youtube_upload_confirms_public_and_disclosure(cfg, example, tmp_path):
    service = FakeYouTubeService(privacy="public", new_id="abc")
    payload = publishing_payload(Script.from_dict(example), cfg)
    payload["disclosure"] = True
    video = tmp_path / "v.mp4"
    video.write_bytes(b"fake-mp4-for-upload-stub")
    result = upload_video(service, video, payload, cfg, privacy_status="public", notify_subscribers=False, log=lambda *_: None)
    assert result["video_id"] == "abc"
    assert result["privacy_status"] == "public"
    assert result["url"] == "https://www.youtube.com/shorts/abc"
    insert_kwargs = [kw for name, kw in service.calls if name == "insert"][0]
    assert insert_kwargs["part"] == "snippet,status"
    assert insert_kwargs["body"]["status"]["containsSyntheticMedia"] is True
    assert insert_kwargs["notifySubscribers"] is False


def test_youtube_forced_private_raises_policy_error_with_video_id(cfg, example, tmp_path):
    service = FakeYouTubeService(privacy="private", new_id="priv1")
    payload = publishing_payload(Script.from_dict(example), cfg)
    payload["disclosure"] = False
    video = tmp_path / "v.mp4"
    video.write_bytes(b"fake-mp4-for-upload-stub")
    with pytest.raises(PolicyError) as info:
        upload_video(service, video, payload, cfg, privacy_status="public", log=lambda *_: None)
    assert info.value.code == "forced_private"
    assert info.value.details["video_id"] == "priv1"
    assert info.value.details["actual"] == "private"


def test_youtube_public_test_locks_until_passed_and_deletes_forced_private(cfg, example, tmp_path):
    state = StateStore(cfg.path("state.path"))
    publisher = YouTubePublisher(cfg, state, service_factory=lambda: FakeYouTubeService(privacy="public"))
    video = tmp_path / "v.mp4"
    video.write_bytes(b"fake-mp4-for-upload-stub")
    payload = publishing_payload(Script.from_dict(example), cfg)
    payload["disclosure"] = False
    # Public uploads stay locked until the public-upload test passes.
    with pytest.raises(TokenError) as info:
        publisher.upload(video, payload)
    assert info.value.code == "test_required"

    # A forced-private test must be deleted and must not unlock uploads.
    priv = FakeYouTubeService(privacy="private", new_id="priv-test")
    publisher = YouTubePublisher(cfg, state, service_factory=lambda: priv)
    with pytest.raises(PolicyError):
        publisher.run_public_test(tmp_path / "tests", service_factory=lambda: priv)
    assert state.data["youtube_verified"] is False
    assert ("delete", {"id": "priv-test"}) in priv.calls

    # Passing public test deletes the test and unlocks daily public uploads.
    good = FakeYouTubeService(privacy="public", new_id="pub-test")
    result = publisher.run_public_test(tmp_path / "tests", service_factory=lambda: good)
    assert result["verified"] is True
    assert state.data["youtube_verified"] is True
    assert ("delete", {"id": "pub-test"}) in good.calls
    assert one_upload_privacy(cfg, example, tmp_path, state, publisher) == "public"


def one_upload_privacy(cfg, example, tmp_path, state, publisher):
    service = FakeYouTubeService(privacy="public", new_id="daily1")
    publisher._service_factory = lambda: service
    video = tmp_path / "v.mp4"
    video.write_bytes(b"fake-mp4-for-upload-stub")
    payload = publishing_payload(Script.from_dict(example), cfg)
    payload["disclosure"] = False
    publisher.upload(video, payload)
    insert_kwargs = [kw for name, kw in service.calls if name == "insert"][0]
    return insert_kwargs["body"]["status"]["privacyStatus"]


# ---------- Instagram fakes ----------
class _Resp:
    def __init__(self, status=200, payload=None, text=""):
        self.status_code = status
        self._payload = payload if payload is not None else {}
        self.text = text

    def json(self):
        return self._payload


class FakeHTTP:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []
        self.puts = []

    def request(self, method, url, *, params=None, data=None, timeout=None):
        self.calls.append((method, url, dict(params or {}), dict(data or {})))
        return self.handler(method, url, params or {}, data or {})

    def get(self, url, *, headers=None, timeout=None):
        return self.handler("GET", url, {}, {})

    def put(self, url, *, headers=None, json=None, timeout=None):
        self.puts.append({"url": url, "headers": headers, "json": json})
        return _Resp(201, {})


def ig_cfg(cfg_factory):
    return cfg_factory({
        "INSTAGRAM_ACCESS_TOKEN": "tok-old",
        "INSTAGRAM_USER_ID": "uid1",
        "GH_SECRETS_TOKEN": "pat1",
        "GITHUB_REPOSITORY": "alice/history",
    })


def test_instagram_reel_flow(cfg_factory):
    cfg = ig_cfg(cfg_factory)
    state = StateStore(cfg.path("state.path"))
    state.data["instagram_token_refreshed_at"] = iso_now()

    def handler(method, url, params, data):
        if url.endswith("/content_publishing_limit"):
            return _Resp(200, {"data": [{"quota_usage": 1, "config": {"quota_total": 100}}]})
        if url.endswith("/uid1/media"):
            return _Resp(200, {"id": "container1"})
        if url.endswith("/container1"):
            return _Resp(200, {"status_code": "FINISHED", "status": "ready"})
        if url.endswith("/uid1/media_publish"):
            return _Resp(200, {"id": "media1"})
        if url.endswith("/media1"):
            return _Resp(200, {"id": "media1", "permalink": "https://www.instagram.com/reel/media1/"})
        raise AssertionError(f"Unexpected call {method} {url}")

    http = FakeHTTP(handler)
    pub = InstagramPublisher(cfg, state, http=http, sleep=lambda s: None, log=lambda *_: None)
    result = pub.publish_reel("https://alice.github.io/history/media/2026-12-30-x.mp4", "Caption #Shorts", disclosure=True)
    assert result["media_id"] == "media1"
    assert result["container_id"] == "container1"
    assert result["url"].startswith("https://www.instagram.com/reel/")
    media_call = [c for c in http.calls if c[0] == "POST" and c[1].endswith("/uid1/media")][0]
    payload = media_call[3]
    assert payload["media_type"] == "REELS"
    assert payload["video_url"].startswith("https://alice.github.io/")
    assert payload["share_to_feed"] == "true"
    assert payload["is_ai_generated"] == "true"
    assert payload["access_token"] == "tok-old"
    assert any(c[1].endswith("/container1") and c[2].get("fields") == "status_code,status" for c in http.calls if c[0] == "GET")


@pytest.mark.parametrize(
    "status,payload,expected",
    [
        (401, {"error": {"message": "Session has expired", "code": 190}}, TokenError),
        (400, {"error": {"message": "Unsupported post request", "code": 10}}, TokenError),
        (400, {"error": {"message": "Application request limit reached", "code": 4}}, RateLimitError),
        (400, {"error": {"message": "This content violates our community guideline", "code": "999"}}, PolicyError),
        (500, {"error": {"message": "Internal server error", "code": "1"}}, PlatformError),
    ],
)
def test_instagram_error_classification(cfg_factory, status, payload, expected):
    cfg = ig_cfg(cfg_factory)
    state = StateStore(cfg.path("state.path"))
    pub = InstagramPublisher(cfg, state, http=FakeHTTP(lambda *a: _Resp(status, payload)), sleep=lambda s: None, log=lambda *_: None)
    with pytest.raises(expected) as info:
        pub.create_container("https://example.test/x.mp4", "Caption", disclosure=False)
    if expected is PolicyError:
        assert info.value.transient is False
    if expected is RateLimitError:
        assert info.value.transient is True


def test_instagram_container_error_is_not_marked_policy_without_evidence(cfg_factory):
    cfg = ig_cfg(cfg_factory)
    state = StateStore(cfg.path("state.path"))
    state.data["instagram_token_refreshed_at"] = iso_now()

    def handler(method, url, params, data):
        if url.endswith("/container1"):
            return _Resp(200, {"status_code": "ERROR", "status": "Something went wrong"})
        raise AssertionError(url)

    pub = InstagramPublisher(cfg, state, http=FakeHTTP(handler), sleep=lambda s: None, log=lambda *_: None)
    with pytest.raises(PlatformError) as info:
        pub.wait_for_container("container1")
    assert not isinstance(info.value, PolicyError)
    assert info.value.transient is False


def test_instagram_token_refresh_saves_github_secret(cfg_factory, monkeypatch):
    cfg = ig_cfg(cfg_factory)
    state = StateStore(cfg.path("state.path"))

    def handler(method, url, params, data):
        if "refresh_access_token" in url:
            assert params["grant_type"] == "ig_refresh_token"
            assert params["access_token"] == "tok-old"
            return _Resp(200, {"access_token": "tok-new", "expires_in": 5184000})
        raise AssertionError(url)

    saved = {}
    monkeypatch.setattr(ig_mod, "update_github_secret", lambda owner, repo, name, value, token, **kw: saved.update(owner=owner, repo=repo, name=name, value=value, token=token))
    pub = InstagramPublisher(cfg, state, http=FakeHTTP(handler), sleep=lambda s: None, log=lambda *_: None)
    pub.maybe_refresh_token()
    assert pub.access_token == "tok-new"
    assert saved == {"owner": "alice", "repo": "history", "name": "INSTAGRAM_ACCESS_TOKEN", "value": "tok-new", "token": "pat1"}
    assert state.data["instagram_token_refreshed_at"]
    pub.maybe_refresh_token()  # second call inside 20 days is a no-op
    assert len([c for c in pub.http.calls if "refresh_access_token" in c[1]]) == 1
    raw = cfg.path("state.path").read_text()
    assert "tok-new" not in raw and "tok-old" not in raw


def test_github_secret_encryption_roundtrip():
    from nacl import encoding, public

    priv = public.PrivateKey.generate()
    pub = priv.public_key
    key_b64 = pub.encode(encoding.Base64Encoder()).decode()

    class SecretHTTP:
        def get(self, url, **kwargs):
            assert url.endswith("/actions/secrets/public-key")
            assert kwargs["headers"]["Authorization"] == "Bearer pat"
            return _Resp(200, {"key": key_b64, "key_id": "kid1"})

        def put(self, url, **kwargs):
            assert url.endswith("/actions/secrets/INSTAGRAM_ACCESS_TOKEN")
            self.body = kwargs["json"]
            return _Resp(204, {})

    http = SecretHTTP()
    update_github_secret("alice", "history", "INSTAGRAM_ACCESS_TOKEN", "secret-token-value", "pat", http=http)
    assert http.body["key_id"] == "kid1"
    box = public.SealedBox(priv)
    decrypted = box.decrypt(base64.b64decode(http.body["encrypted_value"])).decode()
    assert decrypted == "secret-token-value"
