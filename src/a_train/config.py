"""Startup configuration for the declarative train and OBS listeners.

The whole startup configuration — including every former CLI option — lives
in the single positional JSON file (``a-train train.json``) with a flat
shape: ``train_id``, ``cabs``, ``physics``, and ``equipment`` at the top
level, an optional ``obs_host`` string in ``host:port`` form (comma-separated
for several listeners), an ``auto_run`` boolean (default true) that starts the
core RUNNING in REALTIME instead of STOPPED, and the server options
``web_host``, ``reload``, and ``log_level``. The parsed train, listeners, and
``auto_run`` are handed to the server through the ``A_TRAIN_CONFIG``
environment variable so the uvicorn factory and reload subprocesses receive
the same values.

Listener dictionaries are plain transport-neutral data: ``host``
(non-empty str) and ``port`` (1-65535). OBS connections carry no cab binding;
the train identity and cab targets live in the protocol messages.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

TRAIN_CONFIG_ENV = "A_TRAIN_CONFIG"

_MAX_PORT = 65535


class ConfigError(ValueError):
    """Invalid startup configuration; reported before the server runs."""


def _require_mapping(value: Any, where: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ConfigError(f"{where}: expected an object, got {value!r}")
    return value


def _require_number(value: Any, field: str, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ConfigError(f"{where}: {field!r} must be a finite number, got {value!r}")
    return float(value)


def _require_str(value: Any, field: str, where: str) -> str:
    if not isinstance(value, str) or not value:
        raise ConfigError(f"{where}: {field!r} must be a non-empty string, got {value!r}")
    return value


def _require_int(value: Any, field: str, where: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{where}: {field!r} must be an integer, got {value!r}")
    if not minimum <= value <= maximum:
        raise ConfigError(f"{where}: {field!r} must be in [{minimum}, {maximum}], got {value}")
    return value


def _generated_equipment_key(equipment_type: str, params: Mapping[str, Any], used: set[str]) -> str:
    if "cab_id" in params:
        base = f"{equipment_type}_{params['cab_id']}"
    elif equipment_type == "door" and "side" in params:
        base = f"{params['side']}_door"
    else:
        base = equipment_type
    key = base
    suffix = 2
    while key in used:
        key = f"{base}_{suffix}"
        suffix += 1
    used.add(key)
    return key


def parse_host_port(entry: Any, where: str = "host:port") -> dict[str, Any]:
    """Normalise one ``host:port`` address string, raising ConfigError when invalid."""

    if not isinstance(entry, str) or not entry.strip():
        raise ConfigError(f"{where}: expected a 'host:port' string, got {entry!r}")
    host, sep, port = entry.rpartition(":")
    if not sep or not host:
        raise ConfigError(f"{where}: expected 'host:port', got {entry!r}")
    try:
        port_value = int(port)
    except ValueError:
        raise ConfigError(f"{where}: port must be an integer, got {entry!r}") from None
    if not 1 <= port_value <= _MAX_PORT:
        raise ConfigError(f"{where}: port must be in [1, {_MAX_PORT}], got {entry!r}")
    return {"host": host.strip(), "port": port_value}


_LOG_LEVELS = ("CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG")
_DEFAULT_WEB_HOST = "127.0.0.1:8000"


def server_options_from_data(data: Any, where: str = "startup config") -> dict[str, Any]:
    """Validate the server fields: ``web_host``, ``reload``, ``log_level``."""

    root = _require_mapping(data, where)
    web = parse_host_port(root.get("web_host", _DEFAULT_WEB_HOST), where=f"{where}.web_host")
    reload_value = root.get("reload", False)
    if not isinstance(reload_value, bool):
        raise ConfigError(f"{where}.reload: must be a boolean, got {reload_value!r}")
    log_level = root.get("log_level", "INFO")
    if not isinstance(log_level, str) or log_level.upper() not in _LOG_LEVELS:
        raise ConfigError(
            f"{where}.log_level: must be one of {list(_LOG_LEVELS)}, got {log_level!r}"
        )
    return {
        "host": web["host"],
        "port": web["port"],
        "reload": reload_value,
        "log_level": log_level.upper(),
    }


def endpoints_from_data(data: Any, where: str = "obs_host") -> list[dict[str, Any]]:
    """Validate the ``obs_host`` value: a ``host:port`` string (or list of them)."""

    if data is None or (isinstance(data, str) and not data.strip()):
        return []
    items = [data] if isinstance(data, str) else data
    if not isinstance(items, list):
        raise ConfigError(
            f"{where}: expected a 'host:port' string or list, got {type(data).__name__}"
        )
    parts = [
        piece for item in items for piece in (item.split(",") if isinstance(item, str) else [item])
    ]
    return [parse_host_port(part, where=f"{where}[{i}]") for i, part in enumerate(parts)]


def train_config_from_data(data: Mapping[str, Any]):
    """Build one domain ``TrainConfig`` from the declarative JSON shape."""

    from .domain.train import EquipmentConfig, TrainConfig

    root = _require_mapping(data, "train config")
    unknown = set(root) - {
        "train_id",
        "cabs",
        "physics",
        "equipment",
        "obs_host",
        "web_host",
        "reload",
        "log_level",
        "auto_run",
    }
    if unknown:
        hint = (
            "; the config is flat now: train fields live at the top level and "
            "the listener is the 'obs_host' 'host:port' string"
            if unknown & {"train", "atp"}
            else ""
        )
        raise ConfigError(f"train config: unknown key(s) {sorted(unknown)}{hint}")

    train_id = _require_str(root.get("train_id"), "train_id", "train config")
    cabs = root.get("cabs")
    if not isinstance(cabs, list) or not cabs:
        raise ConfigError("train config: 'cabs' must be a non-empty list")
    cab_ids: list[int] = []
    facings: dict[int, int] = {}
    active_cabs: list[int] = []
    key_cabs: list[int] = []
    for index, raw_cab in enumerate(cabs):
        where = f"train config.cabs[{index}]"
        cab = _require_mapping(raw_cab, where)
        cab_id = _require_int(cab.get("cab_id"), "cab_id", where, 1, 10_000)
        if cab_id in cab_ids:
            raise ConfigError(f"{where}: duplicate cab_id {cab_id}")
        facing = cab.get("facing", "forward")
        if facing not in ("forward", "backward"):
            raise ConfigError(f"{where}: 'facing' must be 'forward' or 'backward'")
        key_inserted = cab.get("key_inserted", False)
        if not isinstance(key_inserted, bool):
            raise ConfigError(f"{where}: 'key_inserted' must be a boolean")
        cab_ids.append(cab_id)
        facings[cab_id] = 1 if facing == "forward" else -1
        if cab.get("active", False):
            active_cabs.append(cab_id)
        if key_inserted:
            key_cabs.append(cab_id)
    if len(active_cabs) != 1:
        raise ConfigError("train config.cabs: exactly one cab must have 'active': true")

    physics = _require_mapping(root.get("physics"), "train config.physics")
    equipment_data = root.get("equipment")
    equipment_configs: list[EquipmentConfig] | None = None
    if equipment_data is not None:
        if not isinstance(equipment_data, list):
            raise ConfigError("train config.equipment: expected a list")
        equipment_configs = []
        generated_keys: set[str] = set()
        for index, raw_equipment in enumerate(equipment_data):
            where = f"train config.equipment[{index}]"
            item = _require_mapping(raw_equipment, where)
            eq_type = _require_str(item.get("type"), "type", where)
            if "key" in item:
                raise ConfigError(f"{where}: 'key' is generated and must not be provided")
            enabled = item.get("enabled", True)
            if not isinstance(enabled, bool):
                raise ConfigError(f"{where}: 'enabled' must be a boolean")
            params = item.get("params", {})
            if not isinstance(params, Mapping):
                raise ConfigError(f"{where}: 'params' must be an object")
            params = dict(params)
            if "side" in item:
                if "side" in params and params["side"] != item["side"]:
                    raise ConfigError(f"{where}: side conflicts with params.side")
                params["side"] = item["side"]
            if "cab_id" in item:
                cab_id = _require_int(item["cab_id"], "cab_id", where, 1, 10_000)
                if cab_id not in cab_ids:
                    raise ConfigError(f"{where}: cab_id {cab_id} is not configured")
                if "cab_id" in params and params["cab_id"] != cab_id:
                    raise ConfigError(f"{where}: cab_id conflicts with params.cab_id")
                params["cab_id"] = cab_id
            key = _generated_equipment_key(eq_type, params, generated_keys)
            equipment_configs.append(EquipmentConfig(eq_type, key, params, enabled=enabled))

        cab_addresses: set[tuple[str, int]] = set()
        for item in equipment_configs:
            cab_id = item.params.get("cab_id")
            if not item.enabled or not isinstance(cab_id, int):
                continue
            address = (item.type, cab_id)
            if address in cab_addresses:
                raise ConfigError(
                    f"train config.equipment: duplicate '{item.type}' for cab {cab_id}"
                )
            cab_addresses.add(address)

    return TrainConfig(
        train_id=train_id,
        cab_ids=tuple(cab_ids),
        initial_active_cab=active_cabs[0],
        initial_key_cabs=tuple(key_cabs),
        max_traction_accel=_require_number(
            physics.get("max_traction_accel"), "max_traction_accel", "train config.physics"
        ),
        max_decel=_require_number(physics.get("max_decel"), "max_decel", "train config.physics"),
        initial_position=_require_number(
            physics.get("initial_position", 0.0), "initial_position", "train config.physics"
        ),
        initial_speed=_require_number(
            physics.get("initial_speed", 0.0), "initial_speed", "train config.physics"
        ),
        cab_facings=facings,
        equipment_configs=(None if equipment_configs is None else tuple(equipment_configs)),
    )


def startup_config_from_data(
    data: Mapping[str, Any],
) -> tuple[Any | None, list[dict[str, Any]], dict[str, Any], bool]:
    """Parse the flat startup file shape: train fields, ``obs_host``, server options.

    A root without ``train_id`` yields ``train`` of ``None`` so the
    environment handoff can configure listeners alone. ``auto_run`` (default
    ``True``) starts the simulation core RUNNING/REALTIME instead of STOPPED,
    and re-enters RUNNING on every simulation reset; set ``"auto_run":
    false`` to boot stopped.
    """

    root = _require_mapping(data, "startup config")
    auto_run = root.get("auto_run", True)
    if not isinstance(auto_run, bool):
        raise ConfigError(f"startup config.auto_run: must be a boolean, got {auto_run!r}")
    train = None if "train_id" not in root else train_config_from_data(root)
    endpoints = endpoints_from_data(root.get("obs_host"), where="startup config.obs_host")
    server = server_options_from_data(root)
    return train, endpoints, server, auto_run


def load_config_file(path: str | Path):
    """Load and validate one startup configuration JSON file.

    Returns ``(train_config, obs_endpoints, server_options, auto_run)``.
    """

    try:
        raw = Path(path).read_text("utf-8")
    except OSError as exc:
        raise ConfigError(f"cannot read train config file {path}: {exc}") from None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"train config file {path} is not valid JSON: {exc}") from None
    try:
        train, endpoints, server, auto_run = startup_config_from_data(data)
    except (KeyError, TypeError, ValueError) as exc:
        if isinstance(exc, ConfigError):
            raise
        raise ConfigError(f"train config file {path}: {exc}") from None
    if train is None:
        raise ConfigError(f"train config file {path}: 'train_id' is required")
    return train, endpoints, server, auto_run


def train_config_to_data(config) -> dict[str, Any]:
    """Serialize a domain train config into the startup file's ``train`` object."""

    equipment = []
    for item in config.equipment_configs:
        params = dict(item.params)
        entry: dict[str, Any] = {"type": item.type}
        if not item.enabled:
            entry["enabled"] = False
        if "cab_id" in params:
            entry["cab_id"] = params.pop("cab_id")
        if params:
            entry["params"] = params
        equipment.append(entry)
    return {
        "train_id": config.train_id,
        "cabs": [
            {
                "cab_id": cab_id,
                "facing": "forward" if config.cab_facings[cab_id] == 1 else "backward",
                "active": cab_id == config.initial_active_cab,
                "key_inserted": cab_id in config.initial_key_cabs,
            }
            for cab_id in config.cab_ids
        ],
        "physics": {
            "initial_position": config.initial_position,
            "initial_speed": config.initial_speed,
            "max_traction_accel": config.max_traction_accel,
            "max_decel": config.max_decel,
        },
        "equipment": equipment,
    }


