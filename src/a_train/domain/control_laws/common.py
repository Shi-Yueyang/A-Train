"""Shared planning primitives for control laws."""

from __future__ import annotations

from ..motion import TrainMotion


def track_acceleration(desired_speed: float, motion: TrainMotion, gain: float) -> float:
    """Proportional speed tracking, clamped to the train's acceleration limits."""

    requested_accel = gain * (desired_speed - motion.speed)
    return max(-motion.max_decel, min(motion.max_traction_accel, requested_accel))
