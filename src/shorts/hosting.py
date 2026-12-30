"""Free public MP4 hosting on GitHub Pages.

Instagram needs a public video URL. GitHub Pages is free, needs no card and
serves .mp4 as video/mp4. Old media files are removed on every publish.
"""

from __future__ import annotations

import os
import stat
import time
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

from .config import Settings
from .errors import HostingError
from .state import StateStore
from .util import has_staged_changes, iso_now, run_command, utc_now


def parse_repo(value: str) -> tuple[str, str]:
    v = (value or "").strip().strip("/")
    if "/" not in v:
        raise HostingError("GITHUB_REPOSITORY is not set (expected owner/repo).")
    owner, repo = v.split("/", 1)
    if not owner or not repo:
        raise HostingError("GITHUB_REPOSITORY is invalid.")
    return owner, repo


def pages_base_url(cfg: Settings, repo_slug: str) -> str:
    configured = str(cfg.get("hosting.public_base_url", "") or "").strip().rstrip("/")
    if configured:
        return configured
    owner, repo = parse_repo(repo_slug)
    owner_slug = owner.lower()
    if repo.lower() == f"{owner_slug}.github.io":
        root = f"https://{owner_slug}.github.io"
    else:
        root = f"https://{owner_slug}.github.io/{repo}"
    sub = str(cfg.get("hosting.media_subdir", "media")).strip("/")
    return f"{root}/{sub}" if sub else root


def media_name(date_key: str, slug: str, suffix: str = ".mp4") -> str:
    safe = "".join(ch for ch in slug.lower() if ch.isalnum() or ch in "-_") or "video"
    return f"{date_key}-{safe}{suffix}"


