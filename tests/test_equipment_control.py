"""Equipment state through the generic REST endpoint.

Covers immediate application (no fixed step needed), per-type validation,
cab flags as native train state, and error isolation, all observed through
the public API against the real application (§6.1).
"""

from __future__ import annotations

import base64
import time

import pytest

from a_train.domain.train import EquipmentConfig, TrainConfig
from tests.support.app import running_app

T1 = TrainConfig(
    train_id="TRAIN001",
    cab_ids=(1, 2),
    initial_active_cab=1,
    max_traction_accel=1.0,
    max_decel=2.0,
    initial_position=0.0,
)

T_ANALOGUE = TrainConfig(
    train_id="TRAIN001",
    cab_ids=(1,),
    initial_active_cab=1,
    max_traction_accel=1.0,
    max_decel=2.0,
    initial_position=0.0,
    equipment_configs=(
        EquipmentConfig(
            "obs_stcs_atp_duo",
            "obs_stcs_atp_duo_1",
            {"cab_id": 1, "analogue_channels": 2},
        ),
    ),
)


async def _manual_start(c) -> None:
    await c.post("/api/simulation/time-mode", json={"mode": "MANUAL"})
    await c.post("/api/simulation/start")


async def _train(c, tid: str = "TRAIN001") -> dict:
    return (await c.get(f"/api/trains/{tid}")).json()


async def _equipment(c, key: str, **params) -> tuple[int, dict]:
    r = await c.post(f"/api/trains/TRAIN001/equipment/{key}/control", json={"params": params})
    return r.status_code, r.json()


async def _step(c, delta: float) -> None:
    await c.post("/api/simulation/step", json={"delta": delta})


# -- Doors: immediate state change, no effect on dynamics ----------------------


async def test_door_state_applies_immediately_without_affecting_drive() -> None:
    async with running_app([T1]) as c:
        await _manual_start(c)

        status, snap = await _equipment(c, "left_door", command="open")
        assert status == 200
        door = next(e for e in snap["equipment"] if e["key"] == "left_door")
        assert door["state"]["state"] == "open"  # no step required

        await c.post("/api/trains/TRAIN001/commands", json={"cab_id": 1, "drive_demand": 1.0})
        await _step(c, 0.50)
        moving = await _train(c)
        assert moving["position"] > 0.0  # door open: dynamics unaffected


# -- Invalid input: 400 and state unchanged ------------------------------------


async def test_invalid_equipment_commands_are_rejected_without_state_change() -> None:
    async with running_app([T1]) as c:
        await _manual_start(c)

        status, body = await _equipment(c, "left_door", command="explode")
        assert status == 400
        door = next(e for e in (await _train(c))["equipment"] if e["key"] == "left_door")
        assert door["state"]["state"] == "closed"

        status, _ = await _equipment(c, "unknown_device", command="open")
        assert status == 400
        assert all(e["key"] != "unknown_device" for e in (await _train(c))["equipment"])

        r = await c.post(
            "/api/trains/NOPE/equipment/left_door/control", json={"params": {"command": "open"}}
        )
        assert r.status_code == 400


# -- Control contract: params keyed by the published schema (§3.5) -------------


async def test_control_params_reject_unknown_and_empty_fields() -> None:
    async with running_app([T1]) as c:
        await _manual_start(c)

        status, body = await _equipment(c, "left_door", explode="yes")
        assert status == 400
        assert "has no settable field 'explode'" in body["detail"]

        status, body = await _equipment(c, "left_door")
        assert status == 400
        assert "requires at least one control field" in body["detail"]

        door = next(e for e in (await _train(c))["equipment"] if e["key"] == "left_door")
        assert door["state"]["state"] == "closed"


