"""FastAPI routers package and compact console logger for Hybrid CAPTCHA."""

from __future__ import annotations

import logging
import sys

_EVENT_BADGES: dict[str, tuple[str, str]] = {
    "init": ("INIT       ", "\x1b[36m"),
    "init_error": ("INIT ERR   ", "\x1b[31m"),
    "rate_limit": ("RATE LIMIT ", "\x1b[33m"),
    "verify": ("VERIFY     ", "\x1b[32m"),
    "submit": ("SUBMIT     ", "\x1b[32m"),
    "admin_login_ok": ("ADMIN IN   ", "\x1b[32m"),
    "admin_login_failed": ("ADMIN FAIL ", "\x1b[33m"),
    "admin_login_locked": ("ADMIN LOCK ", "\x1b[31m"),
    "admin_logout": ("ADMIN OUT  ", "\x1b[36m"),
    "admin_config_updated": ("ADMIN MODE ", "\x1b[35m"),
}
_RESET = "\x1b[0m"
_DIM = "\x1b[90m"


def _parse_kv(message: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for part in message.split():
        if "=" in part:
            k, v = part.split("=", 1)
            fields[k] = v
    return fields


class CompactConsoleFormatter(logging.Formatter):
    """Format key=value router events as compact, single-line aligned terminal rows."""

    def __init__(self, *, use_color: bool = False) -> None:
        super().__init__(datefmt="%H:%M:%S")
        self.use_color = use_color

    def format(self, record: logging.LogRecord) -> str:
        ts = self.formatTime(record, self.datefmt)
        raw = record.getMessage()
        kv = _parse_kv(raw)
        event = kv.get("event", "")

        label, color = _EVENT_BADGES.get(event, (f"{event.upper():<11}"[:11], "\x1b[37m"))
        summary = raw

        if event == "init":
            summary = (
                f"sid={kv.get('session', '-')} ch={kv.get('challenge', '-')} "
                f"{kv.get('preset', '-')} k={kv.get('pow_k', '-')} ({kv.get('total_ms', '0')}ms)"
            )
        elif event == "verify":
            ok = kv.get("verified") == "True"
            label = "VERIFY OK  " if ok else "VERIFY FAIL"
            color = "\x1b[32m" if ok else "\x1b[33m"
            detail = "ok" if ok else kv.get("reason", "failed")
            if not ok and kv.get("attempts_left") not in (None, "None"):
                detail += f" left={kv['attempts_left']}"
            summary = f"sid={kv.get('session', '-')} ch={kv.get('challenge', '-')} {detail}"
        elif event == "submit":
            ok = kv.get("accepted") == "True"
            label = "SUBMIT OK  " if ok else "SUBMIT ERR "
            color = "\x1b[32m" if ok else "\x1b[31m"
            summary = f"sid={kv.get('session', '-')} ({kv.get('total_ms', '0')}ms)"
        elif event == "rate_limit":
            summary = (
                f"sid={kv.get('session', '-')} {kv.get('mode', '-')} "
                f"wait={kv.get('retry_after', '-')}s"
            )
        elif event == "init_error":
            summary = f"sid={kv.get('session', '-')} {kv.get('preset', '-')} {kv.get('reason', 'err')}"
        elif event == "admin_config_updated":
            summary = f"preset={kv.get('preset', '-')}"
        elif event == "admin_login_failed":
            summary = f"attempts={kv.get('attempts', '-')} locked={kv.get('locked', 'false')}"
        elif event == "admin_login_locked":
            summary = f"wait={kv.get('retry_after', '-')}s"
        elif event in ("admin_login_ok", "admin_logout"):
            summary = "ok"

        if self.use_color:
            return f"{_DIM}{ts}{_RESET} {color}{label}{_RESET} {summary}"
        return f"{ts} {label} {summary}"


def get_app_logger() -> logging.Logger:
    """Return the 'hybrid_captcha' logger configured for compact console visibility."""
    log = logging.getLogger("hybrid_captcha")
    log.setLevel(logging.INFO)
    if not log.handlers:
        handler = logging.StreamHandler()
        is_tty = bool(getattr(sys.stderr, "isatty", lambda: False)())
        handler.setFormatter(CompactConsoleFormatter(use_color=is_tty))
        log.addHandler(handler)
    return log


get_app_logger()
