"""Standalone Backend API server entrypoint for Hybrid CAPTCHA."""

from __future__ import annotations

import argparse

import uvicorn

from app.config import load_settings


def main() -> None:
    settings = load_settings()
    parser = argparse.ArgumentParser(description="Start the Hybrid CAPTCHA backend API server.")
    parser.add_argument("--host", default=settings.server.host, help="Bind host (default from config.toml)")
    parser.add_argument("--port", type=int, default=settings.server.port, help="Bind port (default from config.toml)")
    args = parser.parse_args()
    uvicorn.run("app.main:app", host=args.host, port=args.port)


if __name__ == "__main__":
    main()