async def test_control_schema_is_published_per_equipment() -> None:
    async with running_app([T1]) as c:
        r = await c.get("/api/trains/TRAIN001/equipment/left_door/control-schema")
        assert r.status_code == 200
        assert r.json() == {
            "fields": [{"name": "command", "type": "str", "required": True, "wire": None}]
        }

        fields = {
            f["name"]: f
            for f in (await c.get("/api/trains/TRAIN001/equipment/btm_1/control-schema")).json()[
                "fields"
            ]
        }
        assert fields["data"] == {
            "name": "data",
            "type": "bytes",
            "required": True,
            "wire": "base64",
        }

        r = await c.get("/api/trains/TRAIN001/equipment/nope/control-schema")
        assert r.status_code == 404
        r = await c.get("/api/trains/NOPE/equipment/left_door/control-schema")
        assert r.status_code == 404


# -- BTM: opaque delivery through the equipment endpoint ------------------------


async def test_btm_delivery_through_equipment_endpoint() -> None:
    payload = bytes([0x01, 0x23, 0xA4, 0xFF, 0x00, 0x81, 0x72])
    async with running_app([T1]) as c:
        await _manual_start(c)

        status, snap = await _equipment(c, "btm_1", data=base64.b64encode(payload).decode("ascii"))
        assert status == 200
        cab1 = next(e["state"] for e in snap["equipment"] if e["key"] == "btm_1")
        assert cab1["received_count"] == 1
        assert base64.b64decode(cab1["payload_b64"]) == payload

        status, _ = await _equipment(c, "btm_9", data="AA==")
        assert status == 400  # cab not configured

        r = await c.post(
            "/api/trains/TRAIN001/equipment/btm_1/control", json={"params": {"data": "!!!"}}
        )
        assert r.status_code == 400  # invalid base64


# -- Door state feeds the stcs_atp train-out feedback through the public API ---


async def test_door_state_reflects_in_stcs_atp_train_out_signal() -> None:
    async with running_app([T1]) as c:
        await _manual_start(c)

        status, snap = await _equipment(c, "left_door", command="open")
        assert status == 200
        atp = next(e for e in snap["equipment"] if e["key"] == "obs_stcs_atp_duo_1")
        assert atp["state"]["train_out_signal"][20] == "1"  # door_state_1
        assert atp["state"]["train_out_signal"][21] == "0"  # door_state_2
        out = {s["name"]: s["value"] for s in atp["state"]["train_out_states"]}
        assert out["door_state_1"] is True and out["door_state_2"] is False

        await _equipment(c, "right_door", command="open")
        await _equipment(c, "left_door", command="close")
        snap = await _train(c)
        atp = next(e for e in snap["equipment"] if e["key"] == "obs_stcs_atp_duo_1")
        assert atp["state"]["train_out_signal"][20] == "0"
        assert atp["state"]["train_out_signal"][21] == "1"

        await c.post("/api/simulation/reset")
        snap = await _train(c)
        atp = next(e for e in snap["equipment"] if e["key"] == "obs_stcs_atp_duo_1")
        assert atp["state"]["train_out_signal"][20:22] == "00"


# -- STCS ATP records the wall-clock time each command was applied ---------------


def _stcs_atp(snap: dict) -> dict:
    return next(e["state"] for e in snap["equipment"] if e["key"] == "obs_stcs_atp_duo_1")


async def test_stcs_atp_command_records_arrival_wall_clock_time() -> None:
    async with running_app([T1]) as c:
        await _manual_start(c)

        before = time.time()
        status, snap = await _equipment(c, "obs_stcs_atp_duo_1", command="100")
        after = time.time()
        assert status == 200
        state = _stcs_atp(snap)
        assert state["last_command"] == "100"
        assert before <= state["last_command_time"] <= after

        # The stamp holds until the next command; it does not drift with
        # simulation time, which is frozen here in MANUAL mode.
        await _step(c, 1.0)
        assert _stcs_atp(await _train(c))["last_command_time"] == pytest.approx(
            state["last_command_time"]
        )

        before = time.time()
        await _equipment(c, "obs_stcs_atp_duo_1", command="010")
        after = time.time()
        restamped = _stcs_atp(await _train(c))["last_command_time"]
        assert before <= restamped <= after

        await c.post("/api/simulation/reset")
        assert _stcs_atp(await _train(c))["last_command_time"] is None


