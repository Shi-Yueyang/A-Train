"""Door equipment."""

from __future__ import annotations

from ..controls import DoorControl
from ..facts import TOPIC_DOOR_STATE, DoorState
from ..snapshots import DoorSnapshot
from .base import Equipment, EquipmentIntent


class Door(Equipment[DoorControl]):
    """One train door whose state changes immediately when commanded.

    It asserts its own open level on the ``door_state`` terminal; consumers
    (e.g. an ATP panel's door-state bits) decide what that means (§3.6).
    """

    type = "door"
    CONTROL_TYPE = DoorControl
    EMITS = frozenset({TOPIC_DOOR_STATE})

    def __init__(self, key: str, *, initial_state: str = "closed", side: str | None = None) -> None:
        if initial_state not in ("open", "closed"):
            raise ValueError(f"invalid initial door state: {initial_state!r}")
        if side not in (None, "left", "right"):
            raise ValueError(f"invalid door side: {side!r}")
        self._key = key
        self._side = side
        self._initial = initial_state
        self._state = initial_state

    @property
    def key(self) -> str:
        return self._key

    @property
    def cab_id(self) -> None:
        return None

    @property
    def closed(self) -> bool:
        return self._state == "closed"

    def apply_control(self, control: DoorControl, *, received_at: float | None = None) -> None:
        if not isinstance(control, DoorControl) or control.command not in ("open", "close"):
            raise ValueError("door control must be 'open' or 'close'")
        self._state = "open" if control.command == "open" else "closed"

    def read_state(self) -> DoorSnapshot:
        return DoorSnapshot(state=self._state)

    def reset(self) -> None:
        self._state = self._initial

    def emit_intents(self) -> tuple[EquipmentIntent, ...]:
        if self._side is None:
            return ()
        fact = DoorState(side=self._side, open=self._state == "open")
        return (EquipmentIntent(source=self._key, target=TOPIC_DOOR_STATE, payload=fact),)
