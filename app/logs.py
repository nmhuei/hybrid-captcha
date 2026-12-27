"""Console logs: one clear line per event, with time and client address."""

from __future__ import annotations

import logging
import re
import sys
from contextvars import ContextVar

# Address of the client whose request is being handled; empty outside a request.
client_address: ContextVar[str] = ContextVar("client_address", default="")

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
        elif event == "tampered_cookie":
            body = f"[session] rejected cookie {kv.get('cookie', '-')} (bad signature), new session issued"
        elif event == "auth_denied":
            body = f"[auth] not signed in: {kv.get('path', '-')}"
        elif event == "admin_context_mismatch":
            body = "[admin] session dropped: used from another browser"
        elif event == "origin_denied":
            body = f"[origin] blocked {kv.get('method', '-')} {kv.get('path', '-')} from {kv.get('origin', '-')}"
        elif event == "invalid_request":
            body = f"[request] rejected {kv.get('method', '-')} {kv.get('path', '-')} fields={kv.get('fields', '-')}"
        elif event == "logout":
            body = "[auth] logout"
        elif event == "app":
            body = f"[app] {raw}"
        else:
            body = raw
        if event == "init_error" and " detail=" in raw:
            body += f": {raw.split(' detail=', 1)[1]}"
        address = client_address.get()
        if address:
            body += f" ip={address}"
        if record.exc_info:
            body += "\n" + self.formatException(record.exc_info)

        lvl = record.levelname
        pad = " " * max(1, 9 - len(lvl))
        if self.use_color:
            color = _LEVEL_COLORS.get(lvl, "")
            prefix = f"{color}{lvl}{_RESET}:{pad}"
        else:
            prefix = f"{lvl}:{pad}"
        return f"{prefix}{ts} {body}"


class AccessFormatter(logging.Formatter):
    """Format Uvicorn access records in the same style: time, address, request, status."""

    def __init__(self, *, use_color: bool = False) -> None:
        super().__init__(datefmt="%H:%M:%S")
        self.use_color = use_color

    def format(self, record: logging.LogRecord) -> str:
        if not isinstance(record.args, tuple) or len(record.args) != 5:
            return super().format(record)
        address, method, path, _version, status = record.args
        level = "ERROR" if int(status) >= 500 else "WARNING" if int(status) >= 400 else "INFO"
        label = f"{_LEVEL_COLORS[level]}{level}{_RESET}" if self.use_color else level
        host = str(address).rsplit(":", 1)[0]
        prefix = f"{label}:{' ' * (9 - len(level))}{self.formatTime(record, self.datefmt)}"
        return f"{prefix} [http] {method} {path} {status} ip={host}"


# These requests already have a line of their own that says what happened.
_EVENT_PATHS = re.compile(r"^/(captcha/(init|verify)|submit|logout|admin/(session|config))$")


class QuietAccessFilter(logging.Filter):
    """Hide successful static files, preflights, and requests that an event line already reports."""

    def filter(self, record: logging.LogRecord) -> bool:
        if not isinstance(record.args, tuple) or len(record.args) != 5:
            return True
        _address, method, full_path, _version, status = record.args
        path = str(full_path).split("?", 1)[0]
        code = int(status)
        if code < 400 and (method == "OPTIONS" or path == "/favicon.ico" or path.startswith("/static/")):
            return False
        if _EVENT_PATHS.match(path) and method not in ("GET", "OPTIONS") and code in (200, 401, 422, 429):
            return False
        return True


def setup_server_logs() -> None:
    """Give Uvicorn's own lines the same clock and style; safe to call more than once."""
    is_tty = bool(getattr(sys.stderr, "isatty", lambda: False)())
    access = logging.getLogger("uvicorn.access")
    for handler in access.handlers:
        # Only the handler Uvicorn created; a host program may have attached its own.
        if not type(handler.formatter).__module__.startswith(("uvicorn", __name__)):
            continue
        handler.setFormatter(AccessFormatter(use_color=is_tty))
        if not any(isinstance(f, QuietAccessFilter) for f in handler.filters):
            handler.addFilter(QuietAccessFilter())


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
