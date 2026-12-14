"""Stopping-position envelope law."""

from __future__ import annotations

import math

from .base import DrivingLaw, LawInput
from .common import track_acceleration


class StoppingEnvelopeLaw(DrivingLaw):
    """Drive to an absolute track position ahead of the cab facing.

    Pursues only targets ahead of the cab facing, capped by ``max_speed``
    and slowed by ``v = sqrt(2 * max_decel * remaining)``; a behind or
    overshot target demands zero speed and is never reversed to.
    """

    label = "Stopping envelope"
    targets = ("target_position", "max_speed", "speed_gain")

    DEFAULT_SPEED_GAIN = 4.0
    target_defaults = {"speed_gain": DEFAULT_SPEED_GAIN}
    _POSITION_TOLERANCE = 0.05

    def step(self, dt: float, obs: LawInput) -> float:
        targets = obs.targets
        assert (
            targets.target_position is not None
            and targets.max_speed is not None
            and targets.speed_gain is not None
        )
        ahead = (targets.target_position - obs.motion.position) * obs.facing
        remaining = max(0.0, ahead - self._POSITION_TOLERANCE)
        desired_speed = (
            obs.facing
            * min(
                targets.max_speed,
                math.sqrt(2.0 * obs.motion.max_decel * remaining),
            )
            if remaining > 0.0
            else 0.0
        )
        return track_acceleration(desired_speed, obs.motion, gain=targets.speed_gain)
