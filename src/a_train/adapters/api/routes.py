"""REST request handlers that submit core commands (§5.2).

Handlers never mutate simulation objects directly; they read the core from
``app.state`` and submit commands, then return the resulting read-only
snapshot. Invalid input is reported by the core as a ``CommandResult`` and
mapped to HTTP 400; adapter exceptions never enter ``run_loop()`` (§2.6).
"""

from __future__ import annotations

import base64
import binascii
import dataclasses
import logging
from collections.abc import Iterable

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from ...domain.equipment import EQUIPMENT_CLASSES
from ...domain.train import EquipmentControl, TrainControl
from ...simulation.commands import (
    Command,
    EquipmentCommand,
    LinkCutsCommand,
    TrainControlCommand,
)
from ...simulation.core import SimulationCore
from ...simulation.snapshots import SimulationSnapshot
from ...telegram import TelegramError, encode_telegram
from .schemas import (
    AtpConnectionResponse,
    AtpStatusResponse,
    ControlFieldResponse,
    ControlSchemaResponse,
    EncodedPayloadResponse,
    EquipmentControlRequest,
    EquipmentControlResponse,
    LinkCutInput,
    LinkCutsReplaceRequest,
    ObsSessionResponse,
    StatusResponse,
    StepRequest,
    TimeModeRequest,
    TrainControlRequest,
    TrainResponse,
    TrainsResponse,
    train_snapshot_to_response,
)

router = APIRouter(prefix="/api")
logger = logging.getLogger(__name__)


def get_core(request: Request) -> SimulationCore:
    return request.app.state.core


def _to_status(snap: SimulationSnapshot) -> StatusResponse:
    return StatusResponse(
        simulation_state=snap.simulation_state.value,
        simulation_time=snap.simulation_time,
        time_mode=snap.time_mode.value,
        time_multiplier=snap.time_multiplier,
    )


def _raise_on_error(result) -> None:
    if not result.ok:
        raise HTTPException(status_code=400, detail=result.error)


async def _train_command_response(
    core: SimulationCore, train_id: str, command: Command
) -> TrainResponse:
    """Submit a train-scoped command and respond with the resulting snapshot."""

    result = await core.submit_command(command)
    _raise_on_error(result)
    train = _find_train(core.get_snapshot(), train_id)
    if train is None:
        raise HTTPException(status_code=404, detail=f"unknown train: {train_id}")
    return train_snapshot_to_response(train)


def _find_train(snap: SimulationSnapshot, train_id: str):
    for train in snap.trains:
        if train.train_id == train_id:
            return train
    return None


@router.get("/status", response_model=StatusResponse)
async def get_status(core: SimulationCore = Depends(get_core)) -> StatusResponse:
    return _to_status(core.get_snapshot())


@router.get("/atp/status", response_model=AtpStatusResponse)
async def get_atp_status(request: Request) -> AtpStatusResponse:
    """Report each configured ATP listener, its active peer count, and
    live telemetry for every open OBS session."""

    manager = request.app.state.atp_manager
    state = "READY" if manager.listening else "STOPPED"
    return AtpStatusResponse(
        connections=[
            AtpConnectionResponse(
                host=endpoint.host,
                port=endpoint.port,
                state=state,
                ready=manager.listening,
                active_peers=manager.active_peer_count(endpoint),
            )
            for endpoint in manager.endpoints
        ],
        sessions=[
            ObsSessionResponse(
                peer=f"{client.host}:{client.port}",
                host=client.host,
                port=client.port,
                state="READY" if client.ready else "CLOSED",
                connected_at=client.connected_at,
                received_count=client.received_count,
                sent_count=client.sent_count,
                last_inbound=client.last_inbound,
                last_inbound_at=client.last_inbound_at,
                last_outbound=client.last_outbound,
                last_outbound_at=client.last_outbound_at,
            )
            for client in manager.clients
        ],
    )


