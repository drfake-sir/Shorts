"""Caption chunking and timing.

Word timestamps may come from faster-whisper, but the drawn text is always the
script's own words. If alignment is unavailable, timings fall back to a
length-weighted estimate inside each beat.
"""

from __future__ import annotations

import difflib
import math
import re
from pathlib import Path
from typing import Any, Callable

from .config import Settings
from .models import CaptionChunk, Script
from .util import atomic_write_json, normalize_word

_MODEL_CACHE: dict[tuple[str, str], Any] = {}
_SENTENCE_RE = re.compile(r"[^.!?]+[.!?]*", re.UNICODE)


def split_sentences(text: str) -> list[list[str]]:
    sentences: list[list[str]] = []
    for match in _SENTENCE_RE.finditer(text.strip()):
        words = match.group(0).split()
        if words:
            sentences.append(words)
    return sentences or [text.split()]


def _partition(n: int, max_words: int) -> list[int]:
    if n <= max_words:
        return [n]
    parts = math.ceil(n / max_words)
    base, extra = divmod(n, parts)
    return [base + (1 if i < extra else 0) for i in range(parts)]


def chunk_words(text: str, max_words: int = 4, min_words: int = 2) -> list[str]:
    """Split narration into balanced chunks of at most max_words words.

    Sentence boundaries are respected. A one-word sentence is joined to a
    neighbour when that still fits.
    """
    if max_words < 1:
        raise ValueError("max_words must be positive")
    raw_chunks: list[str] = []
    for sentence in split_sentences(text):
        start = 0
        for size in _partition(len(sentence), max_words):
            raw_chunks.append(" ".join(sentence[start:start + size]))
            start += size
    # Avoid lonely one-word chunks when possible.
    merged: list[str] = []
    i = 0
    while i < len(raw_chunks):
        chunk = raw_chunks[i]
        if len(chunk.split()) < min_words and merged and len(merged[-1].split()) + len(chunk.split()) <= max_words:
            merged[-1] = merged[-1] + " " + chunk
            i += 1
            continue
        if len(chunk.split()) < min_words and i + 1 < len(raw_chunks) and len(chunk.split()) + len(raw_chunks[i + 1].split()) <= max_words:
            raw_chunks[i + 1] = chunk + " " + raw_chunks[i + 1]
            i += 1
            continue
        merged.append(chunk)
        i += 1
    return merged


def proportional_timings(words: list[str], duration: float) -> list[tuple[float, float]]:
    """Length-weighted word timings inside one beat."""
    if not words:
        return []
    weights = []
    for word in words:
        w = max(1, len(normalize_word(word))) * 1.0 + 0.7
        if re.search(r"[,;:]$", word):
            w += 1.2
        if re.search(r"[.!?]$", word):
            w += 1.8
        weights.append(w)
    total = sum(weights)
    cursor = 0.0
    out: list[tuple[float, float]] = []
    for w in weights:
        span = duration * (w / total)
        out.append((cursor, cursor + span))
        cursor += span
    return out


def _interpolate_unmatched(
    script_norm: list[str],
    anchors: dict[int, tuple[float, float]],
    duration: float,
) -> list[tuple[float, float]]:
    n = len(script_norm)
    result: list[tuple[float, float] | None] = [anchors.get(i) for i in range(n)]
    for i in range(n):
        if result[i] is not None:
            continue
        prev_i = next((j for j in range(i - 1, -1, -1) if result[j] is not None), None)
        next_i = next((j for j in range(i + 1, n) if result[j] is not None), None)
        left = result[prev_i][1] if prev_i is not None else 0.0
        right = result[next_i][0] if next_i is not None else duration
        if right < left:
            right = left
        group_start = (prev_i + 1) if prev_i is not None else 0
        group_end = (next_i - 1) if next_i is not None else n - 1
        count = group_end - group_start + 1
        weights = [max(1, len(script_norm[j])) + 0.7 for j in range(group_start, group_end + 1)]
        total = sum(weights)
        cursor = left
        for j, w in zip(range(group_start, group_end + 1), weights):
            span = (right - left) * (w / total) if total else 0.0
            result[j] = (cursor, cursor + span)
            cursor += span
    out = [r or (0.0, 0.0) for r in result]
    # Enforce monotonic, non-overlapping timings.
    fixed: list[tuple[float, float]] = []
    for start, end in out:
        start = max(0.0, min(duration, start))
        end = max(start, min(duration, end))
        if fixed and start < fixed[-1][1]:
            start = fixed[-1][1]
            end = max(start, end)
        fixed.append((start, end))
    return fixed


