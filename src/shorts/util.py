"""Small shared helpers. No secrets are ever written to logs."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso_now() -> str:
    return utc_now().replace(microsecond=0).isoformat().replace("+00:00", "Z")


def utc_date() -> str:
    return utc_now().date().isoformat()


def slugify(text: str, max_len: int = 60) -> str:
    text = text.lower().strip()
    text = re.sub(r"[^a-z0-9]+", "-", text)
    text = re.sub(r"-{2,}", "-", text).strip("-")
    return (text or "video")[:max_len].rstrip("-")


def normalize_word(word: str) -> str:
    return re.sub(r"[^a-z0-9]", "", word.lower())


def normalize_topic(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


def atomic_write_text(path: Path, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def atomic_write_json(path: Path, data: Any) -> None:
    atomic_write_text(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def read_json(path: Path, default: Any = None) -> Any:
    path = Path(path)
    if not path.exists():
        return default
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def redact(text: str, secrets: Iterable[str]) -> str:
    """Remove secret values from text before logging or storing errors."""
    out = str(text)
    for secret in secrets:
        if secret and len(secret) >= 6:
            out = out.replace(secret, "[REDACTED]")
    # Common token shapes, even when we do not know the exact value.
    out = re.sub(r"(?i)(access_token|refresh_token|api_key|key|secret|password)=([^&\s\"']+)", r"\1=[REDACTED]", out)
    out = re.sub(r"(?i)Bearer\s+[A-Za-z0-9._~+/=-]{8,}", "Bearer [REDACTED]", out)
    return out


def run_command(
    args: list[str],
    *,
    cwd: Path | str | None = None,
    input_bytes: bytes | None = None,
    env: dict[str, str] | None = None,
    timeout: int | None = None,
) -> subprocess.CompletedProcess:
    proc_env = os.environ.copy()
    if env:
        proc_env.update(env)
    result = subprocess.run(
        args,
        cwd=str(cwd) if cwd else None,
        input=input_bytes,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=proc_env,
        timeout=timeout,
        check=False,
    )
    if result.returncode != 0:
        err = result.stderr.decode("utf-8", "replace")[-2000:]
        raise RuntimeError(f"Command failed ({result.returncode}): {args[0]} {args[1] if len(args) > 1 else ''}: {err}")
    return result


def has_staged_changes(cwd: Path | str) -> bool:
    """True when git has staged changes. (git diff --quiet exits 1 when there are changes.)"""
    result = subprocess.run(
        ["git", "diff", "--cached", "--quiet"],
        cwd=str(cwd),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    return result.returncode != 0


def env_bool(name: str, default: bool = False) -> bool:
    val = os.environ.get(name)
    if val is None or val == "":
        return default
    return val.strip().lower() in {"1", "true", "yes", "on"}
