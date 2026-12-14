"""Signed speed-setpoint tracking law."""

from __future__ import annotations

from .base import DrivingLaw, LawInput
from .common import track_acceleration


class HoldSpeedLaw(DrivingLaw):
    """Track a signed speed setpoint.

    A rearward (cab-relative) setpoint drives the train rearward — unlike
    the position law, reversing here is the operator's explicit command,
    not an unattended controller maneuver.
    """

    label = "Hold speed"
    targets = ("target_speed",)

    _SPEED_GAIN = 4.0

    def step(self, dt: float, obs: LawInput) -> float:
        assert obs.targets.target_speed is not None
        return track_acceleration(obs.targets.target_speed, obs.motion, gain=self._SPEED_GAIN)
