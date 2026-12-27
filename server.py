"""Standalone Backend API server entrypoint for Hybrid CAPTCHA."""

from __future__ import annotations

import argparse
import sqlite3
import sys

import uvicorn

from app.config import load_settings


def main() -> None:
    try:
        settings = load_settings()
    except (OSError, ValueError, KeyError) as exc:
        sys.exit(f"Cannot start the server: {exc}")
    parser = argparse.ArgumentParser(description="Start the Hybrid CAPTCHA backend API server.")
    parser.add_argument("--host", default=settings.server.host, help="Bind host (default from config.toml)")
    parser.add_argument("--port", type=int, default=settings.server.port, help="Bind port (default from config.toml)")
    args = parser.parse_args()
    try:
        from app.main import app
    except (sqlite3.Error, OSError) as exc:
        sys.exit(f"Cannot start the server: database {settings.db_path}: {exc}")
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
