"""Equipment state facts asserted on producer-named terminals (§3.6).

An internal equipment-to-equipment wire carries a *fact* — one producer's
current output-terminal level, expressed in the producer's own vocabulary —
never the target's control type. The producer declares the terminal in
``EMITS`` and knows only its own state; the consumer declares it in
``SUBSCRIBES`` and decides what the fact means. This is the state-assertion
half of the intent bus: effort requests to the train (``DriverControl``,
``TrainControl``) stay targeted demands, because an actuator command names
its actuator by physical necessity.

``FACT_TOPICS`` is the bus vocabulary the aggregate validates against at
construction, so a mis-declared terminal is a loud defect, never a silently
dropped fact (same doctrine as the cut-wire rules in §3.7).
"""

from __future__ import annotations

from dataclasses import dataclass

# Terminal names: each is one producer's output, named by the producer.
TOPIC_DOOR_STATE = "door_state"
TOPIC_HANDLE_POSITION = "handle_position"
TOPIC_BOX_SELECTION = "box_selection"
TOPIC_ATP_C2_AUTHORIZATION = "atp_c2_authorization"
TOPIC_TRACTION_CUT = "traction_cut"


@dataclass(frozen=True)
class DoorState:
    """One door's open level. Train-wide: both cabs' panels mirror it."""

    side: str  # "left" | "right"
    open: bool


@dataclass(frozen=True)
class HandlePosition:
    """One cab driving system's effective mode/direction handles."""

    cab_id: int
    mode: str  # "traction" | "off" | "brake"
    direction: str  # "forward" | "off" | "backward"


@dataclass(frozen=True)
class BoxSelection:
    """One switch box's selector position plus its control-state pair levels.

    The pair values are the box's own truth-table outputs (position and
    authorizations resolved); consumers map them onto their bits.
    """

    cab_id: int
    position: str  # "c2" | "auto" | "cbtc"
    c2_pair: bool
    cbtc_pair: bool


@dataclass(frozen=True)
class AtpC2Authorization:
    """The STCS ATP C2-authorization output wire level for one cab."""

    cab_id: int
    authorized: bool


@dataclass(frozen=True)
class TractionCut:
    """The STCS ATP traction-cut protection output level for one cab."""

    cab_id: int
    cut: bool


FACT_TOPICS: dict[str, type] = {
    TOPIC_DOOR_STATE: DoorState,
    TOPIC_HANDLE_POSITION: HandlePosition,
    TOPIC_BOX_SELECTION: BoxSelection,
    TOPIC_ATP_C2_AUTHORIZATION: AtpC2Authorization,
    TOPIC_TRACTION_CUT: TractionCut,
}
