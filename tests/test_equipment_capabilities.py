"""Declared equipment capabilities (§3.6): ABC lifecycle + intent-group wiring.

Equipment conformance is nominal: an incomplete interface cannot be built,
mis-declared intent groups fail at train construction, a known group with no
fitted member is a legitimate empty fan-out, and a control that contradicts
the receiver's declared group type raises instead of vanishing.
"""

from __future__ import annotations

from typing import Any

import pytest

from a_train.domain.controls import DoorControl, SwitchBoxControl
from a_train.domain.equipment import (
    EQUIPMENT_FACTORIES,
    Equipment,
    EquipmentIntent,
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
    """Complete interface, but wired to a group name that does not exist."""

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
        return (EquipmentIntent(source=self._key, target="bogus_group", control=DoorControl("x")),)


class _EmptyGroup(_Bare):
    """Wired to a known group that no installed unit receives."""

    EMITS = frozenset({"switch_box"})

    def emit_intents(self) -> tuple[EquipmentIntent, ...]:
        return (
            EquipmentIntent(
                source=self._key, target="switch_box", control=SwitchBoxControl(position="c2")
            ),
        )


class _WrongControl(_Bare):
    """Targets the stcs_atp group with a control its members do not accept."""

    EMITS = frozenset({"stcs_atp"})

    def emit_intents(self) -> tuple[EquipmentIntent, ...]:
        return (
            EquipmentIntent(
                source=self._key,
                target="stcs_atp",
                control=SwitchBoxControl(cab_id=1, position="c2"),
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


def test_unknown_declared_group_fails_at_construction(monkeypatch) -> None:
    monkeypatch.setitem(EQUIPMENT_FACTORIES, "bare", lambda key, ctx, **kw: _Bare(key))
    config = _config((EquipmentConfig("bare", "bare_1"),))
    with pytest.raises(ValueError, match="unknown intent group 'bogus_group'"):
        Train(config)


def test_known_group_without_fitted_member_delivers_nothing(monkeypatch) -> None:
    # A layout with STCS ATP but no switch box: the stcs_atp wire delivers,
    # the switch_box wire is simply not fitted, and construction proceeds.
    monkeypatch.setitem(EQUIPMENT_FACTORIES, "empty_group", lambda key, ctx, **kw: _EmptyGroup(key))
    config = _config(
        (
            EquipmentConfig("empty_group", "empty_1"),
            EquipmentConfig("obs_stcs_atp_solo", "obs_stcs_atp_solo_1", {"cab_id": 1}),
        )
    )
    train = Train(config)
    assert any(e.key == "empty_1" for e in train.get_snapshot().equipment)


def test_group_control_type_contradiction_raises(monkeypatch) -> None:
    # EMITS names a real group, so construction passes; the runtime intent
    # carries the wrong control type for the installed member's declaration.
    monkeypatch.setitem(
        EQUIPMENT_FACTORIES, "wrong_ctrl", lambda key, ctx, **kw: _WrongControl(key)
    )
    config = _config(
        (
            EquipmentConfig("wrong_ctrl", "wrong_1"),
            EquipmentConfig("obs_stcs_atp_solo", "obs_stcs_atp_solo_1", {"cab_id": 1}),
        )
    )
    with pytest.raises(ValueError, match="SwitchBoxControl, expected StcsAtpControl"):
        Train(config)


def test_shipped_equipment_declares_only_known_groups() -> None:
    from a_train.domain.equipment import (
        KNOWN_TARGET_GROUPS,
        Btm,
        Door,
        DrivingSystem,
        StcsAtpDuo,
        SwitchBox,
    )

    groups: set[str] = set()
    for cls in (Door, Btm, DrivingSystem, StcsAtpDuo, SwitchBox):
        declared = cls.EMITS | frozenset(cls.RECV_GROUPS)
        assert declared <= KNOWN_TARGET_GROUPS
        groups |= declared
    assert groups == {"stcs_atp", "driving_system", "switch_box", "train"}
