"""Instagram content publishing API (Instagram Login) for Reels.

Long-lived tokens are refreshed automatically. The new token is written to the
GitHub Actions secret INSTAGRAM_ACCESS_TOKEN with GH_SECRETS_TOKEN, never to
state or logs.
"""

from __future__ import annotations

import base64
import os
import time
from datetime import datetime, timezone
from typing import Any

import requests

from .config import Settings
from .errors import ConfigError, PlatformError, PolicyError, RateLimitError, TokenError
from .state import StateStore
from .util import iso_now, utc_now

GRAPH = "https://graph.instagram.com"
FACEBOOK = "https://graph.facebook.com"


def update_github_secret(owner: str, repo: str, name: str, value: str, token: str, *, http=None, timeout: int = 30) -> None:
    """Create or update one GitHub Actions repository secret (encrypted with LibSodium)."""
    http = http or requests
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    base = f"https://api.github.com/repos/{owner}/{repo}/actions/secrets"
    try:
        key_resp = http.get(f"{base}/public-key", headers=headers, timeout=timeout)
        if getattr(key_resp, "status_code", 0) != 200:
            raise PlatformError(f"Could not read the GitHub repository public key (HTTP {getattr(key_resp, 'status_code', '?')}).", code="secret_key_read")
        payload = key_resp.json()
        from nacl import encoding, public

        pub = public.PublicKey(payload["key"].encode("utf-8"), encoding.Base64Encoder())
        sealed = public.SealedBox(pub).encrypt(value.encode("utf-8"))
        encrypted = base64.b64encode(sealed).decode("ascii")
        put = http.put(f"{base}/{name}", headers=headers, json={"encrypted_value": encrypted, "key_id": payload["key_id"]}, timeout=timeout)
        if getattr(put, "status_code", 0) not in (201, 204):
            raise PlatformError(f"GitHub refused to update the secret (HTTP {getattr(put, 'status_code', '?')}).", code="secret_write")
    except PlatformError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise PlatformError(f"Could not update GitHub secret {name}: {type(exc).__name__}", code="secret_update") from exc


def _error_from_payload(payload: Any, status: int = 0) -> PlatformError:
    err = payload.get("error") if isinstance(payload, dict) else None
    if isinstance(err, dict):
        message = str(err.get("message") or "")
        code = str(err.get("code") or "")
        subcode = str(err.get("error_subcode") or "")
    else:
        message = str(payload)[:400] if payload is not None else ""
        code = ""
        subcode = ""
    lower = message.lower()
    details = {"http_status": status, "code": code, "subcode": subcode, "message": message[:500]}
    if code in {"190", "102"} or "access token" in lower and any(k in lower for k in ("expired", "invalid", "session")):
        return TokenError("Instagram access token is invalid or expired. Make a new long-lived token and update INSTAGRAM_ACCESS_TOKEN.", code=code or "token", details=details)
    if code == "10" or ("permission" in lower and ("not" in lower or "missing" in lower or "denied" in lower)):
        return TokenError("Instagram permission is missing or was removed. Re-authorize instagram_business_basic and instagram_business_content_publish.", code=code or "permission", details=details)
    if code in {"4", "17", "32", "613"} or code.startswith("8000") or "rate limit" in lower or "too many" in lower:
        return RateLimitError("Instagram rate limit reached. Will try again later.", code=code or "rate_limit", details=details)
    if status >= 500 or status == 429:
        return PlatformError(f"Instagram temporary error (HTTP {status}).", code=code or "server", details=details, transient=True)
    if any(k in lower for k in ("policy", "community guideline", "violat", "rejected", "restrict", "not eligible", "terms", "copyright", "intellectual property", "unsupported")):
        return PolicyError("Instagram rejected the Reel for a policy or content reason.", code=code or "policy", details=details)
    return PlatformError(f"Instagram API error: {message[:180] or 'unknown error'}", code=code or "api", details=details, transient=False)


