"""Voice providers behind one interface.

Edge TTS is unofficial and its commercial-use terms are not confirmed.
Piper with the public-domain LJSpeech voice is the offline, free fallback.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import sys
import tempfile
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests

from .config import Settings
from .util import atomic_write_json, iso_now, run_command


class VoiceError(RuntimeError):
    pass


class VoiceProvider(ABC):
    name: str = "base"
    license_note: str = ""

    @abstractmethod
    def synthesize(self, text: str, out_path: Path) -> Path:
        raise NotImplementedError


class EdgeTTSProvider(VoiceProvider):
    name = "edge-tts"
    license_note = (
        "Unofficial Microsoft Edge read-aloud endpoint (edge-tts package LGPLv3). "
        "Commercial use of the service is not confirmed by Microsoft terms. Use Piper if you need a clear commercial licence."
    )

    def __init__(self, voice: str = "en-US-GuyNeural", rate: str = "+8%", pitch: str = "+0Hz"):
        self.voice = voice
        self.rate = rate
        self.pitch = pitch

    def synthesize(self, text: str, out_path: Path) -> Path:
        import edge_tts

        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            async def _run() -> None:
                comm = edge_tts.Communicate(text, self.voice, rate=self.rate, pitch=self.pitch)
                await comm.save(str(out_path))

            asyncio.run(_run())
        except Exception as exc:  # noqa: BLE001 - network and service errors vary
            raise VoiceError(f"Edge TTS failed: {type(exc).__name__}: {exc}") from exc
        if not out_path.exists() or out_path.stat().st_size < 800:
            raise VoiceError("Edge TTS returned no usable audio.")
        return out_path


class PiperTTSProvider(VoiceProvider):
    name = "piper"
    license_note = (
        "Piper TTS (MIT). Voice en_US-ljspeech-high: trained on the public-domain LJSpeech dataset; "
        "model card: https://huggingface.co/rhasspy/piper-voices (en_US/ljspeech/high/MODEL_CARD)."
    )

    def __init__(self, voice: str, url_base: str, model_dir: Path, timeout: int = 60):
        self.voice = voice
        self.url_base = url_base.rstrip("/")
        self.model_dir = Path(model_dir)
        self.timeout = timeout

    def _ensure_model(self) -> tuple[Path, Path]:
        self.model_dir.mkdir(parents=True, exist_ok=True)
        model = self.model_dir / f"{self.voice}.onnx"
        config = self.model_dir / f"{self.voice}.onnx.json"
        for target, filename in ((model, f"{self.voice}.onnx"), (config, f"{self.voice}.onnx.json")):
            if target.exists() and target.stat().st_size > 1000:
                continue
            url = f"{self.url_base}/{filename}"
            with requests.get(url, stream=True, timeout=self.timeout) as resp:
                resp.raise_for_status()
                tmp = target.with_suffix(target.suffix + ".part")
                with tmp.open("wb") as fh:
                    for chunk in resp.iter_content(1024 * 256):
                        if chunk:
                            fh.write(chunk)
                tmp.replace(target)
        if not model.exists() or not config.exists():
            raise VoiceError("Piper model download did not complete.")
        return model, config

    def synthesize(self, text: str, out_path: Path) -> Path:
        model, config = self._ensure_model()
        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            result = run_command(
                [sys.executable, "-m", "piper", "-m", str(model), "-c", str(config), "-f", str(out_path)],
                input_bytes=text.encode("utf-8"),
                timeout=180,
            )
        except Exception as exc:  # noqa: BLE001
            raise VoiceError(f"Piper TTS failed: {exc}") from exc
        if result.returncode != 0 or not out_path.exists() or out_path.stat().st_size < 800:
            raise VoiceError("Piper TTS returned no usable audio.")
        return out_path


@dataclass
class BeatAudio:
    index: int
    audio_path: str
    padded_path: str
    duration: float
    start: float
    end: float
    scene_end: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "audio_path": self.audio_path,
            "padded_path": self.padded_path,
            "duration": self.duration,
            "start": self.start,
            "end": self.end,
            "scene_end": self.scene_end,
        }


def ffprobe_duration(path: Path) -> float:
    result = run_command(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(path)],
        timeout=60,
    )
    return float(result.stdout.decode().strip())


def edge_voice_pool(cfg: Settings) -> list[str]:
    """Free Edge TTS voices to rotate between videos (no duplicates, no blanks)."""
    v = cfg.data.get("voice", {})
    raw = v.get("edge_voices")
    names = [str(x).strip() for x in raw] if isinstance(raw, list) else []
    names = [n for n in names if n]
    if not names:
        fallback = str(v.get("edge_voice") or "").strip()
        names = [fallback] if fallback else []
    out: list[str] = []
    for name in names:
        if name not in out:
            out.append(name)
    return out


def choose_edge_voice(cfg: Settings, recent_voices: list[str] | None = None) -> str:
    """Pick the next narrator. Avoids every voice used in the recent videos first."""
    pool = edge_voice_pool(cfg)
    if not pool:
        return "en-US-GuyNeural"
    if len(pool) == 1:
        return pool[0]
    recent = [str(x).strip() for x in (recent_voices or []) if str(x).strip()]
    last = recent[0] if recent else ""
    start = pool.index(last) if last in pool else -1
    for step in range(1, len(pool) + 1):
        name = pool[(start + step) % len(pool)]
        if name not in recent:
            return name
    return pool[0]


def make_provider(name: str, cfg: Settings, *, voice: str | None = None) -> VoiceProvider:
    v = cfg.data["voice"]
    name = name.lower()
    if name == "edge":
        return EdgeTTSProvider(voice or v["edge_voice"], v["edge_rate"], v["edge_pitch"])
    if name == "piper":
        return PiperTTSProvider(v["piper_voice"], v["piper_voice_url_base"], cfg.path("voice.piper_model_dir"))
    raise VoiceError(f"Unknown voice provider: {name}")


def resolve_provider(cfg: Settings, *, voice: str | None = None) -> tuple[VoiceProvider, list[str]]:
    """Return the primary provider and an ordered fallback list."""
    preferred = str(cfg.get("voice.provider", "auto")).lower()
    if preferred == "edge":
        return make_provider("edge", cfg, voice=voice), ["piper"]
    if preferred == "piper":
        return make_provider("piper", cfg), []
    return make_provider("edge", cfg, voice=voice), ["piper"]


def _convert_beat(raw_path: Path, wav_path: Path, gap_seconds: float, tail_seconds: float, is_last: bool) -> tuple[float, float]:
    run_command(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(raw_path),
            "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(wav_path),
        ],
        timeout=120,
    )
    duration = ffprobe_duration(wav_path)
    if duration <= 0.2:
        raise VoiceError(f"Voice audio is too short ({duration:.2f}s).")
    pad = tail_seconds if is_last else gap_seconds
    run_command(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(wav_path),
            "-af", f"apad=pad_dur={pad:.3f}", "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(wav_path.with_name(wav_path.stem + "_pad.wav")),
        ],
        timeout=120,
    )
    return duration, pad


def synthesize_narration(
    script_data: dict[str, Any],
    cfg: Settings,
    out_dir: Path,
    *,
    log=None,
    recent_voices: list[str] | None = None,
) -> dict[str, Any]:
    """Generate one audio clip per beat, then join them with short gaps.

    Updates each beat with start/end/duration timing. Returns a manifest with paths,
    provider and timing. Falls back to Piper when Edge fails in auto mode. When Edge
    is used, the narrator rotates through voice.edge_voices and avoids recent voices.
    """
    out_dir = Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    beats = script_data["beats"]
    gap = float(cfg.get("voice.gap_seconds", 0.18))
    tail = float(cfg.get("voice.tail_seconds", 0.55))
    preferred = str(cfg.get("voice.provider", "auto")).lower()
    chosen_voice = choose_edge_voice(cfg, recent_voices) if preferred in {"auto", "edge"} else None
    provider, fallbacks = resolve_provider(cfg, voice=chosen_voice)
    providers: list[VoiceProvider] = [provider] + [make_provider(f, cfg) for f in fallbacks]
    log = log or (lambda msg: print(msg, flush=True))

    raw_files: list[Path] = []
    chosen: VoiceProvider | None = None
    last_error: Exception | None = None
    for candidate in providers:
        raw_files = []
        temp_dir = out_dir / f"tmp_{candidate.name}"
        temp_dir.mkdir(parents=True, exist_ok=True)
        ok = True
        for i, beat in enumerate(beats):
            ext = ".mp3" if candidate.name == "edge-tts" else ".wav"
            raw = temp_dir / f"beat_{i:02d}{ext}"
            try:
                candidate.synthesize(beat["narration"], raw)
                raw_files.append(raw)
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                log(f"Voice provider {candidate.name} failed on beat {i + 1}: {exc}")
                ok = False
                break
        if ok:
            chosen = candidate
            break
    if chosen is None:
        raise VoiceError(f"All voice providers failed. Last error: {last_error}")

    beat_audio: list[BeatAudio] = []
    cursor = 0.0
    padded_paths: list[str] = []
    for i, raw in enumerate(raw_files):
        wav = out_dir / f"beat_{i:02d}.wav"
        duration, pad = _convert_beat(raw, wav, gap, tail, i == len(raw_files) - 1)
        padded = wav.with_name(wav.stem + "_pad.wav")
        beat_audio.append(BeatAudio(i, str(wav), str(padded), duration, cursor, cursor + duration, cursor + duration + pad))
        padded_paths.append(str(padded))
        cursor += duration + pad

    list_file = out_dir / "concat.txt"
    list_file.write_text("".join(f"file '{p}'\n" for p in padded_paths), encoding="utf-8")
    narration = out_dir / "narration.wav"
    run_command(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(list_file),
            "-af", "loudnorm=I=-16:TP=-1.5:LRA=11", "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(narration),
        ],
        timeout=180,
    )
    total = max((b.scene_end for b in beat_audio), default=0.0)
    for beat, info in zip(script_data["beats"], beat_audio):
        beat["start"] = round(info.start, 3)
        beat["end"] = round(info.scene_end, 3)
        beat["duration"] = round(info.duration, 3)
    manifest = {
        "provider": chosen.name,
        "license_note": chosen.license_note,
        "voice": chosen.voice if hasattr(chosen, "voice") else "",
        "audio_path": str(narration),
        "total_duration": round(total, 3),
        "beats": [b.to_dict() for b in beat_audio],
        "fallback_used": chosen.name != providers[0].name,
        "created_at": iso_now(),
    }
    atomic_write_json(out_dir / "audio_manifest.json", manifest)
    log(f"Voice ready with {chosen.name}: {total:.2f}s across {len(beats)} beats.")
    return manifest
