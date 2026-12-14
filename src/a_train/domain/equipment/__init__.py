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
from .obs import ObsEquipment, SignalDefinition, StcsAtpBase, StcsAtpDuo, StcsAtpSolo
from .registry import (
    EQUIPMENT_CLASSES,
    EQUIPMENT_FACTORIES,
    OBS_TYPES,
    STCS_ATP_TYPES,
)
from .switch_box import SwitchBox

__all__ = [
    "Btm",
    "CabStateObserver",
    "EQUIPMENT_CLASSES",
    "OBS_TYPES",
    "STCS_ATP_TYPES",
    "Door",
    "DrivingSystem",
    "KNOWN_TARGET_GROUPS",
    "EQUIPMENT_FACTORIES",
    "Equipment",
    "EquipmentContext",
    "EquipmentIntent",
    "ObsEquipment",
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
