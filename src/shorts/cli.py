"""Command line entry point: python -m shorts.cli <command>."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from .config import ROOT, ConfigError, Settings, load_settings
from .errors import PipelineError
from .models import Script
from .pipeline import Pipeline
from .render import render_video
from .schedule import next_slot_labels
from .state import StateStore
from .util import has_staged_changes, run_command
from .validation import validate_script_shape
from .youtube import run_oauth_helper


def _find_root(explicit: str | None) -> Path:
    if explicit:
        return Path(explicit).resolve()
    cwd = Path.cwd()
    if (cwd / "config.yaml").exists():
        return cwd
    return ROOT


def _load_dotenv(root: Path, log=print) -> None:
    env_file = root / ".env"
    if not env_file.exists():
        return
    try:
        from dotenv import load_dotenv

        load_dotenv(env_file, override=False)
    except Exception as exc:  # noqa: BLE001
        log(f"Could not read .env ({type(exc).__name__}); using real environment variables.")


def _make_committer(cfg: Settings, log=print):
    auto = str(cfg.env.get("AUTO_COMMIT_STATE", "")).strip().lower() in {"1", "true", "yes", "on"}
    if not auto:
        return None
    if not (cfg.env.get("GH_TOKEN") or cfg.env.get("GITHUB_TOKEN") or "").strip():
        log("AUTO_COMMIT_STATE is on but GH_TOKEN is missing; state will only be saved locally.")
        return None

    def _git(args: list[str]) -> None:
        run_command(["git", "-c", "user.name=github-actions[bot]", "-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com", *args], cwd=cfg.root, timeout=120)

    def commit(path: str, message: str) -> None:
        p = Path(path)
        try:
            rel = p.resolve().relative_to(cfg.root.resolve())
        except ValueError:
            return  # Never commit files outside the repository.
        paths = [str(rel)]
        feedback = cfg.get("state.feedback_path", "state/feedback.json")
        if feedback and (cfg.root / feedback).exists():
            paths.append(str(feedback))
        _git(["add", "--", *paths])
        if not has_staged_changes(cfg.root):
            return
        _git(["commit", "-m", message])
        try:
            _git(["push", "origin", "HEAD"])
        except RuntimeError:
            # Another run may have pushed state first. Rebase once and retry.
            try:
                _git(["pull", "--rebase", "--autostash", "origin", "HEAD"])
                _git(["push", "origin", "HEAD"])
            except RuntimeError as exc:
                log(f"State commit could not be pushed ({type(exc).__name__}). The workflow's final save step will retry.")
                raise

    return commit


def _state(cfg: Settings, log=print) -> StateStore:
    return StateStore(cfg.path("state.path"), committer=_make_committer(cfg, log))


def cmd_render(cfg: Settings, state: StateStore, args: argparse.Namespace, log=print) -> int:
    script_path = Path(args.script)
    if not script_path.is_absolute():
        script_path = cfg.root / script_path
    with script_path.open("r", encoding="utf-8") as fh:
        script = Script.from_dict(json.load(fh))
    errors, warnings = validate_script_shape(script.to_dict(), cfg)
    for w in warnings:
        log(f"Warning: {w}")
    if errors and not args.force:
        log("Script does not pass checks:\n- " + "\n- ".join(errors))
        return 1
    # CLI --aligner is a mode name; build_captions expects a callable or None.
    aligner = None
    if args.aligner:
        cfg.data["captions"]["aligner"] = args.aligner
        if args.aligner == "proportional":
            aligner = lambda *_args: None  # noqa: E731 - forces the estimated timings
    out, report, manifest = render_video(
        script, cfg,
        out_path=args.out, work_dir=args.work_dir,
        use_ai_backgrounds=bool(args.ai_backgrounds),
        state=state, aligner=aligner, log=log,
    )
    log(f"Finished: {out} ({manifest.get('target_duration')}s). Quality checks passed: {report.ok}. Nothing was uploaded.")
    return 0


def cmd_run(cfg: Settings, state: StateStore, args: argparse.Namespace, log=print) -> int:
    mode = args.mode
    if mode == "resume":
        if cfg.paused:
            log("PAUSE_ALL is still on. Turn it off before resuming.")
            return 1
        was = bool(state.data.get("paused_uploading"))
        state.resume_uploading()
        state.commit("chore: resume uploads")
        log("Uploads resumed." if was else "Uploads were not paused; they remain active.")
        return 0
    if mode == "pause":
        state.pause_uploading(args.reason or "Paused manually with the workflow pause switch.")
        state.commit("chore: pause uploads manually")
        log("Uploads paused. Run 'resume' to turn them back on.")
        return 0
    pipeline = Pipeline(cfg, state, log=log)
    if mode == "daily":
        return pipeline.run_daily()
    if mode == "run-now":
        return pipeline.run_daily(manual=True)
    if mode == "dry-run":
        return pipeline.run_daily(dry_run=True)
    if mode == "youtube-test":
        return pipeline.run_youtube_test()
    if mode == "weekly":
        return pipeline.run_weekly()
    raise ConfigError(f"Unknown mode: {mode}")


def cmd_status(cfg: Settings, state: StateStore, args: argparse.Namespace, log=print) -> int:
    data = state.data
    summary: dict[str, Any] = {
        "paused_by_switch": cfg.paused,
        "paused_uploading": bool(data.get("paused_uploading")),
        "pause_reason": data.get("pause_reason"),
        "youtube_verified": bool(data.get("youtube_verified")),
        "videos_per_day": cfg.videos_per_day,
        "timezone": cfg.get("schedule.timezone"),
        "today_slots": next_slot_labels(cfg, state),
        "videos_recorded": len(data.get("videos", [])),
        "recent_videos": [
            {
                "slug": v.get("slug"), "status": v.get("status"), "publish": v.get("publish"),
                "youtube": (v.get("youtube") or {}).get("status"),
                "instagram": (v.get("instagram") or {}).get("status"),
                "url_youtube": (v.get("youtube") or {}).get("url"),
                "url_instagram": (v.get("instagram") or {}).get("url"),
            }
            for v in data.get("videos", [])[-5:]
        ],
        "gemini_calls_today": state.usage_on("gemini"),
        "cloudflare_neurons_estimated_today": state.usage_on("cloudflare"),
        "last_alert": (data.get("alerts") or [None])[-1],
    }
    log(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


def cmd_youtube_auth(cfg: Settings, args: argparse.Namespace, log=print) -> int:
    out = Path(args.out)
    if not out.is_absolute():
        out = cfg.root / out
    out.parent.mkdir(parents=True, exist_ok=True)
    path = run_oauth_helper(out, cfg, port=int(args.port or 8080), log=log)
    log(f"Refresh token written to {path} (permissions restricted). Copy it into the GitHub secret YOUTUBE_REFRESH_TOKEN, then delete the file.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m shorts.cli", description="Faceless stickman history-shorts pipeline")
    p.add_argument("--root", help="Project folder (default: current folder if it has config.yaml)")
    sub = p.add_subparsers(dest="command", required=True)

    r = sub.add_parser("render", help="Render one hand-written script to MP4. No upload.")
    r.add_argument("--script", default="examples/mary_celeste.json")
    r.add_argument("--out", default=None)
    r.add_argument("--work-dir", default=None)
    r.add_argument("--aligner", choices=["whisper", "proportional"], default=None)
    r.add_argument("--ai-backgrounds", action="store_true", help="Use Cloudflare FLUX backgrounds (needs CLOUDFLARE_* keys)")
    r.add_argument("--force", action="store_true", help="Render even if script checks fail")

    run = sub.add_parser("run", help="Run the automatic pipeline in one mode")
    run.add_argument("--mode", default="daily", choices=["daily", "dry-run", "run-now", "resume", "pause", "youtube-test", "weekly"])
    run.add_argument("--reason", default=None, help="Reason for manual pause")

    sub.add_parser("status", help="Show pause state, today's slots and recent videos")

    ya = sub.add_parser("youtube-auth", help="One-time YouTube sign-in helper (run on your own computer)")
    ya.add_argument("--out", default=".secrets/youtube_refresh_token.txt")
    ya.add_argument("--port", type=int, default=8080)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    log = print

    def _log(msg: str) -> None:
        print(msg, flush=True)

    log = _log
    root = _find_root(args.root)
    _load_dotenv(root, log=log)
    try:
        cfg = load_settings(root=root)
    except ConfigError as exc:
        log(f"Configuration error: {exc}")
        return 1
    if args.command == "youtube-auth":
        try:
            return cmd_youtube_auth(cfg, args, log=log)
        except Exception as exc:  # noqa: BLE001
            log(f"YouTube sign-in helper failed: {type(exc).__name__}: {exc}")
            return 1
    state = _state(cfg, log=log)
    try:
        if args.command == "render":
            return cmd_render(cfg, state, args, log=log)
        if args.command == "run":
            return cmd_run(cfg, state, args, log=log)
        if args.command == "status":
            return cmd_status(cfg, state, args, log=log)
        log(f"Unknown command: {args.command}")
        return 1
    except PipelineError as exc:
        log(f"Stopped: {exc}")
        return 1
    except KeyboardInterrupt:
        log("Stopped by user.")
        return 130
    except Exception as exc:  # noqa: BLE001
        log(f"Unexpected error: {type(exc).__name__}: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
