"""Switch-box equipment: a three-position system selector feeds one cab's STCS bits.

Covers config-only installation, one-hot cab-scoped mirroring, box authority
over operator assertions with wire-cut freeze/self-heal, and reset -- all
through the public API against the real application (§6.1).
"""

from __future__ import annotations

from a_train.domain.train import EquipmentConfig, TrainConfig
from tests.support.app import running_app

SWITCH_ROLES = ("system_switch_c2", "system_switch_auto", "system_switch_cbtc")

T2 = TrainConfig(
    train_id="TRAIN001",
    cab_ids=(1, 2),
    initial_active_cab=1,
    max_traction_accel=1.0,
    max_decel=2.0,
    equipment_configs=(
        EquipmentConfig("door", "left_door", {"side": "left"}),
        EquipmentConfig("door", "right_door", {"side": "right"}),
        *[EquipmentConfig("btm", f"btm_{cab}", {"cab_id": cab}) for cab in (1, 2)],
        *[
            EquipmentConfig("driving_system", f"driving_system_{cab}", {"cab_id": cab})
            for cab in (1, 2)
        ],
        *[
            EquipmentConfig("obs_stcs_atp_duo", f"obs_stcs_atp_duo_{cab}", {"cab_id": cab})
            for cab in (1, 2)
        ],
        # Only cab 1 is fitted with a system-selection box.
        EquipmentConfig("switch_box", "switch_box_1", {"cab_id": 1}),
    ),
)


async def _manual_start(c) -> None:
    await c.post("/api/simulation/time-mode", json={"mode": "MANUAL"})
    await c.post("/api/simulation/start")


def _state(snap: dict, key: str) -> dict:
    return next(e["state"] for e in snap["equipment"] if e["key"] == key)


def _switch_bits(snap: dict, key: str = "obs_stcs_atp_duo_1") -> dict[str, bool]:
    return {
        s["name"]: s["value"]
        for s in _state(snap, key)["train_out_states"]
        if s["name"] in SWITCH_ROLES
    }


async def test_fitted_box_feeds_one_hot_system_bits_at_startup() -> None:
    async with running_app([T2]) as c:
        await _manual_start(c)
        snap = (await c.get("/api/trains/TRAIN001")).json()

        assert _state(snap, "switch_box_1") == {
            "cab_id": 1,
            "position": "c2",
            "c2_authorized": False,
            "cbtc_authorized": False,
        }
        assert _switch_bits(snap) == {
            "system_switch_c2": True,
            "system_switch_auto": False,
            "system_switch_cbtc": False,
        }
        # An unfitted cab leaves the roles unasserted panel bits.
        assert _switch_bits(snap, "obs_stcs_atp_duo_2") == dict.fromkeys(SWITCH_ROLES, False)


async def test_position_changes_mirror_to_the_matching_cab_only() -> None:
    async with running_app([T2]) as c:
        await _manual_start(c)

        r = await c.post(
            "/api/trains/TRAIN001/equipment/switch_box_1", json={"system_switch": "cbtc"}
        )
        assert r.status_code == 200
        snap = r.json()
        assert _switch_bits(snap) == {
            "system_switch_c2": False,
            "system_switch_auto": False,
            "system_switch_cbtc": True,
        }
        # Roles 25-27 of the train-out bit string reach the ATP wire.
        assert _state(snap, "obs_stcs_atp_duo_1")["train_out_signal"][25:28] == "001"
        assert _switch_bits(snap, "obs_stcs_atp_duo_2") == dict.fromkeys(SWITCH_ROLES, False)

        r = await c.post(
            "/api/trains/TRAIN001/equipment/switch_box_1", json={"system_switch": "auto"}
        )
        assert r.status_code == 200
        assert _switch_bits(r.json()) == {
            "system_switch_c2": False,
            "system_switch_auto": True,
            "system_switch_cbtc": False,
        }

        r = await c.post(
            "/api/trains/TRAIN001/equipment/switch_box_1", json={"system_switch": "rrr"}
        )
        assert r.status_code == 400
        assert "switch box position" in r.json()["detail"]
        r = await c.post("/api/trains/TRAIN001/equipment/switch_box_1", json={})
        assert r.status_code == 400  # system_switch required


