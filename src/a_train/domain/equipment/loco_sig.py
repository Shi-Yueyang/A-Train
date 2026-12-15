"""Loco-signaling (loco_sig) equipment.

One cab's balise-group-style reader of the track circuit's coding: a
low-frequency code name and a carrier frequency name, both plain strings
from closed choice tables (the empty carrier name means no-code, no
carrier). Like the BTM it stores what the track presents and asserts
nothing onto the intent bus — consumers (OBS peers today, panels later)
read its published state. It is an OBS-family device: its
``(low_freq, carry_freq)`` pair ships on the OBS wire as the ``loco_sig``
entry (obs-api.md §3.1).
"""

from __future__ import annotations

from ..controls import LocoSigControl
from ..snapshots import LocoSigSnapshot
from .obs.base import ObsEquipment


class LocoSig(ObsEquipment[LocoSigControl]):
    """A cab loco-signaling reader holding the last read low/carrier frequency coding."""

    type = "loco_sig"
    CONTROL_TYPE = LocoSigControl

    LOW_FREQUENCIES = (
        "L2",
        "L",
        "LU",
        "LU2",
        "U",
        "U2S",
        "U2",
        "U3",
        "UUS",
        "UU",
        "HB",
        "HU",
        "H",
        "L4",
        "L5",
        "No-code-H",
        "No-code-B",
    )
    CARRIER_FREQUENCIES = (
        "",
        "550",
        "750",
        "650",
        "850",
        "1701.4",
        "1698.7",
        "2301.4",
        "2298.7",
        "2001.4",
        "1998.7",
        "2601.4",
        "2598.7",
        "25A",
        "25B",
        "50A",
        "50B",
    )

    def __init__(
        self,
        key: str,
        *,
        cab_id: int,
        initial_low_frequency: str | None = None,
        initial_carry_frequency: str | None = None,
    ) -> None:
        self._initial_low = self._validated("low_frequency", initial_low_frequency)
        self._initial_carry = self._validated("carry_frequency", initial_carry_frequency)
        super().__init__(key, cab_id=cab_id)
        self._low_frequency = self._initial_low
        self._carry_frequency = self._initial_carry

    @classmethod
    def _validated(cls, field: str, value: str | None) -> str | None:
        if value is None:
            return None
        choices = cls.LOW_FREQUENCIES if field == "low_frequency" else cls.CARRIER_FREQUENCIES
        if value not in choices:
            raise ValueError(f"loco_sig {field} must be one of {choices}, got {value!r}")
        return value

    def apply_control(self, control: LocoSigControl, *, received_at: float | None = None) -> None:
        if not isinstance(control, LocoSigControl):
            raise ValueError("loco_sig control is invalid")
        if control.low_frequency is None and control.carry_frequency is None:
            raise ValueError("loco_sig requires low_frequency or carry_frequency")
        # Validate both before mutating either: an invalid control leaves the
        # reader's state unchanged (all-or-nothing, like every control).
        low = self._validated("low_frequency", control.low_frequency)
        carry = self._validated("carry_frequency", control.carry_frequency)
        if low is not None:
            self._low_frequency = low
        if carry is not None:
            self._carry_frequency = carry

    def read_state(self) -> LocoSigSnapshot:
        return LocoSigSnapshot(
            cab_id=self._cab_id,
            low_frequency=self._low_frequency,
            carry_frequency=self._carry_frequency,
            low_frequencies=self.LOW_FREQUENCIES,
            carry_frequencies=self.CARRIER_FREQUENCIES,
        )

    def reset(self) -> None:
        self._low_frequency = self._initial_low
        self._carry_frequency = self._initial_carry