# -- STCS ATP train->ATP (out) signals are assertable through the API ----------


async def test_stcs_atp_train_out_signal_is_settable_through_the_api() -> None:
    async with running_app([T1]) as c:
        await _manual_start(c)

        # Bit 11 = turnback_button: a train-originated signal the simulator
        # never derives, so the assertion sticks.
        status, snap = await _equipment(c, "obs_stcs_atp_duo_1", train_out_signal="0" * 11 + "1")
        assert status == 200
        state = _stcs_atp(snap)
        assert state["train_out_states"][11]["name"] == "turnback_button"
        assert state["train_out_states"][11]["value"] is True
        assert state["train_out_signal"][11] == "1"

        # Bits the simulator derives from real train state reject the
        # override: door_state_1 (bit 20) is re-asserted from the open door.
        await _equipment(c, "left_door", command="open")
        status, snap = await _equipment(c, "obs_stcs_atp_duo_1", train_out_signal="0" * 21)
        assert status == 200
        signal = _stcs_atp(snap)["train_out_signal"]
        assert signal[11] == "0"  # the button was explicitly released
        assert signal[20] == "1"  # authoritative door state wins

        # Shorter strings keep positions beyond the last bit unchanged.
        await _equipment(c, "obs_stcs_atp_duo_1", train_out_signal="0")
        assert _stcs_atp(snap)["train_out_signal"][20] == "1"

        # Validation mirrors the inbound command: non-binary or empty rejected,
        # and at least one control field is required.
        for bad in ("10x", ""):
            status, _ = await _equipment(c, "obs_stcs_atp_duo_1", train_out_signal=bad)
            assert status == 400
        empty_status, error = await _equipment(c, "obs_stcs_atp_duo_1")
        assert empty_status == 400
        assert "at least one control field" in error["detail"]


async def test_stcs_atp_named_signal_updates_patch_train_in_and_train_out() -> None:
    async with running_app([T1]) as c:
        await _manual_start(c)

        status, snap = await _equipment(
            c, "obs_stcs_atp_duo_1", train_in_signals={"turnback_activation": True}
        )
        assert status == 200
        state = _stcs_atp(snap)
        input_bits = {signal["name"]: signal["value"] for signal in state["train_in_states"]}
        assert input_bits["turnback_activation"] is True
        assert input_bits["emergency_brake_1"] is False
        assert state["last_command"] is None
        output_bits = {signal["name"]: signal["value"] for signal in state["train_out_states"]}
        assert output_bits["turnback_activation_feedback"] is False

        status, snap = await _equipment(
            c, "obs_stcs_atp_duo_1", train_out_signals={"turnback_button": True}
        )
        assert status == 200
        state = _stcs_atp(snap)
        assert state["train_out_signal"][11] == "1"
        assert state["train_out_signal"][12] == "0"


async def test_stcs_atp_named_signal_updates_validate_before_mutation() -> None:
    async with running_app([T1]) as c:
        await _manual_start(c)

        status, body = await _equipment(
            c,
            "obs_stcs_atp_duo_1",
            train_out_signals={"turnback_button": True, "unknown_signal": False},
        )
        assert status == 400
        assert "unknown stcs_atp signal" in body["detail"]
        assert _stcs_atp(await _train(c))["train_out_signal"][11] == "0"

        status, body = await _equipment(
            c, "obs_stcs_atp_duo_1", train_out_signals={"turnback_activation_feedback": True}
        )
        assert status == 400
        assert "must be blocked" in body["detail"]

        status, snap = await _equipment(
            c,
            "obs_stcs_atp_duo_1",
            block=["turnback_activation_feedback"],
            train_out_signals={"turnback_activation_feedback": False},
        )
        assert status == 200
        feedback = _out_bits(snap)["turnback_activation_feedback"]
        assert feedback["value"] is False and feedback["blocked"] is True


