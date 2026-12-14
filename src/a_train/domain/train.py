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

from collections.abc import Iterable, Mapping
from dataclasses import MISSING, dataclass, field
from dataclasses import fields as dataclass_fields
from typing import Any

from .controls import CabStateControl, DriverControl, TrainControl
from .equipment import (
    EQUIPMENT_FACTORIES,
    FACT_TOPICS,
    KNOWN_TARGETS,
    TARGET_ALL_EQUIPMENTS,
    TARGET_TRAIN,
    CabStateObserver,
    Equipment,
    EquipmentContext,
    EquipmentIntent,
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
from .snapshots import CabSnapshot, ControlField, EquipmentSnapshot, TrainSnapshot

_KEY_COERCIONS = {"int": int, "float": float, "str": str}
_FIELD_KINDS = ("bytes", "bool", "float", "int", "str", "dict", "tuple", "list")


def _field_kind(annotation: Any) -> str:
    text = str(annotation).strip()
    for kind in _FIELD_KINDS:
        if text == kind or text.startswith(f"{kind}[") or text.startswith(f"{kind} |"):
            return kind
    return "any"


@dataclass(frozen=True)
class ControlResult:
    """Structured result of applying a control at the aggregate boundary.

    Invalid input is reported here rather than raised, so adapter exceptions
    never enter the simulation loop.
    """

    ok: bool = True
    error: str | None = None


@dataclass(frozen=True)
class EquipmentControl:
    """A transport-neutral equipment-control request (§3.5).

    Adapters resolve protocol addressing to the concrete instance ``key``,
    then submit exactly the fields of that instance's declared
    ``CONTROL_TYPE``. The aggregate maps the params onto the control
    dataclass generically — no per-type knowledge lives here — and the
    equipment's own ``apply_control`` validation remains the value guard.
    JSON arrays become tuples on ``tuple``-annotated fields, and dict keys
    are coerced when the field declares ``metadata={"keys": "int"}``.
    """

    key: str
    params: Mapping[str, Any]


@dataclass(frozen=True)
class EquipmentConfig:
    """Configuration for a single pluggable addon equipment instance.

    ``type`` selects the factory in ``EQUIPMENT_FACTORIES``; ``key`` gives the
    unique instance identity within the train and carries no meaning — the
    spelling is never parsed. ``params`` are forwarded as keyword arguments
    to the factory, so missing or unknown names fail construction with the
    key named in the error. Cab-scoped types require an explicit ``cab_id``.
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
        self._equipment: dict[str, Equipment[Any]] = {}
        for eq_cfg in config.equipment_configs:
            if not eq_cfg.enabled:
                continue
            try:
                equipment = EQUIPMENT_FACTORIES[eq_cfg.type](eq_cfg.key, ctx, **eq_cfg.params)
            except TypeError as exc:
                raise ValueError(f"equipment {eq_cfg.key!r} params are invalid: {exc}") from None
            self._equipment[eq_cfg.key] = equipment
        cab_scoped: set[tuple[str, int]] = set()
        for key, equipment in self._equipment.items():
            # Declared wiring (§3.6): every EMITS terminal and SUBSCRIBES
            # terminal must exist in the bus vocabulary, so a mis-declared
            # wire is a construction error, never a silently dropped fact.
            for target in equipment.EMITS | equipment.SUBSCRIBES:
                if target not in KNOWN_TARGETS:
                    raise ValueError(f"equipment {key!r} declares unknown intent target {target!r}")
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
        self, control: EquipmentControl, *, received_at: float | None = None
    ) -> ControlResult:
        """Apply an equipment-control request immediately (no time advance).

        The target's declared ``CONTROL_TYPE`` maps the request params
        generically (§3.5); no per-equipment-type branching lives in the
        aggregate. Value validation stays with each component's
        ``apply_control``. ``received_at`` is the wall-clock time (POSIX
        seconds) at which the core applied this external command; it is
        injected by the simulation layer and passed to every component so
        equipment can record command arrival.
        """

        equipment = self._equipment.get(control.key)
        if equipment is None:
            return ControlResult(
                ok=False, error=f"no '{control.key}' equipment on {self._config.train_id}"
            )

        try:
            equipment.apply_control(
                self._build_control(equipment, control.params), received_at=received_at
            )
            self._resolve_all_intents()
        except (ValueError, TypeError) as exc:
            return ControlResult(ok=False, error=str(exc))
        return ControlResult()

    def control_schema(self, key: str) -> tuple[ControlField, ...] | None:
        """The settable fields of one installed equipment instance (§3.5).

        Returns ``None`` when no such instance is installed. The publication
        follows the ``control_options`` doctrine: clients build their control
        surfaces from generated state, never a hard-coded copy.
        """

        equipment = self._equipment.get(key)
        if equipment is None:
            return None
        return tuple(
            ControlField(
                name=f.name,
                type=_field_kind(f.type),
                required=f.default is MISSING and f.default_factory is MISSING,
                wire=f.metadata.get("wire"),
            )
            for f in dataclass_fields(equipment.CONTROL_TYPE)
        )

    @staticmethod
    def _build_control(equipment: Equipment[Any], params: Mapping[str, Any]) -> Any:
        """Map request params onto the equipment's declared control type.

        Unknown names and an empty request are errors naming the instance;
        JSON arrays become tuples where the field is ``tuple``-annotated, and
        dict keys are coerced per the field's ``keys`` metadata. Missing
        required fields raise ``TypeError`` from the dataclass constructor,
        reported at the boundary like any invalid control.
        """

        control_cls = equipment.CONTROL_TYPE
        declared = {f.name: f for f in dataclass_fields(control_cls)}
        unknown = sorted(set(params) - set(declared))
        if unknown:
            raise ValueError(
                f"{equipment.key!r} has no settable field {', '.join(repr(n) for n in unknown)}"
            )
        if not params:
            raise ValueError(f"{equipment.key!r} requires at least one control field")
        selected: dict[str, Any] = {}
        for name, value in params.items():
            f = declared[name]
            if isinstance(value, list) and "tuple" in str(f.type):
                value = tuple(value)
            elif isinstance(value, dict):
                coerce = _KEY_COERCIONS.get(str(f.metadata.get("keys", "")))
                if coerce is not None:
                    try:
                        value = {coerce(k): v for k, v in value.items()}
                    except (TypeError, ValueError):
                        raise ValueError(
                            f"{equipment.key!r} field {name!r} keys must be {coerce.__name__}s"
                        ) from None
            selected[name] = value
        return control_cls(**selected)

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
                payload=CabStateControl(
                    cab_id=cab_id,
                    active=self._cab_active[cab_id],
                    key_inserted=self._cab_key[cab_id],
                ),
            )
            for cab_id in self._cab_active
        )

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

        Three payload kinds, three directions (§3.6): effort requests to the
        ``train`` target are targeted demands; the native ``all_equipments``
        cab-state broadcast reaches ``CabStateObserver`` members; every other
        target is a producer-named fact terminal, and each subscriber
        interprets the fact for itself. Driver inputs are state assertions:
        the aggregate rebuilds its driver-input set from the current batch,
        so an input absent from the batch (mode back to ``off``, brake
        released) lapses automatically.
        """

        driver_inputs: list[DriverControl] = []
        for intent in intents:
            if intent.target == TARGET_TRAIN:
                if self._link_cuts.is_cut(intent.source, TARGET_TRAIN):
                    continue
                if isinstance(intent.payload, TrainControl):
                    self.apply_control(intent.payload)
                elif isinstance(intent.payload, DriverControl):
                    driver_inputs.append(intent.payload)
                continue
            for key in self._intent_recipients(intent):
                if self._link_cuts.is_cut(intent.source, key):
                    continue
                equipment = self._equipment[key]
                if isinstance(intent.payload, CabStateControl) and isinstance(
                    equipment, CabStateObserver
                ):
                    equipment.observe_cab_state(intent.payload)
                else:
                    equipment.receive_fact(intent.target, intent.payload)
        self._driver_inputs = tuple(driver_inputs)

    def _intent_recipients(self, intent: EquipmentIntent) -> tuple[str, ...]:
        """Expand an intent target to its concrete physical recipient keys.

        Expansion is declared-capability driven (§3.6): a fact terminal
        reaches every installed member that declares it in ``SUBSCRIBES``,
        so a cut addresses one concrete source→recipient pair (§3.7). A
        fact carrying a non-null ``cab_id`` filters to that cab's members;
        one without is a train-wide assertion reaching every member. A
        known terminal with no installed subscriber expands to nothing —
        the wire is simply not fitted, and the recipient doctrine of §3.7
        leaves nothing to stale. A target outside the resolved vocabulary
        or a payload of the terminal's declared fact type is a wiring bug
        and raises rather than dropping the fact.
        """

        if intent.target == TARGET_ALL_EQUIPMENTS:
            if not isinstance(intent.payload, CabStateControl):
                raise ValueError(
                    f"cab broadcast from {intent.source!r} carries "
                    f"{type(intent.payload).__name__}, expected CabStateControl"
                )
            return tuple(
                key
                for key, equipment in self._equipment.items()
                if isinstance(equipment, CabStateObserver)
            )
        fact_cls = FACT_TOPICS.get(intent.target)
        if fact_cls is None:
            raise ValueError(
                f"unknown intent target {intent.target!r} from {intent.source!r}; "
                "not a declared fact terminal or native target"
            )
        if not isinstance(intent.payload, fact_cls):
            raise ValueError(
                f"fact on terminal {intent.target!r} from {intent.source!r} is "
                f"{type(intent.payload).__name__}, expected {fact_cls.__name__}"
            )
        cab_id = getattr(intent.payload, "cab_id", None)
        return tuple(
            key
            for key, equipment in self._equipment.items()
            if intent.target in equipment.SUBSCRIBES
            and (cab_id is None or equipment.cab_id == cab_id)
        )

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
