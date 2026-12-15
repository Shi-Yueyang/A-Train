"""Phase 0 acceptance tests (TODO.md §Phase 0 passing criteria).

* ``python -m a_train --help`` documents the ``run`` command.
* The application starts and stops cleanly.
* ``pytest`` discovers and runs the integration suite.
* The fixture starts the real application and a controllable TCP test ATP
  server without mocking production modules.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from a_train import __main__ as cli
from a_train.config import TRAIN_CONFIG_ENV

VALID_TRAIN = {
    "train_id": "DISC01",
    "cabs": [{"cab_id": 1, "active": True}],
    "physics": {"max_traction_accel": 1.0, "max_decel": 2.0},
}


def test_cli_help_documents_run_command() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "a_train", "--help"],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "TRAIN_JSON" in result.stdout


def test_cli_takes_only_the_positional_config_file() -> None:
    parser = cli._build_parser()

    args = parser.parse_args(["my_train.json"])
    assert args.config == "my_train.json"
    assert parser.parse_args([]).config is None

    # Startup options are config-file fields now, not CLI flags.
    with pytest.raises(SystemExit):
        parser.parse_args(["--host", "0.0.0.0", "my_train.json"])


def test_find_default_config_prefers_exact_then_alphabetical(tmp_path) -> None:
    assert cli.find_default_config(tmp_path) is None
    (tmp_path / "train.zulu.json").write_text("{}", encoding="utf-8")
    (tmp_path / "train.alpha.json").write_text("{}", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("{}", encoding="utf-8")
    assert Path(cli.find_default_config(tmp_path)).name == "train.alpha.json"
    (tmp_path / "train.json").write_text("{}", encoding="utf-8")
    assert Path(cli.find_default_config(tmp_path)).name == "train.json"


def test_main_without_argument_discovers_config(tmp_path, monkeypatch) -> None:
    (tmp_path / "train.disc.json").write_text(json.dumps(VALID_TRAIN), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv(TRAIN_CONFIG_ENV, raising=False)
    captured: dict = {}
    monkeypatch.setattr("uvicorn.run", lambda _app, **kwargs: captured.update(kwargs))
    try:
        assert cli.main([]) == 0
        handoff = json.loads(os.environ[TRAIN_CONFIG_ENV])
    finally:
        os.environ.pop(TRAIN_CONFIG_ENV, None)
    assert handoff["train_id"] == "DISC01"
    assert captured["host"] == "127.0.0.1"


def test_main_without_any_config_reports_error(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.chdir(tmp_path)
    assert cli.main([]) == 2
    assert "'train.json'" in capsys.readouterr().err


async def test_application_starts_and_stops_cleanly(app_client) -> None:
    # The fixture's lifespan has already started the real core and ATP manager.
    # A successful request proves the app responds; clean fixture teardown
    # proves graceful shutdown.
    response = await app_client.get("/api/status")
    assert response.status_code == 200
    body = response.json()
    assert body["simulation_state"] == "STOPPED"
    assert body["simulation_time"] == 0.0


async def test_fixture_starts_real_app_and_atp_server(app_client, atp_server) -> None:
    response = await app_client.get("/api/status")
    assert response.status_code == 200
    assert atp_server.port > 0