# -- Cab activation is native train state, no authority ------------------------


async def test_cab_activate_is_native_flag_with_no_control_effect() -> None:
    async with running_app([T1]) as c:
        await _manual_start(c)

        # Cab 1 drives.
        r = await c.post("/api/trains/TRAIN001/commands", json={"cab_id": 1, "drive_demand": 0.5})
        assert r.status_code == 200

        r = await c.post("/api/trains/TRAIN001/commands", json={"cab_id": 2, "active": True})
        assert r.status_code == 200
        flags = {entry["cab_id"]: entry["active"] for entry in r.json()["cabs"]}
        assert flags == {1: True, 2: True}  # flags independent, no transfer

        # The former cab is still accepted; cabs carry no authority.
        r = await c.post("/api/trains/TRAIN001/commands", json={"cab_id": 1, "drive_demand": 0.0})
        assert r.status_code == 200

        # Both cabs can be deactivated in any order.
        for cab_id in (1, 2):
            r = await c.post(
                "/api/trains/TRAIN001/commands", json={"cab_id": cab_id, "active": False}
            )
            assert r.status_code == 200
        flags = {entry["cab_id"]: entry["active"] for entry in (await _train(c))["cabs"]}
        assert flags == {1: False, 2: False}

        # An unconfigured cab is rejected and its activation flag is unchanged.
        r = await c.post("/api/trains/TRAIN001/commands", json={"cab_id": 9, "active": True})
        assert r.status_code == 400
        flags = {entry["cab_id"]: entry["active"] for entry in (await _train(c))["cabs"]}
        assert flags == {1: False, 2: False}

        # Cabs are no longer equipment entries.
        snap = await _train(c)
        assert all(e["type"] != "cab" for e in snap["equipment"])
        status, _ = await _equipment(c, "cab_1", command="activate")
        assert status == 400

        # Reset restores the configured activation flags.
        await c.post("/api/simulation/reset")
        reset_flags = {entry["cab_id"]: entry["active"] for entry in (await _train(c))["cabs"]}
        assert reset_flags == {1: True, 2: False}


async def test_drive_accepted_from_any_configured_cab() -> None:
    async with running_app([T1]) as c:
        await _manual_start(c)

        r = await c.post("/api/trains/TRAIN001/commands", json={"cab_id": 2, "drive_demand": 1.0})
        assert r.status_code == 200

        await _step(c, 0.50)
        assert (await _train(c))["speed"] > 0.0

        r = await c.post("/api/trains/TRAIN001/commands", json={"cab_id": 1, "drive_demand": 0.0})
        assert r.status_code == 200

        r = await c.post("/api/trains/TRAIN001/commands", json={"cab_id": 9, "drive_demand": 0.0})
        assert r.status_code == 400  # cab not configured

        r = await c.post("/api/trains/TRAIN001/commands", json={"drive_demand": 0.25})
        assert r.status_code == 200  # train-wide demand does not require a cab selector

        r = await c.post("/api/trains/TRAIN001/commands", json={"active": True})
        assert r.status_code == 400  # cab-specific controls still require cab_id


async def test_key_state_is_independent_per_cab_and_resets() -> None:
    async with running_app([T1]) as c:
        await _manual_start(c)

        r = await c.post(
            "/api/trains/TRAIN001/commands",
            json={"cab_id": 2, "key": True},
        )
        assert r.status_code == 200
        keys = {entry["cab_id"]: entry["key"] for entry in r.json()["cabs"]}
        assert keys == {1: False, 2: True}

        r = await c.post(
            "/api/trains/TRAIN001/commands",
            json={"cab_id": 2, "key": False},
        )
        assert r.status_code == 200
        assert all(entry["key"] is False for entry in r.json()["cabs"])

        r = await c.post("/api/simulation/reset")
        assert r.status_code == 200
        reset_state = await _train(c)
        assert all(entry["key"] is False for entry in reset_state["cabs"])