def _askpass_script(directory: Path) -> Path:
    path = directory / "git-askpass.sh"
    path.write_text(
        "#!/bin/sh\n"
        "case \"$1\" in\n"
        "  *Username*) echo \"x-access-token\" ;;\n"
        "  *Password*) echo \"$GH_TOKEN\" ;;\n"
        "  *) echo \"\" ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IRUSR)
    return path


class GitHubPagesHost:
    def __init__(self, cfg: Settings, *, log=print, env: dict[str, str] | None = None):
        self.cfg = cfg
        self.log = log
        self.env = dict(cfg.env if env is None else env)
        self.repo_slug = (self.env.get("GITHUB_REPOSITORY") or "").strip()
        self.token = (self.env.get("GH_TOKEN") or "").strip()
        self.branch = str(cfg.get("hosting.branch", "gh-pages"))
        self.subdir = str(cfg.get("hosting.media_subdir", "media")).strip("/")
        self.repo_dir = cfg.path("hosting.repo_dir", ".cache/pages-repo")

    @property
    def configured(self) -> bool:
        return bool(self.repo_slug and self.token and "/" in self.repo_slug)

    def _git(self, args: list[str], *, cwd: Path, askpass: Path) -> None:
        env = {"GH_TOKEN": self.token, "GIT_ASKPASS": str(askpass), "GIT_TERMINAL_PROMPT": "0"}
        try:
            run_command(["git", *args], cwd=cwd, env=env, timeout=180)
        except RuntimeError as exc:
            text = str(exc)
            if self.token:
                text = text.replace(self.token, "[REDACTED]")
            raise HostingError(f"git {args[0] if args else ''} failed for the media branch: {text[-500:]}") from exc

    def _clone_or_init(self, askpass: Path) -> None:
        repo_url = f"https://github.com/{self.repo_slug}.git"
        if (self.repo_dir / ".git").exists():
            self._git(["remote", "set-url", "origin", repo_url], cwd=self.repo_dir, askpass=askpass)
            self._git(["fetch", "--depth", "1", "origin", self.branch], cwd=self.repo_dir, askpass=askpass)
            self._git(["checkout", "-B", self.branch, "FETCH_HEAD"], cwd=self.repo_dir, askpass=askpass)
            self._git(["reset", "--hard", "FETCH_HEAD"], cwd=self.repo_dir, askpass=askpass)
            return
        self.repo_dir.parent.mkdir(parents=True, exist_ok=True)
        try:
            run_command(["git", "clone", "--depth", "1", "--branch", self.branch, "--single-branch", repo_url, str(self.repo_dir)], env={"GH_TOKEN": self.token, "GIT_ASKPASS": str(askpass), "GIT_TERMINAL_PROMPT": "0"}, timeout=180)
        except RuntimeError as exc:
            raise HostingError(f"Clone of branch '{self.branch}' failed (it may not exist yet).") from exc
        self._git(["config", "user.name", "github-actions[bot]"], cwd=self.repo_dir, askpass=askpass)
        self._git(["config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com"], cwd=self.repo_dir, askpass=askpass)

    def _init_orphan(self, askpass: Path) -> None:
        if self.repo_dir.exists():
            # Remove only our own cache directory.
            import shutil

            shutil.rmtree(self.repo_dir)
        self.repo_dir.mkdir(parents=True, exist_ok=True)
        self._git(["init", "-b", self.branch], cwd=self.repo_dir, askpass=askpass)
        self._git(["remote", "add", "origin", f"https://github.com/{self.repo_slug}.git"], cwd=self.repo_dir, askpass=askpass)
        self._git(["config", "user.name", "github-actions[bot]"], cwd=self.repo_dir, askpass=askpass)
        self._git(["config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com"], cwd=self.repo_dir, askpass=askpass)

    def publish(self, video_path: str | Path, remote_name: str) -> str:
        """Commit the MP4 to the media branch, prune old files and return its public URL."""
        if not self.configured:
            raise HostingError("GitHub Pages hosting needs GITHUB_REPOSITORY and GH_TOKEN in GitHub Actions.")
        video_path = Path(video_path)
        if not video_path.exists():
            raise HostingError(f"Video file not found for hosting: {video_path}")
        if not remote_name.endswith(".mp4") or "/" in remote_name or "\\" in remote_name:
            raise HostingError("Invalid media file name.")
        askpass = _askpass_script(self.repo_dir.parent if self.repo_dir.parent.exists() else Path.cwd())
        try:
            self._clone_or_init(askpass)
        except HostingError:
            self._init_orphan(askpass)
        media_dir = self.repo_dir / self.subdir if self.subdir else self.repo_dir
        media_dir.mkdir(parents=True, exist_ok=True)
        (self.repo_dir / ".nojekyll").write_text("", encoding="utf-8")
        if not (self.repo_dir / "index.html").exists():
            (self.repo_dir / "index.html").write_text("<!doctype html><title>Media hosting</title><p>Public media files for automated video publishing.</p>\n", encoding="utf-8")
        self._prune_media_dir(media_dir)
        dest = media_dir / remote_name
        dest.write_bytes(video_path.read_bytes())
        self._git(["add", "-A"], cwd=self.repo_dir, askpass=askpass)
        # Commit only when something changed.
        if has_staged_changes(self.repo_dir):
            self._git(["commit", "-m", f"media: publish {remote_name}"], cwd=self.repo_dir, askpass=askpass)
            self._git(["push", "origin", f"HEAD:{self.branch}"], cwd=self.repo_dir, askpass=askpass)
            self.log(f"Hosting: published {remote_name} to {self.branch}.")
        else:
            self.log("Hosting: media already present in branch; nothing to push.")
        return f"{pages_base_url(self.cfg, self.repo_slug)}/{remote_name}"

    def _prune_media_dir(self, media_dir: Path) -> None:
        """Remove old media. Names start with YYYY-MM-DD; unknown files are left alone."""
        keep_days = max(1, int(self.cfg.get("hosting.keep_media_days", 3)))
        cutoff = (utc_now() - timedelta(days=keep_days - 1)).date().isoformat()
        for f in media_dir.glob("*.mp4"):
            prefix = f.name[:10]
            if len(prefix) == 10 and prefix[4] == "-" and prefix[7] == "-" and prefix < cutoff:
                f.unlink()

    def prune(self) -> bool:
        """Clean old media on the media branch even when no new video is published."""
        if not self.configured:
            return False
        askpass = _askpass_script(self.repo_dir.parent if self.repo_dir.parent.exists() else Path.cwd())
        try:
            self._clone_or_init(askpass)
        except HostingError:
            return False  # No media branch yet: nothing to prune.
        media_dir = self.repo_dir / self.subdir if self.subdir else self.repo_dir
        if not media_dir.exists():
            return False
        self._prune_media_dir(media_dir)
        self._git(["add", "-A"], cwd=self.repo_dir, askpass=askpass)
        if has_staged_changes(self.repo_dir):
            self._git(["commit", "-m", "media: prune old files"], cwd=self.repo_dir, askpass=askpass)
            self._git(["push", "origin", f"HEAD:{self.branch}"], cwd=self.repo_dir, askpass=askpass)
            self.log("Hosting: pruned old media files.")
            return True
        return False

    def verify_public_url(self, url: str, *, attempts: int = 12, wait_seconds: int = 8) -> dict[str, Any]:
        """Confirm the MP4 is publicly reachable with a video content type."""
        last = ""
        for attempt in range(max(1, attempts)):
            try:
                with requests.get(url, stream=True, timeout=25, allow_redirects=True) as resp:
                    ctype = str(resp.headers.get("content-type", "")).lower()
                    clen = resp.headers.get("content-length") or ""
                    if resp.status_code == 200 and ctype.startswith("video/") and (not clen or int(clen) > 10000):
                        return {"url": url, "status": resp.status_code, "content_type": ctype, "length": int(clen) if clen.isdigit() else None, "checked_at": iso_now()}
                    last = f"HTTP {resp.status_code}, content-type {ctype or 'missing'}, length {clen or 'missing'}"
                    # Drain nothing: stream is closed without reading the whole file.
            except Exception as exc:  # noqa: BLE001
                last = f"{type(exc).__name__}: {exc}"
            if attempt + 1 < attempts:
                time.sleep(wait_seconds)
        raise HostingError(
            "The public video URL is not serving video/mp4 yet. "
            "Enable GitHub Pages once: repository Settings > Pages > Build and deployment: Deploy from a branch > "
            f"branch '{self.branch}', folder '/ (root)'. Last check: {last}"
        )

    def download(self, url: str, dest: str | Path) -> Path:
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            with requests.get(url, stream=True, timeout=60) as resp:
                resp.raise_for_status()
                with dest.open("wb") as fh:
                    for chunk in resp.iter_content(1024 * 256):
                        if chunk:
                            fh.write(chunk)
        except Exception as exc:  # noqa: BLE001
            raise HostingError(f"Could not download hosted video: {type(exc).__name__}") from exc
        return dest


class LocalHost:
    """Test/local host. Stores files in a folder and returns file:// or a base URL."""

    def __init__(self, base_dir: Path, base_url: str = "https://example.test/media"):
        self.base_dir = Path(base_dir)
        self.base_url = base_url.rstrip("/")
        self.published: list[str] = []

    def publish(self, video_path: str | Path, remote_name: str) -> str:
        self.base_dir.mkdir(parents=True, exist_ok=True)
        (self.base_dir / remote_name).write_bytes(Path(video_path).read_bytes())
        self.published.append(remote_name)
        return f"{self.base_url}/{remote_name}"

    def verify_public_url(self, url: str, **_: Any) -> dict[str, Any]:
        return {"url": url, "status": 200, "content_type": "video/mp4", "length": None, "checked_at": iso_now()}

    def download(self, url: str, dest: str | Path) -> Path:
        name = url.rsplit("/", 1)[-1]
        src = self.base_dir / name
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(src.read_bytes())
        return dest
