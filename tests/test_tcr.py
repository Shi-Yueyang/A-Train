"""TCR (track circuit reader) equipment through the public API.

Covers per-cab installation from generated keys, closed-choice validation on
both coding fields, the meaningful empty carrier, reset to configured
initials, and OBS-family membership (§3.5, §3.6, obs-api.md §3.1).
"""

from __future__ import annotations

import pytest

from a_train.domain.equipment import OBS_TYPES, ObsEquipment, Tcr
from a_train.domain.train import EquipmentConfig, Train, TrainConfig
from tests.support.app import running_app

T_TCR = TrainConfig(
    train_id="TRAIN001",
    cab_ids=(1, 2),
    initial_active_cab=1,
    max_traction_accel=1.0,
    max_decel=2.0,
    equipment_configs=(
        EquipmentConfig("tcr", "tcr_1", {"cab_id": 1}),
        EquipmentConfig(
            "tcr",
            "tcr_2",
            {"cab_id": 2, "initial_low_frequency": "LU", "initial_carry_frequency": "1701.4"},
        ),
    ),
)


async def _train(c) -> dict:
    return (await c.get("/api/trains/TRAIN001")).json()


def _tcr(snap: dict, key: str = "tcr_1") -> dict:
    return next(e["state"] for e in snap["equipment"] if e["key"] == key)


async def _set(c, key: str, **params) -> tuple[int, dict]:
    r = await c.post(f"/api/trains/TRAIN001/equipment/{key}/control", json={"params": params})
    return r.status_code, r.json()


def test_tcr_is_an_obs_family_member() -> None:
    # Joining the family by inheritance is all it took: the OBS wire
    # publishes it with no adapter type-list edit (architectural.md §3.5).
    assert issubclass(Tcr, ObsEquipment)
    assert "tcr" in OBS_TYPES


def test_invalid_initial_coding_fails_construction() -> None:
    config = TrainConfig(
        train_id="BAD001",
        cab_ids=(1,),
        initial_active_cab=1,
        max_traction_accel=1.0,
        max_decel=2.0,
        equipment_configs=(
            EquipmentConfig("tcr", "tcr_1", {"cab_id": 1, "initial_low_frequency": "XX"}),
        ),
    )
    with pytest.raises(ValueError, match="low_frequency must be one of"):
        Train(config)


async def test_tcr_coding_set_and_read_through_the_api() -> None:
    async with running_app([T_TCR]) as c:
        status, snap = await _set(c, "tcr_1", low_frequency="U2S", carry_frequency="2601.4")
        assert status == 200
        assert _tcr(snap) == {"cab_id": 1, "low_frequency": "U2S", "carry_frequency": "2601.4"}

        # Sparse update: an omitted field keeps its value.
        status, snap = await _set(c, "tcr_1", carry_frequency="")
        assert status == 200
        assert _tcr(snap)["carry_frequency"] == ""  # the meaningful no-carrier level
        assert _tcr(snap)["low_frequency"] == "U2S"

        # The second cab's configured initials are independent.
        tcr2 = _tcr(await _train(c), "tcr_2")
        assert tcr2["low_frequency"] == "LU" and tcr2["carry_frequency"] == "1701.4"


async def test_tcr_choice_validation_is_all_or_nothing() -> None:
    async with running_app([T_TCR]) as c:
        status, body = await _set(c, "tcr_1", low_frequency="XX")
        assert status == 400
        assert "low_frequency must be one of" in body["detail"]

        status, body = await _set(c, "tcr_1", carry_frequency="551")
        assert status == 400
        assert "carry_frequency must be one of" in body["detail"]

        # One invalid field leaves the other unapplied.
        status, _ = await _set(c, "tcr_1", low_frequency="H", carry_frequency="9999")
        assert status == 400
        state = _tcr(await _train(c))
        assert state["low_frequency"] is None and state["carry_frequency"] is None

        status, body = await _set(c, "tcr_1")
        assert status == 400
        assert "requires at least one control field" in body["detail"]


async def test_tcr_schema_and_reset_round_trip() -> None:
    async with running_app([T_TCR]) as c:
        r = await c.get("/api/trains/TRAIN001/equipment/tcr_1/control-schema")
        assert r.status_code == 200
        assert {f["name"] for f in r.json()["fields"]} == {"low_frequency", "carry_frequency"}

        await _set(c, "tcr_2", low_frequency="HB", carry_frequency="25A")
        r = await c.post("/api/trains/TRAIN001/equipment/tcr_2/reset", json={})
        assert r.status_code == 200
        assert _tcr(r.json(), "tcr_2") == {
            "cab_id": 2,
            "low_frequency": "LU",
            "carry_frequency": "1701.4",
        }