@pytest.mark.parametrize("command", ["open", "close"])
async def test_equipment_changes_do_not_advance_time(command: str) -> None:
    async with running_app([T1]) as c:
        await _manual_start(c)
        before = (await c.get("/api/status")).json()["simulation_time"]
        await _equipment(c, "right_door", command=command)
        after = (await c.get("/api/status")).json()["simulation_time"]
        assert after == before


# -- STCS ATP internal derivations can be blocked through the API -------------


def _atp_state(snap: dict, key: str = "obs_stcs_atp_duo_1") -> dict:
    return next(e["state"] for e in snap["equipment"] if e["key"] == key)


def _out_bits(snap: dict, key: str = "obs_stcs_atp_duo_1") -> dict[str, dict]:
    return {s["name"]: s for s in _atp_state(snap, key)["train_out_states"]}


async def test_block_freezes_feedback_while_the_protection_brake_still_bites() -> None:
    async with running_app([T1]) as c:
        await _manual_start(c)

        # Roll the train, and confirm the clear-brake feedback is derived.
        await c.post("/api/trains/TRAIN001/commands", json={"cab_id": 1, "drive_demand": 1.0})
        await _step(c, 1.0)
        moving = (await _train(c))["speed"]
        assert moving > 0.0
        feedback = _out_bits(await _train(c))["service_brake_7_feedback"]
        assert feedback == {
            "name": "service_brake_7_feedback",
            "value": True,
            "blockable": True,
            "blocked": False,
        }
        assert _out_bits(await _train(c))["door_state_1"]["blockable"] is False

        # Block, then assert maximum_service_brake_7 (bit 2): the feedback
        # freezes claiming a clear brake while the input bit lands.
        status, _ = await _equipment(c, "obs_stcs_atp_duo_1", block=["service_brake_7_feedback"])
        assert status == 200
        status, snap = await _equipment(c, "obs_stcs_atp_duo_1", command="001")
        assert status == 200
        frozen = _out_bits(snap)["service_brake_7_feedback"]
        assert frozen["value"] is True and frozen["blocked"] is True

        # The blocked feedback does not gate the train-target reaction.
        await _step(c, 1.0)
        assert (await _train(c))["speed"] == 0.0

        # Manual assertions stick on the frozen bit; unblocked derived bits
        # are still re-established against the operator's override.
        status, snap = await _equipment(c, "obs_stcs_atp_duo_1", train_out_signal="0000")
        assert status == 200
        assert _atp_state(snap)["train_out_signal"][:4] == "1110"  # service brake feedback is low

        # Unblocking self-heals immediately (brake is still commanded).
        status, snap = await _equipment(
            c, "obs_stcs_atp_duo_1", unblock=["service_brake_7_feedback"]
        )
        assert status == 200
        healed = _out_bits(snap)["service_brake_7_feedback"]
        assert healed["value"] is False and healed["blocked"] is False

        await c.post("/api/simulation/reset")
        after_reset = _out_bits(await _train(c))["service_brake_7_feedback"]
        assert after_reset["value"] is True and after_reset["blocked"] is False


