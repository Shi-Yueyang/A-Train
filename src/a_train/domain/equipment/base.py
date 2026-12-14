"""Shared base classes and values for train-facing equipment.

``Equipment`` is the nominal lifecycle and wiring contract every equipment
class inherits, bound to its own control type (``class Door(Equipment[
DoorControl])``). Two class-level declarations make the equipment-wire
topology inspectable instead of implicit (§3.6):

- ``EMITS``: the target groups an instance asserts intents into.
- ``RECV_GROUPS``: the target groups it accepts, mapped to the control
  type each group carries.

The train aggregate validates declared group names against
``KNOWN_TARGET_GROUPS`` at construction, expands group targets to installed
recipients at delivery, and raises on a target outside the vocabulary, so a
mis-declared wire is a loud defect, never a silently dropped intent.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, ClassVar, Generic, TypeVar

from ..controls import CabStateControl, Control, EquipmentControl
from ..motion import TrainMotion

EquipmentControlT = TypeVar("EquipmentControlT", bound=EquipmentControl)

# Intent target groups: the shared bus names equipment declares in
# ``EMITS``/``RECV_GROUPS``. ``train`` and ``all_equipments`` are native:
# the aggregate resolves them itself (driver/train controls, and the
# cab-state broadcast to ``CabStateObserver`` instances). An intent may also
# target one equipment by its exact key with no declaration; equipment
# reachability is per concrete wire (§3.7).
TARGET_TRAIN = "train"
TARGET_ALL_EQUIPMENTS = "all_equipments"
TARGET_STCS_ATP = "stcs_atp"
TARGET_DRIVING_SYSTEM = "driving_system"
TARGET_SWITCH_BOX = "switch_box"
KNOWN_TARGET_GROUPS = frozenset(
    {
        TARGET_TRAIN,
        TARGET_ALL_EQUIPMENTS,
        TARGET_STCS_ATP,
        TARGET_DRIVING_SYSTEM,
        TARGET_SWITCH_BOX,
    }
)


@dataclass(frozen=True)
class EquipmentIntent:
    """A reference-free request for the train aggregate to resolve."""

    source: str
    target: str
    control: Control


class Equipment(ABC, Generic[EquipmentControlT]):
    """Common lifecycle and wiring contract for pluggable equipment instances.

    Concrete classes inherit bound to their control type and declare their
    wiring. A class that does not implement the abstract surface cannot even
    be constructed; ``step`` and ``emit_intents`` carry neutral defaults
    because "no tick behavior" and "no asserted state" are the honest
    defaults, while ``reset`` has no neutral answer and stays abstract.
    """

    EMITS: ClassVar[frozenset[str]] = frozenset()
    RECV_GROUPS: ClassVar[dict[str, type]] = {}
    # The typed control dataclass an instance exposes to external control
    # requests; the aggregate maps request params onto its fields generically.
    CONTROL_TYPE: ClassVar[type]

    @property
    @abstractmethod
    def type(self) -> str:
        """Behavior type identifier, set by concrete classes as a plain
        class attribute (e.g. ``type = "door"``)."""
        ...

    @property
    @abstractmethod
    def key(self) -> str: ...

    @property
    @abstractmethod
    def cab_id(self) -> int | None:
        """The cab this instance is scoped to, or ``None`` for train-wide."""
        ...

    @abstractmethod
    def apply_control(
        self, control: EquipmentControlT, *, received_at: float | None = None
    ) -> None:
        """Apply one control. ``received_at`` is the wall-clock time (POSIX
        seconds) at which the core applied an external command; ``None`` marks
        internal intent-driven applications, which carry no arrival time.
        Equipment that records command arrival uses it, e.g. STCS ATP's
        ``last_command_time``."""
        ...

    @abstractmethod
    def read_state(self) -> Any: ...

    @abstractmethod
    def reset(self) -> None: ...

    def step(self, dt: float, motion: TrainMotion) -> None:
        """Per-tick hook with an immutable motion observation; a passive
        unit keeps its asserted state unchanged."""

    def emit_intents(self) -> tuple[EquipmentIntent, ...]:
        """Level assertions of this unit's current state onto its declared
        ``EMITS`` groups; equipment wired to nothing asserts nothing."""
        return ()


class CabStateObserver(ABC):
    """Equipment that mirrors the native cab-state broadcast (§3.5).

    Only observers receive the ``all_equipments`` ``CabStateControl``
    fan-out, delivered through this method rather than ``apply_control``.
    """

    @abstractmethod
    def observe_cab_state(self, state: CabStateControl) -> None: ...


@dataclass(frozen=True, kw_only=True)
class EquipmentContext:
    """Train-scope configuration shared with equipment factories."""

    cab_facings: dict[int, int] = field(default_factory=dict)
