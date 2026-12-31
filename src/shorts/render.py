"""Frame renderer: Pillow art + FFmpeg H.264/AAC MP4 at 1080x1920, 30 fps."""

from __future__ import annotations

import json
import math
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from .art import camera_for, draw_overlay
from .backgrounds import background_for_beat
from .captions import build_captions, save_captions
from .config import Settings
from .models import CaptionChunk, Script
from .quality import QualityError, QualityReport, run_quality_checks
from .util import atomic_write_json, iso_now, run_command
from .voice import synthesize_narration


_FONT_CACHE: dict[tuple[str, int], ImageFont.FreeTypeFont] = {}


def _font(cfg: Settings, size: int) -> ImageFont.FreeTypeFont:
    font_path = str(cfg.path("captions.font"))
    key = (font_path, size)
    font = _FONT_CACHE.get(key)
    if font is None:
        font = ImageFont.truetype(font_path, size)
        _FONT_CACHE[key] = font
    return font


def _balanced_wrap(text: str, font: ImageFont.FreeTypeFont, max_width: int, stroke_width: int) -> list[str]:
    """Wrap to at most a few lines, avoiding a lonely one-word second line when possible."""
    words = text.split()
    if not words:
        return [text]
    probe = ImageDraw.Draw(Image.new("RGB", (8, 8)))

    def width(s: str) -> int:
        box = probe.textbbox((0, 0), s, font=font, stroke_width=stroke_width)
        return box[2] - box[0]

    if width(text) <= max_width or len(words) == 1:
        return [text]
    greedy: list[str] = []
    current = ""
    for word in words:
        trial = (current + " " + word).strip()
        if current and width(trial) > max_width:
            greedy.append(current)
            current = word
        else:
            current = trial
    if current:
        greedy.append(current)
    if len(greedy) == 2:
        best = None
        for i in range(1, len(words)):
            a, b = " ".join(words[:i]), " ".join(words[i:])
            wa, wb = width(a), width(b)
            if wa <= max_width and wb <= max_width:
                score = max(wa, wb)
                if best is None or score < best[0]:
                    best = (score, [a, b])
        if best is not None:
            return best[1]
    return greedy


def _layout_at_size(text: str, cfg: Settings, width: int, height: int, font_size: int) -> tuple[list[dict[str, Any]], list[float]]:
    s = width / 1080.0
    stroke = max(2, int(round(10 * s)))
    font = _font(cfg, font_size)
    left = float(cfg.get("captions.safe_left", 56)) * s
    right = float(cfg.get("captions.safe_right", 920)) * s
    top = float(cfg.get("captions.safe_top", 1300)) * s
    bottom = float(cfg.get("captions.safe_bottom", 1620)) * s
    max_width = int(right - left - 2 * stroke - 4 * s)
    lines = _balanced_wrap(text, font, max_width, stroke)
    probe = ImageDraw.Draw(Image.new("RGB", (8, 8)))
    line_gap = 6.0 * s
    measured = []
    for line in lines:
        box = probe.textbbox((0, 0), line, font=font, stroke_width=stroke)
        measured.append({"text": line, "w": box[2] - box[0], "h": box[3] - box[1], "box": box})
    available = bottom - top
    total_h = sum(m["h"] for m in measured) + line_gap * (len(measured) - 1)
    # If the block is taller than the safe area, reduce the gap first.
    if total_h > available and len(measured) > 1:
        line_gap = max(0.0, (available - sum(m["h"] for m in measured)) / (len(measured) - 1))
        total_h = sum(m["h"] for m in measured) + line_gap * (len(measured) - 1)
    start_y = top + max(0.0, (available - total_h) / 2.0)
    x_center = (left + right) / 2.0
    placements = []
    ink_top: float | None = None
    ink_bottom: float | None = None
    y = start_y
    for m in measured:
        box = m["box"]
        placements.append({"text": m["text"], "x": x_center - m["w"] / 2.0 - box[0], "y": y - box[1]})
        top_ink = y
        bottom_ink = y + m["h"]
        ink_top = top_ink if ink_top is None else min(ink_top, top_ink)
        ink_bottom = bottom_ink if ink_bottom is None else max(ink_bottom, bottom_ink)
        y += m["h"] + line_gap
    ink_box = [
        round(x_center - max(m["w"] for m in measured) / 2.0, 2),
        round(ink_top if ink_top is not None else top, 2),
        round(x_center + max(m["w"] for m in measured) / 2.0, 2),
        round(ink_bottom if ink_bottom is not None else top, 2),
    ]
    return placements, ink_box


