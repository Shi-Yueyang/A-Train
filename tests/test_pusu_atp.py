"""Pusu ATP panel through the public REST boundary.

Command-bit ingestion, follow-derived brake feedbacks (live, blockable,
freeze-on-block), driving-handle mirrors, validation, and reset, all observed
through the public API (§6.1). The wire shape (packed ``digital_out`` only) is
documented in obs-api.md §3.1/§4.2; the TCP transport itself is exercised by
the ATP integration suite.
"""

from __future__ import annotations

from a_train.domain.equipment import OBS_TYPES, ObsEquipment, PusuAtp
from a_train.domain.train import EquipmentConfig, TrainConfig
from tests.support.app import running_app

T = TrainConfig(
    train_id="TRAIN001",
    cab_ids=(1,),
    initial_active_cab=1,
    max_traction_accel=1.0,
    max_decel=2.0,
    initial_position=0.0,
    equipment_configs=(
        EquipmentConfig("driving_system", "driving_system_1", {"cab_id": 1}),
        EquipmentConfig("pusu_atp", "pusu_atp_1", {"cab_id": 1}),
    ),
)

PUSU = "pusu_atp_1"


async def _manual_start(c) -> None:
    await c.post("/api/simulation/time-mode", json={"mode": "MANUAL"})
    await c.post("/api/simulation/start")


async def _train(c) -> dict:
    return (await c.get("/api/trains/TRAIN001")).json()


async def _equipment(c, key: str = PUSU, **params) -> tuple[int, dict]:
    r = await c.post(f"/api/trains/TRAIN001/equipment/{key}/control", json={"params": params})
    return r.status_code, r.json()


def _state(snap: dict, key: str = PUSU) -> dict:
    return next(e for e in snap["equipment"] if e["key"] == key)["state"]


def _in_bits(snap: dict) -> dict[str, dict]:
    return {s["name"]: s for s in _state(snap)["train_in_states"]}


def _out_bits(snap: dict) -> dict[str, dict]:
    return {s["name"]: s for s in _state(snap)["train_out_states"]}


def test_pusu_atp_is_an_obs_family_panel() -> None:
    assert "pusu_atp" in OBS_TYPES
    assert issubclass(PusuAtp, ObsEquipment)


async def test_command_bits_assert_inputs_and_feedbacks_follow() -> None:
    async with running_app([T]) as c:
        await _manual_start(c)

        status, snap = await _equipment(c, command="11000000")
        assert status == 200
        bits = _in_bits(snap)
        assert bits["emergency_brake"]["value"] is True
        assert bits["service_brake"]["value"] is True
        out = _out_bits(snap)
        assert out["emergency_brake_feedback"]["value"] is True
        assert out["service_brake_feedback"]["value"] is True
        assert out["emergency_brake_feedback"]["blockable"] is True
        assert out["emergency_brake_feedback"]["blocked"] is False
        # Packed output: mutual (handle zero position, mirrored) plus the two
        # trailing feedback rows high.
        assert _state(snap)["train_out_signal"] == "1000011"
        assert _state(snap)["last_command"] == "11000000"

        # Clearing the inputs flows through the follow rows on the next read.
        status, snap = await _equipment(c, command="00000000")
        assert status == 200
        assert _out_bits(snap)["emergency_brake_feedback"]["value"] is False
        assert _out_bits(snap)["service_brake_feedback"]["value"] is False
        assert _state(snap)["train_out_signal"] == "1000000"


async def test_block_freezes_feedback_and_unblock_resumes() -> None:
    async with running_app([T]) as c:
        await _manual_start(c)

        await _equipment(c, command="11000000")
        status, snap = await _equipment(c, block=["emergency_brake_feedback"])
        assert status == 200
        frozen = _out_bits(snap)["emergency_brake_feedback"]
        assert frozen["value"] is True and frozen["blocked"] is True

        status, snap = await _equipment(c, command="00000000")
        assert status == 200
        bits = _out_bits(snap)
        assert bits["emergency_brake_feedback"]["value"] is True  # frozen
        assert bits["service_brake_feedback"]["value"] is False  # still following

        status, snap = await _equipment(c, unblock=["emergency_brake_feedback"])
        assert status == 200
        assert _out_bits(snap)["emergency_brake_feedback"]["value"] is False