async def test_auto_position_is_mirrored_even_after_selecting_another_mode() -> None:
    async with running_app([T2]) as c:
        await _manual_start(c)

        await c.post("/api/trains/TRAIN001/equipment/switch_box_1", json={"system_switch": "cbtc"})
        r = await c.post(
            "/api/trains/TRAIN001/equipment/switch_box_1", json={"system_switch": "auto"}
        )
        assert r.status_code == 200
        assert _switch_bits(r.json()) == {
            "system_switch_c2": False,
            "system_switch_auto": True,
            "system_switch_cbtc": False,
        }


async def test_box_state_is_authoritative_and_wire_cut_freezes_the_mirror() -> None:
    async with running_app([T2]) as c:
        await _manual_start(c)

        # An operator assertion of a box-fed bit is re-established by the box
        # within the same command (the intent resolver redelivers its state).
        zero = "0" * 28
        r = await c.post(
            "/api/trains/TRAIN001/equipment/obs_stcs_atp_duo_1", json={"train_out_signal": zero}
        )
        assert r.status_code == 200
        assert _switch_bits(r.json())["system_switch_c2"] is True

        # Cut the box wire: the mirror is stale-not-zeroed and drives manually.
        r = await c.post(
            "/api/trains/TRAIN001/links/cut",
            json={"source": "switch_box_1", "target": "obs_stcs_atp_duo_1"},
        )
        assert r.status_code == 200
        r = await c.post(
            "/api/trains/TRAIN001/equipment/obs_stcs_atp_duo_1", json={"train_out_signal": zero}
        )
        assert _switch_bits(r.json()) == dict.fromkeys(SWITCH_ROLES, False)

        # Restoring the wire self-heals on the next delivery.
        r = await c.delete(
            "/api/trains/TRAIN001/links/cut?source=switch_box_1&target=obs_stcs_atp_duo_1"
        )
        assert r.status_code == 200
        r = await c.post("/api/trains/TRAIN001/equipment/obs_stcs_atp_duo_1", json={"command": "0"})
        assert _switch_bits(r.json())["system_switch_c2"] is True


async def test_reset_restores_the_box_default_position() -> None:
    async with running_app([T2]) as c:
        await _manual_start(c)
        await c.post("/api/trains/TRAIN001/equipment/switch_box_1", json={"system_switch": "cbtc"})
        await c.post("/api/simulation/reset")
        snap = (await c.get("/api/trains/TRAIN001")).json()
        assert _state(snap, "switch_box_1")["position"] == "c2"
        assert _switch_bits(snap)["system_switch_c2"] is True


async def test_switch_box_has_no_control_state_field() -> None:
    config = TrainConfig(
        train_id="CONTROL001",
        cab_ids=(1,),
        initial_active_cab=1,
        max_traction_accel=1.0,
        max_decel=2.0,
        equipment_configs=(
            EquipmentConfig("obs_stcs_atp_duo", "obs_stcs_atp_duo_1", {"cab_id": 1}),
            EquipmentConfig(
                "switch_box",
                "switch_box_1",
                {"cab_id": 1, "initial_position": "auto"},
            ),
        ),
    )
    async with running_app([config]) as c:
        snap = (await c.get("/api/trains/CONTROL001")).json()
        box = _state(snap, "switch_box_1")
        assert box == {
            "cab_id": 1,
            "position": "auto",
            "c2_authorized": False,
            "cbtc_authorized": False,
        }
        assert _switch_bits(snap, "obs_stcs_atp_duo_1") == {
            "system_switch_c2": False,
            "system_switch_auto": True,
            "system_switch_cbtc": False,
        }

        r = await c.post(
            "/api/trains/CONTROL001/equipment/switch_box_1",
            json={"control_state": "c2"},
        )
        assert r.status_code == 400
        snap = (await c.get("/api/trains/CONTROL001")).json()
        assert _state(snap, "switch_box_1") == box

        r = await c.post(
            "/api/trains/CONTROL001/equipment/switch_box_1/reset",
            json={},
        )
        assert r.status_code == 200
        box = _state(r.json(), "switch_box_1")
        assert box["position"] == "auto"
        assert "control_state" not in box


async def _wire(c, authorized: bool) -> dict:
    """Drive the ATP authorization output (train-in bit 14) and settle the
    one-pass lag (intents are collected before delivery, so box-derived rows
    reflect the level one pass later — a real ATP re-sends every cycle)."""
    command = {"command": "0" * 14 + ("1" if authorized else "0") + "0" * 2}
    for _ in range(2):
        r = await c.post("/api/trains/TRAIN001/equipment/obs_stcs_atp_duo_1", json=command)
        assert r.status_code == 200
    return r.json()


