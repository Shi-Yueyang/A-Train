"""The installed control-law collection.

One explicit table, mirroring ``equipment/registry.py``: adding a law means
writing its module and naming it here — no import-side-effect
self-registration. The driving system publishes this set (plus manual) as
its ``control_options`` so clients build their control lists from state.
"""

from __future__ import annotations

from .base import DrivingLaw
from .hold_speed import HoldSpeedLaw
from .stopping_envelope import StoppingEnvelopeLaw

CONTROL_LAWS: dict[str, type[DrivingLaw]] = {
    "hold_speed": HoldSpeedLaw,
    "stopping_envelope": StoppingEnvelopeLaw,
}
