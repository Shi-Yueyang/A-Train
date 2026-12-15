"""Train-facing equipment components and their factory registry."""

from ..facts import FACT_TOPICS
from .base import (
    KNOWN_TARGETS,
    TARGET_ALL_EQUIPMENTS,
    TARGET_TRAIN,
    CabStateObserver,
    Equipment,
    EquipmentContext,
    EquipmentIntent,
)
from .btm import Btm
from .door import Door
from .driving_system import DrivingSystem
from .loco_sig import LocoSig
from .obs import (
    ObsEquipment,
    PusuAtp,
    SignalDefinition,
    StcsAtpBase,
    StcsAtpDuo,
    StcsAtpSolo,
)
from .registry import (
    ATP_COMMAND_TYPES,
    EQUIPMENT_CLASSES,
    EQUIPMENT_FACTORIES,
    OBS_TYPES,
)
from .switch_box import SwitchBox

__all__ = [
    "ATP_COMMAND_TYPES",
    "Btm",
    "CabStateObserver",
    "EQUIPMENT_CLASSES",
    "FACT_TOPICS",
    "KNOWN_TARGETS",
    "OBS_TYPES",
    "PusuAtp",
    "Door",
    "DrivingSystem",
    "EQUIPMENT_FACTORIES",
    "Equipment",
    "EquipmentContext",
    "EquipmentIntent",
    "ObsEquipment",
    "TARGET_ALL_EQUIPMENTS",
    "TARGET_TRAIN",
    "StcsAtpBase",
    "StcsAtpDuo",
    "StcsAtpSolo",
    "SignalDefinition",
    "LocoSig",
    "SwitchBox",
]
