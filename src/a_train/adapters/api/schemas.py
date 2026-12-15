"""HTTP request and response validation models (§5.2).

Phase 1 defines the simulation-control request models (time mode, step) and the
``StatusResponse`` model. Phase 2 adds the train-facing request/response models
and the snapshot converters shared by the REST and WebSocket adapters. Numeric
range validation for train controls is performed by the train model at the
aggregate boundary, so the request models accept the raw values and report
errors as HTTP 400 via the core's ``CommandResult``.
"""

from __future__ import annotations

import dataclasses
from typing import Any

from pydantic import BaseModel, Field

from ...domain.snapshots import TrainSnapshot
from ...simulation.snapshots import SimulationSnapshot


class StatusResponse(BaseModel):
    simulation_state: str
    simulation_time: float
    time_mode: str
    time_multiplier: float | None = None


class TimeModeRequest(BaseModel):
    mode: str = Field(description="One of REALTIME, SCALED, or MANUAL.")
    time_multiplier: float | None = Field(
        default=None,
        description="Positive finite multiplier; required for SCALED mode.",
    )


class StepRequest(BaseModel):
    delta: float = Field(description="Non-negative seconds to advance (MANUAL mode only).")


class TrainControlRequest(BaseModel):
    """A normalized train-control request from any configured cab (§3.3)."""

    cab_id: int | None = Field(
        default=None,
        description=(
            "Configured cab for cab activation/key controls; optional for train-wide drive demand."
        ),
    )
    drive_demand: float | None = Field(
        default=None,
        description="Signed drive lever in [-1.0, 1.0]: positive drives, negative decelerates.",
    )
    active: bool | None = Field(
        default=None,
        description="Sets the cab's native activation flag; omitted leaves it unchanged.",
    )
    key: bool | None = Field(
        default=None,
        description="Sets whether the key is inserted in this cab; omitted leaves it unchanged.",
    )


class EquipmentControlRequest(BaseModel):
    """Body for the instance-scoped equipment control endpoint (§3.5).

    ``params`` carries exactly the fields of the addressed instance's
    declared control type; GET the instance's ``control-schema`` for the
    authoritative field list, types, requiredness, and transport coercions.
    Unknown, empty, or invalid params are rejected 400 naming the key.
    A field whose schema declares ``wire: "base64"`` accepts base64 text,
    and a field declaring a JSON alternative (the BTM ``telegram`` payload
    form) may be sent under that alternative name instead.
    """

    params: dict[str, Any] = Field(default_factory=dict)


class ControlFieldResponse(BaseModel):
    """One settable field of an equipment instance's control surface."""

    name: str
    type: str
    required: bool
    wire: str | None = None


class ControlSchemaResponse(BaseModel):
    fields: list[ControlFieldResponse]


class CabResponse(BaseModel):
    cab_id: int
    active: bool
    key: bool
    facing: str = Field(
        description="Cab track facing: 'forward' drives toward increasing position."
    )


class LinkCutInput(BaseModel):
    """One physical wire to cut: source equipment/cab to target instance."""

    source: str = Field(description="Equipment key or 'cab_<id>' broadcast source.")
    target: str = Field(description="Equipment key or 'train'.")


class LinkCutsReplaceRequest(BaseModel):
    """Whole cut set; an empty list restores every wire (§3.7)."""

    cuts: list[LinkCutInput] = Field(default_factory=list)


class TrainResponse(BaseModel):
    train_id: str
    cabs: list[CabResponse]
    speed: float
    acceleration: float
    position: float
    direction: str
    drive_demand: float
    equipment: list[object] = Field(default_factory=list)
    link_cuts: list[object] = Field(default_factory=list)


class EncodedPayloadResponse(BaseModel):
    hex: str
    b64: str


class EquipmentControlResponse(TrainResponse):
    """Train response after an equipment control; ``encoded`` echoes the
    telegram bytes when the JSON-alternative field form was used."""

    encoded: EncodedPayloadResponse | None = None