async def test_emergency_brake_feedback_is_low_only_when_both_brakes_are_active() -> None:
    async with running_app([T1]) as c:
        await _manual_start(c)

        async def eb_feedback() -> bool:
            return _out_bits(await _train(c))["emergency_brake_feedback"]["value"]

        assert await eb_feedback() is True  # neither active
        await _equipment(c, "obs_stcs_atp_duo_1", command="100")  # emergency_brake_1 active
        assert await eb_feedback() is True
        await _equipment(c, "obs_stcs_atp_duo_1", command="010")  # only emergency_brake_2 active
        assert await eb_feedback() is True
        bits = _out_bits(await _train(c))
        # The inner feedbacks remain active-low per-brake inversions.
        assert bits["emergency_brake_1_inner_feedback"]["value"] is True
        assert bits["emergency_brake_2_inner_feedback"]["value"] is False
        await _equipment(c, "obs_stcs_atp_duo_1", command="110")  # both active
        assert await eb_feedback() is False
        await _equipment(c, "obs_stcs_atp_duo_1", command="000")
        assert await eb_feedback() is True


async def test_turnback_activation_feedback_is_the_inverse_of_activation() -> None:
    async with running_app([T1]) as c:
        await _manual_start(c)

        feedback = _out_bits(await _train(c))["turnback_activation_feedback"]
        assert feedback["value"] is True
        assert feedback["blockable"] is True

        await _equipment(c, "obs_stcs_atp_duo_1", command="00001")
        feedback = _out_bits(await _train(c))["turnback_activation_feedback"]
        assert feedback["value"] is False

        await _equipment(c, "obs_stcs_atp_duo_1", command="00000")
        feedback = _out_bits(await _train(c))["turnback_activation_feedback"]
        assert feedback["value"] is True


async def test_cut_off_traction_holds_same_cab_system_off_and_clears_drive_demand() -> None:
    async with running_app([T1]) as c:
        await _manual_start(c)
        await c.post("/api/trains/TRAIN001/commands", json={"cab_id": 1, "drive_demand": 0.75})
        await _equipment(
            c,
            "driving_system_1",
            mode="traction",
            direction="forward",
            acceleration=1.0,
        )
        await _equipment(
            c,
            "driving_system_2",
            mode="brake",
            direction="backward",
            acceleration=0.4,
        )

        status, snap = await _equipment(c, "obs_stcs_atp_duo_1", command="0000001")
        assert status == 200

        def equipment_state(snapshot: dict, key: str) -> dict:
            return next(item["state"] for item in snapshot["equipment"] if item["key"] == key)

        train = await _train(c)
        assert train["drive_demand"] == 0.0
        driving_system = equipment_state(snap, "driving_system_1")
        assert driving_system["mode"] == "off"
        assert driving_system["direction"] == "off"
        assert driving_system["acceleration"] == 0.0
        assert driving_system["control_mode"] == "manual"
        assert driving_system["manual_mode"] == "off"
        assert driving_system["manual_direction"] == "off"
        assert driving_system["manual_acceleration"] == 0.0
        assert equipment_state(snap, "driving_system_2")["mode"] == "brake"

        await _equipment(
            c,
            "driving_system_1",
            mode="traction",
            direction="forward",
            acceleration=1.0,
        )
        await c.post("/api/trains/TRAIN001/commands", json={"cab_id": 1, "drive_demand": 0.5})
        assert (await _train(c))["drive_demand"] == 0.5
        await _step(c, 0.05)
        held = await _train(c)
        assert held["drive_demand"] == 0.0
        assert equipment_state(held, "driving_system_1")["mode"] == "off"

        await _equipment(c, "obs_stcs_atp_duo_1", command="0000000")
        await _equipment(
            c,
            "driving_system_1",
            mode="traction",
            direction="forward",
            acceleration=1.0,
        )
        released = await _train(c)
        assert equipment_state(released, "driving_system_1")["mode"] == "traction"