def caption_layout(text: str, cfg: Settings, width: int, height: int) -> tuple[list[dict[str, Any]], list[float]]:
    """Pick the largest caption size that fits in the safe area, ideally on one line.

    If a chunk cannot fit on one line at a readable size, it uses two balanced
    lines. Returns placements and the text ink box.
    """
    s = width / 1080.0
    base_size = max(12, int(round(float(cfg.get("captions.font_size", 112)) * s)))
    min_size = max(10, int(round(base_size * 0.72)))
    probe = ImageDraw.Draw(Image.new("RGB", (8, 8)))
    # First choice: one line, shrinking a little if that avoids a bad split.
    for size in range(base_size, min_size - 1, -2):
        placements, ink_box = _layout_at_size(text, cfg, width, height, size)
        if len(placements) == 1:
            return placements, ink_box
    # Second choice: two balanced lines at the largest readable size.
    safe_h = (float(cfg.get("captions.safe_bottom", 1620)) - float(cfg.get("captions.safe_top", 1300))) * s
    for size in range(base_size, min_size - 1, -2):
        placements, ink_box = _layout_at_size(text, cfg, width, height, size)
        lines = [p["text"] for p in placements]
        if len(lines) == 2 and ink_box[3] - ink_box[1] <= safe_h + 1:
            font = _font(cfg, size)
            stroke = max(2, int(round(10 * s)))
            widths = []
            for line in lines:
                box = probe.textbbox((0, 0), line, font=font, stroke_width=stroke)
                widths.append(box[2] - box[0])
            if min(widths) / max(widths) >= 0.45:
                return placements, ink_box
    return _layout_at_size(text, cfg, width, height, min_size)


def _pop_scale(elapsed: float, seconds: float, start_scale: float) -> float:
    """Ease-out-back spring: starts small, overshoots a little, settles at 1.0."""
    if seconds <= 0 or elapsed >= seconds:
        return 1.0
    p = max(0.0, min(1.0, elapsed / seconds))
    c1 = 1.70158
    c3 = c1 + 1.0
    back = 1.0 + c3 * (p - 1.0) ** 3 + c1 * (p - 1.0) ** 2
    return start_scale + (1.0 - start_scale) * back


def _highlight_color(cfg: Settings) -> tuple[int, int, int]:
    raw = cfg.get("captions.highlight_color", [236, 190, 92])
    try:
        rgb = [max(0, min(255, int(v))) for v in list(raw)[:3]]
        if len(rgb) == 3:
            return rgb[0], rgb[1], rgb[2]
    except Exception:  # noqa: BLE001 - bad config falls back to the accent colour
        pass
    return 236, 190, 92


def _draw_word(
    draw: ImageDraw.ImageDraw,
    word: str,
    x: float,
    y: float,
    font: ImageFont.FreeTypeFont,
    size: int,
    scale: float,
    fill: tuple[int, int, int, int],
    stroke: int,
    shadow: int,
    s: float,
    cfg: Settings,
) -> None:
    if scale > 1.001 or scale < 0.999:
        base_box = draw.textbbox((0, 0), word, font=font, stroke_width=stroke)
        cx = x + (base_box[0] + base_box[2]) / 2.0
        cy = y + (base_box[1] + base_box[3]) / 2.0
        sfont = _font(cfg, max(8, int(round(size * scale))))
        sbox = draw.textbbox((0, 0), word, font=sfont, stroke_width=stroke)
        sx = cx - (sbox[0] + sbox[2]) / 2.0
        sy = cy - (sbox[1] + sbox[3]) / 2.0
        draw.text((sx + shadow, sy + shadow + int(2 * s)), word, font=sfont, fill=(0, 0, 0, 190), stroke_width=stroke, stroke_fill=(0, 0, 0, 190))
        draw.text((sx, sy), word, font=sfont, fill=fill, stroke_width=stroke, stroke_fill=(8, 8, 12, 255))
        return
    draw.text((x + shadow, y + shadow + int(2 * s)), word, font=font, fill=(0, 0, 0, 190), stroke_width=stroke, stroke_fill=(0, 0, 0, 190))
    draw.text((x, y), word, font=font, fill=fill, stroke_width=stroke, stroke_fill=(8, 8, 12, 255))


