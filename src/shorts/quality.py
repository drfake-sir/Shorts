"""Automatic quality checks. A failed check means the video is not published."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .config import Settings
from .util import run_command


class QualityError(RuntimeError):
    pass


@dataclass
class QualityReport:
    ok: bool
    checks: dict[str, dict[str, Any]] = field(default_factory=dict)
    failures: list[str] = field(default_factory=list)

    def add(self, name: str, ok: bool, detail: Any) -> None:
        self.checks[name] = {"ok": bool(ok), "detail": detail}
        if not ok:
            self.failures.append(name)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _ffprobe(path: Path) -> dict[str, Any]:
    res = run_command(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        timeout=90,
    )
    return json.loads(res.stdout.decode("utf-8", "replace"))


def _rate(value: str | None) -> float:
    if not value:
        return 0.0
    if "/" in value:
        a, b = value.split("/", 1)
        return float(a) / float(b) if float(b) else 0.0
    return float(value)


def _format_duration(ff: dict[str, Any]) -> float:
    formats = ff.get("format") or {}
    try:
        return float(formats.get("duration") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _stream_duration(stream: dict[str, Any], fallback: float) -> float:
    try:
        return float(stream.get("duration") or fallback)
    except (TypeError, ValueError):
        return fallback


def run_quality_checks(
    video_path: str | Path,
    cfg: Settings,
    caption_boxes: list[list[float]] | None = None,
    *,
    min_seconds: float | None = None,
    max_seconds: float | None = None,
    freeze_seconds: float = 1.0,
    black_seconds: float = 0.25,
) -> QualityReport:
    video_path = Path(video_path)
    report = QualityReport(ok=False)
    if not video_path.exists() or video_path.stat().st_size < 10_000:
        report.add("file", False, f"missing or empty: {video_path}")
        return report
    report.add("file", True, {"bytes": video_path.stat().st_size})
    ff = _ffprobe(video_path)
    streams = ff.get("streams") or []
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    duration = _format_duration(ff)
    want_w, want_h, want_fps = int(cfg.get("render.width", 1080)), int(cfg.get("render.height", 1920)), float(cfg.get("render.fps", 30))
    lo = float(cfg.get("content.min_seconds", 30)) if min_seconds is None else float(min_seconds)
    hi = float(cfg.get("content.max_seconds", 40)) if max_seconds is None else float(max_seconds)

    if v is None:
        report.add("video_stream", False, "no video stream")
        report.add("audio_stream", a is not None, "audio stream present" if a else "no audio stream")
        return report
    report.add("video_stream", v.get("codec_name") == "h264", {"codec": v.get("codec_name")})
    report.add("resolution", int(v.get("width", 0)) == want_w and int(v.get("height", 0)) == want_h, f"{v.get('width')}x{v.get('height')} (need {want_w}x{want_h})")
    fps = _rate(v.get("avg_frame_rate")) or _rate(v.get("r_frame_rate"))
    report.add("fps", abs(fps - want_fps) < 0.05, round(fps, 3))
    report.add("pixel_format", v.get("pix_fmt") == "yuv420p", v.get("pix_fmt"))
    report.add("duration", lo <= duration <= hi, {"seconds": round(duration, 3), "min": lo, "max": hi})

    if a is None:
        report.add("audio_stream", False, "no audio stream")
        report.add("audio_levels", False, "no audio")
    else:
        report.add("audio_stream", a.get("codec_name") == "aac", {"codec": a.get("codec_name"), "channels": a.get("channels"), "sample_rate": a.get("sample_rate")})
        a_dur = _stream_duration(a, duration)
        report.add("audio_length", abs(a_dur - duration) <= 0.6, {"audio_seconds": round(a_dur, 3), "video_seconds": round(duration, 3)})
        vol = run_command(["ffmpeg", "-hide_banner", "-nostats", "-i", str(video_path), "-vn", "-af", "volumedetect", "-f", "null", "-"], timeout=120)
        text = vol.stderr.decode("utf-8", "replace")
        mmax = re.search(r"max_volume:\s*(-?[0-9.]+)\s*dB", text)
        mmean = re.search(r"mean_volume:\s*(-?[0-9.]+)\s*dB", text)
        max_vol = float(mmax.group(1)) if mmax else None
        mean_vol = float(mmean.group(1)) if mmean else None
        levels_ok = max_vol is not None and mean_vol is not None and mean_vol > -45.0 and max_vol > -30.0
        report.add("audio_levels", levels_ok, {"max_db": max_vol, "mean_db": mean_vol})
        report.add("no_clipping", max_vol is not None and max_vol < -0.1, {"max_db": max_vol})

    # Black and frozen frame scan over the video stream.
    scan = run_command(
        ["ffmpeg", "-hide_banner", "-nostats", "-i", str(video_path), "-an", "-vf", f"blackdetect=d={black_seconds}:pic_th=0.98:pix_th=0.10,freezedetect=n=-60dB:d={freeze_seconds}", "-f", "null", "-"],
        timeout=180,
    )
    scan_text = scan.stderr.decode("utf-8", "replace")
    black = [float(x) for x in re.findall(r"black_duration:\s*([0-9.]+)", scan_text)]
    frozen = [float(x) for x in re.findall(r"freeze_duration:\s*([0-9.]+)", scan_text)]
    report.add("no_black_frames", not black, {"black_segments": black})
    report.add("no_frozen_frames", not frozen, {"freeze_segments": frozen})

    if caption_boxes is not None:
        left, right, top, bottom = (float(cfg.get(f"captions.safe_{k}")) for k in ("left", "right", "top", "bottom"))
        bad = []
        for b in caption_boxes:
            x0, y0, x1, y1 = (float(q) for q in b)
            if x0 < left - 2 or x1 > right + 2 or y0 < top - 2 or y1 > bottom + 2:
                bad.append([round(q, 1) for q in b])
        report.add("captions_safe_area", not bad, {"bad_boxes": bad[:5], "safe_area": [left, top, right, bottom]})
    else:
        report.add("captions_safe_area", False, "no caption layout supplied")

    report.ok = not report.failures
    return report
