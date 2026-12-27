"""FastAPI routers package and structured server logger configuration."""

from __future__ import annotations

import logging


def get_app_logger() -> logging.Logger:
    """Return the 'hybrid_captcha' logger configured for Uvicorn console visibility."""
    log = logging.getLogger("hybrid_captcha")
    log.setLevel(logging.INFO)
    if not log.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s")
        )
        log.addHandler(handler)
    return log


get_app_logger()
