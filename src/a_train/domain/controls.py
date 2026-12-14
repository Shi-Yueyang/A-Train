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
class CabStateControl:
    """Native state observed by equipment associated with one cab."""

    cab_id: int
    active: bool
    key_inserted: bool


@dataclass(frozen=True)
class StcsAtpControl:
    """The complete writable surface of one ``obs_stcs_atp_duo_<cab_id>`` instance.

    Every field is optional; ``None`` leaves that state unchanged. ``command``
    is the raw ATP-to-train bit string; the door fields are observed door
    state fed back by the doors through the intent resolver. The handle
    fields are one driving system's full handle state, asserted per cab
    through the intent resolver; STCS projects the handle positions onto its
    direction/traction mirror bits at ingest. ``train_out_signal`` is a raw
    train-to-ATP bit assertion from the API; the simulator re-derives
    state-derived feedback bits after applying it unless a bit is blocked, so
    unblocked derived bits keep reflecting real train state and blocked or
    train-originated bits persist as asserted.
    ``block``/``unblock`` freeze or resume the simulator's derivation of the
    named derived train-out signals (all-or-nothing validation). ``system_switch``
    is one switch box position assert, delivered through the stcs_atp feedback
    group and mirrored to the matching cab's one-hot ``system_switch_*`` bits.
    ``analogue_out`` is a sparse channel-index to value update of the
    instance's numeric feedback array (indices beyond ``analogue_channels``
    are rejected).
    """

    command: str | None = None
    left_door_open: bool | None = None
    right_door_open: bool | None = None
    cab_id: int | None = None
    direction: str | None = None
    mode: str | None = None
    train_out_signal: str | None = None
    train_in_signals: dict[str, bool] | None = None
    train_out_signals: dict[str, bool] | None = None
    block: tuple[str, ...] | None = None
    unblock: tuple[str, ...] | None = None
    system_switch: str | None = None
    analogue_out: dict[int, float] | None = field(default=None, metadata={"keys": "int"})


@dataclass(frozen=True)
class SwitchBoxControl:
    """A cab switch-box state update."""

    cab_id: int | None = None
    position: str | None = None
    c2_authorized: bool | None = None
    cbtc_authorized: bool | None = None


@dataclass(frozen=True, kw_only=True)
class DrivingSystemControl:
    """Driving control law selection, targets, and manual handles of one
    cab's driving system. ``control_mode`` is ``"manual"`` or a registered
    control law name; law targets must be declared by that law."""

    cab_id: int | None = None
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
    DoorControl | BtmControl | StcsAtpControl | DrivingSystemControl | SwitchBoxControl
)
Control = EquipmentControl | CabStateControl | TrainControl | DriverControl
