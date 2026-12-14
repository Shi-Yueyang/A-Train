"""The immutable physical-observation value shared across domain layers.

``TrainMotion`` is the train's state as seen at one pre-integration instant.
The aggregate builds it once per step and hands the same value to every
equipment tick and to the control laws, so planning code never receives
mutable train access (§3.6). It lives here, beside the pure physics, rather
than inside the equipment package: it describes the train, not a component.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class TrainMotion:
    position: float
    speed: float
    max_traction_accel: float
    max_decel: float