def map_transcript_timings(
    script_words: list[str],
    heard_words: list[tuple[str, float, float]],
    duration: float,
) -> tuple[list[tuple[float, float]], int]:
    """Map heard word times onto script words. Returns (timings, match_count)."""
    script_norm = [normalize_word(w) for w in script_words]
    heard_norm = [normalize_word(h[0]) for h in heard_words]
    matcher = difflib.SequenceMatcher(None, script_norm, heard_norm, autojunk=False)
    anchors: dict[int, tuple[float, float]] = {}
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag != "equal":
            continue
        for offset in range(i2 - i1):
            _, start, end = heard_words[j1 + offset]
            anchors[i1 + offset] = (
                max(0.0, min(duration, float(start))),
                max(0.0, min(duration, float(end))),
            )
    count = len(anchors)
    timings = _interpolate_unmatched(script_norm, anchors, duration)
    return timings, count


def transcribe_words(audio_path: str | Path, model_name: str, cache_dir: Path) -> list[tuple[str, float, float]]:
    """Return (word, start, end) from faster-whisper. Raises on failure."""
    key = (model_name, str(cache_dir))
    model = _MODEL_CACHE.get(key)
    if model is None:
        from faster_whisper import WhisperModel

        model = WhisperModel(model_name, device="cpu", compute_type="int8", download_root=str(cache_dir))
        _MODEL_CACHE[key] = model
    segments, _info = model.transcribe(str(audio_path), word_timestamps=True, beam_size=1, vad_filter=False)
    words: list[tuple[str, float, float]] = []
    for seg in segments:
        for w in seg.words or []:
            token = (w.word or "").strip()
            if token:
                words.append((token, float(w.start), float(w.end)))
    return words


Aligner = Callable[[str | Path, list[str], float], list[tuple[float, float]] | None]


def whisper_aligner(cfg: Settings, log=print) -> Aligner:
    model_name = str(cfg.get("captions.whisper_model", "tiny.en"))
    cache_dir = cfg.path("captions.whisper_cache", ".cache/whisper")

    def _align(audio_path: str | Path, words: list[str], duration: float):
        try:
            heard = transcribe_words(audio_path, model_name, cache_dir)
        except Exception as exc:  # noqa: BLE001
            log(f"Caption aligner unavailable ({type(exc).__name__}: {exc}); using estimated timings.")
            return None
        if not heard:
            return None
        timings, matched = map_transcript_timings(words, heard, duration)
        if len(words) >= 4 and matched < max(2, len(words) // 5):
            log(f"Caption aligner matched too few words ({matched}/{len(words)}); using estimated timings.")
            return None
        return timings

    return _align


def build_captions(
    script: Script,
    audio_manifest: dict[str, Any],
    cfg: Settings,
    *,
    aligner: Aligner | None = None,
    log=print,
) -> list[CaptionChunk]:
    """Build timed caption chunks for every beat from the script's own words."""
    max_words = int(cfg.get("captions.max_words", 4))
    min_words = int(cfg.get("captions.min_words", 2))
    if aligner is None and str(cfg.get("captions.aligner", "whisper")).lower() == "whisper":
        aligner = whisper_aligner(cfg, log=log)
    last_end = 0.0
    chunks: list[CaptionChunk] = []
    for i, (beat, info) in enumerate(zip(script.beats, audio_manifest["beats"])):
        words = beat.narration.split()
        chunks_text = chunk_words(beat.narration, max_words, min_words)
        # chunk_words keeps every word in order.
        assert " ".join(chunks_text).split() == words
        timings = None
        if aligner is not None:
            timings = aligner(info["audio_path"], words, float(info["duration"]))
        if not timings:
            timings = proportional_timings(words, float(info["duration"]))
        beat_start = float(info["start"])
        idx = 0
        for text in chunks_text:
            n = len(text.split())
            start_local = timings[idx][0]
            end_local = timings[idx + n - 1][1]
            raw_words = [
                {"text": word, "start": beat_start + timings[idx + j][0], "end": beat_start + timings[idx + j][1]}
                for j, word in enumerate(text.split())
            ]
            idx += n
            start = beat_start + start_local
            end = beat_start + end_local
            end = min(end + 0.06, float(info["scene_end"]) - 0.02)
            if end <= start:
                end = start + 0.05
            start = max(start, last_end)
            if end <= start:
                end = start + 0.05
            words = _clamp_word_times(raw_words, start, end)
            chunks.append(CaptionChunk(text=text, start=round(start, 3), end=round(end, 3), beat_index=i, words=words))
            last_end = end
    return chunks


def _clamp_word_times(entries: list[dict[str, Any]], start: float, end: float) -> list[dict[str, Any]]:
    """Keep each word timing inside its caption chunk and in a safe order."""
    out: list[dict[str, Any]] = []
    prev = start
    for entry in entries:
        ws = max(prev, min(end, float(entry["start"])))
        we = max(ws, min(end, float(entry["end"])))
        out.append({"text": str(entry["text"]), "start": round(ws, 3), "end": round(we, 3)})
        prev = ws
    return out


def save_captions(chunks: list[CaptionChunk], path: Path) -> None:
    atomic_write_json(path, [c.to_dict() for c in chunks])
