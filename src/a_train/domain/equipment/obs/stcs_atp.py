"""STCS ATP protection state and train-output feedback.

The component maintains two protocol bit maps as family ``SignalStore``s.
Train-in bits are asserted verbatim by the ATP ``command`` string. The
train-out store keeps only what has been *asserted* into it (door, cab,
driving-handle, and switch-box mirrors, operator panels, and settled blocks);
``derive`` declares STCS's own internal logic -- boolean operations over
signals the component already holds -- and the store folds it at read time, so
mutation paths carry no recompute obligation. Duo and solo variants differ
only by their tables.

A derived row is *blockable*: blocking settles its current derived value into
the store (the one timing decision in the component) and takes it out of the
read-time fold, so operator ``train_out_signal`` assertions stick; unblocking
lets the rule shine through again immediately.

The train-in ``c2_authorized`` bit is mirrored to the cab's switch box as a
live level every pass (that box input is an authorization *wire*, not a knob;
manual writes to it hold only behind an
``obs_stcs_atp_duo_<cab> -> switch_box_<cab>`` cut).
"""

from __future__ import annotations

from collections.abc import Mapping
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
from ...snapshots import StcsAtpSnapshot
from ..base import (
    TARGET_TRAIN,
    CabStateObserver,
    EquipmentIntent,
)
from .base import (
    Invert,
    Nand,
    ObsEquipment,
    Or,
    SignalDefinition,
    SignalStore,
)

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

    def __init__(self, key: str, *, cab_id: int) -> None:
        super().__init__(key, cab_id=cab_id)
        self._last_command: str | None = None
        self._last_command_time: float | None = None
        self._handles: dict[int, tuple[str, str]] = {}
        self._train_in = SignalStore(self.ATP_TO_TRAIN_SIGNALS, name="stcs_atp")
        self._train_out = SignalStore(
            self.TRAIN_TO_ATP_SIGNALS, resolve=self._resolve_bit, name="stcs_atp"
        )

    def _resolve_bit(self, name: str, view: Mapping[str, bool]) -> bool:
        # The family owns the algebra and the fold; STCS only supplies name
        # precedence: train-in bits first, then the folded train-out store.
        if name in self._train_in:
            return self._train_in.get(name)
        return view.get(name, False)

    def apply_control(self, control: StcsAtpControl, *, received_at: float | None = None) -> None:
        if not isinstance(control, StcsAtpControl):
            raise ValueError("stcs_atp control is invalid")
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

    def _validate_signal_updates(self, control: StcsAtpControl) -> None:
        # Named-map validation runs up front for all paths so a rejected
        # request never leaves the stores partially updated; derived
        # train-out rows may only be asserted while (about to be) blocked.
        if control.train_in_signals is not None:
            self._train_in.validate_named(control.train_in_signals, "train_in_signals")
        if control.train_out_signals is not None:
            blocked_after = self._train_out.blocked_after(control.block, control.unblock)
            self._train_out.validate_named(
                control.train_out_signals, "train_out_signals", blocked_after=blocked_after
            )

    def _set_train_out_state(self, name: str, value: bool) -> None:
        self._train_out.set_if_known(name, value)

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

    def emit_intents(self) -> tuple[EquipmentIntent, ...]:
        intents: list[EquipmentIntent] = []

        if self._train_in.get("cut_off_traction") is True:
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
            if self._train_in.get("emergency_brake_1") is False:
                intents.append(
                    EquipmentIntent(
                        source=self._key,
                        target=TARGET_TRAIN,
                        payload=DriverControl(brake=0.7),
                    )
                )
            if self._train_in.get("emergency_brake_2") is False:
                intents.append(
                    EquipmentIntent(
                        source=self._key,
                        target=TARGET_TRAIN,
                        payload=DriverControl(brake=0.7),
                    )
                )
            if self._train_in.get("maximum_service_brake_7") is False:
                intents.append(
                    EquipmentIntent(
                        source=self._key,
                        target=TARGET_TRAIN,
                        payload=DriverControl(brake=0.7),
                    )
                )
            if self._train_in.get("service_brake_4") is True:
                intents.append(
                    EquipmentIntent(
                        source=self._key,
                        target=TARGET_TRAIN,
                        payload=DriverControl(brake=0.4),
                    )
                )
            if self._train_in.get("service_brake_1") is True:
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
        if "c2_authorized" in self._train_in:
            intents.append(
                EquipmentIntent(
                    source=self._key,
                    target=TOPIC_ATP_C2_AUTHORIZATION,
                    payload=AtpC2Authorization(
                        cab_id=self._cab_id,
                        authorized=self._train_in.get("c2_authorized"),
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
        return dict(self._train_in.values)

    @property
    def train_out_states(self) -> dict[str, bool]:
        return self._train_out.effective()

    def read_state(self) -> StcsAtpSnapshot:
        effective = self._train_out.effective()
        return StcsAtpSnapshot(
            last_command=self._last_command,
            last_command_time=self._last_command_time,
            train_out_signal=self._train_out.pack(effective),
            train_in_states=self._train_in.rows(),
            train_out_states=self._train_out.rows(effective),
        )

    def reset(self) -> None:
        self._last_command = None
        self._last_command_time = None
        self._handles.clear()
        self._train_in.reset()
        self._train_out.reset()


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
