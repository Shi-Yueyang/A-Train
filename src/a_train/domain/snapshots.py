"""Frozen, transport-neutral snapshot types for the train world (§2.6, §3.6).

Snapshots are read-only views produced by the train aggregate. They contain
only scalar values, immutable tuples, and frozen nested dataclasses; they never
expose a mutable internal object. Cab activation is native train state and is
reported per configured cab in ``TrainSnapshot.cabs``. Equipment state (doors,
BTM) is represented as individually addressed entries, so new equipment can be
added without changing TrainSnapshot.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class CabSnapshot:
    """Read-only view of one cab's key, activation state, and track facing."""

    cab_id: int
    active: bool = False
    key: bool = False
    facing: str = "forward"


@dataclass(frozen=True)
class DoorSnapshot:
    """Read-only view of the train door state."""

    state: str = "closed"


@dataclass(frozen=True)
class BtmSnapshot:
    """Read-only view of the BTM equipment for one cab/train.

    The BTM payload is opaque bytes; this snapshot reports its base64 form and
    the total delivered count.
    """

    cab_id: int = 0
    payload_b64: str | None = None
    received_count: int = 0


@dataclass(frozen=True)
class DrivingControlOption:
    """One selectable driving control mode with its operator-facing label
    and the target fields that mode consumes (empty for manual)."""

    value: str
    label: str
    targets: tuple[str, ...] = ()


@dataclass(frozen=True)
class DrivingSystemSnapshot:
    """Read-only view of one cab's driving system and active control.

    ``mode`` is ``"traction"`` / ``"off"`` / ``"brake"``, ``direction`` is
    ``"forward"`` / ``"off"`` / ``"backward"`` (cab-relative), and
    ``acceleration`` is the effective handle effort in ``[0.0, 1.0]``.
    Manual handle positions are retained separately while a control law
    operates the effective handles. ``control_options`` carries the full
    selectable list — manual plus every registered control law, each with
    its label and declared targets — so clients build their controls from
    published state rather than a hard-coded copy; ``law`` names the
    currently armed speed-planning control law, or ``None`` in manual mode.
    """

    cab_id: int = 0
    facing: str = "forward"
    mode: str = "off"
    direction: str = "off"
    acceleration: float = 0.0
    control_mode: str = "manual"
    target_speed: float | None = None
    target_position: float | None = None
    max_speed: float | None = None
    speed_gain: float | None = None
    manual_mode: str = "off"
    manual_direction: str = "off"
    manual_acceleration: float = 0.0
    law: str | None = None
    control_options: tuple[DrivingControlOption, ...] = ()


@dataclass(frozen=True)
class LocoSigSnapshot:
    """Read-only view of one cab's loco-signaling (track-circuit) reader.

    ``None`` means the reader has not been set since reset; an empty
    ``carry_frequency`` is a real level: no carrier (no-code section).
    ``low_frequencies`` and ``carry_frequencies`` carry the full closed
    choice tables, so clients build their selectors from published state
    rather than a hard-coded copy (like the driving system's
    ``control_options``).
    """

    cab_id: int = 0
    low_frequency: str | None = None
    carry_frequency: str | None = None
    low_frequencies: tuple[str, ...] = ()
    carry_frequencies: tuple[str, ...] = ()


@dataclass(frozen=True)
class SwitchBoxSnapshot:
    """Read-only view of one cab's system-selection switch box state."""

    cab_id: int
    position: str
    c2_authorized: bool = False
    cbtc_authorized: bool = False


@dataclass(frozen=True)
class SignalState:
    """One named boolean signal, ordered by bit index in its snapshot list.

    ``blockable`` marks signals whose value the simulator derives from other
    state and whose derivation the equipment API can freeze; ``blocked``
    reports that a freeze is currently active. Both are ``False`` for plain
    asserted signals.
    """

    name: str
    value: bool
    blockable: bool = False
    blocked: bool = False


@dataclass(frozen=True)
class StcsAtpSnapshot:
    """Read-only view of the ATP protection equipment state.

    ``train_in_states`` and ``train_out_states`` list every decoded signal by
    name in bit order; ``train_out_signal`` is the same train-out state as one
    bit string, ``last_command`` the raw last ATP assertion, and
    ``last_command_time`` the wall-clock time (POSIX seconds) at which the
    core applied that assertion (``None`` until the first command). Derived
    train-out signals report their ``blockable``/``blocked`` state per
    :class:`SignalState`.
    """

    last_command: str | None = None
    last_command_time: float | None = None
    train_out_signal: str = ""
    train_in_states: tuple[SignalState, ...] = ()
    train_out_states: tuple[SignalState, ...] = ()


@dataclass(frozen=True)
class PusuAtpSnapshot:
    """Read-only view of the Pusu ATP panel state.

    Same shape as :class:`StcsAtpSnapshot`: packed raw command plus named
    in/out rows with block state; the OBS wire ships only ``digital_out``
    from ``train_out_signal``.
    """

    last_command: str | None = None
    last_command_time: float | None = None
    train_out_signal: str = ""
    train_in_states: tuple[SignalState, ...] = ()
    train_out_states: tuple[SignalState, ...] = ()


@dataclass(frozen=True)
class EquipmentSnapshot:
    """Read-only state for one uniquely addressed equipment instance.

    ``key`` is the transport-neutral REST address; ``cab_id`` carries the
    owning cab for cab-scoped equipment (BTM, driving systems, STCS ATP) and
    is ``None`` for train-level instances such as doors.
    """

    type: str
    key: str
    state: Any
    cab_id: int | None = None


@dataclass(frozen=True)
class LinkCutSnapshot:
    """One cut physical wire: intents from ``source`` reaching ``target`` drop."""

    source: str
    target: str


@dataclass(frozen=True)
class ControlField:
    """One settable field of an equipment instance's control surface.

    Generated from the instance's declared ``CONTROL_TYPE`` dataclass:
    ``type`` is the Python field kind as published text (``"str"``,
    ``"int"``, ``"float"``, ``"bool"``, ``"bytes"``, ``"tuple"``, ``"dict"``),
    ``required`` marks fields with no default, and ``wire`` names a transport
    coercion the adapter applies before submitting (``"base64"``).
    """

    name: str
    type: str
    required: bool
    wire: str | None = None


@dataclass(frozen=True)
class TrainSnapshot:
    """Read-only view of a single train at a point in simulation time.

    Physical fields keep their names and meanings across versions. Cab
    activation is native train state exposed as one entry per configured cab.
    ``direction`` is derived from the current speed sign: ``"forward"``,
    ``"backward"``, or ``"stopped"`` at zero speed. ``drive_demand`` is the
    held legacy lever and has no effect while any driving system is engaged
    (the engaged driving system overwrites it). Equipment state is a stable
    tuple of individually addressed entries. ``link_cuts`` lists the cut
    physical wires (equipment fault wiring, §3.7), sorted by source and target.
    """

    train_id: str
    cabs: tuple[CabSnapshot, ...] = ()
    speed: float = 0.0
    acceleration: float = 0.0
    position: float = 0.0
    direction: str = "stopped"
    drive_demand: float = 0.0
    equipment: tuple[EquipmentSnapshot, ...] = field(default_factory=tuple)
    link_cuts: tuple[LinkCutSnapshot, ...] = field(default_factory=tuple)
