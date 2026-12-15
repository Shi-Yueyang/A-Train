"""Command-line entry point: ``a-train [train.json]``.

There are no CLI options: the single optional positional argument is the
startup configuration JSON file, which also carries the server options
(``web_host``, ``reload``, ``log_level``) alongside the train, the
``obs_host`` OBS listener, and the ``auto_run`` startup-run flag (default
true: the simulation is RUNNING/REALTIME from launch; set it to false to
boot stopped). When it is omitted, the
current directory is searched: ``train.json`` first, else the alphabetically
first ``train.*.json``; the first hit is used. The app starts the simulator
HTTP/WebSocket server headlessly; the web UI is an optional client.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="a-train",
        description=(
            "Deterministic, headless train simulator. All startup options live "
            "in the train JSON file; without an argument, 'train.json' or the "
            "first 'train.*.json' in the current directory is auto-selected."
        ),
    )
    parser.add_argument(
        "config",
        metavar="TRAIN_JSON",
        nargs="?",
        default=None,
        help=(
            "JSON file defining the train (train_id, cabs, physics, equipment), "
            "the optional 'obs_host' OBS listener(s), the 'auto_run' startup "
            "flag (default true — runs immediately unless set false), and the "
            "server options 'web_host', 'reload', and 'log_level'. "
            "Omit to auto-discover 'train.json', then the alphabetically first "
            "'train.*.json', in the current directory."
        ),
    )
    return parser


def find_default_config(root: Path | None = None) -> str | None:
    """Auto-discover the startup config: ``train.json``, else the first
    ``train.*.json`` by name; ``None`` when neither exists."""

    base = Path.cwd() if root is None else root
    exact = base / "train.json"
    if exact.is_file():
        return str(exact)
    candidates = sorted(p for p in base.glob("train.*.json") if p.is_file())
    return str(candidates[0]) if candidates else None


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    config = args.config if args.config is not None else find_default_config()
    if config is None:
        print(
            "error: no TRAIN_JSON given and none found: expected 'train.json' "
            "or 'train.*.json' in the current directory",
            file=sys.stderr,
        )
        return 2
    return _run_server(config)


def _run_server(train_config: str) -> int:
    import uvicorn

    from .config import (
        TRAIN_CONFIG_ENV,
        ConfigError,
        encode_config,
        load_config_file,
    )

    try:
        configured_train, obs_endpoints, server, auto_run = load_config_file(train_config)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    # uvicorn configures only its own loggers; give a_train records a matching
    # root handler.
    logging.basicConfig(
        level=getattr(logging, server["log_level"]), format="%(levelname)s:\t%(message)s"
    )

    os.environ[TRAIN_CONFIG_ENV] = encode_config(configured_train, obs_endpoints, auto_run)

    if getattr(sys, "frozen", False):
        # Frozen executables cannot resolve the ``module:attr`` factory string;
        # build the app object directly and skip reload (no source tree).
        from .bootstrap import create_app

        uvicorn.run(create_app(), host=server["host"], port=server["port"])
        return 0

    uvicorn.run(
        "a_train.bootstrap:create_app",
        factory=True,
        host=server["host"],
        port=server["port"],
        reload=server["reload"],
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