class TrainsResponse(BaseModel):
    trains: list[TrainResponse]


class AtpConnectionResponse(BaseModel):
    """One A-Train ATP listener state (obs-api.md §6.2)."""

    host: str
    port: int
    state: str = Field(
        description="READY while the listener accepts connections; otherwise STOPPED."
    )
    ready: bool = Field(description="True while the TCP listener is active.")
    active_peers: int = Field(description="Number of currently connected ATP clients.")


class ObsSessionResponse(BaseModel):
    """One live OBS peer session (obs-api.md §6.2)."""

    peer: str = Field(description="Peer address as 'host:port'.")
    host: str
    port: int
    state: str = Field(description='"READY" while the socket is open, else "CLOSED".')
    connected_at: float = Field(description="Wall-clock POSIX seconds of acceptance.")
    received_count: int = Field(description="NDJSON lines read from the peer.")
    sent_count: int = Field(description="NDJSON messages written to the peer.")
    last_inbound: str | None = Field(
        default=None, description="Last raw line received (truncated), None until first."
    )
    last_inbound_at: float | None = None
    last_outbound: str | None = Field(
        default=None, description="Last message sent (truncated), None until first."
    )
    last_outbound_at: float | None = None


class AtpStatusResponse(BaseModel):
    connections: list[AtpConnectionResponse]
    sessions: list[ObsSessionResponse] = Field(
        default_factory=list,
        description="Adapter-local telemetry for each currently open OBS session.",
    )


def _serialize_equipment(equipment: tuple[object, ...]) -> list[object]:
    """Serialize frozen equipment snapshots to JSON-safe dicts."""

    def _serialize(value: object) -> object:
        if dataclasses.is_dataclass(value):
            return dataclasses.asdict(value)
        if isinstance(value, tuple):
            return [_serialize(item) for item in value]
        if isinstance(value, list):
            return [_serialize(item) for item in value]
        return value

    return [_serialize(snapshot) for snapshot in equipment]


def _cabs_to_response(snap: TrainSnapshot) -> list[CabResponse]:
    return [
        CabResponse(
            cab_id=cab.cab_id,
            active=cab.active,
            key=cab.key,
            facing=cab.facing,
        )
        for cab in snap.cabs
    ]


def _link_cuts_to_list(snap: TrainSnapshot) -> list[object]:
    return [dataclasses.asdict(cut) for cut in snap.link_cuts]


def train_snapshot_to_response(snap: TrainSnapshot) -> TrainResponse:
    return TrainResponse(
        train_id=snap.train_id,
        cabs=_cabs_to_response(snap),
        speed=snap.speed,
        acceleration=snap.acceleration,
        position=snap.position,
        direction=snap.direction,
        drive_demand=snap.drive_demand,
        equipment=_serialize_equipment(snap.equipment),
        link_cuts=_link_cuts_to_list(snap),
    )


def _train_to_dict(snap: TrainSnapshot) -> dict:
    return {
        "train_id": snap.train_id,
        "cabs": [dataclasses.asdict(cab) for cab in snap.cabs],
        "speed": snap.speed,
        "acceleration": snap.acceleration,
        "position": snap.position,
        "direction": snap.direction,
        "drive_demand": snap.drive_demand,
        "equipment": _serialize_equipment(snap.equipment),
        "link_cuts": _link_cuts_to_list(snap),
    }


def snapshot_to_dict(snap: SimulationSnapshot) -> dict:
    """Render a simulation snapshot as a JSON-serialisable dict (WebSocket)."""

    return {
        "simulation_state": snap.simulation_state.value,
        "simulation_time": snap.simulation_time,
        "time_mode": snap.time_mode.value,
        "time_multiplier": snap.time_multiplier,
        "trains": [_train_to_dict(t) for t in snap.trains],
    }