@router.post("/simulation/start", response_model=StatusResponse)
async def start_simulation(core: SimulationCore = Depends(get_core)) -> StatusResponse:
    _raise_on_error(await core.run())
    return _to_status(core.get_snapshot())


@router.post("/simulation/pause", response_model=StatusResponse)
async def pause_simulation(core: SimulationCore = Depends(get_core)) -> StatusResponse:
    _raise_on_error(await core.pause())
    return _to_status(core.get_snapshot())


@router.post("/simulation/reset", response_model=StatusResponse)
async def reset_simulation(core: SimulationCore = Depends(get_core)) -> StatusResponse:
    _raise_on_error(await core.reset())
    return _to_status(core.get_snapshot())


@router.post("/simulation/time-mode", response_model=StatusResponse)
async def set_time_mode(
    body: TimeModeRequest,
    core: SimulationCore = Depends(get_core),
) -> StatusResponse:
    _raise_on_error(await core.set_time_mode(body.mode, body.time_multiplier))
    return _to_status(core.get_snapshot())


@router.post("/simulation/step", response_model=StatusResponse)
async def step_simulation(
    body: StepRequest,
    core: SimulationCore = Depends(get_core),
) -> StatusResponse:
    _raise_on_error(await core.step(body.delta))
    return _to_status(core.get_snapshot())


@router.get("/trains", response_model=TrainsResponse)
async def list_trains(core: SimulationCore = Depends(get_core)) -> TrainsResponse:
    snap = core.get_snapshot()
    return TrainsResponse(trains=[train_snapshot_to_response(t) for t in snap.trains])


@router.get("/trains/{train_id}", response_model=TrainResponse)
async def get_train(
    train_id: str,
    core: SimulationCore = Depends(get_core),
) -> TrainResponse:
    train = _find_train(core.get_snapshot(), train_id)
    if train is None:
        raise HTTPException(status_code=404, detail=f"unknown train: {train_id}")
    return train_snapshot_to_response(train)


@router.post("/trains/{train_id}/commands", response_model=TrainResponse)
async def control_train(
    train_id: str,
    body: TrainControlRequest,
    core: SimulationCore = Depends(get_core),
) -> TrainResponse:
    payload = TrainControl(
        cab_id=body.cab_id,
        drive_demand=body.drive_demand,
        active=body.active,
        key=body.key,
    )
    return await _train_command_response(
        core, train_id, TrainControlCommand(train_id=train_id, payload=payload)
    )


@router.post("/trains/{train_id}/equipment/{key}/control", response_model=EquipmentControlResponse)
async def set_equipment(
    train_id: str,
    key: str,
    body: EquipmentControlRequest,
    core: SimulationCore = Depends(get_core),
) -> TrainResponse:
    """Control one equipment instance through the core, applied immediately.

    ``params`` carries exactly the addressed instance's control fields (§3.5,
    see GET .../control-schema). Transport coercions come from the control
    dataclass's field metadata: ``wire: "base64"`` decodes text, and a
    ``wire_json_alt`` field (the BTM ``telegram`` form) is accepted under the
    alternative name in place of the wire field. No per-equipment-type code
    lives here.
    """

    params = dict(body.params)
    encoded = None
    control_cls = None
    train = _find_train(core.get_snapshot(), train_id)
    if train is not None:
        entry = next((item for item in train.equipment if item.key == key), None)
        if entry is not None:
            cls = EQUIPMENT_CLASSES.get(entry.type)
            control_cls = cls.CONTROL_TYPE if cls is not None else None
    if control_cls is not None:
        for f in dataclasses.fields(control_cls):
            alt = f.metadata.get("wire_json_alt")
            if alt is not None and alt in params:
                telegram = params.pop(alt)
                if f.name in params:
                    raise HTTPException(
                        status_code=400, detail=f"'{alt}' and '{f.name}' are mutually exclusive"
                    )
                try:
                    data = encode_telegram(telegram)
                except TelegramError as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from None
                params[f.name] = data
                encoded = EncodedPayloadResponse(
                    hex=" ".join(f"{byte:02x}" for byte in data),
                    b64=base64.b64encode(data).decode("ascii"),
                )
                logger.debug("%s: %s", key.upper(), encoded.hex)
            if f.metadata.get("wire") == "base64" and isinstance(params.get(f.name), str):
                try:
                    params[f.name] = base64.b64decode(params[f.name], validate=True)
                except (binascii.Error, ValueError):
                    raise HTTPException(
                        status_code=400, detail=f"{f.name} must be valid base64"
                    ) from None
    response = await _train_command_response(
        core,
        train_id,
        EquipmentCommand(train_id=train_id, payload=EquipmentControl(key=key, params=params)),
    )
    return EquipmentControlResponse(**response.model_dump(), encoded=encoded)