def draw_caption(draw: ImageDraw.ImageDraw, chunk: CaptionChunk, cfg: Settings, width: int, height: int, t: float | None = None) -> list[float]:
    s = width / 1080.0
    font_size = max(12, int(round(float(cfg.get("captions.font_size", 112)) * s)))
    stroke = max(3, int(round(10 * s)))
    shadow = max(2, int(round(5 * s)))
    font = _font(cfg, font_size)
    placements, ink_box = caption_layout(chunk.text, cfg, width, height)
    words = getattr(chunk, "words", None) or []
    animate = (
        t is not None
        and bool(cfg.get("captions.word_by_word", True))
        and len(words) == len(chunk.text.split())
    )
    if not animate:
        for p in placements:
            draw.text((p["x"] + shadow, p["y"] + shadow + int(2 * s)), p["text"], font=font, fill=(0, 0, 0, 190), stroke_width=stroke, stroke_fill=(0, 0, 0, 190))
        for p in placements:
            draw.text((p["x"], p["y"]), p["text"], font=font, fill=(255, 255, 255, 255), stroke_width=stroke, stroke_fill=(8, 8, 12, 255))
        return [round(float(v), 2) for v in ink_box]

    start_scale = float(cfg.get("captions.pop_scale", 0.72))
    pop_seconds = float(cfg.get("captions.pop_seconds", 0.22))
    hi = _highlight_color(cfg)
    wi = 0
    # Pass 1: words that are already spoken; upcoming words stay hidden.
    for p in placements:
        parts = p["text"].split(" ")
        for k, word in enumerate(parts):
            entry = words[wi]
            wi += 1
            appeared = float(entry.get("start", chunk.start))
            if t is None or t < appeared:
                continue
            prefix = " ".join(parts[:k]) + (" " if k else "")
            x = p["x"] + draw.textlength(prefix, font=font)
            word_end = float(entry.get("end", appeared + 0.2))
            current = appeared <= t < max(word_end, appeared + 0.01)
            elapsed = t - appeared
            scale = _pop_scale(elapsed, pop_seconds, start_scale) if elapsed < pop_seconds else 1.0
            fill = (hi[0], hi[1], hi[2], 255) if current else (255, 255, 255, 255)
            _draw_word(draw, word, x, float(p["y"]), font, font_size, scale, fill, stroke, shadow, s, cfg)
    return [round(float(v), 2) for v in ink_box]


def draw_scene_label(draw: ImageDraw.ImageDraw, text: str, cfg: Settings, width: int, height: int) -> None:
    if not text.strip():
        return
    s = width / 1080.0
    label = text.strip().upper()
    font_path = str(cfg.path("captions.font"))
    size = max(10, int(48 * s))
    max_text_w = int(760 * s)
    font = ImageFont.truetype(font_path, size)
    probe = ImageDraw.Draw(Image.new("RGB", (8, 8)))
    stroke = max(2, int(5 * s))
    box = probe.textbbox((0, 0), label, font=font, stroke_width=stroke)
    while box[2] - box[0] > max_text_w and size > 12:
        size -= 2
        font = ImageFont.truetype(font_path, size)
        box = probe.textbbox((0, 0), label, font=font, stroke_width=stroke)
    tw, th = box[2] - box[0], box[3] - box[1]
    x = 58 * s
    y = float(cfg.get("render.label_top", 166)) * s
    pad_x, pad_y = 24 * s, 14 * s
    rect = (x, y, x + tw + pad_x * 2 + 10 * s, y + th + pad_y * 2)
    draw.rounded_rectangle(rect, radius=int(12 * s), fill=(8, 14, 24, 196), outline=(255, 255, 255, 46), width=max(1, int(2 * s)))
    draw.rounded_rectangle((x, y, x + 9 * s, rect[3]), radius=int(5 * s), fill=(236, 190, 92, 255))
    draw.text((x + 10 * s + pad_x - box[0], y + pad_y - box[1]), label, font=font, fill=(250, 247, 238, 255), stroke_width=stroke, stroke_fill=(8, 8, 12, 230))
    # small channel wordmark above the label
    brand = str(cfg.get("channel.name", "")).upper()
    if brand:
        bsize = max(8, int(25 * s))
        bfont = ImageFont.truetype(font_path, bsize)
        btext = "  ".join(brand)
        draw.text((x + 4 * s, y - 46 * s), btext, font=bfont, fill=(245, 242, 232, 150), stroke_width=max(1, int(2 * s)), stroke_fill=(0, 0, 0, 110))