async def test_c2_authorization_is_an_atp_wire_mirror_not_a_knob() -> None:
    async with running_app([T2]) as c:
        await _manual_start(c)

        # An operator write survives only as far as the wire level agrees:
        # c2_authorized is the ATP authorization output, re-driven every pass.
        r = await c.post(
            "/api/trains/TRAIN001/equipment/switch_box_1",
            json={"system_switch": "auto", "c2_authorized": True},
        )
        assert r.status_code == 200
        assert _state(r.json(), "switch_box_1") == {
            "cab_id": 1,
            "position": "auto",
            "c2_authorized": False,  # wire is low; the arm does not stick
            "cbtc_authorized": False,
        }
        assert _switch_bits(r.json()) == {
            "system_switch_c2": False,
            "system_switch_auto": True,
            "system_switch_cbtc": False,
        }

        # The wire driving high authorizes C2 through the box ...
        snap = await _wire(c, True)
        assert _state(snap, "switch_box_1")["c2_authorized"] is True

        # ... and the drop (the level-transfer latch releases C2) clears the
        # box without any operator write. The pre-2026-10-10 feedback emitted
        # True only, so the box stayed sticky-authorized and the CBTC side
        # could never become exclusively authorized — the seam that forced the
        # wire-cut workaround in scenarios/c2-to-cbtc-via-btm.
        snap = await _wire(c, False)
        assert _state(snap, "switch_box_1")["c2_authorized"] is False


async def test_native_handover_flips_the_control_pair_on_wire_release() -> None:
    async with running_app([T2]) as c:
        await _manual_start(c)
        await _set_box(c, "auto")

        # C2 running: authorization wire high -> box derives the C2 pair.
        assert _c2_values(await _wire(c, True)) == C2_SELECTED

        # CBTC claims authorization while C2 still holds it: equal -> all
        # four low (TIU forgiveness). This is why stage B must never pre-arm.
        r = await c.post(
            "/api/trains/TRAIN001/equipment/switch_box_1", json={"cbtc_authorized": True}
        )
        assert r.status_code == 200
        assert _c2_values(await _wire(c, True)) == NEITHER_SELECTED

        # The latch: C2 authorization drops on the wire, the box sees CBTC
        # exclusively authorized and emits the CBTC pair — no manual release,
        # no assertion on the ATP input rows, both wires intact.
        snap = await _wire(c, False)
        assert _state(snap, "switch_box_1")["c2_authorized"] is False
        assert _c2_values(snap) == CBTC_SELECTED
        # The CBTC device's TIU wire ("I am in control") rides the same pair:
        # derived, so the box claim arms it with no second actor — the ATP's
        # CBTC-level branch then holds C2 authorization low and the pattern
        # HOLDS instead of collapsing to all-low.
        bits = _out_bits(snap)
        assert bits["cbtc_authorized_command"]["value"] is True
        assert bits["cbtc_authorized_command"]["blockable"] is True


async def test_cbtc_authorized_command_wire_is_derived_and_blockable() -> None:
    async with running_app([T2]) as c:
        await _manual_start(c)

        # C2 control: pair C2 -> the device wire is low.
        bits = _out_bits(await _train(c))
        assert bits["cbtc_authorized_command"]["value"] is False

        # Direct manual update requires blocking (it is a derived row).
        r = await c.post(
            "/api/trains/TRAIN001/equipment/obs_stcs_atp_duo_1",
            json={"train_out_signals": {"cbtc_authorized_command": True}},
        )
        assert r.status_code == 400

        # Block freezes it high while the box keeps feeding the C2 pair —
        # the escape hatch for scenarios without a switch box driving it.
        r = await c.post(
            "/api/trains/TRAIN001/equipment/obs_stcs_atp_duo_1",
            json={
                "block": ["cbtc_authorized_command"],
                "train_out_signals": {"cbtc_authorized_command": True},
            },
        )
        assert r.status_code == 200
        assert _out_bits(r.json())["cbtc_authorized_command"]["value"] is True


async def test_c2_authorization_feedback_respects_a_cut_wire() -> None:
    async with running_app([T2]) as c:
        await _manual_start(c)
        await c.post(
            "/api/trains/TRAIN001/links/cut",
            json={"source": "obs_stcs_atp_duo_1", "target": "switch_box_1"},
        )
        r = await c.post(
            "/api/trains/TRAIN001/equipment/obs_stcs_atp_duo_1",
            json={"command": "0" * 14 + "1" + "0" * 2},
        )
        assert r.status_code == 200
        assert _state(r.json(), "switch_box_1")["c2_authorized"] is False


