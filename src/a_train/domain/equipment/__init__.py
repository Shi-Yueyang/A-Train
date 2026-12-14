"""Train-facing equipment components and their factory registry."""

from .base import (
    KNOWN_TARGET_GROUPS,
    TARGET_ALL_EQUIPMENTS,
    TARGET_DRIVING_SYSTEM,
    TARGET_STCS_ATP,
    TARGET_SWITCH_BOX,
    TARGET_TRAIN,
    CabStateObserver,
    Equipment,
    EquipmentContext,
    EquipmentIntent,
)
from .btm import Btm
from .door import Door
from .driving_system import DrivingSystem
from .registry import EQUIPMENT_CLASSES, EQUIPMENT_FACTORIES
from .stcs_atp import SignalDefinition, StcsAtpBase, StcsAtpDuo, StcsAtpSolo
from .switch_box import SwitchBox

__all__ = [
    "Btm",
    "CabStateObserver",
    "EQUIPMENT_CLASSES",
    "Door",
    "DrivingSystem",
    "KNOWN_TARGET_GROUPS",
    "EQUIPMENT_FACTORIES",
    "Equipment",
    "EquipmentContext",
    "EquipmentIntent",
    "TARGET_ALL_EQUIPMENTS",
    "TARGET_DRIVING_SYSTEM",
    "TARGET_STCS_ATP",
    "TARGET_SWITCH_BOX",
    "TARGET_TRAIN",
    "StcsAtpBase",
    "StcsAtpDuo",
    "StcsAtpSolo",
    "SignalDefinition",
    "SwitchBox",
]
