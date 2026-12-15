"""Typed domain controls shared by trains, equipment, and intents."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class DoorControl:
    command: str


@dataclass(frozen=True)
class BtmControl:
    # ``wire`` metadata names the transport coercions the API adapter applies
    # (base64 text -> bytes; the ``telegram`` JSON alternative encodes to the
    # same bytes; docs/btm-telegram.md). The domain value is always ``bytes``.
    data: bytes = field(metadata={"wire": "base64", "wire_json_alt": "telegram"})
    cab_id: int | None = None


@dataclass(frozen=True)
class LocoSigControl:
    """A loco-signaling reader's coding state update.

    Both fields are optional; at least one must be set. ``low_frequency`` is
    one of the loco-signaling low-frequency code names, ``carry_frequency``
    one of the carrier names — the empty string means no carrier (no-code
    section).
    """

    low_frequency: str | None = None
    carry_frequency: str | None = None


@dataclass(frozen=True)
class CabStateControl:
    """Native state observed by equipment associated with one cab."""

    cab_id: int
    active: bool
    key_inserted: bool


@dataclass(frozen=True)
class StcsAtpControl:
    """The operator-writable surface of one STCS ATP instance (§3.5).

    Every field is optional; ``None`` leaves that state unchanged. Peer
    equipment state (doors, handles, switch boxes) is NOT part of this
    control: it arrives as facts on the intent bus, interpreted by the
    instance's ``receive_fact`` (§3.6), so this type is exactly the
    externally settable contract the REST/WebSocket and ATP adapters see.

    ``command`` is the raw ATP-to-train bit string. ``train_out_signal`` is
    a raw train-to-ATP bit assertion from the API; the simulator re-derives
    state-derived feedback bits after applying it unless a bit is blocked, so
    unblocked derived bits keep reflecting real train state and blocked or
    train-originated bits persist as asserted.
    ``block``/``unblock`` freeze or resume the simulator's derivation of the
    named derived train-out signals (all-or-nothing validation).
    """

    command: str | None = field(default=None, metadata={"atp_command": True})
    train_out_signal: str | None = None
    train_in_signals: dict[str, bool] | None = None
    train_out_signals: dict[str, bool] | None = None
    block: tuple[str, ...] | None = None
    unblock: tuple[str, ...] | None = None


@dataclass(frozen=True)
class PusuAtpControl:
    """The operator-writable surface of one Pusu ATP instance.

    The same raw-panel contract as STCS ATP (§3.5): ``command`` is the raw
    ATP-to-train bit string asserting the panel inputs, ``train_out_signal``
    a packed train-to-ATP assertion, the named maps sparse per-signal
    updates (derived output rows only while blocked), and ``block``/
    ``unblock`` freeze or resume the follow rules.
    """

    command: str | None = field(default=None, metadata={"atp_command": True})
    train_out_signal: str | None = None
    train_in_signals: dict[str, bool] | None = None
    train_out_signals: dict[str, bool] | None = None
    block: tuple[str, ...] | None = None
    unblock: tuple[str, ...] | None = None


@dataclass(frozen=True)
class SwitchBoxControl:
    """A cab switch-box state update (operator surface; the ATP
    authorization wire arrives as an ``AtpC2Authorization`` fact)."""

    position: str | None = None
    c2_authorized: bool | None = None
    cbtc_authorized: bool | None = None


@dataclass(frozen=True, kw_only=True)
class DrivingSystemControl:
    """Driving control law selection, targets, and manual handles of one
    cab's driving system. ``control_mode`` is ``"manual"`` or a registered
    control law name; law targets must be declared by that law. The ATP
    traction cut arrives as a ``TractionCut`` fact (§3.6), never through
    this control."""

    control_mode: str | None = None
    mode: str | None = None
    direction: str | None = None
    acceleration: float | None = None
    target_speed: float | None = None
    target_position: float | None = None
    max_speed: float | None = None
    speed_gain: float | None = None


@dataclass(frozen=True, kw_only=True)
class DriverControl:
    """A driving system's resolved request to the train, in track-relative
    terms. ``traction`` is signed (positive pulls toward increasing position)
    and scaled by the traction limit; ``brake`` opposes the current motion
    and is scaled by the deceleration limit. Emitted by equipment intents,
    never by adapters.
    """

    cab_id: int | None = None
    traction: float = 0.0
    brake: float = 0.0


@dataclass(frozen=True, kw_only=True)
class TrainControl:
    cab_id: int | None = None
    drive_demand: float | None = None
    active: bool | None = None
    key: bool | None = None


EquipmentControl = (
    DoorControl
    | BtmControl
    | LocoSigControl
    | StcsAtpControl
    | PusuAtpControl
    | DrivingSystemControl
    | SwitchBoxControl
)
Control = EquipmentControl | CabStateControl | TrainControl | DriverControl
