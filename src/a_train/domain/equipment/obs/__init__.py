"""OBS equipment: cab-scoped devices published to the OBS peer wire."""

from .base import ObsEquipment
from .stcs_atp import SignalDefinition, StcsAtpBase, StcsAtpDuo, StcsAtpSolo

__all__ = [
    "ObsEquipment",
    "SignalDefinition",
    "StcsAtpBase",
    "StcsAtpDuo",
    "StcsAtpSolo",
]
