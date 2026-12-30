"""Alerts by email only for breakage, token problems and policy errors.

If SMTP is not configured, the caller exits with a failure code so GitHub
Actions sends its own failed-workflow email. No alert is sent for routine runs.
"""

from __future__ import annotations

import smtplib
from email.message import EmailMessage
from typing import Any

from .config import Settings
from .state import StateStore


def smtp_configured(cfg: Settings) -> bool:
    env = cfg.env
    return bool((env.get("ALERT_EMAIL_TO") or "").strip() and (env.get("SMTP_USERNAME") or "").strip() and (env.get("SMTP_PASSWORD") or "").strip())


def send_alert(cfg: Settings, state: StateStore, kind: str, subject: str, message: str, *, log=print) -> bool:
    """Record and try to email an alert. Returns True only when SMTP delivery worked."""
    state.record_alert(kind, message)
    env = cfg.env
    to = (env.get("ALERT_EMAIL_TO") or "").strip()
    user = (env.get("SMTP_USERNAME") or "").strip()
    password = (env.get("SMTP_PASSWORD") or "").strip()
    host = (env.get("SMTP_HOST") or str(cfg.get("alerts.smtp_host", "smtp.gmail.com"))).strip()
    port = int(env.get("SMTP_PORT") or cfg.get("alerts.smtp_port", 587))
    sender = (env.get("SMTP_FROM") or str(cfg.get("alerts.smtp_from", "")) or user).strip()
    if not (to and user and password):
        log(f"ALERT [{kind}] {subject}: {message}")
        log("Email is not configured (ALERT_EMAIL_TO/SMTP_USERNAME/SMTP_PASSWORD). The failed run is the notification.")
        return False
    msg = EmailMessage()
    msg["Subject"] = f"[Shorts pipeline] {subject}"[:180]
    msg["From"] = sender
    msg["To"] = to
    msg.set_content(message + "\n\n--\nAutomated alert. Routine runs do not send email.\n")
    try:
        with smtplib.SMTP(host, port, timeout=30) as smtp:
            smtp.starttls()
            smtp.login(user, password)
            smtp.send_message(msg)
        log(f"ALERT [{kind}] emailed to {to}: {subject}")
        return True
    except Exception as exc:  # noqa: BLE001
        log(f"ALERT [{kind}] {subject}: {message}")
        log(f"Email delivery failed ({type(exc).__name__}). The failed run is the notification.")
        return False
