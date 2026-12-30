"""YouTube Data API publisher with OAuth refresh tokens and a public-upload test."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .config import Settings
from .errors import ConfigError, PlatformError, PolicyError, RateLimitError, TokenError
from .state import StateStore
from .util import iso_now, run_command, slugify

YOUTUBE_SCOPES = [
    "https://www.googleapis.com/auth/youtube.force-ssl",
    "https://www.googleapis.com/auth/yt-analytics.readonly",
]
TOKEN_URI = "https://oauth2.googleapis.com/token"


def youtube_credentials(cfg: Settings):
    """Build refreshable OAuth credentials. Raises TokenError if anything is missing."""
    env = cfg.env
    cid = (env.get("YOUTUBE_CLIENT_ID") or "").strip()
    secret = (env.get("YOUTUBE_CLIENT_SECRET") or "").strip()
    refresh = (env.get("YOUTUBE_REFRESH_TOKEN") or "").strip()
    if not cid or not secret or not refresh:
        raise TokenError("YouTube is not connected. Set YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET and YOUTUBE_REFRESH_TOKEN.")
    try:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials

        creds = Credentials(
            token=None,
            refresh_token=refresh,
            token_uri=TOKEN_URI,
            client_id=cid,
            client_secret=secret,
            scopes=YOUTUBE_SCOPES,
        )
        creds.refresh(Request())
        return creds
    except Exception as exc:  # noqa: BLE001 - Google auth errors vary
        msg = str(exc)
        if "invalid_grant" in msg.lower() or "expired" in msg.lower() or "revoked" in msg.lower():
            raise TokenError(
                "YouTube refresh token is expired or revoked. Run the youtube-auth helper again and replace YOUTUBE_REFRESH_TOKEN.",
                code="invalid_grant",
            ) from exc
        raise TokenError(f"YouTube sign-in failed: {type(exc).__name__}: {msg[:300]}") from exc


def youtube_service(cfg: Settings, *, readonly: bool = False, analytics: bool = False):
    try:
        from googleapiclient.discovery import build
    except Exception as exc:  # noqa: BLE001
        raise ConfigError("google-api-python-client is not installed.") from exc
    creds = youtube_credentials(cfg)
    kwargs: dict[str, Any] = {"credentials": creds, "cache_discovery": False}
    if readonly:
        kwargs["static_discovery"] = True
    if analytics:
        return build("youtubeAnalytics", "v2", **kwargs)
    return build("youtube", "v3", **kwargs)


def build_video_body(payload: dict[str, Any], cfg: Settings, *, privacy_status: str) -> dict[str, Any]:
    """Exact videos.insert body. Honest made-for-kids and synthetic-content fields."""
    if privacy_status not in {"private", "unlisted", "public"}:
        raise ConfigError(f"Invalid YouTube privacy status: {privacy_status}")
    return {
        "snippet": {
            "title": payload["title"][:100],
            "description": payload["youtube_description"][:5000],
            "tags": list(payload.get("tags") or [])[: int(cfg.get("youtube.max_tags", 8))],
            "categoryId": str(cfg.get("youtube.category_id", "27")),
            "defaultLanguage": "en",
            "defaultAudioLanguage": "en",
        },
        "status": {
            "privacyStatus": privacy_status,
            "selfDeclaredMadeForKids": False,
            "containsSyntheticMedia": bool(payload.get("disclosure", False)),
            "license": "youtube",
            "embeddable": True,
        },
    }


def _http_error_details(exc: Exception) -> tuple[int, str, str]:
    status = int(getattr(getattr(exc, "resp", None), "status", 0) or 0)
    reason = ""
    message = str(exc)
    try:
        content = getattr(exc, "content", b"")
        if isinstance(content, bytes):
            content = content.decode("utf-8", "replace")
        data = json.loads(content)
        err = (data.get("error") or {})
        message = str(err.get("message") or message)
        errors = err.get("errors") or []
        if errors:
            reason = str(errors[0].get("reason") or "")
    except Exception:  # noqa: BLE001
        pass
    lower = message.lower()
    if status in {429, 500, 502, 503, 504}:
        return status, reason, "transient"
    if status == 401 or reason in {"authError", "invalidCredentials"} or "invalid_grant" in lower:
        return status, reason, "token"
    if reason in {"quotaExceeded", "rateLimitExceeded", "userRateLimitExceeded", "uploadLimitExceeded"} or status == 429:
        return status, reason, "rate"
    if any(k in lower for k in ("policy", "terms of service", "violat", "abusive", "rejected", "not eligible", "audit", "verification")):
        return status, reason, "policy"
    return status, reason, "platform"


def classify_http_error(exc: Exception) -> PlatformError:
    status, reason, kind = _http_error_details(exc)
    details = {"status": status, "reason": reason, "message": str(exc)[:600]}
    if kind == "token":
        return TokenError("YouTube sign-in needs re-approval. Run the youtube-auth helper again.", code=reason or "auth", details=details)
    if kind == "rate":
        return RateLimitError("YouTube rate or upload limit reached. Will try again later.", code=reason or "rate", details=details)
    if kind == "policy":
        return PolicyError("YouTube rejected the upload for a policy or verification reason.", code=reason or "policy", details=details)
    return PlatformError(f"YouTube upload failed (HTTP {status or '?'} {reason}).", code=reason or "upload", details=details, transient=kind == "transient")


def upload_video(
    service: Any,
    video_path: str | Path,
    payload: dict[str, Any],
    cfg: Settings,
    *,
    privacy_status: str,
    notify_subscribers: bool = False,
    log=print,
) -> dict[str, Any]:
    """Upload one video. Verifies that YouTube kept the requested privacy status."""
    from googleapiclient.http import MediaFileUpload

    video_path = Path(video_path)
    if not video_path.exists():
        raise PlatformError(f"Video file not found: {video_path}")
    body = build_video_body(payload, cfg, privacy_status=privacy_status)
    media = MediaFileUpload(str(video_path), mimetype="video/mp4", resumable=True, chunksize=8 * 1024 * 1024)
    request = service.videos().insert(part="snippet,status", body=body, media_body=media, notifySubscribers=bool(notify_subscribers))
    response = None
    try:
        while response is None:
            status, response = request.next_chunk()
            if status is not None and callable(log):
                log(f"YouTube upload: {int(status.progress() * 100)}%")
    except Exception as exc:  # noqa: BLE001
        raise classify_http_error(exc) from exc
    if not isinstance(response, dict) or not response.get("id"):
        raise PlatformError("YouTube returned no video id.")
    video_id = str(response["id"])
    actual_privacy = str((response.get("status") or {}).get("privacyStatus") or "")
    # Check the stored status; unverified API projects can be forced to private.
    try:
        listed = service.videos().list(part="status,snippet,processingDetails", id=video_id).execute()
        items = listed.get("items") or []
        if items:
            actual_privacy = str((items[0].get("status") or {}).get("privacyStatus") or actual_privacy)
    except Exception:  # noqa: BLE001
        # If listing fails we still have the insert response. A public request that is not confirmed public fails closed.
        if privacy_status in {"public", "unlisted"} and actual_privacy != privacy_status:
            details = {"video_id": video_id, "requested": privacy_status, "actual": actual_privacy or "unknown"}
            raise PolicyError(
                "YouTube did not confirm the requested public visibility. The app may need verification/auditing. "
                "The video was left private or unconfirmed; public uploads stay locked.",
                code="privacy_unconfirmed",
                details=details,
            )
    if privacy_status in {"public", "unlisted"} and actual_privacy != privacy_status:
        details = {"video_id": video_id, "requested": privacy_status, "actual": actual_privacy or "unknown"}
        if actual_privacy == "private":
            raise PolicyError(
                "YouTube forced this upload to private. Your API project is probably not verified/audited for public uploads. "
                "Complete Google's OAuth app verification / YouTube API audit, then run the upload test again.",
                code="forced_private",
                details=details,
            )
        raise PolicyError(
            f"YouTube changed the visibility from {privacy_status} to {actual_privacy or 'unknown'}. Public uploads stay locked.",
            code="privacy_changed",
            details=details,
        )
    return {
        "video_id": video_id,
        "url": f"https://www.youtube.com/shorts/{video_id}",
        "privacy_status": actual_privacy or privacy_status,
        "upload_status": str(response.get("status", {}).get("uploadStatus") or "uploaded"),
        "channel_id": str((response.get("snippet") or {}).get("channelId") or ""),
        "uploaded_at": iso_now(),
    }


class YouTubePublisher:
    def __init__(self, cfg: Settings, state: StateStore, *, service_factory=None, log=print):
        self.cfg = cfg
        self.state = state
        self.log = log
        self._service_factory = service_factory or (lambda: youtube_service(cfg))

    @property
    def configured(self) -> bool:
        env = self.cfg.env
        return bool((env.get("YOUTUBE_CLIENT_ID") or "").strip() and (env.get("YOUTUBE_CLIENT_SECRET") or "").strip() and (env.get("YOUTUBE_REFRESH_TOKEN") or "").strip())

    @property
    def public_verified(self) -> bool:
        return bool(self.state.data.get("youtube_verified"))

    def upload(self, video_path: str | Path, payload: dict[str, Any]) -> dict[str, Any]:
        if not self.public_verified:
            raise TokenError("YouTube public upload is locked until the upload test passes. Run the youtube-test workflow.", code="test_required")
        privacy = str(self.cfg.get("youtube.privacy_status", "private"))
        if privacy != "public" and bool(self.cfg.get("youtube.public_after_test", True)):
            privacy = "public"
        service = self._service_factory()
        result = upload_video(service, video_path, payload, self.cfg, privacy_status=privacy, notify_subscribers=bool(self.cfg.get("youtube.notify_subscribers", True)), log=self.log)
        return result

    def run_public_test(self, out_dir: Path, *, service_factory=None) -> dict[str, Any]:
        """Upload a tiny test, confirm it can be public, then delete it.

        On success, state.youtube_verified becomes true and daily uploads may go public.
        """
        test_mp4 = Path(out_dir) / "youtube-upload-test.mp4"
        Path(out_dir).mkdir(parents=True, exist_ok=True)
        run_command(
            [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "testsrc2=size=1080x1920:rate=30",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=4",
                "-t", "4", "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", "-movflags", "+faststart", str(test_mp4),
            ],
            timeout=120,
        )
        service = (service_factory or self._service_factory)()
        payload = {
            "title": "Upload test - deleted right away",
            "youtube_description": "Automated upload test for this channel. This short test video is deleted right after the check.",
            "tags": ["upload test"],
            "disclosure": True,
        }
        result: dict[str, Any] | None = None
        try:
            result = upload_video(service, test_mp4, payload, self.cfg, privacy_status="public", notify_subscribers=False, log=self.log)
        except PolicyError as exc:
            # A forced-private test may still exist as a private video. Try to remove it, then stop.
            vid = (exc.details or {}).get("video_id")
            if vid:
                try:
                    service.videos().delete(id=vid).execute()
                    self.log(f"YouTube test was forced private; deleted test video {vid}.")
                except Exception as cleanup_exc:  # noqa: BLE001
                    self.log(f"YouTube test was forced private; could not delete test video {vid} ({type(cleanup_exc).__name__}). Delete it in YouTube Studio.")
            self.log("YouTube test did not stay public. Public uploads stay locked.")
            raise
        # Delete immediately so no test video stays on the channel.
        try:
            service.videos().delete(id=result["video_id"]).execute()
        except Exception as exc:  # noqa: BLE001
            raise PlatformError(
                f"The public test succeeded but could not be deleted (video {result['video_id']}). Delete it in YouTube Studio, then run the test again.",
                code="test_cleanup_failed",
            ) from exc
        self.state.data["youtube_verified"] = True
        self.state.data["youtube_verified_at"] = iso_now()
        self.state.data["youtube_channel_id"] = result.get("channel_id") or self.state.data.get("youtube_channel_id")
        self.state.commit("chore: confirm YouTube public upload test")
        return {"verified": True, "deleted_test_video_id": result["video_id"], "privacy_status": result["privacy_status"]}


def run_oauth_helper(out_file: Path, cfg: Settings | None = None, *, port: int = 8080, log=print) -> Path:
    """One-time desktop OAuth helper. Writes only the refresh token to a private file."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    cid = (os.environ.get("YOUTUBE_CLIENT_ID") or "").strip()
    secret = (os.environ.get("YOUTUBE_CLIENT_SECRET") or "").strip()
    if not cid or not secret:
        raise ConfigError("Set YOUTUBE_CLIENT_ID and YOUTUBE_CLIENT_SECRET in .env before running the auth helper.")
    client_config = {
        "installed": {
            "client_id": cid,
            "client_secret": secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": TOKEN_URI,
            "redirect_uris": [f"http://localhost:{port}/"],
        }
    }
    flow = InstalledAppFlow.from_client_config(client_config, scopes=YOUTUBE_SCOPES)
    creds = flow.run_local_server(port=port, access_type="offline", prompt="consent", include_granted_scopes=True, open_browser=False, authorization_prompt_message="Open this URL in a browser and approve access:\n{url}")
    if not creds.refresh_token:
        raise TokenError("Google did not return a refresh token. Remove the app's previous access at myaccount.google.com/permissions and run the helper again.")
    out_file = Path(out_file)
    out_file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    out_file.write_text(creds.refresh_token, encoding="utf-8")
    try:
        os.chmod(out_file, 0o600)
    except OSError:
        pass
    log(f"Refresh token saved to {out_file}. Copy it into the GitHub secret YOUTUBE_REFRESH_TOKEN, then delete the file.")
    return out_file
