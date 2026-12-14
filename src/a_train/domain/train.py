"""Train aggregate and stable per-step update entry point (§3).

The train model owns mutable physical and control state and converts accepted
control commands into physical motion. It does not know whether a command came
from the browser, an ATP process, or a test; adapters identify the train and
cab and submit a transport-neutral command to the simulation core, which calls
the small aggregate API:

    apply_control(control)   validate + update control state (no time advance)
    set_equipment(command)   validate + update equipment state (no time advance)
    replace/add/remove_link_cuts  cut physical equipment wires (§3.7)
    step(dt)                 resolve dynamics, integrate
    get_snapshot()           construct an immutable view
    reset()                  restore configured physical state, clear runtime

The aggregate coordinates its equipment in a documented, stable order (§3.6):
apply accepted controls, resolve dynamics, then construct the snapshot.
Physics lives in ``physics.py``; it never mutates aggregate state.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from .controls import (
    BtmControl,
    CabStateControl,
    DoorControl,
    DriverControl,
    DrivingSystemControl,
    StcsAtpControl,
    SwitchBoxControl,
    TrainControl,
)
from .equipment import (
    EQUIPMENT_FACTORIES,
    KNOWN_TARGET_GROUPS,
    TARGET_ALL_EQUIPMENTS,
    TARGET_TRAIN,
    Btm,
    CabStateObserver,
    Door,
    DrivingSystem,
    Equipment,
    EquipmentContext,
    EquipmentIntent,
    StcsAtpBase,
    SwitchBox,
)
from .link_cuts import LinkCuts
from .motion import TrainMotion
from .physics import (
    integrate,
    is_finite,
    is_normalized,
    is_positive_finite,
    resolve_acceleration,
    resolve_driver_acceleration,
)
from .snapshots import CabSnapshot, EquipmentSnapshot, TrainSnapshot


@dataclass(frozen=True)
class ControlResult:
    """Structured result of applying a control at the aggregate boundary.

    Invalid input is reported here rather than raised, so adapter exceptions
    never enter the simulation loop.
    """

    ok: bool = True
    error: str | None = None


@dataclass(frozen=True)
class EquipmentControlRequest:
    """A transport-neutral equipment-control request (§3.5).

    The generic REST equipment endpoint maps its JSON body onto this command;
    the train dispatcher validates the fields each equipment type requires:

    - ``door``: ``command`` is ``"open"`` or ``"close"``.
    - ``btm``: ``cab_id`` plus opaque ``data`` bytes.
    - ``stcs_atp`` with ``cab_id``: ``command`` is recorded on that cab's STCS instance.
        - ``stcs_atp`` ``train_in_signals``/``train_out_signals``: sparse named
            signal updates; omitted bits remain unchanged.
    - ``stcs_atp`` ``train_out_signal``: raw train-to-ATP bit assertion;
      simulator-derived feedback bits are re-established from real state
      unless their derivation is blocked.
    - ``stcs_atp`` ``block``/``unblock``: freeze or resume this instance's
      internal derivation of the named derived train-out signals.
    - ``stcs_atp`` ``analogue_out``: sparse ``{channel: value}`` writes onto
      the numeric feedback array; omitted channels keep their value.
        - ``switch_box``: ``system_switch`` is the box position ``"c2"`,
            ``"auto"``, or ``"cbtc"``; ``c2_authorized`` and ``cbtc_authorized``
            set the box's boolean authorization state.
    - ``driving_system``: ``control_mode`` selects ``"manual"`` or a
      registered control law name; manual ``mode``/``direction``/
      ``acceleration`` handle positions, or the law's declared targets
      (``target_speed`` for ``hold_speed``, ``target_position``/
      ``max_speed``/``speed_gain`` for ``stopping_envelope``).
    """

    key: str | None = None
    equipment_type: str | None = None
    command: str | None = None
    cab_id: int | None = None
    data: bytes | None = None
    mode: str | None = None
    direction: str | None = None
    acceleration: float | None = None
    control_mode: str | None = None
    target_speed: float | None = None
    target_position: float | None = None
    max_speed: float | None = None
    speed_gain: float | None = None
    train_out_signal: str | None = None
    train_in_signals: dict[str, bool] | None = None
    train_out_signals: dict[str, bool] | None = None
    block: tuple[str, ...] | None = None
    unblock: tuple[str, ...] | None = None
    system_switch: str | None = None
    c2_authorized: bool | None = None
    cbtc_authorized: bool | None = None
    analogue_out: dict[int, float] | None = None


@dataclass(frozen=True)
class EquipmentConfig:
    """Configuration for a single pluggable addon equipment instance.

    ``type`` selects the factory in ``EQUIPMENT_FACTORIES``; ``key`` gives the
    unique instance identity within the train. ``params`` are forwarded as
    keyword arguments to the factory, so unknown names are rejected at
    construction.
    """

    type: str
    key: str
    params: dict[str, Any] = field(default_factory=dict)
    enabled: bool = True


@dataclass(frozen=True, kw_only=True)
class TrainConfig:
    """Frozen per-train configuration (§3.2).

    Acceleration limits are positive and finite. Motion is reversible along
    the single linear track: speed may be negative (rearward). Each cab's
    ``cab_facings`` entry is its track facing, ``+1`` (the cab drives toward
    increasing position) or ``-1``; the driving system maps its cab-relative
    direction handle through this facing.
    """

    train_id: str
    cab_ids: tuple[int, ...]
    initial_active_cab: int
    initial_key_cabs: tuple[int, ...] = ()
    max_traction_accel: float
    max_decel: float
    initial_position: float = 0.0
    initial_speed: float = 0.0
    cab_facings: dict[int, int] | None = None
    equipment_configs: tuple[EquipmentConfig, ...] | None = None

    def __post_init__(self) -> None:
        if not self.train_id or not isinstance(self.train_id, str):
            raise ValueError("train_id must be a non-empty string")
        object.__setattr__(self, "cab_ids", tuple(self.cab_ids))
        if len(self.cab_ids) not in (1, 2):
            raise ValueError("a train has one or two cabs")
        if len(set(self.cab_ids)) != len(self.cab_ids):
            raise ValueError("cab_ids must be unique")
        if any(not isinstance(c, int) or c <= 0 for c in self.cab_ids):
            raise ValueError("cab_ids must be positive integers")
        if self.initial_active_cab not in self.cab_ids:
            raise ValueError("initial_active_cab must be one of cab_ids")
        initial_key_cabs = tuple(self.initial_key_cabs)
        if not set(initial_key_cabs) <= set(self.cab_ids):
            raise ValueError("initial_key_cabs must contain only configured cabs")
        object.__setattr__(self, "initial_key_cabs", initial_key_cabs)
        if not is_finite(self.initial_position):
            raise ValueError("initial_position must be finite")
        if not is_finite(self.initial_speed):
            raise ValueError("initial_speed must be a finite number")
        if not is_positive_finite(self.max_traction_accel):
            raise ValueError("max_traction_accel must be a positive finite number")
        if not is_positive_finite(self.max_decel):
            raise ValueError("max_decel must be a positive finite number")
        if self.cab_facings is None:
            # Real driver rooms: the first cab faces track-increasing, the
            # other faces the opposite way.
            object.__setattr__(
                self,
                "cab_facings",
                {cab_id: 1 if index == 0 else -1 for index, cab_id in enumerate(self.cab_ids)},
            )
        else:
            facings = dict(self.cab_facings)
            if set(facings) != set(self.cab_ids):
                raise ValueError("cab_facings must cover exactly the configured cabs")
            if any(facing not in (-1, 1) for facing in facings.values()):
                raise ValueError("cab facings must be +1 or -1")
            object.__setattr__(self, "cab_facings", facings)
        if self.equipment_configs is None:
            # Standard fit: one Btm and one DrivingSystem per cab, two Doors,
            # one StcsAtpDuo.
            object.__setattr__(
                self,
                "equipment_configs",
                tuple(
                    [
                        EquipmentConfig("door", "left_door", {"side": "left"}),
                        EquipmentConfig("door", "right_door", {"side": "right"}),
                    ]
                    + [
                        EquipmentConfig("btm", f"btm_{cab_id}", {"cab_id": cab_id})
                        for cab_id in self.cab_ids
                    ]
                    + [
                        EquipmentConfig(
                            "driving_system", f"driving_system_{cab_id}", {"cab_id": cab_id}
                        )
                        for cab_id in self.cab_ids
                    ]
                    + [
                        EquipmentConfig(
                            "obs_stcs_atp_duo", f"obs_stcs_atp_duo_{cab_id}", {"cab_id": cab_id}
                        )
                        for cab_id in self.cab_ids
                    ]
                ),
            )
        keys = [eq_cfg.key for eq_cfg in self.equipment_configs]
        if len(set(keys)) != len(keys):
            raise ValueError("equipment keys must be unique")
        for eq_cfg in self.equipment_configs:
            if eq_cfg.type not in EQUIPMENT_FACTORIES:
                raise ValueError(f"unknown equipment type: {eq_cfg.type!r}")
            if not isinstance(eq_cfg.enabled, bool):
                raise ValueError(f"equipment {eq_cfg.key!r} enabled must be a boolean")


class Train:
    """The aggregate that owns one train's mutable physical and control state."""

    def __init__(self, config: TrainConfig) -> None:
        self._config = config

        # Build every addon equipment instance through the factory registry;
        # TrainConfig guarantees a fully populated equipment_configs. The
        # context carries train-scope values; params override per instance.
        ctx = EquipmentContext(
            cab_facings=config.cab_facings,
        )
        self._equipment: dict[str, Equipment[Any]] = {
            eq_cfg.key: EQUIPMENT_FACTORIES[eq_cfg.type](eq_cfg.key, ctx, **eq_cfg.params)
            for eq_cfg in config.equipment_configs
            if eq_cfg.enabled
        }
        cab_scoped: set[tuple[str, int]] = set()
        for key, equipment in self._equipment.items():
            # Declared wiring (§3.6): every EMITS/RECV_GROUPS target group
            # must exist in the bus vocabulary, so a mis-declared wire is a
            # construction error, never a silently dropped delivery.
            for group in equipment.EMITS | frozenset(equipment.RECV_GROUPS):
                if group not in KNOWN_TARGET_GROUPS:
                    raise ValueError(f"equipment {key!r} declares unknown intent group {group!r}")
            cab_id = equipment.cab_id
            if cab_id is None:
                continue
            address = (equipment.type, cab_id)
            if address in cab_scoped:
                raise ValueError(f"duplicate '{equipment.type}' equipment for cab {cab_id}")
            cab_scoped.add(address)

        self._position = config.initial_position
        self._speed = config.initial_speed
        self._acceleration = 0.0
        # Physical wire-fault state (§3.7): cut pairs are validated against
        # the installed equipment and native cabs, then consulted on every
        # intent delivery.
        self._link_cuts = LinkCuts()

        self._drive_demand = 0.0
        self._driver_inputs: tuple[DriverControl, ...] = ()
        self._cab_active = {
            cab_id: cab_id == config.initial_active_cab for cab_id in config.cab_ids
        }
        self._cab_key = {cab_id: cab_id in config.initial_key_cabs for cab_id in config.cab_ids}
        # Sync observer equipment (e.g. door feedback into obs_stcs_atp_duo) with the
        # configured initial state before the first snapshot is taken.
        self._resolve_all_intents()

    @property
    def train_id(self) -> str:
        return self._config.train_id

    def apply_control(self, control: TrainControl) -> ControlResult:
        """Validate a control request and update control state (no time advance).

        Validation is all-or-nothing: if any field is invalid, nothing is applied
        and the state is unchanged.
        """

        if control.cab_id is not None and control.cab_id not in self._config.cab_ids:
            return ControlResult(
                ok=False,
                error=f"cab {control.cab_id} is not configured on {self._config.train_id}",
            )
        if control.drive_demand is not None and not is_normalized(control.drive_demand):
            return ControlResult(ok=False, error="drive_demand must be in [-1.0, 1.0]")
        if control.active is not None and control.cab_id is None:
            return ControlResult(ok=False, error="cab activation requires cab_id")
        if control.key is not None and control.cab_id is None:
            return ControlResult(ok=False, error="cab key state requires cab_id")

        if control.drive_demand is not None:
            self._drive_demand = control.drive_demand
        if control.active is not None:
            self._cab_active[control.cab_id] = control.active
        if control.key is not None:
            self._cab_key[control.cab_id] = control.key
        if control.active is not None or control.key is not None:
            self._resolve_all_intents()
        return ControlResult()

    # -- Physical link cuts (§3.7) --------------------------------------

    def replace_link_cuts(self, cuts: Iterable[tuple[str, str]]) -> ControlResult:
        """Replace the whole cut set; all-or-nothing validation (§3.7)."""

        pairs = set(cuts)
        error = self._validate_link_cuts(pairs)
        if error is not None:
            return ControlResult(ok=False, error=error)
        self._link_cuts.replace(pairs)
        return ControlResult()

    def add_link_cuts(self, cuts: Iterable[tuple[str, str]]) -> ControlResult:
        """Cut additional physical wires; already-cut pairs are no-ops."""

        pairs = set(cuts)
        error = self._validate_link_cuts(pairs)
        if error is not None:
            return ControlResult(ok=False, error=error)
        self._link_cuts.add(pairs)
        return ControlResult()

    def remove_link_cuts(self, cuts: Iterable[tuple[str, str]]) -> ControlResult:
        """Restore physical wires; cutting no such pair is a no-op (§3.7)."""

        error = self._validate_link_cuts(set(cuts))
        if error is not None:
            return ControlResult(ok=False, error=error)
        self._link_cuts.remove(set(cuts))
        return ControlResult()

    def _validate_link_cuts(self, cuts: set[tuple[str, str]]) -> str | None:
        sources = set(self._equipment) | {f"cab_{cab_id}" for cab_id in self._config.cab_ids}
        targets = set(self._equipment) | {"train"}
        for source, target in sorted(cuts):
            if source == target:
                return f"link source and target are identical: {source!r}"
            if source not in sources:
                return f"unknown link source: {source!r}"
            if target not in targets:
                return f"unknown link target: {target!r}"
        return None

    def set_equipment(
        self, command: EquipmentControlRequest, *, received_at: float | None = None
    ) -> ControlResult:
        """Apply an equipment-control request immediately (no time advance).

        Every equipment state change is routed to the component and validated
        at the aggregate boundary. ``received_at`` is the wall-clock time
        (POSIX seconds) at which the core applied this external command; it
        is injected by the simulation layer and passed to every component so
        equipment can record command arrival.
        """

        equipment = self._equipment.get(command.key) if command.key is not None else None
        if equipment is None and command.equipment_type == "stcs_atp":
            equipment = next(
                (
                    candidate
                    for candidate in self._equipment.values()
                    if isinstance(candidate, StcsAtpBase) and candidate.cab_id == command.cab_id
                ),
                None,
            )
        if equipment is None:
            return ControlResult(
                ok=False,
                error=(
                    f"no '{command.key or command.equipment_type}' equipment "
                    f"on {self._config.train_id}"
                ),
            )

        try:
            equipment.apply_control(
                self._equipment_control(equipment, command), received_at=received_at
            )
        except ValueError as exc:
            return ControlResult(ok=False, error=str(exc))
        self._resolve_all_intents()
        return ControlResult()

    def _resolve_all_intents(self) -> None:
        # Resolve again so state changes delivered to equipment can propagate
        # through its newly emitted intents in the same aggregate operation.
        for _ in range(2):
            self._resolve_equipment_intents(
                self._collect_equipment_intents() + self._cab_state_intents()
            )

    def _cab_state_intents(self) -> tuple[EquipmentIntent, ...]:
        return tuple(
            EquipmentIntent(
                source=f"cab_{cab_id}",
                target=TARGET_ALL_EQUIPMENTS,
                control=CabStateControl(
                    cab_id=cab_id,
                    active=self._cab_active[cab_id],
                    key_inserted=self._cab_key[cab_id],
                ),
            )
            for cab_id in self._cab_active
        )

    @staticmethod
    def _equipment_control(equipment: Equipment[Any], command: EquipmentControlRequest):
        if isinstance(equipment, Door):
            if command.command is None:
                raise ValueError("door requires a command")
            return DoorControl(command.command)
        if isinstance(equipment, Btm):
            if command.data is None:
                raise ValueError("btm requires data")
            return BtmControl(command.data, command.cab_id)
        if isinstance(equipment, StcsAtpBase):
            if (
                command.command is None
                and command.train_out_signal is None
                and command.train_in_signals is None
                and command.train_out_signals is None
                and command.block is None
                and command.unblock is None
                and command.analogue_out is None
            ):
                raise ValueError(
                    "stcs_atp requires a command, signal update, train_out_signal, "
                    "block/unblock signals, or analogue_out"
                )
            return StcsAtpControl(
                command=command.command,
                train_out_signal=command.train_out_signal,
                train_in_signals=command.train_in_signals,
                train_out_signals=command.train_out_signals,
                block=command.block,
                unblock=command.unblock,
                analogue_out=command.analogue_out,
            )
        if isinstance(equipment, SwitchBox):
            if (
                command.system_switch is None
                and command.c2_authorized is None
                and command.cbtc_authorized is None
            ):
                raise ValueError("switch box requires system_switch or authorization state")
            return SwitchBoxControl(
                position=command.system_switch,
                c2_authorized=command.c2_authorized,
                cbtc_authorized=command.cbtc_authorized,
            )
        if isinstance(equipment, DrivingSystem):
            if all(
                value is None
                for value in (
                    command.control_mode,
                    command.mode,
                    command.direction,
                    command.acceleration,
                    command.target_speed,
                    command.target_position,
                    command.max_speed,
                    command.speed_gain,
                )
            ):
                raise ValueError("driving system requires mode, direction, or acceleration")
            return DrivingSystemControl(
                control_mode=command.control_mode,
                mode=command.mode,
                direction=command.direction,
                acceleration=command.acceleration,
                target_speed=command.target_speed,
                target_position=command.target_position,
                max_speed=command.max_speed,
                speed_gain=command.speed_gain,
            )
        raise ValueError(f"equipment '{command.key}' does not expose settable state")

    def step(self, dt: float) -> None:
        """Integrate reversible motion over one fixed step (§3.4).

        Equipment intents are collected before integration and resolved by
        the aggregate. An engaged driving system (or an asserted ATP
        protection brake) overwrites the legacy drive-demand lever for the
        step; with no driver intents the lever applies unchanged.
        """

        motion = TrainMotion(
            position=self._position,
            speed=self._speed,
            max_traction_accel=self._config.max_traction_accel,
            max_decel=self._config.max_decel,
        )
        for equipment in self._equipment.values():
            equipment.step(dt, motion)
        self._resolve_equipment_intents(self._collect_equipment_intents())
        if self._driver_inputs:
            traction = max(-1.0, min(1.0, sum(d.traction for d in self._driver_inputs)))
            brake = max(0.0, min(1.0, sum(d.brake for d in self._driver_inputs)))
            accel = resolve_driver_acceleration(
                traction, brake, speed=self._speed, limits=self._config
            )
        else:
            accel = resolve_acceleration(self._drive_demand, self._config, speed=self._speed)
        self._position, self._speed, self._acceleration = integrate(
            position=self._position,
            speed=self._speed,
            acceleration=accel,
            dt=dt,
        )

    def _collect_equipment_intents(self) -> tuple[EquipmentIntent, ...]:
        """Collect cross-component requests without sharing equipment refs."""
        return tuple(
            intent for equipment in self._equipment.values() for intent in equipment.emit_intents()
        )

    def _resolve_equipment_intents(self, intents: tuple[EquipmentIntent, ...]) -> None:
        """Route intents without embedding equipment-specific action logic.

        Driver intents are state assertions: the aggregate rebuilds its
        driver-input set from the current batch, so an input absent from the
        batch (mode back to ``off``, brake released) lapses automatically.
        """

        driver_inputs: list[DriverControl] = []
        for intent in intents:
            if intent.target == TARGET_TRAIN:
                if self._link_cuts.is_cut(intent.source, TARGET_TRAIN):
                    continue
                if isinstance(intent.control, TrainControl):
                    self.apply_control(intent.control)
                elif isinstance(intent.control, DriverControl):
                    driver_inputs.append(intent.control)
                continue
            for key in self._intent_recipients(intent):
                if self._link_cuts.is_cut(intent.source, key):
                    continue
                equipment = self._equipment[key]
                if isinstance(intent.control, CabStateControl) and isinstance(
                    equipment, CabStateObserver
                ):
                    equipment.observe_cab_state(intent.control)
                else:
                    equipment.apply_control(intent.control)
        self._driver_inputs = tuple(driver_inputs)

    def _intent_recipients(self, intent: EquipmentIntent) -> tuple[str, ...]:
        """Expand an intent target to its concrete physical recipient keys.

        Expansion is declared-capability driven (§3.6): a grouped target
        reaches every installed member that declares it in ``RECV_GROUPS``
        and accepts the intent's control type, so a cut addresses one
        concrete source→recipient pair (§3.7). A control carrying a
        non-null ``cab_id`` filters to that cab's members; ``cab_id``
        ``None`` is a train-wide assertion reaching every member. A known
        group with no installed member expands to nothing — the wire is
        simply not fitted, and the recipient doctrine of §3.7 leaves
        nothing to stale. A target outside the resolved vocabulary is a
        wiring bug and raises rather than dropping the intent.
        """

        if intent.target in self._equipment:
            return (intent.target,)
        if intent.target not in KNOWN_TARGET_GROUPS:
            raise ValueError(
                f"unknown intent target {intent.target!r} from {intent.source!r}; "
                "not an installed key or declared group"
            )
        if intent.target == TARGET_ALL_EQUIPMENTS:
            if not isinstance(intent.control, CabStateControl):
                raise ValueError(
                    f"cab broadcast from {intent.source!r} carries "
                    f"{type(intent.control).__name__}, expected CabStateControl"
                )
            return tuple(
                key
                for key, equipment in self._equipment.items()
                if isinstance(equipment, CabStateObserver)
            )
        cab_id = getattr(intent.control, "cab_id", None)
        recipients: list[str] = []
        for key, equipment in self._equipment.items():
            control_cls = equipment.RECV_GROUPS.get(intent.target)
            if control_cls is None:
                # The group is known but this member is not wired to it.
                continue
            if not isinstance(intent.control, control_cls):
                raise ValueError(
                    f"intent from {intent.source!r} to group {intent.target!r} carries "
                    f"{type(intent.control).__name__}, expected {control_cls.__name__}"
                )
            if cab_id is not None and equipment.cab_id != cab_id:
                continue
            recipients.append(key)
        return tuple(recipients)

    def _equipment_snapshot(self) -> tuple[EquipmentSnapshot, ...]:
        """Group per-instance snapshots by type key for the train snapshot.

        Train-level singletons (empty slot, one instance) expose a single
        snapshot; slotted equipment (per-cab BTM, multiple doors) exposes a
        tuple with one entry per instance, §3.5.
        """

        return tuple(
            EquipmentSnapshot(
                type=equipment.type,
                key=key,
                state=equipment.read_state(),
                cab_id=equipment.cab_id,
            )
            for key, equipment in self._equipment.items()
        )

    def get_snapshot(self) -> TrainSnapshot:
        equipment = self._equipment_snapshot()
        facings = self._config.cab_facings
        return TrainSnapshot(
            train_id=self._config.train_id,
            cabs=tuple(
                CabSnapshot(
                    cab_id=cab_id,
                    active=active,
                    key=self._cab_key[cab_id],
                    facing="forward" if facings[cab_id] == 1 else "backward",
                )
                for cab_id, active in self._cab_active.items()
            ),
            speed=self._speed,
            acceleration=self._acceleration,
            position=self._position,
            direction=(
                "forward" if self._speed > 0.0 else "backward" if self._speed < 0.0 else "stopped"
            ),
            drive_demand=self._drive_demand,
            equipment=equipment,
            link_cuts=self._link_cuts.snapshot(),
        )

    def reset(self) -> None:
        """Restore configured physical state; clear control, equipment, and
        link-cut runtime state."""

        self._position = self._config.initial_position
        self._speed = self._config.initial_speed
        self._acceleration = 0.0
        self._drive_demand = 0.0
        self._cab_active = {
            cab_id: cab_id == self._config.initial_active_cab for cab_id in self._config.cab_ids
        }
        self._cab_key = {
            cab_id: cab_id in self._config.initial_key_cabs for cab_id in self._config.cab_ids
        }
        self._link_cuts.clear()
        for eq in self._equipment.values():
            eq.reset()
        self._resolve_all_intents()

    def reset_equipment(self, key: str) -> ControlResult:
        """Reset a single equipment instance identified by `key`.

        Returns a ControlResult with an error if the key is unknown.
        """
        equipment = self._equipment.get(key)
        if equipment is None:
            return ControlResult(ok=False, error=f"unknown equipment: {key!r}")
        equipment.reset()
        self._resolve_all_intents()
        return ControlResult()
