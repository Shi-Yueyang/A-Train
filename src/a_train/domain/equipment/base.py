"""Shared base classes and values for train-facing equipment.

``Equipment`` is the nominal lifecycle and wiring contract every equipment
class inherits, bound to its own control type (``class Door(Equipment[
DoorControl])``). Two class-level declarations make the equipment-wire
topology inspectable instead of implicit (§3.6):

- ``EMITS``: the producer-named fact terminals an instance asserts, plus
  the native ``train`` target for effort requests.
- ``SUBSCRIBES``: the fact terminals whose facts this instance interprets.

A fact states what happened at the producer's output in the producer's own
vocabulary (``domain/facts.py``); the subscriber decides what it means. The
train aggregate validates declared terminal names against ``KNOWN_TARGETS``
at construction, expands terminals to installed subscribers at delivery,
and raises on an unknown terminal or a wrong fact type, so a mis-declared
wire is a loud defect, never a silently dropped fact.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, ClassVar, Generic, TypeVar

from ..controls import CabStateControl, EquipmentControl
from ..facts import FACT_TOPICS
from ..motion import TrainMotion

EquipmentControlT = TypeVar("EquipmentControlT", bound=EquipmentControl)

# Native bus targets the aggregate resolves itself: ``train`` receives
# effort requests (driver demands, train controls), and ``all_equipments``
# broadcasts native cab state to ``CabStateObserver`` instances. Fact
# terminals come from ``FACT_TOPICS``; each is one producer's output named
# by that producer, so no source ever names a consumer.
TARGET_TRAIN = "train"
TARGET_ALL_EQUIPMENTS = "all_equipments"
KNOWN_TARGETS = frozenset(FACT_TOPICS) | frozenset({TARGET_TRAIN, TARGET_ALL_EQUIPMENTS})


@dataclass(frozen=True)
class EquipmentIntent:
    """A reference-free assertion for the train aggregate to resolve.

    ``payload`` is either a state fact (delivered to terminal subscribers
    via ``receive_fact``), an effort request to the train, or the native
    ``CabStateControl`` broadcast.
    """

    source: str
    target: str
    payload: Any


class Equipment(ABC, Generic[EquipmentControlT]):
    """Common lifecycle and wiring contract for pluggable equipment instances.

    Concrete classes inherit bound to their control type and declare their
    wiring. A class that does not implement the abstract surface cannot even
    be constructed; ``step`` and ``emit_intents`` carry neutral defaults
    because "no tick behavior" and "no asserted state" are the honest
    defaults, while ``reset`` has no neutral answer and stays abstract.
    ``receive_fact`` has a neutral answer (unsubscribed equipment never
    receives one) so it stays concrete; subscribers override and dispatch
    on the fact types of their declared ``SUBSCRIBES`` terminals.
    """

    EMITS: ClassVar[frozenset[str]] = frozenset()
    SUBSCRIBES: ClassVar[frozenset[str]] = frozenset()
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
        ``EMITS`` terminals; equipment wired to nothing asserts nothing."""
        return ()

    def receive_fact(self, topic: str, fact: Any) -> None:
        """Interpret one fact asserted on a subscribed terminal (§3.6).

        The producer only stated what happened at its own output; mapping
        it onto this device's state is entirely this device's decision.
        """

        raise NotImplementedError(
            f"{type(self).__name__} declares no subscription for terminal {topic!r}"
        )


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
