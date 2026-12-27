"""FastAPI routers package and clean single-line console logger matching Uvicorn format."""

from __future__ import annotations

import logging
import sys

_RESET = "\x1b[0m"
_LEVEL_COLORS: dict[str, str] = {
    "INFO": "\x1b[32m",
    "WARNING": "\x1b[33m",
    "ERROR": "\x1b[31m",
}


def _parse_kv(message: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for part in message.split():
        if "=" in part:
            k, v = part.split("=", 1)
            fields[k] = v
    return fields


class CompactConsoleFormatter(logging.Formatter):
    """Format key=value router events in Uvicorn's INFO: style without line wrapping."""

    def __init__(self, *, use_color: bool = False) -> None:
        super().__init__(datefmt="%H:%M:%S")
        self.use_color = use_color

    def format(self, record: logging.LogRecord) -> str:
        ts = self.formatTime(record, self.datefmt)
        raw = record.getMessage()
        kv = _parse_kv(raw)
        event = kv.get("event", "app")

        if event == "init":
            body = (
                f"[init] sid={kv.get('session', '-')} ch={kv.get('challenge', '-')} "
                f"{kv.get('preset', '-')} k={kv.get('pow_k', '-')} {kv.get('total_ms', '0')}ms"
            )
        elif event == "verify":
            ok = kv.get("verified") == "True"
            detail = "ok" if ok else kv.get("reason", "fail")
            if not ok and kv.get("attempts_left") not in (None, "None"):
                detail += f" left={kv['attempts_left']}"
            body = f"[verify] sid={kv.get('session', '-')} ch={kv.get('challenge', '-')} {detail}"
        elif event == "submit":
            outcome = "ok" if kv.get("accepted") == "True" else "rejected"
            body = f"[submit] sid={kv.get('session', '-')} {outcome} {kv.get('total_ms', '0')}ms"
        elif event == "rate_limit":
            body = (
                f"[rate_limit] sid={kv.get('session', '-')} {kv.get('mode', '-')} "
                f"wait={kv.get('retry_after', '-')}s"
            )
        elif event == "init_error":
            body = f"[init_error] sid={kv.get('session', '-')} {kv.get('preset', '-')} {kv.get('reason', 'err')}"
        elif event == "admin_config_updated":
            body = f"[admin] mode={kv.get('preset', '-')}"
        elif event == "admin_login_failed":
            body = f"[admin] login_failed attempts={kv.get('attempts', '-')} locked={kv.get('locked', 'false')}"
        elif event == "admin_login_locked":
            body = f"[admin] locked wait={kv.get('retry_after', '-')}s"
        elif event in ("admin_login_ok", "admin_logout"):
            action = "login" if event == "admin_login_ok" else "logout"
            body = f"[admin] {action}"
        else:
            body = raw

        lvl = record.levelname
        pad = " " * max(1, 9 - len(lvl))
        if self.use_color:
            color = _LEVEL_COLORS.get(lvl, "")
            prefix = f"{color}{lvl}{_RESET}:{pad}"
        else:
            prefix = f"{lvl}:{pad}"
        return f"{prefix}{ts} {body}"


def get_app_logger() -> logging.Logger:
    """Return the 'hybrid_captcha' logger formatted cleanly alongside Uvicorn logs."""
    log = logging.getLogger("hybrid_captcha")
    log.setLevel(logging.INFO)
    if not log.handlers:
        handler = logging.StreamHandler()
        is_tty = bool(getattr(sys.stderr, "isatty", lambda: False)())
        handler.setFormatter(CompactConsoleFormatter(use_color=is_tty))
        log.addHandler(handler)
    return log


get_app_logger()