def config_to_data(
    train_config,
    atp_endpoints: Sequence[Mapping[str, Any]] = (),
    auto_run: bool = True,
) -> dict[str, Any]:
    """Serialize parsed startup configuration into the file/env JSON shape.

    ``auto_run`` is always emitted so an explicit ``false`` survives the
    environment handoff against its default-``true`` decoding.
    """

    data: dict[str, Any] = {}
    if train_config is not None:
        data.update(train_config_to_data(train_config))
    if atp_endpoints:
        data["obs_host"] = ",".join(f"{entry['host']}:{entry['port']}" for entry in atp_endpoints)
    data["auto_run"] = bool(auto_run)
    return data


def encode_config(
    train_config,
    atp_endpoints: Sequence[Mapping[str, Any]] = (),
    auto_run: bool = True,
) -> str:
    """Serialize validated startup configuration for the environment handoff."""

    return json.dumps(config_to_data(train_config, atp_endpoints, auto_run))


def decode_config(value: str):
    """Decode the ``A_TRAIN_CONFIG`` environment value.

    Returns ``(train_config | None, atp_endpoints, auto_run)``; either of the
    first two may be absent so explicit constructor arguments can override
    just one of them. Server options are CLI-file concerns and are not
    carried in the handoff.
    """

    if not value or not value.strip():
        raise ConfigError(f"{TRAIN_CONFIG_ENV}: value is empty")
    try:
        data = json.loads(value)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{TRAIN_CONFIG_ENV} is not valid JSON: {exc}") from None
    train, endpoints, _server, auto_run = startup_config_from_data(data)
    return train, endpoints, auto_run