async def test_block_validation_is_all_or_nothing_and_scoped_to_derived_signals() -> None:
    async with running_app([T1]) as c:
        await _manual_start(c)

        status, body = await _equipment(c, "obs_stcs_atp_duo_1", block=["nope"])
        assert status == 400
        assert "unknown stcs_atp signal" in body["detail"]

        status, body = await _equipment(c, "obs_stcs_atp_duo_1", block=["door_state_1"])
        assert status == 400
        assert "not blockable" in body["detail"]
        # The handle mirrors are asserted intents, not internal derivation.
        status, body = await _equipment(c, "obs_stcs_atp_duo_1", block=["traction_handle_traction"])
        assert status == 400
        assert "not blockable" in body["detail"]

        # Train-in bits have no simulator-side derivation to freeze.
        status, _ = await _equipment(c, "obs_stcs_atp_duo_1", block=["emergency_brake_1"])
        assert status == 400

        # One invalid name poisons the whole request in either list.
        status, _ = await _equipment(
            c, "obs_stcs_atp_duo_1", block=["sleep_signal", "cab_activation"], unblock=["nope"]
        )
        assert status == 400
        assert not any(s["blocked"] for s in _out_bits(await _train(c)).values())

        # A lone block is a valid equipment request.
        status, _ = await _equipment(c, "obs_stcs_atp_duo_1", block=["sleep_signal"])
        assert status == 200


async def test_handle_bits_are_asserted_mirrors_frozen_by_wire_cut() -> None:
    async with running_app([T1]) as c:
        await _manual_start(c)

        status, snap = await _equipment(
            c, "driving_system_1", mode="traction", direction="forward", acceleration=1.0
        )
        assert status == 200
        bits = _out_bits(snap)
        assert bits["traction_handle_traction"]["value"] is True
        assert bits["traction_handle_traction"]["blockable"] is False
        assert bits["direction_handle_forward_1"]["value"] is True
        assert bits["direction_handle_forward_2"]["value"] is True  # duplicate wire
        other = _out_bits(snap, "obs_stcs_atp_duo_2")
        assert other["traction_handle_traction"]["value"] is False
        assert other["direction_handle_forward_1"]["value"] is False

        # Mirror rows are plain asserts, not STCS derivations: the block
        # surface rejects them.
        status, body = await _equipment(c, "obs_stcs_atp_duo_1", block=["traction_handle_traction"])
        assert status == 400
        assert "not blockable" in body["detail"]

        # The freeze lever is the physical wire: releasing the handles leaves
        # the cut instance stale at its last mirrored value.
        r = await c.post(
            "/api/trains/TRAIN001/links/cut",
            json={"source": "driving_system_1", "target": "obs_stcs_atp_duo_1"},
        )
        assert r.status_code == 200
        await _equipment(c, "driving_system_1", mode="off", direction="off")
        bits = _out_bits(await _train(c))
        assert bits["traction_handle_traction"]["value"] is True
        assert bits["direction_handle_forward_1"]["value"] is True
        assert bits["direction_handle_forward_2"]["value"] is True

        # While frozen, the operator can drive the bits; signals the
        # simulator still owns (derived feedbacks, cab activation) win.
        status, snap = await _equipment(c, "obs_stcs_atp_duo_1", train_out_signal="0" * 11)
        assert status == 200
        signal = _atp_state(snap)["train_out_signal"]
        assert signal[5] == "0" and signal[6] == "0"  # frozen duplicate wires stick
        assert signal[9] == "0"  # frozen mirror: manual sticks
        assert signal[0] == "1" and signal[4] == "1"  # derived + re-asserted rows

        # Restoring the wire self-heals the mirror on the next delivery.
        r = await c.delete(
            "/api/trains/TRAIN001/links/cut?source=driving_system_1&target=obs_stcs_atp_duo_1"
        )
        assert r.status_code == 200
        status, snap = await _equipment(c, "obs_stcs_atp_duo_1", command="0")
        bits = _out_bits(snap)
        assert bits["traction_handle_traction"]["value"] is False
        assert bits["direction_handle_forward_1"]["value"] is False
        assert bits["direction_handle_forward_2"]["value"] is False


