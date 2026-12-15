"""End-to-end acceptance: the environment train config reaches the public API."""

from __future__ import annotations

import pytest_asyncio

from a_train.config import TRAIN_CONFIG_ENV, encode_config
from a_train.domain.train import EquipmentConfig, TrainConfig
from tests.support.app import running_app

CUSTOM = TrainConfig(
    train_id="CUSTOM001",
    cab_ids=(10, 20),
    initial_active_cab=10,
    initial_key_cabs=(10,),
    max_traction_accel=2.5,
    max_decel=3.0,
    initial_position=12.5,
    initial_speed=-1.0,
    equipment_configs=(
        EquipmentConfig("door", "left_door", {"side": "left"}),
        EquipmentConfig("btm", "btm_10", {"cab_id": 10}),
        EquipmentConfig(
            "obs_stcs_atp_duo",
            "obs_stcs_atp_duo_10",
            {"cab_id": 10},
        ),
        EquipmentConfig(
            "driving_system",
            "driving_system_10",
            {"cab_id": 10, "initial_direction": "forward"},
        ),
    ),
)


@pytest_asyncio.fixture
async def configured_client(monkeypatch):
    # Boot stopped so the drift-sensitive position/speed assertions stay
    # deterministic despite the auto_run default.
    monkeypatch.setenv(TRAIN_CONFIG_ENV, encode_config(CUSTOM, auto_run=False))
    async with running_app(use_environment_train_config=True) as client:
        yield client


async def test_environment_train_config_reaches_public_snapshot(configured_client) -> None:
    response = await configured_client.get("/api/trains")
    assert response.status_code == 200
    train = response.json()["trains"][0]
    assert train["train_id"] == "CUSTOM001"
    assert train["position"] == 12.5
    cabs = {cab["cab_id"]: cab for cab in train["cabs"]}
    assert cabs[10]["key"] is True
    assert cabs[20]["key"] is False
    assert {entry["key"] for entry in train["equipment"]} == {
        "left_door",
        "btm_10",
        "obs_stcs_atp_duo_10",
        "driving_system_10",
    }
    stcs = next(entry for entry in train["equipment"] if entry["key"] == "obs_stcs_atp_duo_10")
    assert stcs["type"] == "obs_stcs_atp_duo"

    response = await configured_client.post(
        "/api/trains/CUSTOM001/commands", json={"cab_id": 10, "key": False}
    )
    assert response.status_code == 200
    response = await configured_client.post("/api/simulation/reset")
    assert response.status_code == 200
    train = (await configured_client.get("/api/trains/CUSTOM001")).json()
    assert next(cab for cab in train["cabs"] if cab["cab_id"] == 10)["key"] is True
