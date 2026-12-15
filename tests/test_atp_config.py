"""End-to-end acceptance for OBS listeners configured at startup (obs-api.md §6.1).

Only the real boundaries are exercised: the environment-configured app binds
a listener used by a production-protocol OBS test client, invalid
configuration fails startup, and the real CLI run command rejects bad input.
The startup config is flat: train fields at the top level, listener in
``obs_host`` as a ``host:port`` string.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest

from a_train import __main__ as cli
from a_train.config import TRAIN_CONFIG_ENV, ConfigError, startup_config_from_data
from a_train.domain.train import TrainConfig
from tests.support.app import running_app
from tests.support.atp_server import TestAtpServer

T1 = TrainConfig(
    train_id="TRAIN001",
    cab_ids=(1, 2),
    initial_active_cab=1,
    max_traction_accel=1.0,
    max_decel=2.0,
    initial_position=0.0,
)

TRAIN_CONFIG = "docs/train.json"


def test_run_command_reports_invalid_atp_config_without_starting(
    monkeypatch, capsys, tmp_path
) -> None:
    def boom(*args, **kwargs):
        raise AssertionError("uvicorn must not start on invalid config")

    monkeypatch.setattr("uvicorn.run", boom)
    monkeypatch.delenv(TRAIN_CONFIG_ENV, raising=False)
    config = json.loads(Path(TRAIN_CONFIG).read_text("utf-8"))
    config["obs_host"] = "127.0.0.1"  # missing :port
    path = tmp_path / "train.json"
    path.write_text(json.dumps(config), encoding="utf-8")

    code = cli.main([str(path)])
    assert code == 2
    assert "port" in capsys.readouterr().err
    assert TRAIN_CONFIG_ENV not in os.environ


def test_startup_file_carries_server_options(tmp_path) -> None:
    base = json.loads(Path(TRAIN_CONFIG).read_text("utf-8"))

    server = startup_config_from_data({**base, "web_host": "0.0.0.0:9000", "log_level": "debug"})[2]
    assert server == {"host": "0.0.0.0", "port": 9000, "reload": False, "log_level": "DEBUG"}

    defaults = startup_config_from_data(base)[2]
    assert defaults == {"host": "127.0.0.1", "port": 8000, "reload": False, "log_level": "INFO"}

    with pytest.raises(ConfigError, match="log_level"):
        startup_config_from_data({**base, "log_level": "verbose"})
    with pytest.raises(ConfigError, match="web_host"):
        startup_config_from_data({**base, "web_host": "99999"})
    with pytest.raises(ConfigError, match="reload"):
        startup_config_from_data({**base, "reload": "yes"})

    # auto_run: absent defaults True, explicit false opts out, non-bool fails.
    bare = {k: v for k, v in base.items() if k != "auto_run"}
    assert startup_config_from_data(bare)[3] is True
    assert startup_config_from_data({**base, "auto_run": False})[3] is False
    with pytest.raises(ConfigError, match="auto_run"):
        startup_config_from_data({**base, "auto_run": "yes"})


async def test_auto_run_defaults_on_and_off_survives_handoff(monkeypatch) -> None:
    base = {
        "train_id": "AUTO01",
        "cabs": [{"cab_id": 1, "active": True}],
        "physics": {"max_traction_accel": 1.0, "max_decel": 2.0},
    }
    monkeypatch.setenv(TRAIN_CONFIG_ENV, json.dumps(base))
    async with running_app(atp_endpoints=()) as c:
        status = (await c.get("/api/status")).json()
        assert status["simulation_state"] == "RUNNING"
    monkeypatch.setenv(TRAIN_CONFIG_ENV, json.dumps({**base, "auto_run": False}))
    async with running_app(atp_endpoints=()) as c:
        status = (await c.get("/api/status")).json()
        assert status["simulation_state"] == "STOPPED"


async def test_auto_run_starts_running_and_reset_re_enters_running(monkeypatch) -> None:
    config = {
        "train_id": "AUTO01",
        "cabs": [{"cab_id": 1, "active": True}],
        "physics": {"max_traction_accel": 1.0, "max_decel": 2.0},
        "auto_run": True,
    }
    monkeypatch.setenv(TRAIN_CONFIG_ENV, json.dumps(config))
    async with running_app(atp_endpoints=()) as c:
        status = (await c.get("/api/status")).json()
        assert status["simulation_state"] == "RUNNING"
        assert status["time_mode"] == "REALTIME"
        r = await c.post("/api/simulation/reset", json={})
        assert r.status_code == 200
        assert r.json()["simulation_state"] == "RUNNING"


async def test_env_configured_listener_accepts_through_run_wiring(monkeypatch) -> None:
    server = TestAtpServer()
    port = await server.start()
    monkeypatch.setenv(TRAIN_CONFIG_ENV, json.dumps({"obs_host": f"127.0.0.1:{port}"}))
    try:
        async with running_app([T1]) as c:

            async def _poll_ready() -> dict:
                while True:
                    body = (await c.get("/api/atp/status")).json()
                    if body["connections"][0]["active_peers"] == 1:
                        return body
                    await asyncio.sleep(0.02)

            body = await asyncio.wait_for(_poll_ready(), 5.0)
            conn = body["connections"][0]
            assert conn == {
                "host": "127.0.0.1",
                "port": port,
                "state": "READY",
                "ready": True,
                "active_peers": 1,
            }
            # The channel carries content with no handshake exchange.
            first = await server.wait_for_message()
            assert first["type"] == "train_state"
            assert "cab_id" not in first

            # Live session telemetry covers the open peer.
            session = body["sessions"][0]
            assert len(body["sessions"]) == 1
            assert session["host"] == "127.0.0.1"
            assert session["state"] == "READY"
            assert session["sent_count"] >= 1
            assert "train_state" in session["last_outbound"]
    finally:
        await server.stop()


async def test_invalid_env_config_fails_startup(monkeypatch) -> None:
    monkeypatch.setenv(TRAIN_CONFIG_ENV, "{not json")
    with pytest.raises(ConfigError):
        async with running_app([T1]):
            pass


async def test_no_endpoints_configured_exposes_empty_status(app_client) -> None:
    body = (await app_client.get("/api/atp/status")).json()
    assert body == {"connections": [], "sessions": []}
