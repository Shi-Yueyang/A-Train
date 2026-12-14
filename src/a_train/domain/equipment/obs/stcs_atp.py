"""STCS ATP protection state and train-output feedback.

The component maintains two protocol bit maps. Train-in bits are asserted
verbatim by the ATP ``command`` string. The train-out map stores only what has
been *asserted* into it (door, cab, driving-handle, and switch-box mirrors,
operator panels, and settled blocks); ``derive`` declares STCS's own internal
logic -- boolean operations over signals the component already holds -- and is
evaluated as a pure fold over the store at read time, so mutation paths carry
no recompute obligation.
Duo and solo variants differ only by their tables.

A derived row is *blockable*: blocking settles its current derived value into
the store (the one timing decision in the component) and takes it out of the
read-time fold, so operator ``train_out_signal`` assertions stick; unblocking
lets the rule shine through again immediately.

The train-in ``c2_authorized`` bit is mirrored to the cab's switch box as a
live level every pass (that box input is an authorization *wire*, not a knob;
manual writes to it hold only behind an
``obs_stcs_atp_duo_<cab> -> switch_box_<cab>`` cut).

``analogue_out`` is a fixed-length numeric feedback array (configurable
channel count, zero at startup); channels are written sparsely through the
``analogue_out`` control and it ships on the OBS wire beside ``digital_out``
(obs-api.md §3.1). ``simulation/reset`` re-zeroes it.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import ClassVar

from ...controls import (
    CabStateControl,
    DriverControl,
    StcsAtpControl,
    TrainControl,
)
from ...facts import (
    TOPIC_ATP_C2_AUTHORIZATION,
    TOPIC_BOX_SELECTION,
    TOPIC_DOOR_STATE,
    TOPIC_HANDLE_POSITION,
    TOPIC_TRACTION_CUT,
    AtpC2Authorization,
    BoxSelection,
    DoorState,
    HandlePosition,
    TractionCut,
)
from ...snapshots import SignalState, StcsAtpSnapshot
from ..base import (
    TARGET_TRAIN,
    CabStateObserver,
    EquipmentIntent,
)
from .base import ObsEquipment


@dataclass(frozen=True)
class Invert:
    """Derived train-out signal: ``not`` one named signal of either map."""

    source: str


@dataclass(frozen=True)
class Or:
    """Derived train-out signal: ``any of`` the named signals."""

    sources: tuple[str, ...]


@dataclass(frozen=True)
class Nand:
    """Derived train-out signal: high unless all named signals are high."""

    sources: tuple[str, ...]


@dataclass(frozen=True)
class SignalDefinition:
    """One named boolean signal at a protocol-defined bit position.

    ``derive`` declares the rule that derives this bit's value at read time;
    rows without a rule are plain asserted signals the operator owns.
    """

    name: str
    default: bool = False
    derive: Invert | Or | Nand | None = None

    @property
    def blockable(self) -> bool:
        return self.derive is not None


# Train-out signals the simulator derives from other state. Duo and solo
# variants share these rows; a future variant declares its own derivations.
_EB1_FEEDBACK = SignalDefinition(
    "emergency_brake_1_inner_feedback", derive=Invert("emergency_brake_1")
)
_EB2_FEEDBACK = SignalDefinition(
    "emergency_brake_2_inner_feedback", derive=Invert("emergency_brake_2")
)
_EB_FEEDBACK = SignalDefinition(
    "emergency_brake_feedback", derive=Nand(("emergency_brake_1", "emergency_brake_2"))
)
_SB7_FEEDBACK = SignalDefinition(
    "service_brake_7_feedback", derive=Invert("maximum_service_brake_7")
)
_TURNBACK_ACTIVATION_FEEDBACK = SignalDefinition(
    "turnback_activation_feedback", derive=Invert("turnback_activation")
)
_SLEEP = SignalDefinition("sleep_signal", derive=Invert("cab_activation"))

# The CBTC device's "I am in control" wire to the C2 ATP TIU. On a real train
# the CBTC onboard unit drives it beside the box's CBTC-authorization wire;
# the bench has no device instance wired to A-Train, so the row follows the
# CBTC control pair the fitted switch box feeds — arming the box arms this
# wire, and de-authorizing drops both. The ATP reads it only in the CBTC-level
# authorization branch (CVC-Noir level_transfer_proc.c:678-689: output low
# while this is high); the C2-level drop at the latch (:665-676) ignores it,
# so a derived high can never block the handover. Derived => blockable:
# operators may block and force the row for standalone tests.
_CBTC_AUTH_COMMAND = SignalDefinition(
    "cbtc_authorized_command",
    derive=Or(("c2_control_state_2_1", "c2_control_state_2_2")),
)

# Handle-mirror rows are asserted at ingest from the driving system's feedback
# intent (see ``_apply_handle_feedback``), not derived from STCS's own signal
# maps: plain signals, ``blockable`` false, and the freeze lever is the
# physical wire cut ``driving_system_<cab> -> obs_stcs_atp_duo_<cab>`` (§3.7).
# The forward pair are duplicate bit wires of a single signal — both rows
# always carry one value; the ``_1``/``_2`` suffix is not a cab index.
_DIRECTION_FORWARD_1 = SignalDefinition("direction_handle_forward_1")
_DIRECTION_FORWARD_2 = SignalDefinition("direction_handle_forward_2")
_DIRECTION_BACKWARD = SignalDefinition("direction_handle_backward")
_HANDLE_TRACTION = SignalDefinition("traction_handle_traction")
_HANDLE_BRAKE = SignalDefinition("traction_handle_brake")


class StcsAtpBase(ObsEquipment[StcsAtpControl], CabStateObserver):
    """Shared lifecycle and feedback behavior for STCS ATP variants."""

    CONTROL_TYPE = StcsAtpControl
    EMITS = frozenset({TARGET_TRAIN, TOPIC_TRACTION_CUT, TOPIC_ATP_C2_AUTHORIZATION})
    SUBSCRIBES = frozenset({TOPIC_DOOR_STATE, TOPIC_HANDLE_POSITION, TOPIC_BOX_SELECTION})
    ATP_TO_TRAIN_SIGNALS: ClassVar[tuple[SignalDefinition, ...]]
    TRAIN_TO_ATP_SIGNALS: ClassVar[tuple[SignalDefinition, ...]]

    def __init__(self, key: str, *, cab_id: int, analogue_channels: int = 0) -> None:
        if isinstance(analogue_channels, bool) or not isinstance(analogue_channels, int):
            raise ValueError("stcs_atp analogue_channels must be an integer")
        if analogue_channels < 0:
            raise ValueError("stcs_atp analogue_channels must not be negative")
        super().__init__(key, cab_id=cab_id)
        self._analogue_channels = analogue_channels
        self._analogue_out: tuple[float, ...] = (0.0,) * analogue_channels
        self._last_command: str | None = None
        self._last_command_time: float | None = None
        self._handles: dict[int, tuple[str, str]] = {}
        self._blocked: set[str] = set()
        self._train_out_states = {
            signal.name: signal.default for signal in self.TRAIN_TO_ATP_SIGNALS
        }
        self._train_in_states = {
            signal.name: signal.default for signal in self.ATP_TO_TRAIN_SIGNALS
        }

    def apply_control(self, control: StcsAtpControl, *, received_at: float | None = None) -> None:
        if not isinstance(control, StcsAtpControl):
            raise ValueError("stcs_atp control is invalid")
        self._validate_signal_updates(control)
        if control.block is not None or control.unblock is not None:
            self._apply_blocks(control.block, control.unblock)
        if control.command is not None:
            if (
                not isinstance(control.command, str)
                or not control.command
                or any(bit not in "01" for bit in control.command)
            ):
                raise ValueError("stcs_atp command must be a non-empty string of '0' and '1'")
            self._last_command = control.command
            self._last_command_time = received_at
            for signal, bit in zip(self.ATP_TO_TRAIN_SIGNALS, control.command):
                self._train_in_states[signal.name] = bit == "1"
        if control.train_out_signal is not None:
            bits = control.train_out_signal
            if not isinstance(bits, str) or not bits or any(bit not in "01" for bit in bits):
                raise ValueError(
                    "stcs_atp train_out_signal must be a non-empty string of '0' and '1'"
                )
            for signal, bit in zip(self.TRAIN_TO_ATP_SIGNALS, bits):
                self._train_out_states[signal.name] = bit == "1"
        if control.train_in_signals is not None:
            self._train_in_states.update(control.train_in_signals)
        if control.train_out_signals is not None:
            self._train_out_states.update(control.train_out_signals)
        if control.analogue_out is not None:
            self._apply_analogue_out(control.analogue_out)

    def _apply_analogue_out(self, updates: dict[int, float]) -> None:
        if not isinstance(updates, dict) or not updates:
            raise ValueError("stcs_atp analogue_out must be a non-empty object")
        values = list(self._analogue_out)
        for index, value in updates.items():
            if isinstance(index, bool) or not isinstance(index, int):
                raise ValueError(
                    f"stcs_atp analogue_out keys must be channel indices, got {index!r}"
                )
            if not 0 <= index < len(values):
                raise ValueError(
                    f"stcs_atp analogue_out channel index out of range: {index} "
                    f"(instance has {len(values)} channels)"
                )
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"stcs_atp analogue_out values must be numbers, got {value!r}")
            if not math.isfinite(value):
                raise ValueError(f"stcs_atp analogue_out values must be finite, got {value!r}")
            values[index] = float(value)
        self._analogue_out = tuple(values)

    def _validate_signal_updates(self, control: StcsAtpControl) -> None:
        if control.train_in_signals is not None:
            self._validate_signal_map(
                control.train_in_signals,
                self.ATP_TO_TRAIN_SIGNALS,
                "train_in_signals",
            )
        if control.train_out_signals is not None:
            definitions = {signal.name: signal for signal in self.TRAIN_TO_ATP_SIGNALS}
            self._validate_signal_map(
                control.train_out_signals,
                self.TRAIN_TO_ATP_SIGNALS,
                "train_out_signals",
            )
            blocked_after = (self._blocked | set(control.block or ())) - set(control.unblock or ())
            for name in control.train_out_signals:
                if definitions[name].blockable and name not in blocked_after:
                    raise ValueError(
                        f"derived stcs_atp signal must be blocked before manual update: {name}"
                    )

    @staticmethod
    def _validate_signal_map(
        updates: dict[str, bool], definitions: tuple[SignalDefinition, ...], field: str
    ) -> None:
        if not isinstance(updates, dict) or not updates:
            raise ValueError(f"stcs_atp {field} must be a non-empty object")
        names = {signal.name for signal in definitions}
        for name, value in updates.items():
            if name not in names:
                raise ValueError(f"unknown stcs_atp signal in {field}: {name}")
            if not isinstance(value, bool):
                raise ValueError(f"stcs_atp {field} values must be booleans")

    def _apply_blocks(self, block: tuple[str, ...] | None, unblock: tuple[str, ...] | None) -> None:
        block_names = tuple(block or ())
        unblock_names = tuple(unblock or ())
        for name in block_names + unblock_names:
            if not self._train_out_definition(name).blockable:
                raise ValueError(f"stcs_atp signal is not blockable: {name}")
        if block_names:
            settled = self._effective_train_out_states()
            for name in block_names:
                # Only a newly blocked row settles: re-blocking keeps an
                # already-frozen (possibly manual) value untouched.
                if name not in self._blocked:
                    self._train_out_states[name] = settled[name]
        self._blocked.update(block_names)
        self._blocked.difference_update(unblock_names)

    def _train_out_definition(self, name: str) -> SignalDefinition:
        for definition in self.TRAIN_TO_ATP_SIGNALS:
            if definition.name == name:
                return definition
        raise ValueError(f"unknown stcs_atp signal: {name}")

    def _set_train_out_state(self, name: str, value: bool) -> None:
        if name in self._train_out_states:
            self._train_out_states[name] = value

    def observe_cab_state(self, state: CabStateControl) -> None:
        if state.cab_id != self._cab_id:
            return
        self._set_train_out_state("cab_activation", state.active)
        self._set_train_out_state("key_activation", state.key_inserted)

    def receive_fact(self, topic: str, fact: object) -> None:
        """Map peer facts onto this panel's bits — our interpretation only.

        Door/handle/box facts arrive in the producer's vocabulary; which
        signal-table row each one drives is declared here, mirroring the
        read-time derivation rows (§3.6). Rows absent from a variant's
        table are ignored via the store guard.
        """

        if isinstance(fact, DoorState):
            if fact.side == "left":
                self._set_train_out_state("door_state_1", fact.open)
            elif fact.side == "right":
                self._set_train_out_state("door_state_2", fact.open)
            else:
                raise ValueError(f"unknown door side: {fact.side!r}")
            return
        if isinstance(fact, HandlePosition):
            self._apply_handle_position(fact)
            return
        if isinstance(fact, BoxSelection):
            self._apply_box_selection(fact)
            return
        raise ValueError(f"stcs_atp received unexpected fact on {topic!r}: {fact!r}")

    def _apply_handle_position(self, fact: HandlePosition) -> None:
        mode, direction = fact.mode, fact.direction
        if mode not in ("traction", "off", "brake"):
            raise ValueError(f"invalid driving mode feedback: {mode!r}")
        if direction not in ("forward", "off", "backward"):
            raise ValueError(f"invalid driving direction feedback: {direction!r}")
        self._handles[fact.cab_id] = (mode, direction)

        self._set_train_out_state("direction_handle_forward_1", direction == "forward")
        self._set_train_out_state("direction_handle_forward_2", direction == "forward")
        self._set_train_out_state("direction_handle_backward", direction == "backward")
        self._set_train_out_state("traction_handle_traction", mode == "traction")
        self._set_train_out_state("traction_handle_brake", mode == "brake")

    def _apply_box_selection(self, fact: BoxSelection) -> None:
        if fact.position not in ("c2", "auto", "cbtc"):
            raise ValueError(f"invalid system switch position feedback: {fact.position!r}")
        # One-hot mirror of a fitted cab box, plus the box's control-state
        # pair outputs on this panel's rows.
        self._set_train_out_state("system_switch_c2", fact.position == "c2")
        self._set_train_out_state("system_switch_auto", fact.position == "auto")
        self._set_train_out_state("system_switch_cbtc", fact.position == "cbtc")
        self._set_train_out_state("c2_control_state_1_1", fact.c2_pair)
        self._set_train_out_state("c2_control_state_1_2", fact.c2_pair)
        self._set_train_out_state("c2_control_state_2_1", fact.cbtc_pair)
        self._set_train_out_state("c2_control_state_2_2", fact.cbtc_pair)

    def _effective_train_out_states(self) -> dict[str, bool]:
        """The train-out map as seen by every reader.

        The store keeps asserted values; unblocked derived rows are folded
        over it in table (declaration) order, so a rule may reference an
        earlier output row as well as any train-in bit. Pure: derives on
        read, mutates nothing.
        """
        out = dict(self._train_out_states)
        for definition in self.TRAIN_TO_ATP_SIGNALS:
            if definition.derive is not None and definition.name not in self._blocked:
                out[definition.name] = self._evaluate(definition.derive, out)
        return out

    def _evaluate(self, rule: Invert | Or | Nand, out: dict[str, bool]) -> bool:
        if isinstance(rule, Invert):
            return not self._bit(rule.source, out)
        if isinstance(rule, Nand):
            return not all(self._bit(source, out) for source in rule.sources)
        return any(self._bit(source, out) for source in rule.sources)

    def _bit(self, name: str, out: dict[str, bool]) -> bool:
        if name in self._train_in_states:
            return self._train_in_states[name]
        return out.get(name, False)

    def emit_intents(self) -> tuple[EquipmentIntent, ...]:
        intents: list[EquipmentIntent] = []

        if self._train_in_states.get("cut_off_traction", False) is True:
            intents.extend(
                (
                    EquipmentIntent(
                        source=self._key,
                        target=TOPIC_TRACTION_CUT,
                        payload=TractionCut(cab_id=self._cab_id, cut=True),
                    ),
                    EquipmentIntent(
                        source=self._key,
                        target=TARGET_TRAIN,
                        payload=TrainControl(drive_demand=0.0),
                    ),
                )
            )
            if self._train_in_states.get("emergency_brake_1", False) is False:
                intents.append(
                    EquipmentIntent(
                        source=self._key,
                        target=TARGET_TRAIN,
                        payload=DriverControl(brake=0.7),
                    )
                )
            if self._train_in_states.get("emergency_brake_2", False) is False:
                intents.append(
                    EquipmentIntent(
                        source=self._key,
                        target=TARGET_TRAIN,
                        payload=DriverControl(brake=0.7),
                    )
                )
            if self._train_in_states.get("maximum_service_brake_7", False) is False:
                intents.append(
                    EquipmentIntent(
                        source=self._key,
                        target=TARGET_TRAIN,
                        payload=DriverControl(brake=0.7),
                    )
                )
            if self._train_in_states.get("service_brake_4", False) is True:
                intents.append(
                    EquipmentIntent(
                        source=self._key,
                        target=TARGET_TRAIN,
                        payload=DriverControl(brake=0.4),
                    )
                )
            if self._train_in_states.get("service_brake_1", False) is True:
                intents.append(
                    EquipmentIntent(
                        source=self._key,
                        target=TARGET_TRAIN,
                        payload=DriverControl(brake=0.1),
                    )
                )
        # The box's c2_authorized input is a wire driven by this component's
        # authorization output — mirror the live level every pass (asserting
        # only while high made the drop at a level-transfer latch invisible to
        # the box; see the CBTC-cannot-become-exclusively-authorized deadlock).
        if "c2_authorized" in self._train_in_states:
            intents.append(
                EquipmentIntent(
                    source=self._key,
                    target=TOPIC_ATP_C2_AUTHORIZATION,
                    payload=AtpC2Authorization(
                        cab_id=self._cab_id,
                        authorized=self._train_in_states["c2_authorized"],
                    ),
                )
            )

        intents.extend(self._emit_variant_intents())

        return tuple(intents)

    def _emit_variant_intents(self) -> tuple[EquipmentIntent, ...]:
        """Allow a variant to emit additional train-facing intents."""
        return ()

    @property
    def train_in_states(self) -> dict[str, bool]:
        return self._train_in_states.copy()

    @property
    def train_out_states(self) -> dict[str, bool]:
        return self._effective_train_out_states()

    def read_state(self) -> StcsAtpSnapshot:
        effective = self._effective_train_out_states()
        train_out = tuple(
            SignalState(
                name=definition.name,
                value=effective[definition.name],
                blockable=definition.blockable,
                blocked=definition.name in self._blocked,
            )
            for definition in self.TRAIN_TO_ATP_SIGNALS
        )
        return StcsAtpSnapshot(
            last_command=self._last_command,
            last_command_time=self._last_command_time,
            train_out_signal="".join("1" if signal.value else "0" for signal in train_out),
            analogue_out=self._analogue_out,
            train_in_states=tuple(
                SignalState(name=name, value=self._train_in_states[name])
                for name in (signal.name for signal in self.ATP_TO_TRAIN_SIGNALS)
            ),
            train_out_states=train_out,
        )

    def reset(self) -> None:
        self._last_command = None
        self._last_command_time = None
        self._analogue_out = (0.0,) * self._analogue_channels
        self._handles.clear()
        self._blocked.clear()
        self._train_in_states = {
            signal.name: signal.default for signal in self.ATP_TO_TRAIN_SIGNALS
        }
        self._train_out_states = {
            signal.name: signal.default for signal in self.TRAIN_TO_ATP_SIGNALS
        }


class StcsAtpDuo(StcsAtpBase):
    """Duo STCS ATP signal layout."""

    type = "obs_stcs_atp_duo"
    ATP_TO_TRAIN_SIGNALS = (
        SignalDefinition("emergency_brake_1"),
        SignalDefinition("emergency_brake_2"),
        SignalDefinition("maximum_service_brake_7"),
        SignalDefinition("ato_enable"),
        SignalDefinition("turnback_activation"),
        SignalDefinition("powerless_passed_command"),
        SignalDefinition("cut_off_traction"),
        SignalDefinition("service_brake_4"),
        SignalDefinition("service_brake_1"),
        SignalDefinition("open_left_door_permit_1"),
        SignalDefinition("open_left_door_permit_2"),
        SignalDefinition("open_right_door_permit_1"),
        SignalDefinition("open_right_door_permit_2"),
        SignalDefinition("powerless_passed_select"),
        SignalDefinition("c2_authorized"),
        SignalDefinition("c2_zero_speed"),
        SignalDefinition("turnback_indicator"),
    )
    TRAIN_TO_ATP_SIGNALS = (
        _EB1_FEEDBACK,
        _EB2_FEEDBACK,
        _EB_FEEDBACK,
        _SB7_FEEDBACK,
        SignalDefinition("cab_activation"),
        _DIRECTION_FORWARD_1,
        _DIRECTION_FORWARD_2,
        _DIRECTION_BACKWARD,
        _SLEEP,
        _HANDLE_TRACTION,
        _HANDLE_BRAKE,
        SignalDefinition("turnback_button"),
        _TURNBACK_ACTIVATION_FEEDBACK,
        SignalDefinition("left_door_open_button"),
        SignalDefinition("right_door_open_button"),
        SignalDefinition("left_door_close_button"),
        SignalDefinition("right_door_close_button"),
        SignalDefinition("key_activation"),
        SignalDefinition("left_door_open_permit_feedback"),
        SignalDefinition("right_door_open_permit_feedback"),
        SignalDefinition("door_state_1"),
        SignalDefinition("door_state_2"),
        _CBTC_AUTH_COMMAND,
        SignalDefinition("c2_control_state_1_1"),
        SignalDefinition("c2_control_state_2_1"),
        SignalDefinition("system_switch_c2"),
        SignalDefinition("system_switch_auto"),
        SignalDefinition("system_switch_cbtc"),
        SignalDefinition("c2_control_state_1_2"),
        SignalDefinition("c2_control_state_2_2"),
    )


class StcsAtpSolo(StcsAtpBase):
    """C2+ATO solo STCS ATP signal layout."""

    type = "obs_stcs_atp_solo"
    ATP_TO_TRAIN_SIGNALS = (
        SignalDefinition("emergency_brake_1"),
        SignalDefinition("emergency_brake_2"),
        SignalDefinition("maximum_service_brake_7"),
        SignalDefinition("ato_enable"),
        SignalDefinition("turnback_activation"),
        SignalDefinition("powerless_passed_command"),
        SignalDefinition("cut_off_traction"),
        SignalDefinition("service_brake_4"),
        SignalDefinition("service_brake_1"),
        SignalDefinition("powerless_passed_select"),
        SignalDefinition("open_left_door_permit_1"),
        SignalDefinition("open_left_door_permit_2"),
        SignalDefinition("open_right_door_permit_1"),
        SignalDefinition("open_right_door_permit_2"),
        SignalDefinition("turnback_indicator"),
    )
    TRAIN_TO_ATP_SIGNALS = (
        _EB1_FEEDBACK,
        _EB2_FEEDBACK,
        _EB_FEEDBACK,
        _SB7_FEEDBACK,
        SignalDefinition("cab_activation"),
        _DIRECTION_FORWARD_1,
        _DIRECTION_FORWARD_2,
        _DIRECTION_BACKWARD,
        _SLEEP,
        _HANDLE_TRACTION,
        _HANDLE_BRAKE,
        SignalDefinition("turnback_button"),
        _TURNBACK_ACTIVATION_FEEDBACK,
        SignalDefinition("left_door_open_button"),
        SignalDefinition("right_door_open_button"),
        SignalDefinition("left_door_close_button"),
        SignalDefinition("right_door_close_button"),
        SignalDefinition("key_activation"),
        SignalDefinition("left_door_open_permit_feedback"),
        SignalDefinition("right_door_open_permit_feedback"),
        SignalDefinition("door_state_1"),
        SignalDefinition("door_state_2"),
    )
