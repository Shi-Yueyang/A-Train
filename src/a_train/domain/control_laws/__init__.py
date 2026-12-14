"""Replaceable speed-planning control laws for the driving system (§3.5)."""

from .base import DrivingLaw, DrivingTargets, LawInput
from .hold_speed import HoldSpeedLaw
from .registry import CONTROL_LAWS
from .stopping_envelope import StoppingEnvelopeLaw

__all__ = [
    "CONTROL_LAWS",
    "DrivingLaw",
    "DrivingTargets",
    "HoldSpeedLaw",
    "LawInput",
    "StoppingEnvelopeLaw",
]
