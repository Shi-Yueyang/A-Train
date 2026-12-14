"""Balise transmission module equipment."""

from __future__ import annotations

import base64

from ..controls import BtmControl
from ..snapshots import BtmSnapshot
from .obs.base import ObsEquipment


class Btm(ObsEquipment[BtmControl]):
    """BTM with opaque payload storage for one cab; stores deliveries only,
    asserts nothing onto the intent bus. An OBS device: its latest payload
    ships on the OBS wire beside the ATP feedback (obs-api.md §3.1)."""

    type = "btm"
    CONTROL_TYPE = BtmControl

    def __init__(self, key: str, cab_id: int) -> None:
        super().__init__(key, cab_id=cab_id)
        self._payload: bytes | None = None
        self._received_count = 0

    def apply_control(self, control: BtmControl, *, received_at: float | None = None) -> None:
        if not isinstance(control, BtmControl):
            raise ValueError("btm control is invalid")
        if control.cab_id is not None and control.cab_id != self._cab_id:
            raise ValueError("cab_id does not match equipment key")
        self._payload = bytes(control.data)
        self._received_count += 1

    def read_state(self) -> BtmSnapshot:
        return BtmSnapshot(
            cab_id=self._cab_id,
            payload_b64=(
                base64.b64encode(self._payload).decode("ascii")
                if self._payload is not None
                else None
            ),
            received_count=self._received_count,
        )

    def reset(self) -> None:
        self._payload = None
        self._received_count = 0
