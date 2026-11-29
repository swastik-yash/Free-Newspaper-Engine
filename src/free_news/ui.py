"""CLI launcher for the free-news Streamlit workbench (`uv run free-news-ui`)."""

from __future__ import annotations

import argparse
from pathlib import Path


def build_ui_arg_parser() -> argparse.ArgumentParser:
    """Create argument parser for launching the Streamlit UI."""
    parser = argparse.ArgumentParser(
        prog="free-news-ui",
        description="Launch the Streamlit web workbench for free-news.",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Server bind address (default: 127.0.0.1).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8501,
        help="Streamlit server port (default: 8501).",
    )
    parser.add_argument(
        "--headless",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="Run Streamlit without opening a browser tab (default: --no-headless).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Launch Streamlit against ui_app.py."""
    from streamlit.web import cli as st_cli

    args = build_ui_arg_parser().parse_args(argv)
    app_path = Path(__file__).with_name("ui_app.py")
    st_args = [
        str(app_path),
        "--server.address",
        args.host,
        "--server.port",
        str(args.port),
        "--server.headless",
        "true" if args.headless else "false",
    ]
    st_cli.main_run(st_args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
