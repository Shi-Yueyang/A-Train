"""Cab system-selection switch box equipment.

One three-position hardware switch (C2 / AUTO / CBTC). Every collect pass it
asserts its own outputs — the selector position and the resolved control-state
pair levels — on the ``box_selection`` terminal, mirroring the door pattern: the
consuming ATP panel maps them onto its
``system_switch_c2`` / ``system_switch_auto`` / ``system_switch_cbtc`` bits,
which read the switch as installed, mutually exclusive hardware state. A cab without a
fitted box leaves those three rows as free operator-asserted panel signals, and
a cut ``switch_box_<cab> -> obs_stcs_atp_duo_<cab>`` wire freezes the mirror so the
operator can drive it again (stale-not-zeroed, architectural.md section 3.7).

Its two authorization inputs follow that hardware split: ``c2_authorized`` is
the STCS authorization output wire, re-driven as an ``atp_c2_authorization``
fact every pass (manual writes hold only behind a cut
``obs_stcs_atp_duo_<cab> -> switch_box_<cab>``), while ``cbtc_authorized`` belongs
to the CBTC-side device (operator assert or the ``/ws/cbtc`` switch-logic
client). In AUTO the control-state pair follows whichever is *exclusively*
true, so a level transfer completes only when the C2 side truly releases.
"""

from __future__ import annotations

from ..controls import SwitchBoxControl
from ..facts import (
    TOPIC_ATP_C2_AUTHORIZATION,
    TOPIC_BOX_SELECTION,
    AtpC2Authorization,
    BoxSelection,
)
from ..snapshots import SwitchBoxSnapshot
from .base import Equipment, EquipmentIntent


class SwitchBox(Equipment[SwitchBoxControl]):
    """A cab's three-position system-selection switch."""

    type = "switch_box"
    CONTROL_TYPE = SwitchBoxControl
    POSITIONS = ("c2", "auto", "cbtc")
    EMITS = frozenset({TOPIC_BOX_SELECTION})
    SUBSCRIBES = frozenset({TOPIC_ATP_C2_AUTHORIZATION})

    def __init__(
        self,
        key: str,
        *,
        cab_id: int,
        initial_position: str = "c2",
        initial_c2_authorized: bool = False,
        initial_cbtc_authorized: bool = False,
    ) -> None:
        if initial_position not in self.POSITIONS:
            raise ValueError(f"invalid initial switch box position: {initial_position!r}")
        self._key = key
        self._cab_id = cab_id
        self._initial = initial_position
        self._position = initial_position
        self._initial_c2_authorized = initial_c2_authorized
        self._initial_cbtc_authorized = initial_cbtc_authorized
        self._c2_authorized = initial_c2_authorized
        self._cbtc_authorized = initial_cbtc_authorized

    @property
    def key(self) -> str:
        return self._key

    @property
    def cab_id(self) -> int:
        return self._cab_id

    def apply_control(self, control: SwitchBoxControl, *, received_at: float | None = None) -> None:
        if not isinstance(control, SwitchBoxControl):
            raise ValueError("switch box control is invalid")
        if control.position is not None:
            if control.position not in self.POSITIONS:
                raise ValueError(f"switch box position must be one of {self.POSITIONS}")
            self._position = control.position
        if control.c2_authorized is not None:
            if not isinstance(control.c2_authorized, bool):
                raise ValueError("switch box c2_authorized must be a boolean")
            self._c2_authorized = control.c2_authorized
        if control.cbtc_authorized is not None:
            if not isinstance(control.cbtc_authorized, bool):
                raise ValueError("switch box cbtc_authorized must be a boolean")
            self._cbtc_authorized = control.cbtc_authorized
        if (
            control.position is None
            and control.c2_authorized is None
            and control.cbtc_authorized is None
        ):
            raise ValueError("switch box requires a position or authorization state")

    def read_state(self) -> SwitchBoxSnapshot:
        return SwitchBoxSnapshot(
            cab_id=self._cab_id,
            position=self._position,
            c2_authorized=self._c2_authorized,
            cbtc_authorized=self._cbtc_authorized,
        )

    def reset(self) -> None:
        self._position = self._initial
        self._c2_authorized = self._initial_c2_authorized
        self._cbtc_authorized = self._initial_cbtc_authorized

    def receive_fact(self, topic: str, fact: object) -> None:
        if not isinstance(fact, AtpC2Authorization):
            raise ValueError(f"switch box terminal {topic!r} expected AtpC2Authorization")
        self._c2_authorized = fact.authorized

    def emit_intents(self) -> tuple[EquipmentIntent, ...]:
        # The truth table is the box's own output; consumers map the pair
        # levels onto their bits (§3.6).
        c2_pair = self._position == "c2" or (
            self._position == "auto" and self._c2_authorized and not self._cbtc_authorized
        )
        cbtc_pair = self._position == "cbtc" or (
            self._position == "auto" and self._cbtc_authorized and not self._c2_authorized
        )
        return (
            EquipmentIntent(
                source=self._key,
                target=TOPIC_BOX_SELECTION,
                payload=BoxSelection(
                    cab_id=self._cab_id,
                    position=self._position,
                    c2_pair=c2_pair,
                    cbtc_pair=cbtc_pair,
                ),
            ),
        )
