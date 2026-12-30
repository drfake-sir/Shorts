"""Gemini API client with a hard daily call guard and JSON parsing."""

from __future__ import annotations

import json
import re
import time
from typing import Any

from .config import Settings
from .errors import LLMBudgetError, LLMError
from .state import StateStore
from .util import redact, utc_now

SYSTEM_SCRIPT_WRITER = """You write short, factual history-mystery scripts for a family-friendly channel for teens and adults (not children).
Hard rules:
- Use ONLY facts supported by the supplied source text. Never invent facts, dates, names, numbers, or quotes.
- Word every explanation that is not proven as a theory: "One theory", "may have", "could have", "some historians suggest".
- No gore, graphic violence, hate, current politics, religious disputes, medical, legal or financial advice.
- No copyrighted characters or copied catchphrases. Simple English. No greetings, no intro, no "welcome back".
- Seconds 0-3: the strangest verified fact first. The first beat must be at most 8 words.
- The answer or leading theory comes near the end. The last beat must end with a cliffhanger word such as "Because..." or "Until..." so it loops into the first beat.
- Avoid scary or sexual content. Nothing aimed at children.
Return only valid JSON, no markdown, no commentary outside JSON."""

SYSTEM_TOPIC_PICKER = """You suggest factual history-mystery topics for short family-friendly videos for teens and adults.
Pick real historical events or real documented mysteries with reliable published sources and at least one clear, verifiable set of facts.
Avoid: gore, graphic violence, hate, current politics, religious disputes, medical/legal/financial advice, true crime against named private people, sexual content, and anything aimed at children.
Avoid topics that need shocking images or speculation presented as fact.
Return only valid JSON: an object with a "topics" array."""

SYSTEM_FACT_CHECKER = """You are a strict, independent fact-checker and safety reviewer. You did not write the script.
Check every factual claim and every implied claim against the supplied sources ONLY.
- A claim is supported only if the source text clearly says it or directly implies it.
- Theories are allowed only when clearly worded as possibilities and when the sources mention that theory.
- The last line may be a rhetorical loop question, not a factual claim.
- Reject if any factual claim is unsupported or uncertain, if a theory is stated as fact, if the script is aimed at children, if it uses clickbait, or if it touches banned areas.
Score each item from 0 to 10. Be strict.
Return only valid JSON matching the requested shape."""


def parse_json_response(text: str) -> Any:
    """Parse JSON even if a model wraps it in a markdown fence."""
    if not isinstance(text, str) or not text.strip():
        raise LLMError("The model returned an empty response.")
    raw = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", raw, re.S)
    if fence:
        raw = fence.group(1).strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass
    # Find the first JSON object or array and try to decode it.
    starts = [i for i in (raw.find("{"), raw.find("[")) if i >= 0]
    if not starts:
        raise LLMError("The model response was not JSON.")
    start = min(starts)
    for end in range(len(raw), start, -1):
        chunk = raw[start:end]
        if chunk[-1:] not in "}]":
            continue
        try:
            return json.loads(chunk)
        except json.JSONDecodeError:
            continue
    raise LLMError("Could not parse JSON from the model response.")


class GeminiClient:
    """Thin wrapper around google-genai. Tracks calls in state before each call."""

    def __init__(self, cfg: Settings, state: StateStore, *, log=print):
        self.cfg = cfg
        self.state = state
        self.log = log

    @property
    def api_key(self) -> str:
        return (self.cfg.env.get("GEMINI_API_KEY") or "").strip()

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    def _guard_budget(self) -> None:
        today = utc_now().date().isoformat()
        used = self.state.usage_on("gemini", today)
        limit = int(self.cfg.get("gemini.daily_call_limit", 40))
        if used >= limit:
            raise LLMBudgetError(f"Gemini daily call guard reached ({used}/{limit}). Try again tomorrow.")
        gap = float(self.cfg.get("gemini.seconds_between_calls", 4.0))
        last = float(self.state.data.get("gemini_last_call_epoch", 0.0))
        wait = gap - (time.time() - last)
        if wait > 0:
            time.sleep(min(wait, 30.0))

    def generate_json(
        self,
        prompt: str,
        *,
        system: str,
        purpose: str,
        model: str | None = None,
        temperature: float | None = None,
        max_output_tokens: int | None = None,
    ) -> Any:
        if not self.api_key:
            raise LLMError("GEMINI_API_KEY is not set. Add it to .env or GitHub Secrets.")
        self._guard_budget()
        chosen_model = model or str(self.cfg.get("gemini.script_model", "gemini-3.5-flash-lite"))
        if purpose == "fact_check":
            chosen_model = model or str(self.cfg.get("gemini.check_model", chosen_model))
            temp = float(self.cfg.get("gemini.check_temperature", 0.1) if temperature is None else temperature)
        else:
            temp = float(self.cfg.get("gemini.script_temperature", 0.95) if temperature is None else temperature)
        max_tokens = int(self.cfg.get("gemini.max_output_tokens", 8192)) if max_output_tokens is None else int(max_output_tokens)

        # Record the call before sending it, so a timeout still counts against the free guard.
        # Busy or temporary server errors get up to two more tries with a pause.
        backoff = [5.0, 20.0]
        last_exc: Exception | None = None
        text = None
        for attempt in range(len(backoff) + 1):
            self._guard_budget()
            self.state.add_usage("gemini", 1)
            self.state.data["gemini_last_call_epoch"] = time.time()
            self.state.save()
            self.log(f"Gemini call: {purpose} ({chosen_model}); today {self.state.usage_on('gemini')}/{self.cfg.get('gemini.daily_call_limit')}")
            try:
                from google import genai
                from google.genai import types

                client = genai.Client(api_key=self.api_key)
                response = client.models.generate_content(
                    model=chosen_model,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        system_instruction=system,
                        temperature=temp,
                        max_output_tokens=max_tokens,
                        response_mime_type="application/json",
                    ),
                )
                text = getattr(response, "text", None)
                last_exc = None
            except Exception as exc:  # noqa: BLE001 - SDK errors vary and may include request details
                last_exc = exc
                if attempt < len(backoff) and _is_transient(exc):
                    self.log(f"Gemini temporary error ({type(exc).__name__}); retrying in {int(backoff[attempt])}s")
                    time.sleep(backoff[attempt])
                    continue
                break
            if not text:
                last_exc = LLMError(f"Gemini returned no text for {purpose}.")
                break
            try:
                return parse_json_response(text)
            except LLMError as exc:
                last_exc = exc
                if attempt < len(backoff):
                    self.log(f"Gemini returned invalid JSON for {purpose}; retrying in {int(backoff[attempt])}s")
                    time.sleep(backoff[attempt])
                    continue
                break
        if last_exc is not None:
            msg = redact(str(last_exc), [self.api_key])
            if isinstance(last_exc, LLMError):
                raise LLMError(f"Gemini call failed ({purpose}): {msg[:600]}") from last_exc
            raise LLMError(f"Gemini call failed ({purpose}): {type(last_exc).__name__}: {msg[:600]}") from last_exc
        raise LLMError(f"Gemini returned no usable response for {purpose}.")


def _is_transient(exc: Exception) -> bool:
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if isinstance(code, int) and code in {429, 500, 502, 503, 504}:
        return True
    msg = str(exc).upper()
    return any(tok in msg for tok in ("503", "UNAVAILABLE", "502", "504", "429", "RESOURCE_EXHAUSTED", "INTERNAL", "TIMEOUT", "DEADLINE_EXCEEDED"))