@router.get(
    "/trains/{train_id}/equipment/{key}/control-schema", response_model=ControlSchemaResponse
)
async def get_control_schema(
    train_id: str,
    key: str,
    core: SimulationCore = Depends(get_core),
) -> ControlSchemaResponse:
    """Publish one equipment instance's settable control fields (§3.5)."""

    if _find_train(core.get_snapshot(), train_id) is None:
        raise HTTPException(status_code=404, detail=f"unknown train: {train_id}")
    fields = core.control_schema(key)
    if fields is None:
        raise HTTPException(status_code=404, detail=f"unknown equipment: {key!r}")
    return ControlSchemaResponse(
        fields=[
            ControlFieldResponse(name=f.name, type=f.type, required=f.required, wire=f.wire)
            for f in fields
        ]
    )


@router.post("/trains/{train_id}/equipment/{key}/reset", response_model=TrainResponse)
async def reset_equipment(
    train_id: str, key: str, core: SimulationCore = Depends(get_core)
) -> TrainResponse:
    """Reset a single equipment instance on the train to its configured state."""
    from ...simulation.commands import EquipmentResetCommand

    return await _train_command_response(
        core, train_id, EquipmentResetCommand(train_id=train_id, key=key)
    )


# -- Physical link cuts (§3.7) --------------------------------------------------


def _cut_pairs(cuts: Iterable[LinkCutInput]) -> tuple[tuple[str, str], ...]:
    return tuple((cut.source, cut.target) for cut in cuts)


@router.put("/trains/{train_id}/links", response_model=TrainResponse)
async def replace_link_cuts(
    train_id: str,
    body: LinkCutsReplaceRequest,
    core: SimulationCore = Depends(get_core),
) -> TrainResponse:
    """Replace the whole cut set; an empty list restores every wire."""

    return await _train_command_response(
        core,
        train_id,
        LinkCutsCommand(train_id=train_id, action="replace", cuts=_cut_pairs(body.cuts)),
    )


@router.post("/trains/{train_id}/links/cut", response_model=TrainResponse)
async def cut_link(
    train_id: str,
    body: LinkCutInput,
    core: SimulationCore = Depends(get_core),
) -> TrainResponse:
    """Cut one physical wire; already-cut is a no-op (§3.7)."""

    return await _train_command_response(
        core,
        train_id,
        LinkCutsCommand(train_id=train_id, action="add", cuts=_cut_pairs([body])),
    )


@router.delete("/trains/{train_id}/links/cut", response_model=TrainResponse)
async def restore_link(
    train_id: str,
    source: str = Query(description="Cut source: equipment key or 'cab_<id>'."),
    target: str = Query(description="Cut target: equipment key or 'train'."),
    core: SimulationCore = Depends(get_core),
) -> TrainResponse:
    """Restore one physical wire; cutting no such pair is a no-op (§3.7)."""

    return await _train_command_response(
        core,
        train_id,
        LinkCutsCommand(train_id=train_id, action="remove", cuts=((source, target),)),
    )
