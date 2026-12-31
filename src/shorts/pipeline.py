"""Daily orchestration: generate -> render -> host -> publish -> remember.

Core guarantees:
- A dry run never uploads.
- Each platform is attempted independently.
- State is saved before and after each upload so a rerun does not upload twice.
- Policy errors pause uploads automatically and alert the owner.
- Failed platforms are retried on the next run without re-uploading the other.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .alerts import send_alert
from .analytics import fetch_instagram_stats, fetch_youtube_stats, update_state_metrics
from .config import Settings
from .errors import HostingError, LLMError, PlatformError, PolicyError, RateLimitError, ResearchError, ScriptRejected, TokenError
from .feedback import build_feedback, load_feedback
from .hosting import GitHubPagesHost, media_name
from .instagram import InstagramPublisher
from .llm import GeminiClient
from .metadata import publishing_payload
from .models import Script
from .render import render_video
from .research import ResearchClient
from .schedule import due_slot, local_day_key, published_today
from .scriptgen import ScriptGenerator
from .state import StateStore
from .util import iso_now, redact, utc_now
from .youtube import YouTubePublisher, youtube_service

PLATFORMS = ("youtube", "instagram")


def _script_for_state(script: Script) -> dict[str, Any]:
    data = script.to_dict()
    # Source excerpts are in the fact-check logs; state only needs links and ids.
    data["sources"] = [{k: v for k, v in s.items() if k != "excerpt"} for s in data.get("sources", [])]
    return data


def _empty_platform(configured: bool) -> dict[str, Any]:
    return {
        "status": "pending" if configured else "not_configured",
        "attempts": 0,
        "last_error": None,
        "last_error_code": None,
        "last_attempt_at": None,
        "uploaded_at": None,
    }


class Pipeline:
    def __init__(
        self,
        cfg: Settings,
        state: StateStore,
        *,
        generator: Any | None = None,
        llm: Any | None = None,
        research: Any | None = None,
        youtube: Any | None = None,
        instagram: Any | None = None,
        host: Any | None = None,
        renderer=render_video,
        alert_fn=send_alert,
        log=print,
        feedback: dict[str, Any] | None = None,
        analytics_service_factory=None,
        data_service_factory=None,
    ):
        self.cfg = cfg
        self.state = state
        self.log = log
        self.alert_fn = alert_fn
        self.renderer = renderer
        self.llm = llm or GeminiClient(cfg, state, log=log)
        self.research = research or ResearchClient(cfg, log=log)
        self.feedback = feedback if feedback is not None else load_feedback(cfg)
        self.generator = generator or ScriptGenerator(cfg, self.llm, self.research, state, feedback=self.feedback, log=log)
        self.youtube = youtube or YouTubePublisher(cfg, state, log=log)
        self.instagram = instagram or InstagramPublisher(cfg, state, log=log)
        self.host = host or GitHubPagesHost(cfg, log=log)
        self.analytics_service_factory = analytics_service_factory
        self.data_service_factory = data_service_factory

    # -- small helpers ---------------------------------------------------
    def _secrets(self) -> list[str]:
        vals = []
        for k, v in self.cfg.env.items():
            if v and any(word in k.upper() for word in ("TOKEN", "SECRET", "PASSWORD", "API_KEY", "REFRESH")):
                vals.append(v)
        return vals

    def _clean(self, text: Any) -> str:
        return redact(str(text), self._secrets())[:900]

    def _alert_once(self, kind: str, key: str, subject: str, message: str) -> bool:
        """Send at most one alert for the same ongoing problem in 18 hours."""
        dedupe = self.state.data.setdefault("alert_dedupe", {})
        now = utc_now()
        last = dedupe.get(key)
        if last:
            try:
                from datetime import datetime

                prev = datetime.fromisoformat(str(last).replace("Z", "+00:00"))
                if (now - prev).total_seconds() < 18 * 3600:
                    self.log(f"Alert '{key}' already sent recently; not repeating.")
                    return False
            except ValueError:
                pass
        dedupe[key] = iso_now()
        # Keep the map small.
        if len(dedupe) > 80:
            dedupe = dict(sorted(dedupe.items(), key=lambda kv: kv[1])[-60:])
            self.state.data["alert_dedupe"] = dedupe
        self.alert_fn(self.cfg, self.state, kind, subject, self._clean(message), log=self.log)
        self.state.save()
        return True

    def _update_overall(self, record: dict[str, Any]) -> None:
        if not record.get("publish"):
            record["status"] = "rendered"
            return
        yt = (record.get("youtube") or {}).get("status")
        ig = (record.get("instagram") or {}).get("status")
        uploaded = yt == "uploaded" or ig == "uploaded"
        terminal = {"uploaded", "not_configured"}
        if uploaded and yt in terminal and ig in terminal:
            record["status"] = "published"
        elif uploaded:
            record["status"] = "partial"
        elif yt in {"pending", "failed", "blocked"} or ig in {"pending", "failed", "blocked"}:
            record["status"] = "paused" if self.state.data.get("paused_uploading") and "blocked" in {yt, ig} else "failed"
        else:
            record["status"] = "not_configured"

    def _mark_failure(self, record: dict[str, Any], platform: str, exc: PlatformError, *, max_attempts: int = 3) -> bool:
        """Record a platform error. Returns True when this is a new alert worth failing the run."""
        st = record[platform]
        st["last_error"] = self._clean(exc)
        st["last_error_code"] = exc.code or "error"
        st["last_attempt_at"] = iso_now()
        # Token errors are never marked permanently blocked: the next run should retry after the owner fixes the token.
        if isinstance(exc, TokenError):
            st["status"] = "failed"
        elif int(st.get("attempts", 0)) >= max_attempts:
            st["status"] = "blocked"
        else:
            st["status"] = "failed"
        self.state.save()
        if isinstance(exc, RateLimitError) and int(st.get("attempts", 0)) < max_attempts:
            self.log(f"{platform}: temporary rate limit; retry will happen on the next run ({st['attempts']}/{max_attempts}).")
            return False
        final = st["status"] == "blocked" or isinstance(exc, TokenError) or not exc.transient
        if not final:
            self.log(f"{platform}: temporary error; retry will happen on the next run ({st['attempts']}/{max_attempts}).")
            return False
        if isinstance(exc, TokenError):
            key = f"token:{platform}:{exc.code or 'token'}"
            kind = "token"
            subject = f"{platform.capitalize()} token needs attention"
        else:
            key = f"{platform}:{exc.code or 'error'}:{record.get('slug')}:{st['status']}"
            kind = "error"
            subject = f"{platform.capitalize()} upload failed for '{record.get('title') or record.get('slug')}' ({st['status']})"
        message = (
            f"Problem: {exc}\n"
            f"Video: {record.get('title')} ({record.get('slug')})\n"
            f"Platform: {platform}\n"
            f"Attempts: {st.get('attempts')}/{max_attempts}\n"
            f"Error code: {exc.code}\n"
            f"Details: {self._clean(exc.details)}\n"
            "Other platforms are not blocked by this error. Uploads are paused only after a policy rejection."
        )
        return self._alert_once(kind, key, subject, message)

    # -- hosting -----------------------------------------------------------
    def _ensure_hosted(self, record: dict[str, Any], video_path: Path | None) -> bool:
        url = record.get("media_url")
        if url and (record.get("hosting") or {}).get("status") == "uploaded":
            try:
                self.host.verify_public_url(url, attempts=1, wait_seconds=0)
                return True
            except HostingError as exc:
                self.log(f"Hosted URL is no longer public; will try to republish. {self._clean(exc)}")
        self._hosting_new_alert = False
        if not getattr(self.host, "configured", False):
            exc = HostingError("GitHub Pages hosting is not configured. It needs GITHUB_REPOSITORY and GH_TOKEN in GitHub Actions, with Pages enabled for the gh-pages branch.")
            record["hosting"] = {"status": "failed", "error": self._clean(exc), "last_attempt_at": iso_now()}
            self.state.save()
            self._hosting_new_alert = self._alert_once("error", "hosting:not_configured", "Public video hosting is not ready", str(exc))
            return False
        if video_path is None or not Path(video_path).exists():
            record["hosting"] = {"status": "failed", "error": "Local video file is missing.", "last_attempt_at": iso_now()}
            self.state.save()
            self._hosting_new_alert = self._alert_once("error", f"hosting:missing_file:{record.get('slug')}", "Public video hosting failed", "The local MP4 is missing, so the video cannot be hosted for Instagram.")
            return False
        remote = record.get("public_name") or media_name(local_day_key(self.cfg, record.get("created_at")), record.get("slug", "video"))
        try:
            url = self.host.publish(video_path, remote)
            verified = self.host.verify_public_url(url)
            record["hosting"] = {"status": "uploaded", "url": url, "public_name": remote, "verified_at": iso_now(), "verify": verified}
            record["media_url"] = url
            record["public_name"] = remote
            self.state.save()
            return True
        except HostingError as exc:
            record["hosting"] = {"status": "failed", "public_name": remote, "error": self._clean(exc), "last_attempt_at": iso_now()}
            self.state.save()
            self._hosting_new_alert = self._alert_once("error", "hosting:publish_failed", "Public video hosting failed", str(exc))
            return False

    # -- platform upload ---------------------------------------------------
    def _upload_one(self, record: dict[str, Any], platform: str, video_path: Path | None, payload: dict[str, Any]) -> int:
        st = record[platform]
        if st["status"] not in {"pending", "failed"}:
            return 0
        publisher = self.youtube if platform == "youtube" else self.instagram
        if not getattr(publisher, "configured", False):
            st["status"] = "not_configured"
            self.state.save()
            return 0
        if platform == "youtube" and (video_path is None or not Path(video_path).exists()):
            err = PlatformError("Local video file is missing and could not be downloaded for YouTube.", code="local_file_missing", transient=True)
            st["attempts"] = int(st.get("attempts", 0)) + 1
            return 1 if self._mark_failure(record, platform, err) else 0
        if platform == "instagram":
            media_url = record.get("media_url")
            if not media_url:
                err = PlatformError("No verified public video URL is available for Instagram.", code="hosting_unavailable", transient=True)
                st["attempts"] = int(st.get("attempts", 0)) + 1
                return 1 if self._mark_failure(record, platform, err) else 0
        st["attempts"] = int(st.get("attempts", 0)) + 1
        st["last_attempt_at"] = iso_now()
        self.state.save()  # save the attempt BEFORE the network call
        self.log(f"{platform}: uploading '{record.get('title')}' (attempt {st['attempts']})...")
        try:
            if platform == "youtube":
                result = publisher.upload(video_path, payload)
                st.update({
                    "status": "uploaded",
                    "video_id": result.get("video_id"),
                    "url": result.get("url"),
                    "privacy_status": result.get("privacy_status"),
                    "uploaded_at": result.get("uploaded_at") or iso_now(),
                    "last_error": None,
                    "last_error_code": None,
                })
            else:
                result = publisher.publish_reel(str(record["media_url"]), payload["instagram_caption"], disclosure=bool((record.get("disclosure") or {}).get("instagram", True)))
                st.update({
                    "status": "uploaded",
                    "media_id": result.get("media_id"),
                    "container_id": result.get("container_id"),
                    "url": result.get("url") or "",
                    "uploaded_at": iso_now(),
                    "last_error": None,
                    "last_error_code": None,
                })
            self._update_overall(record)
            self.state.save()
            self.state.commit(f"chore: record {platform} upload for {record.get('slug')}")
            self.log(f"{platform}: uploaded {record.get('title')} -> {st.get('url')}")
            return 0
        except PolicyError as exc:
            st["last_error"] = self._clean(exc)
            st["last_error_code"] = exc.code or "policy"
            st["last_attempt_at"] = iso_now()
            st["status"] = "blocked"
            reason = f"{platform} policy rejection: {exc}"
            self.state.pause_uploading(reason)
            self._update_overall(record)
            self.state.save()
            self._alert_once(
                "policy", f"policy:{platform}:{exc.code or 'policy'}", f"{platform.capitalize()} policy error - uploads paused automatically",
                f"{exc}\nVideo: {record.get('title')} ({record.get('slug')})\nDetails: {self._clean(exc.details)}\nAll uploads are paused. Fix the cause, check the platform rules, then run the 'resume' workflow mode.",
            )
            self.state.commit(f"chore: pause uploads after {platform} policy error")
            return 2
        except PlatformError as exc:
            new_alert = self._mark_failure(record, platform, exc)
            self._update_overall(record)
            self.state.save()
            self.state.commit(f"chore: record {platform} failure for {record.get('slug')}")
            return 1 if new_alert else 0
        except Exception as exc:  # noqa: BLE001 - unexpected publisher errors are treated as retryable platform failures
            err = PlatformError(f"Unexpected {platform} error: {type(exc).__name__}: {self._clean(exc)}", code="unexpected", transient=True)
            new_alert = self._mark_failure(record, platform, err)
            self._update_overall(record)
            self.state.save()
            return 1 if new_alert else 0

    def _attempt_uploads(self, record: dict[str, Any], video_path: Path | None, payload: dict[str, Any]) -> int:
        """Attempt every still-pending platform for one video. Returns exit code 0/1/2."""
        code = 0
        yt = record["youtube"]
        ig = record["instagram"]
        any_needed = any(st.get("status") in {"pending", "failed"} for st in (yt, ig))
        if not any_needed:
            self._update_overall(record)
            self.state.save()
            return 0
        if self.state.data.get("paused_uploading"):
            self._update_overall(record)
            self.state.save()
            return 0

        # Hosting is only needed for Instagram. YouTube uses the local MP4 directly.
        ig_needs = ig.get("status") in {"pending", "failed"} and getattr(self.instagram, "configured", False)
        if ig_needs:
            hosted = self._ensure_hosted(record, video_path)
            if not hosted and getattr(self, "_hosting_new_alert", False):
                code = max(code, 1)
            if hosted and (video_path is None or not Path(video_path).exists()):
                try:
                    video_path = self.host.download(str(record["media_url"]), self.cfg.path("render.outputs_dir") / f"{record['slug']}.mp4")
                except HostingError as exc:
                    self.log(f"Could not download hosted file for YouTube: {self._clean(exc)}")

        # YouTube first (it does not need the public URL), then Instagram. Each is isolated.
        if yt.get("status") in {"pending", "failed"}:
            c = self._upload_one(record, "youtube", video_path, payload)
            code = max(code, c)
            if self.state.data.get("paused_uploading"):
                self._update_overall(record)
                self.state.save()
                return code

        if self.state.data.get("paused_uploading"):
            self._update_overall(record)
            self.state.save()
            return code

        if ig.get("status") in {"pending", "failed"}:
            if not getattr(self.instagram, "configured", False):
                ig["status"] = "not_configured"
                self.state.save()
            elif not record.get("media_url"):
                # Hosting failed. Do not call Instagram with a URL that is not public.
                ig["attempts"] = int(ig.get("attempts", 0)) + 1
                err = PlatformError("Public video hosting is unavailable, so Instagram was not attempted.", code="hosting_unavailable", transient=True)
                new_alert = self._mark_failure(record, "instagram", err)
                code = max(code, 1 if new_alert else 0)
            else:
                c = self._upload_one(record, "instagram", video_path, payload)
                code = max(code, c)

        self._update_overall(record)
        self.state.save()
        self.state.commit(f"chore: update publishing state for {record.get('slug')}")
        return code

    # -- retries from earlier runs ----------------------------------------
    def _local_video(self, record: dict[str, Any]) -> Path | None:
        rel = record.get("local_path") or f"outputs/{record.get('slug')}.mp4"
        path = Path(rel)
        if not path.is_absolute():
            path = self.cfg.root / path
        if path.exists() and path.stat().st_size > 1000:
            return path
        url = record.get("media_url")
        if url and getattr(self.host, "configured", False):
            try:
                return self.host.download(url, path)
            except HostingError as exc:
                self.log(f"Could not download earlier video for retry: {self._clean(exc)}")
        return None

    def retry_pending(self, max_videos: int = 2) -> int:
        code = 0
        for record in self.state.retryable_videos()[:max_videos]:
            if self.state.data.get("paused_uploading"):
                break
            # Work on the live dict from state, not a copy.
            live = self.state.find_video(record.get("slug")) or record
            payload = live.get("payload")
            if not isinstance(payload, dict):
                payload = publishing_payload(Script.from_dict(live.get("script") or {}), self.cfg)
            video_path = self._local_video(live)
            self.log(f"Retrying unfinished uploads for '{live.get('title') or live.get('slug')}'...")
            c = self._attempt_uploads(live, video_path, payload)
            code = max(code, c)
            self.state.commit(f"chore: retry uploads for {live.get('slug')}")
            if code == 2:
                break
        return code

    # -- new video -----------------------------------------------------------
    def _new_record(self, script: Script, payload: dict[str, Any], out_path: Path, work_dir: Path, report: Any, manifest: dict[str, Any], *, publish: bool) -> dict[str, Any]:
        used_flux = any(b.get("source") == "cloudflare_flux" for b in manifest.get("backgrounds", []))
        disclosure = {"youtube": bool(script.realistic_scenes or used_flux), "instagram": True}
        yt_configured = bool(getattr(self.youtube, "configured", False))
        ig_configured = bool(getattr(self.instagram, "configured", False))
        record: dict[str, Any] = {
            "slug": script.slug,
            "title": payload["title"],
            "topic": script.topic,
            "topic_key": script.topic_key,
            "created_at": iso_now(),
            "publish": bool(publish),
            "status": "rendered" if not publish else "pending",
            "local_path": str(Path(out_path).relative_to(self.cfg.root)) if Path(out_path).is_relative_to(self.cfg.root) else str(out_path),
            "features": {
                "topic_category": script.topic_category,
                "narrative_structure": script.narrative_structure,
                "hook_style": script.hook_style,
                "opening_scene": script.opening_scene,
                "opening_palette": script.beats[0].palette if script.beats else "",
                "opening_camera": script.beats[0].camera if script.beats else "",
                "camera_style": script.camera_style,
                "narrator": str((manifest.get("audio") or {}).get("voice") or ""),
            },
            "script": _script_for_state(script),
            "payload": payload,
            "disclosure": disclosure,
            "backgrounds_used_flux": used_flux,
            "quality": report.to_dict() if hasattr(report, "to_dict") else report,
            "caption_count": manifest.get("captions_count", 0),
            "duration": manifest.get("target_duration"),
            "audio_provider": manifest.get("audio", {}).get("provider"),
            "hosting": {"status": "pending" if (publish and ig_configured) else "not_needed"},
            "media_url": None,
            "youtube": _empty_platform(publish and yt_configured),
            "instagram": _empty_platform(publish and ig_configured),
            "metrics": {},
            "errors": [],
        }
        if publish and not yt_configured:
            record["youtube"]["note"] = "YouTube credentials not set; skipped."
        if publish and not ig_configured:
            record["instagram"]["note"] = "Instagram credentials not set; skipped."
        return record

    def run_daily(self, *, dry_run: bool = False, manual: bool = False) -> int:
        if self.state.data.get("paused_uploading"):
            self.log(f"Uploads are paused: {self.state.data.get('pause_reason')}. Nothing to do. Run 'resume' after fixing the cause.")
            return 0
        if self.cfg.paused:
            self.log("PAUSE_ALL is on (config paused or PAUSE_ALL variable). Nothing to do.")
            return 0

        now = utc_now()
        today = local_day_key(self.cfg, now)
        code = 0
        slot_label = "dry-run"
        if not dry_run:
            yt_on = bool(getattr(self.youtube, "configured", False))
            ig_on = bool(getattr(self.instagram, "configured", False))
            if not (yt_on or ig_on):
                msg = "Neither YouTube nor Instagram is connected. Add credentials (or run dry-run). No video was generated."
                self.log(msg)
                new = self._alert_once("error", "config:no_platforms", "No publishing account is connected", msg)
                self.state.commit("chore: record missing platform configuration")
                # Alert once; later scheduled runs stay green until an account is connected.
                return 1 if new else 0
            # Retry earlier unfinished uploads first; they do not consume today's new-video slot.
            code = self.retry_pending()
            if self.state.data.get("paused_uploading"):
                return 2 if code == 2 else code
            if published_today(self.cfg, self.state, today) >= self.cfg.videos_per_day:
                self.log(f"Already handled {self.cfg.videos_per_day} video(s) today ({today}, {self.cfg.get('schedule.timezone')}). Nothing new to make.")
                return code
            if manual:
                slot_label = "manual-" + now.strftime("%H:%M")
            else:
                due = due_slot(self.cfg, self.state, now)
                if due is None:
                    self.log("No posting slot is due now. Use scheduled times or manual 'run-now'.")
                    return code
                today, slot_label = due
                if not self.state.claim_slot(today, slot_label):
                    self.log("Slot was already claimed.")
                    return code
                self.log(f"Claimed slot {slot_label} on {today} ({self.cfg.get('schedule.timezone')}).")
                self.state.save()

        # 1-3. Topic, sources, script, separate fact-check.
        try:
            script = self.generator.generate()
        except ScriptRejected as exc:
            msg = f"No video was made: {exc}"
            self.log(msg)
            self._alert_once("error", f"script_rejected:{today}:{slot_label}", "No script passed checks today", msg)
            self.state.commit("chore: record rejected script run")
            return 1
        except (LLMError, ResearchError) as exc:
            msg = f"Generation failed: {exc}"
            self.log(msg)
            self._alert_once("error", f"generation:{type(exc).__name__}", "Video generation failed", msg)
            self.state.commit("chore: record generation error")
            return 1

        # 4-6. Backgrounds, characters, voice, captions, render, automatic checks.
        try:
            out_path, report, manifest = self.renderer(script, self.cfg, use_ai_backgrounds=bool(self.cfg.get("cloudflare.enabled", True)), state=self.state, log=self.log)
        except Exception as exc:  # noqa: BLE001
            msg = f"Rendering or automatic quality checks failed for '{script.title}': {type(exc).__name__}: {self._clean(exc)}"
            self.log(msg)
            self._alert_once("error", f"render:{type(exc).__name__}:{script.slug}", "Rendering failed or a quality check rejected the video", msg)
            self.state.commit("chore: record render failure")
            return 1
        out_path = Path(out_path)
        work_dir = self.cfg.path("render.work_dir") / script.slug
        payload = publishing_payload(script, self.cfg)
        used_flux = any(b.get("source") == "cloudflare_flux" for b in manifest.get("backgrounds", []))
        payload["disclosure"] = bool(script.realistic_scenes or used_flux)
        record = self._new_record(script, payload, out_path, work_dir, report, manifest, publish=not dry_run)
        self.state.upsert_video(record)
        self.state.commit(f"chore: record rendered video {script.slug}")

        if dry_run:
            self.log(f"DRY RUN complete: {out_path}. Nothing was hosted or uploaded.")
            return 0

        # 7-9. Host, upload, record. A platform failure must not block the other platform.
        code = self._attempt_uploads(record, out_path, payload)
        self.state.commit(f"chore: finish publishing {script.slug}")
        self.log(f"Run finished for '{record['title']}': overall status {record.get('status')} (YouTube: {record['youtube']['status']}, Instagram: {record['instagram']['status']}).")
        return code

    # -- YouTube public-upload test ------------------------------------------
    def run_youtube_test(self) -> int:
        if self.state.data.get("paused_uploading"):
            self.log(f"Uploads are paused: {self.state.data.get('pause_reason')}. Resume first, then run the YouTube test.")
            return 2
        try:
            result = self.youtube.run_public_test(self.cfg.path("render.outputs_dir") / "tests")
        except PolicyError as exc:
            reason = f"YouTube public-upload test failed: {exc}"
            self.state.pause_uploading(reason)
            self._alert_once("policy", f"policy:youtube:test:{exc.code or 'policy'}", "YouTube forced the test upload to private - uploads paused", f"{exc}\nDetails: {self._clean(exc.details)}")
            self.state.commit("chore: pause uploads after YouTube test failure")
            return 2
        except TokenError as exc:
            self._alert_once("token", f"token:youtube:test:{exc.code or 'token'}", "YouTube token needs attention", str(exc))
            self.state.commit("chore: record YouTube test token error")
            return 1
        except PlatformError as exc:
            self._alert_once("error", f"youtube:test:{exc.code or 'error'}", "YouTube public-upload test failed", f"{exc}\nDetails: {self._clean(exc.details)}")
            self.state.commit("chore: record YouTube test failure")
            return 1
        self.log(f"YouTube public-upload test passed: video {result.get('deleted_test_video_id')} was public and has been deleted. Daily uploads can now go public.")
        return 0

    # -- weekly stats ----------------------------------------------------------
    def run_weekly(self) -> int:
        code = 0
        yt_stats: dict[str, Any] = {}
        ig_stats: dict[str, Any] = {}
        yt_analytics_factory = self.analytics_service_factory or (lambda: youtube_service(self.cfg, analytics=True))
        yt_data_factory = self.data_service_factory or (lambda: youtube_service(self.cfg))
        try:
            yt_stats = fetch_youtube_stats(self.cfg, self.state, analytics_service_factory=yt_analytics_factory, data_service_factory=yt_data_factory, log=self.log)
        except TokenError as exc:
            if self._alert_once("token", f"token:youtube:analytics:{exc.code or 'token'}", "YouTube stats need re-approval", str(exc)):
                code = max(code, 1)
        except Exception as exc:  # noqa: BLE001
            if self._alert_once("error", f"youtube:stats:{type(exc).__name__}", "Could not read YouTube stats", str(exc)):
                code = max(code, 1)
        if getattr(self.instagram, "configured", False):
            try:
                ig_stats = fetch_instagram_stats(self.cfg, self.state, self.instagram, log=self.log)
            except TokenError as exc:
                if self._alert_once("token", f"token:instagram:stats:{exc.code or 'token'}", "Instagram stats need re-approval", str(exc)):
                    code = max(code, 1)
            except Exception as exc:  # noqa: BLE001
                if self._alert_once("error", f"instagram:stats:{type(exc).__name__}", "Could not read Instagram stats", str(exc)):
                    code = max(code, 1)
        updated = update_state_metrics(self.cfg, self.state, yt_stats, ig_stats)
        feedback = build_feedback(self.cfg, self.state, log=self.log)
        # Clean old public media even in a week with no new uploads.
        if getattr(self.host, "configured", False) and hasattr(self.host, "prune"):
            try:
                self.host.prune()
            except HostingError as exc:
                self.log(f"Hosting cleanup skipped: {self._clean(exc)}")
        self.state.commit("chore: weekly stats and feedback")
        self.log(f"Weekly update done: {updated} videos updated, {feedback.get('videos_with_metrics')} with metrics.")
        return code