def compose_frame(
    bg: Image.Image,
    script: Script,
    beat_idx: int,
    t: float,
    captions: list[CaptionChunk],
    cfg: Settings,
    width: int,
    height: int,
) -> tuple[Image.Image, list[float] | None]:
    """Render one frame. Returns the image and an optional caption ink box."""
    beat = script.beats[beat_idx]
    scene_dur = max(0.05, beat.end - beat.start)
    local_t = max(0.0, t - beat.start)
    progress = max(0.0, min(1.0, local_t / scene_dur))
    focus_x = beat.characters[0].x if beat.characters else 0.5
    focus_y = (beat.characters[0].feet_y - beat.characters[0].height * 0.55) if beat.characters else 0.52
    cam = camera_for(beat.camera, progress, width, height, focus_x=focus_x, focus_y=focus_y)
    frame = bg.resize((width, height), Image.Resampling.BILINEAR, box=cam.box())
    draw = ImageDraw.Draw(frame, "RGBA")
    draw_overlay(draw, beat, cam, local_t, scene_dur, width, height)
    draw_scene_label(draw, beat.label, cfg, width, height)
    active = next((c for c in captions if c.start <= t < c.end), None)
    box = draw_caption(draw, active, cfg, width, height, t) if active else None
    return frame, box


def _iter_frames(
    script: Script,
    backgrounds: list[Image.Image],
    audio_manifest: dict[str, Any],
    captions: list[CaptionChunk],
    cfg: Settings,
    width: int,
    height: int,
    fps: int,
    caption_boxes: list[list[float]],
    frame_log: list[dict[str, Any]] | None = None,
):
    total = float(audio_manifest["total_duration"])
    n_frames = max(1, int(round(total * fps)))
    for i in range(n_frames):
        t = i / fps
        beat_idx = 0
        for j, b in enumerate(script.beats):
            if b.start <= t < b.end:
                beat_idx = j
                break
        else:
            beat_idx = len(script.beats) - 1 if t >= script.beats[-1].start else 0
        frame, box = compose_frame(backgrounds[beat_idx], script, beat_idx, t, captions, cfg, width, height)
        if box is not None:
            caption_boxes.append(box)
        yield frame.tobytes()