async def test_blocking_settles_the_derived_value_over_stale_assertions() -> None:
    async with running_app([T1]) as c:
        await _manual_start(c)

        # An assertion onto a still-unblocked derived bit is shadowed by the
        # rule and must not resurface when the bit later freezes: blocking
        # settles the live derived value, not the stale write.
        status, snap = await _equipment(c, "obs_stcs_atp_duo_1", train_out_signal="0000")
        assert status == 200
        assert _atp_state(snap)["train_out_signal"][:4] == "1111"  # derived feedback wins

        status, snap = await _equipment(c, "obs_stcs_atp_duo_1", block=["service_brake_7_feedback"])
        assert status == 200
        assert _out_bits(snap)["service_brake_7_feedback"]["value"] is True

        # Assertions taken while blocked are the settled value's replacement.
        status, snap = await _equipment(
            c, "obs_stcs_atp_duo_1", train_out_signal="000" + "1" + "0" * 26
        )
        assert _atp_state(snap)["train_out_signal"][3] == "1"

        # Re-blocking an already-blocked row does not disturb its manual value.
        await _equipment(c, "obs_stcs_atp_duo_1", command="001")
        status, snap = await _equipment(c, "obs_stcs_atp_duo_1", block=["service_brake_7_feedback"])
        assert _out_bits(snap)["service_brake_7_feedback"]["value"] is True


async def test_block_freezes_sleep_derivation_from_cab_activation() -> None:
    async with running_app([T1]) as c:
        await _manual_start(c)
        # Cab 1 starts active: sleep is derived false.
        assert _out_bits(await _train(c))["sleep_signal"]["value"] is False

        status, _ = await _equipment(c, "obs_stcs_atp_duo_1", block=["sleep_signal"])
        assert status == 200
        r = await c.post("/api/trains/TRAIN001/commands", json={"cab_id": 1, "active": False})
        assert r.status_code == 200

        bits = _out_bits(await _train(c))
        assert bits["cab_activation"] == {
            "name": "cab_activation",
            "value": False,
            "blockable": False,
            "blocked": False,
        }
        assert bits["sleep_signal"]["value"] is False
        assert bits["sleep_signal"]["blocked"] is True

        status, snap = await _equipment(c, "obs_stcs_atp_duo_1", unblock=["sleep_signal"])
        assert status == 200
        assert _out_bits(snap)["sleep_signal"]["value"] is True


# -- STCS analogue_out: sparse numeric channel writes --------------------------


async def test_analogue_out_writes_sparse_and_reset_rezeros() -> None:
    async with running_app([T_ANALOGUE]) as c:
        status, snap = await _equipment(c, "obs_stcs_atp_duo_1", analogue_out={"1": 2.5})
        assert status == 200
        stcs = next(e for e in snap["equipment"] if e["key"] == "obs_stcs_atp_duo_1")
        assert stcs["state"]["analogue_out"] == [0.0, 2.5]

        # Sparse: an omitted channel keeps its written value.
        status, snap = await _equipment(c, "obs_stcs_atp_duo_1", analogue_out={"0": -1.25})
        assert status == 200
        stcs = next(e for e in snap["equipment"] if e["key"] == "obs_stcs_atp_duo_1")
        assert stcs["state"]["analogue_out"] == [-1.25, 2.5]

        # Out-of-range index, unknown channel count, and empty updates are rejected.
        for bad in [{"2": 1.0}, {"0": "fast"}, {}]:
            status, _ = await _equipment(c, "obs_stcs_atp_duo_1", analogue_out=bad)
            assert status in (400, 422)

        await c.post("/api/simulation/reset")
        stcs = next(e for e in (await _train(c))["equipment"] if e["key"] == "obs_stcs_atp_duo_1")
        assert stcs["state"]["analogue_out"] == [0.0, 0.0]


async def test_analogue_out_rejected_without_channels() -> None:
    async with running_app([T1]) as c:
        status, _ = await _equipment(c, "obs_stcs_atp_duo_1", analogue_out={"0": 1.0})
        assert status == 400