async def _train(c) -> dict:
    return (await c.get("/api/trains/TRAIN001")).json()


def _out_bits(snap: dict, key: str = "obs_stcs_atp_duo_1") -> dict[str, dict]:
    return {s["name"]: s for s in _state(snap, key)["train_out_states"]}


C2_STATES = (
    "c2_control_state_1_1",
    "c2_control_state_1_2",
    "c2_control_state_2_1",
    "c2_control_state_2_2",
)
C2_SELECTED = {
    "c2_control_state_1_1": True,
    "c2_control_state_1_2": True,
    "c2_control_state_2_1": False,
    "c2_control_state_2_2": False,
}
CBTC_SELECTED = {
    "c2_control_state_1_1": False,
    "c2_control_state_1_2": False,
    "c2_control_state_2_1": True,
    "c2_control_state_2_2": True,
}
NEITHER_SELECTED = dict.fromkeys(C2_STATES, False)


async def _set_box(c, position: str) -> None:
    r = await c.post(
        "/api/trains/TRAIN001/equipment/switch_box_1", json={"system_switch": position}
    )
    assert r.status_code == 200


def _c2_values(snap: dict) -> dict[str, bool]:
    bits = _out_bits(snap)
    return {name: bits[name]["value"] for name in C2_STATES}


async def test_control_state_bits_follow_position_and_auto_authorization() -> None:
    async with running_app([T2]) as c:
        await _manual_start(c)

        # This is the box's pure truth table: hand-drive its authorization
        # inputs, which requires cutting the ATP->box c2_authorized feedback
        # wire (there is no live ATP here to hold the level). The box->ATP
        # pattern wire stays intact — assertions below read it back.
        r = await c.post(
            "/api/trains/TRAIN001/links/cut",
            json={"source": "obs_stcs_atp_duo_1", "target": "switch_box_1"},
        )
        assert r.status_code == 200

        assert _c2_values(await _train(c)) == C2_SELECTED
        assert _out_bits(await _train(c))["c2_control_state_1_1"]["blockable"] is False

        cases = (
            (
                {
                    "system_switch": "c2",
                    "c2_authorized": True,
                    "cbtc_authorized": True,
                },
                C2_SELECTED,
            ),
            (
                {
                    "system_switch": "cbtc",
                    "c2_authorized": True,
                    "cbtc_authorized": True,
                },
                CBTC_SELECTED,
            ),
            (
                {
                    "system_switch": "auto",
                    "c2_authorized": True,
                    "cbtc_authorized": False,
                },
                C2_SELECTED,
            ),
            (
                {
                    "system_switch": "auto",
                    "c2_authorized": False,
                    "cbtc_authorized": True,
                },
                CBTC_SELECTED,
            ),
            (
                {
                    "system_switch": "auto",
                    "c2_authorized": True,
                    "cbtc_authorized": True,
                },
                NEITHER_SELECTED,
            ),
            (
                {
                    "system_switch": "auto",
                    "c2_authorized": False,
                    "cbtc_authorized": False,
                },
                NEITHER_SELECTED,
            ),
        )
        for control, expected in cases:
            r = await c.post(
                "/api/trains/TRAIN001/equipment/switch_box_1",
                json=control,
            )
            assert r.status_code == 200
            assert _c2_values(r.json()) == expected

        # Fitted switch-box outputs reassert their truth-table values.
        r = await c.post(
            "/api/trains/TRAIN001/equipment/obs_stcs_atp_duo_1",
            json={"train_out_signals": dict.fromkeys(C2_STATES, True)},
        )
        assert r.status_code == 200
        assert _c2_values(r.json()) == NEITHER_SELECTED

        r = await c.post(
            "/api/trains/TRAIN001/equipment/obs_stcs_atp_duo_1",
            json={"block": ["c2_control_state_1_1"]},
        )
        assert r.status_code == 400
        bits = _out_bits(await _train(c))
        assert bits["c2_control_state_1_1"]["value"] is False
        assert bits["c2_control_state_1_1"]["blockable"] is False

        await c.post("/api/simulation/reset")
        assert _c2_values(await _train(c)) == C2_SELECTED