async def test_manual_signal_maps_validate_against_the_table() -> None:
    async with running_app([T]) as c:
        await _manual_start(c)

        # Unknown names are rejected per the panel vocabulary.
        status, body = await _equipment(c, train_in_signals={"nope": True})
        assert status == 400
        assert "unknown pusu_atp signal" in body["detail"]

        # Unblocked derived rows refuse manual assertion.
        status, body = await _equipment(c, train_out_signals={"service_brake_feedback": True})
        assert status == 400
        assert "must be blocked before manual update" in body["detail"]

        # Plain rows assert directly; a block in the same request unlocks the
        # derived row for its manual update.
        status, snap = await _equipment(
            c,
            train_out_signals={"direction_handle_mutual": True},
        )
        assert status == 200
        assert _out_bits(snap)["direction_handle_mutual"]["value"] is True

        status, snap = await _equipment(
            c,
            block=["service_brake_feedback"],
            train_out_signals={"service_brake_feedback": True},
        )
        assert status == 200
        row = _out_bits(snap)["service_brake_feedback"]
        assert row["value"] is True and row["blocked"] is True


async def test_handle_facts_mirror_onto_the_panel_rows() -> None:
    async with running_app([T]) as c:
        await _manual_start(c)

        status, snap = await _equipment(
            c, "driving_system_1", mode="traction", direction="forward", acceleration=1.0
        )
        assert status == 200
        bits = _out_bits(snap)
        assert bits["traction_handle_traction"]["value"] is True
        assert bits["direction_handle_forward"]["value"] is True
        assert bits["traction_handle_brake"]["value"] is False
        assert bits["direction_handle_backward"]["value"] is False
        assert bits["direction_handle_mutual"]["value"] is False
        # Mirror rows are plain asserts, not follow derivations.
        assert bits["traction_handle_traction"]["blockable"] is False

        status, snap = await _equipment(
            c, "driving_system_1", mode="brake", direction="backward", acceleration=0.0
        )
        assert status == 200
        bits = _out_bits(snap)
        assert bits["traction_handle_brake"]["value"] is True
        assert bits["direction_handle_backward"]["value"] is True
        assert bits["traction_handle_traction"]["value"] is False
        assert bits["direction_handle_mutual"]["value"] is False

        # The zero position is the mutual-use state.
        status, snap = await _equipment(
            c, "driving_system_1", mode="off", direction="off", acceleration=0.0
        )
        assert status == 200
        bits = _out_bits(snap)
        assert bits["direction_handle_mutual"]["value"] is True
        assert bits["direction_handle_forward"]["value"] is False
        assert bits["direction_handle_backward"]["value"] is False


async def test_reset_clears_panel_state() -> None:
    async with running_app([T]) as c:
        await _manual_start(c)

        await _equipment(c, command="11111111")
        await _equipment(c, block=["emergency_brake_feedback"])
        assert _in_bits(await _train(c))["neutral_section_pass"]["value"] is True

        r = await c.post("/api/simulation/reset")
        assert r.status_code == 200
        state = _state(await _train(c))
        assert all(row["value"] is False for row in state["train_in_states"])
        out = {row["name"]: row["value"] for row in state["train_out_states"]}
        # Everything settles; the resting handles re-mirror to mutual.
        assert out["direction_handle_mutual"] is True
        assert not any(v for name, v in out.items() if name != "direction_handle_mutual")
        assert not any(row["blocked"] for row in state["train_out_states"])
        assert state["last_command"] is None
