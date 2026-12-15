"""Command-line entry point: ``a-train train.json``.

There are no CLI options: the single positional argument is the startup
configuration JSON file, which also carries the server options (``web_host``,
``reload``, ``log_level``) alongside the train and the ``obs_host`` OBS
listener. The app starts the simulator HTTP/WebSocket server headlessly; the
web UI is an optional client.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="a-train",
        description=(
            "Deterministic, headless train simulator. All startup options live "
            "in the positional train JSON file."
        ),
    )
    parser.add_argument(
        "config",
        metavar="TRAIN_JSON",
        help=(
            "JSON file defining the train (train_id, cabs, physics, equipment), "
            "the optional 'obs_host' OBS listener(s), the 'auto_run' startup "
            "flag, and the server options 'web_host', 'reload', and 'log_level'."
        ),
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    return _run_server(args.config)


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
