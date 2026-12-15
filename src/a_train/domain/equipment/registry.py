"""Factories for configured equipment instances.

Keys are identities, not carriers of meaning: every parameter a component
needs arrives explicitly in the config entry's ``params``. The JSON config
layer generates keys from those params (§7.2), never the reverse, so a
factory with a missing required param fails construction loudly instead of
guessing from the key spelling.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import fields as dataclass_fields
from typing import Any

from .base import Equipment, EquipmentContext
from .btm import Btm
from .door import Door
from .driving_system import DrivingSystem
from .loco_sig import LocoSig
from .obs import ObsEquipment, PusuAtp, StcsAtpDuo, StcsAtpSolo
from .switch_box import SwitchBox

EQUIPMENT_FACTORIES: dict[str, Callable[..., Equipment[Any]]] = {}


def _create_door(
    key: str,
    _ctx: EquipmentContext,
    *,
    initial_state: str = "closed",
    side: str | None = None,
) -> Door:
    # ``side`` is a deliberate wiring choice: a door without one simply has
    # no STCS door-state feedback line. There is no key-name inference.
    return Door(key, initial_state=initial_state, side=side)


def _create_btm(key: str, _ctx: EquipmentContext, *, cab_id: int) -> Btm:
    return Btm(key, cab_id)


def _create_loco_sig(
    key: str,
    _ctx: EquipmentContext,
    *,
    cab_id: int,
    initial_low_frequency: str | None = None,
    initial_carry_frequency: str | None = None,
) -> LocoSig:
    return LocoSig(
        key,
        cab_id=cab_id,
        initial_low_frequency=initial_low_frequency,
        initial_carry_frequency=initial_carry_frequency,
    )


def _create_stcs_atp_duo(
    key: str,
    _ctx: EquipmentContext,
    *,
    cab_id: int,
) -> StcsAtpDuo:
    return StcsAtpDuo(key, cab_id=cab_id)


def _create_stcs_atp_solo(
    key: str,
    _ctx: EquipmentContext,
    *,
    cab_id: int,
) -> StcsAtpSolo:
    return StcsAtpSolo(key, cab_id=cab_id)


def _create_pusu_atp(
    key: str,
    _ctx: EquipmentContext,
    *,
    cab_id: int,
) -> PusuAtp:
    return PusuAtp(key, cab_id=cab_id)


def _create_switch_box(
    key: str,
    _ctx: EquipmentContext,
    *,
    cab_id: int,
    initial_position: str = "c2",
    initial_c2_authorized: bool = False,
    initial_cbtc_authorized: bool = False,
) -> SwitchBox:
    return SwitchBox(
        key,
        cab_id=cab_id,
        initial_position=initial_position,
        initial_c2_authorized=initial_c2_authorized,
        initial_cbtc_authorized=initial_cbtc_authorized,
    )


def _create_driving_system(
    key: str,
    ctx: EquipmentContext,
    *,
    cab_id: int,
    facing: int | None = None,
    initial_mode: str = "off",
    initial_direction: str = "off",
    initial_acceleration: float = 0.0,
) -> DrivingSystem:
    if facing is None:
        facing = ctx.cab_facings[cab_id]
    return DrivingSystem(
        key,
        cab_id=cab_id,
        facing=facing,
        initial_mode=initial_mode,
        initial_direction=initial_direction,
        initial_acceleration=initial_acceleration,
    )


EQUIPMENT_FACTORIES.update(
    {
        "door": _create_door,
        "btm": _create_btm,
        "loco_sig": _create_loco_sig,
        "obs_stcs_atp_duo": _create_stcs_atp_duo,
        "obs_stcs_atp_solo": _create_stcs_atp_solo,
        "pusu_atp": _create_pusu_atp,
        "driving_system": _create_driving_system,
        "switch_box": _create_switch_box,
    }
)

# Type name -> installed class, derived from each class's declared ``type``,
# so the API adapter can read an equipment type's control metadata (coercion
# hints) from snapshot entries without per-type code.
EQUIPMENT_CLASSES: dict[str, type[Equipment[Any]]] = {
    cls.type: cls
    for cls in (
        Door,
        Btm,
        LocoSig,
        StcsAtpDuo,
        StcsAtpSolo,
        PusuAtp,
        DrivingSystem,
        SwitchBox,
    )
}

# Family type names derived from the declared class tree, so adapters
# address families by declaration instead of type-name string prefixes.
OBS_TYPES: frozenset[str] = frozenset(
    cls.type for cls in EQUIPMENT_CLASSES.values() if issubclass(cls, ObsEquipment)
)
# Types whose operator control declares a raw ATP bit-string command field
# (``metadata={"atp_command": True}``): the OBS peer's ``atp_signal`` arrives
# as that control's ``command``.
ATP_COMMAND_TYPES: frozenset[str] = frozenset(
    cls.type
    for cls in EQUIPMENT_CLASSES.values()
    if any(f.metadata.get("atp_command") for f in dataclass_fields(cls.CONTROL_TYPE))
)
