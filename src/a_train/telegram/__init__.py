"""CTCS balise telegram encoder: JSON telegram object to frame user data.

A pure, deterministic codec with no simulation, domain, or transport
knowledge. Adapters call :func:`encode_telegram` and hand the resulting bytes
to the opaque BTM equipment path; the simulator never interprets payloads on
the output side (architectural.md §7.3 "BTM is opaque to the simulation").

Supported packets: 21 Gradient Profile, 27 Static Speed Profile,
41 Level Transition Order, 44/NID_XUSER 1 C1-in-E44 CTCS-1 track sections.
The wire contract is documented in docs/btm-telegram.md.
"""

from __future__ import annotations

from .errors import TelegramError
from .packets import (
    DiffItem,
    GradientItem,
    Packet,
    Packet21,
    Packet27,
    Packet41,
    PacketC1,
    SectionItem,
    SpeedItem,
    Transition,
)
from .telegram import (
    FRAME_BITS,
    USER_PACKET_AREA_BITS,
    Telegram,
    encode_telegram,
)

__all__ = [
    "TelegramError",
    "Telegram",
    "Packet",
    "Packet21",
    "Packet27",
    "Packet41",
    "PacketC1",
    "DiffItem",
    "GradientItem",
    "SectionItem",
    "SpeedItem",
    "Transition",
    "encode_telegram",
    "FRAME_BITS",
    "USER_PACKET_AREA_BITS",
]