class InstagramPublisher:
    def __init__(self, cfg: Settings, state: StateStore, *, http=None, log=print, sleep=time.sleep):
        self.cfg = cfg
        self.state = state
        self.http = http or requests
        self.log = log
        self.sleep = sleep
        self.version = str(cfg.get("instagram.graph_version", "v27.0"))
        self.style = str(cfg.get("instagram.api_style", "instagram_login")).lower()

    @property
    def graph_base(self) -> str:
        return GRAPH if self.style == "instagram_login" else FACEBOOK

    @property
    def access_token(self) -> str:
        return str(getattr(self, "_access_token", "") or (self.cfg.env.get("INSTAGRAM_ACCESS_TOKEN") or "")).strip()

    @access_token.setter
    def access_token(self, value: str) -> None:
        self._access_token = value

    @property
    def user_id(self) -> str:
        return (self.cfg.env.get("INSTAGRAM_USER_ID") or "").strip()

    @property
    def configured(self) -> bool:
        return bool(self.access_token and self.user_id)

    def _base(self) -> str:
        return f"{self.graph_base}/{self.version}"

    # -- low-level request with safe error handling ----------------------
    def _call(self, method: str, url: str, *, params: dict[str, Any] | None = None, data: dict[str, Any] | None = None, timeout: int = 90) -> dict[str, Any]:
        try:
            resp = self.http.request(method, url, params=params, data=data, timeout=timeout)
        except Exception as exc:  # noqa: BLE001
            raise PlatformError(f"Instagram network error: {type(exc).__name__}", code="network", transient=True) from exc
        status = int(getattr(resp, "status_code", 0) or 0)
        try:
            payload = resp.json()
        except Exception:  # noqa: BLE001
            payload = {"error": {"message": getattr(resp, "text", "")[:300]}}
        if status >= 400 or (isinstance(payload, dict) and payload.get("error")):
            raise _error_from_payload(payload, status)
        return payload if isinstance(payload, dict) else {"data": payload}

    # -- token refresh ----------------------------------------------------
    def _repo(self) -> tuple[str, str] | None:
        slug = (self.cfg.env.get("GITHUB_REPOSITORY") or "").strip()
        if "/" not in slug:
            return None
        owner, repo = slug.split("/", 1)
        return owner, repo

    def maybe_refresh_token(self) -> None:
        """Refresh the long-lived token when due, then store it as a GitHub secret."""
        if not self.configured:
            return
        now = utc_now()
        last_raw = self.state.data.get("instagram_token_refreshed_at") or self.state.data.get("instagram_token_checked_at")
        refresh_days = int(self.cfg.get("instagram.refresh_after_days", 20))
        last_dt = None
        if last_raw:
            try:
                last_dt = datetime.fromisoformat(str(last_raw).replace("Z", "+00:00"))
            except ValueError:
                last_dt = None
        if last_dt is not None and (now - last_dt).total_seconds() < refresh_days * 86400:
            return
        token = self.access_token
        try:
            if self.style == "instagram_login":
                url = f"{GRAPH}/refresh_access_token"
                resp = self.http.request("GET", url, params={"grant_type": "ig_refresh_token", "access_token": token}, timeout=45)
                status = int(getattr(resp, "status_code", 0) or 0)
                payload = resp.json() if hasattr(resp, "json") else {}
                if status >= 400 or payload.get("error"):
                    raise _error_from_payload(payload, status)
            else:
                cid = (self.cfg.env.get("INSTAGRAM_APP_ID") or "").strip()
                secret = (self.cfg.env.get("INSTAGRAM_APP_SECRET") or "").strip()
                if not cid or not secret:
                    raise TokenError("INSTAGRAM_APP_ID and INSTAGRAM_APP_SECRET are needed to refresh a Facebook-Login token.")
                url = f"{FACEBOOK}/oauth/access_token"
                resp = self.http.request("GET", url, params={"grant_type": "fb_exchange_token", "client_id": cid, "client_secret": secret, "fb_exchange_token": token}, timeout=45)
                status = int(getattr(resp, "status_code", 0) or 0)
                payload = resp.json() if hasattr(resp, "json") else {}
                if status >= 400 or payload.get("error"):
                    raise _error_from_payload(payload, status)
        except PlatformError as exc:
            msg = str(exc).lower() + " " + str(getattr(exc, "details", {})).lower()
            if "24 hours" in msg or "too new" in msg or "at least 24" in msg:
                # A freshly created token cannot be refreshed yet. It is still valid; check again next run.
                self.state.data["instagram_token_checked_at"] = iso_now()
                self.state.save()
                self.log("Instagram token is less than 24 hours old; refresh skipped for now.")
                return
            raise
        new_token = str(payload.get("access_token") or "")
        if not new_token:
            raise TokenError("Instagram token refresh returned no access_token.")
        # Store the new token securely BEFORE marking the refresh as done.
        pat = (self.cfg.env.get("GH_SECRETS_TOKEN") or "").strip()
        repo = self._repo()
        if not pat or repo is None:
            raise TokenError(
                "Instagram token is due for refresh, but GH_SECRETS_TOKEN or GITHUB_REPOSITORY is missing, so the new token cannot be stored securely. "
                "Add a fine-grained GitHub token with 'Secrets' repository permission (write) as GH_SECRETS_TOKEN.",
                code="token_store_missing",
            )
        try:
            update_github_secret(repo[0], repo[1], "INSTAGRAM_ACCESS_TOKEN", new_token, pat, http=self.http)
        except PlatformError as exc:
            raise TokenError(
                "Instagram returned a fresh token but it could not be saved to the GitHub secret INSTAGRAM_ACCESS_TOKEN. "
                "Check that GH_SECRETS_TOKEN is valid and has 'Secrets' repository permission (write). " + str(exc),
                code="token_store_failed",
            ) from exc
        self.access_token = new_token
        self.state.data["instagram_token_refreshed_at"] = iso_now()
        self.state.data["instagram_token_checked_at"] = iso_now()
        self.state.save()
        self.log("Instagram token refreshed and stored in GitHub Secrets.")

    # -- publishing steps --------------------------------------------------
    def check_publish_limit(self) -> None:
        try:
            payload = self._call("GET", f"{self._base()}/{self.user_id}/content_publishing_limit", params={"fields": "quota_usage,config", "access_token": self.access_token})
            rows = payload.get("data") or []
            if rows and isinstance(rows[0], dict) and int(rows[0].get("quota_usage", 0)) >= 100:
                raise RateLimitError("Instagram's 24-hour publishing limit is full.", code="publish_limit")
        except RateLimitError:
            raise
        except PlatformError as exc:
            if isinstance(exc, TokenError):
                raise
            # A preflight failure must not stop a valid publish; the publish call will report real errors.
            self.log(f"Instagram publish-limit preflight skipped: {exc}")

    def create_container(self, video_url: str, caption: str, *, disclosure: bool) -> str:
        data = {
            "media_type": "REELS",
            "video_url": video_url,
            "caption": caption,
            "share_to_feed": "true" if self.cfg.get("instagram.share_to_feed", True) else "false",
            "is_ai_generated": "true" if disclosure else "false",
            "access_token": self.access_token,
        }
        payload = self._call("POST", f"{self._base()}/{self.user_id}/media", data=data)
        cid = str(payload.get("id") or "")
        if not cid:
            raise PlatformError("Instagram returned no container id.")
        return cid

    def wait_for_container(self, container_id: str) -> None:
        timeout = int(self.cfg.get("instagram.poll_timeout_seconds", 300))
        interval = int(self.cfg.get("instagram.poll_seconds", 5))
        waited = 0
        while waited <= timeout:
            payload = self._call("GET", f"{self._base()}/{container_id}", params={"fields": "status_code,status", "access_token": self.access_token})
            status = str(payload.get("status_code") or "").upper()
            if status == "FINISHED":
                return
            if status in {"ERROR", "EXPIRED"}:
                # Include the platform message in classification; errors here are often content/policy errors.
                err = _error_from_payload({"error": {"message": str(payload.get("status") or "Container processing failed."), "code": status}}, 400)
                if isinstance(err, PlatformError) and not isinstance(err, (TokenError, RateLimitError, PolicyError)):
                    raise PlatformError(f"Instagram could not process the Reel container ({status}): {payload.get('status') or 'no detail'}", code=status, transient=False)
                raise err
            if status == "PUBLISHED":
                return
            self.sleep(interval)
            waited += interval
        raise PlatformError("Instagram did not finish processing the Reel in time. It will be retried later.", code="container_timeout", transient=True)

    def publish_container(self, container_id: str) -> dict[str, Any]:
        payload = self._call("POST", f"{self._base()}/{self.user_id}/media_publish", data={"creation_id": container_id, "access_token": self.access_token})
        media_id = str(payload.get("id") or "")
        if not media_id:
            raise PlatformError("Instagram returned no published media id.")
        info: dict[str, Any] = {"media_id": media_id, "url": ""}
        try:
            detail = self._call("GET", f"{self._base()}/{media_id}", params={"fields": "id,permalink,media_type,media_product_type", "access_token": self.access_token})
            info["url"] = str(detail.get("permalink") or "")
            info["media_type"] = str(detail.get("media_type") or "")
            info["media_product_type"] = str(detail.get("media_product_type") or "")
        except PlatformError:
            pass
        return info

    def publish_reel(self, video_url: str, caption: str, *, disclosure: bool) -> dict[str, Any]:
        if not self.configured:
            raise TokenError("Instagram is not connected. Set INSTAGRAM_ACCESS_TOKEN and INSTAGRAM_USER_ID.", code="not_configured")
        self.maybe_refresh_token()
        self.check_publish_limit()
        container_id = self.create_container(video_url, caption, disclosure=disclosure)
        self.log(f"Instagram: container {container_id} created; waiting for processing...")
        self.wait_for_container(container_id)
        info = self.publish_container(container_id)
        info.update({"container_id": container_id, "published_at": iso_now(), "status": "uploaded"})
        return info
