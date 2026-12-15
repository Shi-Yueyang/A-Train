"""Pusu ATP protection panel equipment.

A second ATP bit panel of the OBS family: the raw ``command`` string asserts
the train-in rows verbatim, the handle rows mirror the driving system's
``HandlePosition`` facts (the subscriber decides the mapping, §3.6), and the
two brake feedback rows *follow* their input signals at read time — so the
panel reports what it sees, and nothing yet acts on it (``EMITS`` is empty;
train-facing brake logic stays STCS's own). The pressure-contact and
neutral-section inputs are observed state with no consumer until a rule
needs them.

Bit layout (train-in, 8 rows; train-out, 7 rows) is documented in
obs-api.md §4.2; the OBS wire ships only the packed ``digital_out`` line.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import ClassVar

from ...controls import PusuAtpControl
from ...facts import TOPIC_HANDLE_POSITION, HandlePosition
from ...snapshots import PusuAtpSnapshot
from .base import Follow, ObsEquipment, SignalDefinition, SignalStore


class PusuAtp(ObsEquipment[PusuAtpControl]):
    """One cab's Pusu-layout ATP bit panel."""

    type = "pusu_atp"
    CONTROL_TYPE = PusuAtpControl
    SUBSCRIBES = frozenset({TOPIC_HANDLE_POSITION})

    ATP_TO_TRAIN_SIGNALS: ClassVar[tuple[SignalDefinition, ...]] = (
        SignalDefinition("emergency_brake"),
        SignalDefinition("service_brake"),
        SignalDefinition("cut_traction"),  # observed only; no cut logic yet
        SignalDefinition("hold_pressure_no"),
        SignalDefinition("hold_pressure_nc"),
        SignalDefinition("reduce_pressure_no"),
        SignalDefinition("reduce_pressure_nc"),
        SignalDefinition("neutral_section_pass"),
    )
    TRAIN_TO_ATP_SIGNALS: ClassVar[tuple[SignalDefinition, ...]] = (
        SignalDefinition("direction_handle_mutual"),
        SignalDefinition("direction_handle_forward"),
        SignalDefinition("direction_handle_backward"),
        SignalDefinition("traction_handle_traction"),
        SignalDefinition("traction_handle_brake"),
        SignalDefinition("emergency_brake_feedback", derive=Follow("emergency_brake")),
        SignalDefinition("service_brake_feedback", derive=Follow("service_brake")),
    )

    def __init__(self, key: str, *, cab_id: int) -> None:
        super().__init__(key, cab_id=cab_id)
        self._last_command: str | None = None
        self._last_command_time: float | None = None
        self._train_in = SignalStore(self.ATP_TO_TRAIN_SIGNALS, name="pusu_atp")
        self._train_out = SignalStore(
            self.TRAIN_TO_ATP_SIGNALS, resolve=self._resolve_bit, name="pusu_atp"
        )

    def _resolve_bit(self, name: str, view: Mapping[str, bool]) -> bool:
        # Panel precedence, the device's own choice: train-in bits first,
        # then the folded train-out store.
        if name in self._train_in:
            return self._train_in.get(name)
        return view.get(name, False)

    def apply_control(self, control: PusuAtpControl, *, received_at: float | None = None) -> None:
        if not isinstance(control, PusuAtpControl):
            raise ValueError("pusu_atp control is invalid")
        self._validate_signal_updates(control)
        if control.block is not None or control.unblock is not None:
            self._train_out.apply_blocks(control.block, control.unblock)
        if control.command is not None:
            self._last_command = control.command
            self._last_command_time = received_at
            self._train_in.apply_bits(control.command, "command")
        if control.train_out_signal is not None:
            self._train_out.apply_bits(control.train_out_signal, "train_out_signal")
        if control.train_in_signals is not None:
            self._train_in.apply_named(control.train_in_signals, "train_in_signals")
        if control.train_out_signals is not None:
            self._train_out.apply_named(control.train_out_signals, "train_out_signals")

    def _validate_signal_updates(self, control: PusuAtpControl) -> None:
        # Named maps validate up front so a rejected control leaves the
        # stores untouched; unblocked follow rows refuse manual assertion.
        if control.train_in_signals is not None:
            self._train_in.validate_named(control.train_in_signals, "train_in_signals")
        if control.train_out_signals is not None:
            blocked_after = self._train_out.blocked_after(control.block, control.unblock)
            self._train_out.validate_named(
                control.train_out_signals, "train_out_signals", blocked_after=blocked_after
            )

    def receive_fact(self, topic: str, fact: object) -> None:
        """Mirror the driving handles onto this panel's rows."""

        if not isinstance(fact, HandlePosition):
            raise ValueError(f"pusu_atp received unexpected fact on {topic!r}: {fact!r}")
        if fact.mode not in ("traction", "off", "brake"):
            raise ValueError(f"invalid driving mode feedback: {fact.mode!r}")
        if fact.direction not in ("forward", "off", "backward"):
            raise ValueError(f"invalid driving direction feedback: {fact.direction!r}")
        self._train_out.set_if_known("direction_handle_forward", fact.direction == "forward")
        self._train_out.set_if_known("direction_handle_backward", fact.direction == "backward")
        # The zero position is the mutual-use state: no direction committed.
        self._train_out.set_if_known("direction_handle_mutual", fact.direction == "off")
        self._train_out.set_if_known("traction_handle_traction", fact.mode == "traction")
        self._train_out.set_if_known("traction_handle_brake", fact.mode == "brake")

    @property
    def train_in_states(self) -> dict[str, bool]:
        return dict(self._train_in.values)

    @property
    def train_out_states(self) -> dict[str, bool]:
        return self._train_out.effective()

    def read_state(self) -> PusuAtpSnapshot:
        effective = self._train_out.effective()
        return PusuAtpSnapshot(
            last_command=self._last_command,
            last_command_time=self._last_command_time,
            train_out_signal=self._train_out.pack(effective),
            train_in_states=self._train_in.rows(),
            train_out_states=self._train_out.rows(effective),
        )

    def reset(self) -> None:
        self._last_command = None
        self._last_command_time = None
        self._train_in.reset()
        self._train_out.reset()