def render_video(
    script: Script,
    cfg: Settings,
    *,
    out_path: Path | str | None = None,
    work_dir: Path | str | None = None,
    use_ai_backgrounds: bool = False,
    state: Any | None = None,
    aligner=None,
    log=print,
    run_checks: bool = True,
) -> tuple[Path, QualityReport, dict[str, Any]]:
    """Render a full MP4. Raises QualityError if any automatic check fails."""
    width, height, fps = int(cfg.get("render.width", 1080)), int(cfg.get("render.height", 1920)), int(cfg.get("render.fps", 30))
    work = Path(work_dir) if work_dir else cfg.path("render.work_dir") / script.slug
    work = work if work.is_absolute() else cfg.root / work
    work.mkdir(parents=True, exist_ok=True)
    out = Path(out_path) if out_path else cfg.path("render.outputs_dir") / f"{script.slug}.mp4"
    out = out if out.is_absolute() else cfg.root / out
    out.parent.mkdir(parents=True, exist_ok=True)

    log("Voice: generating narration...")
    audio_dir = work / "audio"
    script_data = script.to_dict()
    recent_voices: list[str] = []
    state_data = getattr(state, "data", None)
    if isinstance(state_data, dict):
        for rec in reversed(state_data.get("videos") or []):
            feats = rec.get("features") if isinstance(rec, dict) else None
            narrator = str((feats or {}).get("narrator") or "").strip() if isinstance(feats, dict) else ""
            if narrator:
                recent_voices.append(narrator)
                if len(recent_voices) >= 5:
                    break
    audio_manifest = synthesize_narration(script_data, cfg, audio_dir, log=log, recent_voices=recent_voices)
    script = Script.from_dict(script_data)
    script.audio_provider = audio_manifest["provider"]
    atomic_write_json(work / "audio_manifest.json", audio_manifest)

    log("Captions: timing the script's own words...")
    captions = build_captions(script, audio_manifest, cfg, aligner=aligner, log=log)
    save_captions(captions, work / "captions.json")

    log("Backgrounds: painting scenes...")
    backgrounds: list[Image.Image] = []
    bg_infos: list[dict[str, Any]] = []
    for i, beat in enumerate(script.beats):
        img, info = background_for_beat(beat.to_dict(), cfg, slug=script.slug, use_ai=use_ai_backgrounds, state=state, log=log)
        backgrounds.append(img)
        bg_infos.append(info)

    total = float(audio_manifest["total_duration"])
    n_frames = max(1, int(round(total * fps)))
    log(f"Render: {n_frames} frames at {width}x{height}, {fps} fps (~{total:.1f}s)...")

    video_only = work / "video_only.mp4"
    caption_boxes: list[list[float]] = []
    err_file = tempfile.NamedTemporaryFile(prefix="ffmpeg_render_", suffix=".log", delete=False)
    err_path = Path(err_file.name)
    err_file.close()
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{width}x{height}", "-r", str(fps), "-i", "-",
        "-an", "-c:v", "libx264", "-preset", str(cfg.get("render.preset", "medium")), "-crf", str(cfg.get("render.crf", 20)),
        "-pix_fmt", "yuv420p", "-profile:v", "high", "-level", "4.0", "-g", str(fps * 2), "-movflags", "+faststart", str(video_only),
    ]
    with err_path.open("wb") as err_fh:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=err_fh)
        assert proc.stdin is not None
        try:
            for raw in _iter_frames(script, backgrounds, audio_manifest, captions, cfg, width, height, fps, caption_boxes):
                proc.stdin.write(raw)
        except BrokenPipeError:
            pass
        finally:
            try:
                proc.stdin.close()
            except Exception:  # noqa: BLE001
                pass
        code = proc.wait()
    if code != 0:
        err = err_path.read_text(errors="replace")[-2500:]
        raise RuntimeError(f"FFmpeg frame encode failed ({code}): {err}")

    log("Render: mixing audio and video...")
    run_command(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(video_only), "-i", str(audio_manifest["audio_path"]),
            "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac", "-b:a", str(cfg.get("render.audio_bitrate", "192k")),
            "-ar", "48000", "-ac", "2", "-shortest", "-movflags", "+faststart", str(out),
        ],
        timeout=180,
    )

    manifest = {
        "created_at": iso_now(),
        "slug": script.slug,
        "title": script.title,
        "out_path": str(out),
        "width": width,
        "height": height,
        "fps": fps,
        "frames": n_frames,
        "target_duration": round(total, 3),
        "audio": audio_manifest,
        "backgrounds": bg_infos,
        "captions_count": len(captions),
        "caption_font": {"path": str(cfg.get("captions.font")), "license": "SIL Open Font License 1.1 (Anton); see assets/fonts/OFL.txt"},
        "music": None,
        "music_license": "none (no music used)",
    }
    atomic_write_json(work / "render_manifest.json", manifest)
    atomic_write_json(work / "script.json", script.to_dict())

    report = QualityReport(ok=False)
    if run_checks:
        log("Checks: probing the MP4, audio levels, black/frozen frames and caption safe area...")
        report = run_quality_checks(out, cfg, caption_boxes)
        report.add("caption_count", len(captions) > 0, len(captions))
        report.ok = not report.failures
    atomic_write_json(work / "quality_report.json", report.to_dict())
    atomic_write_json(work / "caption_boxes.json", {"boxes": caption_boxes})
    manifest["quality_ok"] = report.ok
    atomic_write_json(work / "render_manifest.json", manifest)
    if run_checks and not report.ok:
        raise QualityError("Quality checks failed: " + ", ".join(report.failures))
    return out, report, manifest
