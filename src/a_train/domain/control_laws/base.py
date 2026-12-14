"""Control-law contract and observation input (§3.5).

A law is a deterministic speed planner: it turns one frozen ``LawInput``
observation into a single bounded, signed acceleration request in track
terms. The driving system keeps the actuator half — it maps that request
into traction/brake and direction handles, facing, intents, and link-cut
behavior. A law may hold per-instance planner state while armed; the
driving system instantiates a fresh law on every arm or switch, and
``reset()`` clears per-instance state.

``LawInput`` carries every signal a law may read. New observables (movement
authority, gradient profile, temporary speed limits) arrive as optional
fields here so extending the input never breaks an existing law's
signature.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import ClassVar

from ..motion import TrainMotion


@dataclass(frozen=True)
class DrivingTargets:
    """Target values for the armed control law; unused fields stay ``None``."""

    target_speed: float | None = None
    target_position: float | None = None
    max_speed: float | None = None
    speed_gain: float | None = None


@dataclass(frozen=True)
class LawInput:
    """Everything a law may observe on one tick."""

    motion: TrainMotion
    targets: DrivingTargets
    facing: int


class DrivingLaw(ABC):
    """Stateful speed planner armed as the driving system's automatic control.

    Each law declares its operator-facing ``label`` and the ``DrivingTargets``
    fields it consumes, so the driving system validates commands and clients
    build their control lists from published metadata.
    """

    label: ClassVar[str]
    targets: ClassVar[tuple[str, ...]]
    target_defaults: ClassVar[dict[str, float]] = {}

    @abstractmethod
    def step(self, dt: float, obs: LawInput) -> float:
        """Return the bounded signed acceleration request in track terms."""

    def reset(self) -> None:
        """Clear per-instance planner state; a stateless law inherits the no-op."""
