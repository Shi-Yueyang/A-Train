"""Declared equipment capabilities (§3.6): ABC lifecycle + fact-terminal wiring.

Equipment conformance is nominal: an incomplete interface cannot be built,
mis-declared terminals fail at train construction, a known terminal with no
fitted subscriber is a legitimate empty fan-out, and a fact that contradicts
the terminal's declared type raises instead of vanishing.
"""

from __future__ import annotations

from typing import Any

import pytest

from a_train.domain.controls import DoorControl
from a_train.domain.equipment import (
    EQUIPMENT_FACTORIES,
    Equipment,
    EquipmentIntent,
)
from a_train.domain.facts import (
    TOPIC_ATP_C2_AUTHORIZATION,
    TOPIC_BOX_SELECTION,
    TOPIC_DOOR_STATE,
    TOPIC_HANDLE_POSITION,
    TOPIC_TRACTION_CUT,
    TractionCut,
)
from a_train.domain.train import EquipmentConfig, Train, TrainConfig


def _config(equipment_configs: tuple[EquipmentConfig, ...]) -> TrainConfig:
    return TrainConfig(
        train_id="CAP001",
        cab_ids=(1,),
        initial_active_cab=1,
        max_traction_accel=1.0,
        max_decel=2.0,
        equipment_configs=equipment_configs,
    )


class _Bare(Equipment[DoorControl]):
    """Complete interface, but wired to a terminal name that does not exist."""

    type = "bare"
    EMITS = frozenset({"bogus_group"})

    def __init__(self, key: str) -> None:
        self._key = key

    @property
    def key(self) -> str:
        return self._key

    @property
    def cab_id(self) -> None:
        return None

    def apply_control(self, control: DoorControl, *, received_at: float | None = None) -> None:
        pass

    def read_state(self) -> Any:
        return None

    def reset(self) -> None:
        pass

    def emit_intents(self) -> tuple[EquipmentIntent, ...]:
        return (EquipmentIntent(source=self._key, target="bogus_group", payload=DoorControl("x")),)


class _EmptyTerminal(_Bare):
    """Wired to a known terminal that no installed unit subscribes to."""

    EMITS = frozenset({TOPIC_TRACTION_CUT})

    def emit_intents(self) -> tuple[EquipmentIntent, ...]:
        return (
            EquipmentIntent(
                source=self._key,
                target=TOPIC_TRACTION_CUT,
                payload=TractionCut(cab_id=1, cut=True),
            ),
        )


class _WrongFact(_Bare):
    """Targets a real terminal with a payload of the wrong fact type."""

    EMITS = frozenset({TOPIC_DOOR_STATE})

    def emit_intents(self) -> tuple[EquipmentIntent, ...]:
        return (
            EquipmentIntent(
                source=self._key,
                target=TOPIC_DOOR_STATE,
                payload=DoorControl("open"),
            ),
        )


def test_incomplete_interface_cannot_be_constructed() -> None:
    class _Partial(Equipment[DoorControl]):
        type = "partial"

        @property
        def key(self) -> str:
            return "partial"

        @property
        def cab_id(self) -> int | None:
            return None

    with pytest.raises(TypeError):
        _Partial()  # type: ignore[abstract]


def test_unknown_declared_terminal_fails_at_construction(monkeypatch) -> None:
    monkeypatch.setitem(EQUIPMENT_FACTORIES, "bare", lambda key, ctx, **kw: _Bare(key))
    config = _config((EquipmentConfig("bare", "bare_1"),))
    with pytest.raises(ValueError, match="unknown intent target 'bogus_group'"):
        Train(config)


def test_known_terminal_without_subscriber_delivers_nothing(monkeypatch) -> None:
    # A layout with a traction-cut producer but no driving system fitted:
    # the wire is simply not connected, and construction proceeds.
    monkeypatch.setitem(
        EQUIPMENT_FACTORIES, "empty_terminal", lambda key, ctx, **kw: _EmptyTerminal(key)
    )
    config = _config(
        (
            EquipmentConfig("empty_terminal", "empty_1"),
            EquipmentConfig("door", "left_door", {"side": "left"}),
        )
    )
    train = Train(config)
    assert any(e.key == "empty_1" for e in train.get_snapshot().equipment)


def test_terminal_fact_type_contradiction_raises(monkeypatch) -> None:
    # EMITS names a real terminal, so construction passes; the runtime fact
    # carries the wrong type for the terminal's declared fact class.
    monkeypatch.setitem(EQUIPMENT_FACTORIES, "wrong_fact", lambda key, ctx, **kw: _WrongFact(key))
    config = _config(
        (
            EquipmentConfig("wrong_fact", "wrong_1"),
            EquipmentConfig("obs_stcs_atp_solo", "obs_stcs_atp_solo_1", {"cab_id": 1}),
        )
    )
    with pytest.raises(ValueError, match="DoorControl, expected DoorState"):
        Train(config)


def test_door_fact_reaches_panel_bits_with_no_producer_knowledge() -> None:
    # Doctrine check: opening the left door mirrors onto the panel's
    # door_state_1 although the door emits only its own DoorState fact.
    from a_train.domain.equipment import Door
    from a_train.domain.train import EquipmentControl

    assert not any("stcs" in name.lower() for name in dir(Door)), (
        "Door must not reference STCS internals"
    )
    config = _config(
        (
            EquipmentConfig("door", "left_door", {"side": "left"}),
            EquipmentConfig("obs_stcs_atp_solo", "obs_stcs_atp_solo_1", {"cab_id": 1}),
        )
    )
    train = Train(config)
    result = train.set_equipment(EquipmentControl(key="left_door", params={"command": "open"}))
    assert result.ok
    solo = next(e.state for e in train.get_snapshot().equipment if e.key == "obs_stcs_atp_solo_1")
    bits = {s.name: s.value for s in solo.train_out_states}
    assert bits["door_state_1"] is True
    assert bits["door_state_2"] is False


def test_shipped_equipment_declares_only_known_terminals() -> None:
    from a_train.domain.equipment import (
        KNOWN_TARGETS,
        Btm,
        Door,
        DrivingSystem,
        StcsAtpDuo,
        SwitchBox,
    )

    declared: set[str] = set()
    for cls in (Btm, Door, DrivingSystem, StcsAtpDuo, SwitchBox):
        wires = cls.EMITS | cls.SUBSCRIBES
        assert wires <= KNOWN_TARGETS
        declared |= wires
    assert declared == {
        TOPIC_DOOR_STATE,
        TOPIC_HANDLE_POSITION,
        TOPIC_BOX_SELECTION,
        TOPIC_ATP_C2_AUTHORIZATION,
        TOPIC_TRACTION_CUT,
        "train",
    }
