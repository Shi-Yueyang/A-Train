"""NDJSON framing and protocol message validation (obs-api.md §1.2, §5).

The protocol uses TCP + NDJSON (one JSON object per line). TCP provides the
transport; the newline provides application-level message framing. There is
no handshake message: the channel is live the moment TCP opens. Builders and
validators cover cyclic ``TRAIN_STATE`` (obs-api.md §3.1), inbound
``OBS_COMMAND`` (obs-api.md §4.1), and ``ERROR`` reporting (§5).

Wire field names are the compact OBS schema: kinematics carry their unit in
the name (``v_mps``, ``a_mps2``, ``x_m``), equipment entries are addressed by
``(type, cab)``, and each equipment ``state`` is filtered to the fields the
observer consumes (obs-api.md §3.1).
"""

from __future__ import annotations

import dataclasses
import json
import math
from collections.abc import Mapping
from typing import Any

from ...domain.equipment import OBS_TYPES


def decode_line(line: bytes) -> dict[str, Any]:
    """Decode one NDJSON line into a message, raising ValueError when invalid."""

    try:
        message = json.loads(line.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError(f"malformed NDJSON line: {line!r}") from exc
    if not isinstance(message, dict) or "type" not in message:
        raise ValueError(f"message without a 'type' field: {message!r}")
    return message


def encode_message(message: Mapping[str, Any]) -> bytes:
    """Serialize one message as an NDJSON line (newline framing included)."""

    return (json.dumps(dict(message)) + "\n").encode("utf-8")


# -- Outbound message builders (obs-api.md §3, §5) -------------------------------


def _serialize_equipment_state(value: object) -> object:
    """Convert frozen equipment snapshot values to JSON-safe Python objects."""

    if dataclasses.is_dataclass(value):
        return {
            field.name: _serialize_equipment_state(getattr(value, field.name))
            for field in dataclasses.fields(value)
        }
    if isinstance(value, tuple):
        return [_serialize_equipment_state(item) for item in value]
    if isinstance(value, list):
        return [_serialize_equipment_state(item) for item in value]
    return value


def _is_obs_equipment(entry: Any) -> bool:
    """OBS sees exactly the OBS-family equipment (obs-api.md §3).

    Membership comes from the declared class family via ``OBS_TYPES``, not
    a type-name prefix, so a new OBS device joins the wire by inheriting
    ``ObsEquipment`` alone.
    """

    return getattr(entry, "type", None) in OBS_TYPES


def _obs_equipment_entry(entry: Any) -> dict[str, Any]:
    """One wire entry addressed by ``(type, cab)``; internal keys stay home."""

    state = _serialize_equipment_state(entry.state)
    if entry.type == "btm":
        wire_state = {"b64": state["payload_b64"], "cnt": state["received_count"]}
    elif entry.type == "loco_sig":
        wire_state = {"low_freq": state["low_frequency"], "carry_freq": state["carry_frequency"]}
    else:
        # STCS ATP ships only the feedback lines to OBS; the raw command and
        # named state maps stay in REST/WebSocket (obs-api.md §3.1).
        wire_state = {
            "digital_out": state["train_out_signal"],
            "analogue_out": list(state["analogue_out"]),
        }
    return {"type": entry.type, "cab": entry.cab_id, "state": wire_state}


def make_train_state(train: Any) -> dict[str, Any]:
    """One whole-train ``TRAIN_STATE`` line from a train snapshot (obs-api.md §3.1)."""

    message: dict[str, Any] = {
        "type": "train_state",
        "v_mps": train.speed,
        "a_mps2": train.acceleration,
        "x_m": train.position,
        "dir": train.direction,
    }
    equipment = [
        _obs_equipment_entry(item)
        for item in getattr(train, "equipment", ())
        if _is_obs_equipment(item)
    ]
    if equipment:
        message["equipments"] = equipment
    return message


def make_error(code: str, detail: str) -> dict[str, Any]:
    return {"type": "error", "code": code, "detail": detail}


# -- Inbound validation ---------------------------------------------------------


def parse_obs_command(
    message: Mapping[str, Any],
) -> tuple[int, float | None, str | None, str | None]:
    """Validate one ``OBS_COMMAND`` line (obs-api.md §4.1).

    Returns ``(cab, drive, door, atp_signal)``; ``cab`` is always set and at
    least one action is always present. Raises ValueError (reported as
    ``ERROR`` by the caller, obs-api.md §5) on an invalid or missing payload.
    """

    if "train_id" in message:
        raise ValueError("train_id is not part of the OBS protocol")

    cab = message.get("cab")
    if isinstance(cab, bool) or not isinstance(cab, int) or cab < 1:
        raise ValueError(f"cab is required and must be a positive integer, got {cab!r}")

    drive = message.get("drive")
    if drive is not None:
        if isinstance(drive, bool) or not isinstance(drive, (int, float)):
            raise ValueError(f"drive must be a number, got {drive!r}")
        drive = float(drive)
        if not math.isfinite(drive) or not -1.0 <= drive <= 1.0:
            raise ValueError("drive must be a finite value in [-1.0, 1.0]")

    door = message.get("door")
    if door is not None and door not in ("open", "close"):
        raise ValueError(f"door must be 'open' or 'close', got {door!r}")

    atp_signal = message.get("atp_signal")
    if atp_signal is not None:
        if not isinstance(atp_signal, str) or not atp_signal:
            raise ValueError(f"atp_signal must be a non-empty string, got {atp_signal!r}")
        normalized = atp_signal.replace("_", "")
        if not normalized:
            raise ValueError(
                "atp_signal must contain at least one '0' or '1' "
                f"after removing separators, got {atp_signal!r}"
            )
        if not all(c in "01" for c in normalized):
            raise ValueError(
                f"atp_signal must consist of '0' and '1' characters, got {atp_signal!r}"
            )
        atp_signal = normalized

    if drive is None and door is None and atp_signal is None:
        raise ValueError("cmd requires drive, door or atp_signal")
    return cab, drive, door, atp_signal
