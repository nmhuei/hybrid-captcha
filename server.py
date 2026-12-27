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
    parser.add_argument("--access-log", action="store_true", help="Show raw Uvicorn HTTP/OPTIONS access logs")
    args = parser.parse_args()
    print(f"Hybrid CAPTCHA Server  http://{args.host}:{args.port}  (docs: /docs)")
    uvicorn.run(
        "app.main:app",
        host=args.host,
        port=args.port,
        access_log=args.access_log,
        log_level="info" if args.access_log else "warning",
    )


if __name__ == "__main__":
    main()
