"""One accepted OBS TCP connection carrying NDJSON messages."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Mapping
from typing import Any

from ...simulation.snapshots import SimulationSnapshot
from .protocol import encode_message, make_train_state

# Per-direction wire-text cap for session telemetry, so displaying the last
# message cannot grow memory with an oversized peer line.
_MAX_TEXT = 4096


class AtpConnection:
    """An accepted OBS peer; the simulator owns the listening socket.

    Besides the protocol plumbing it keeps adapter-local session telemetry —
    message counters, last wire text, and wall-clock timestamps — for the
    live OBS info endpoint (obs-api.md §6.2). None of it enters the
    deterministic domain or the simulation snapshot.
    """

    def __init__(self, writer: asyncio.StreamWriter) -> None:
        self._writer = writer
        peer = writer.get_extra_info("peername")
        self.host = str(peer[0]) if peer else "unknown"
        self.port = int(peer[1]) if peer else 0
        self.connected_at = time.time()
        self.received_count = 0
        self.sent_count = 0
        self.last_inbound: str | None = None
        self.last_inbound_at: float | None = None
        self.last_outbound: str | None = None
        self.last_outbound_at: float | None = None

    @property
    def ready(self) -> bool:
        return not self._writer.is_closing()

    @property
    def tcp_state(self) -> str:
        return "open" if self.ready else "closed"

    @property
    def ident(self) -> str:
        return f"OBS {self.host}:{self.port}"

    def note_inbound(self, line: bytes) -> None:
        """Record one received NDJSON line (valid or not) for telemetry."""

        self.received_count += 1
        self.last_inbound = self._clip(line)
        self.last_inbound_at = time.time()

    def send_message(self, message: Mapping[str, Any]) -> bool:
        if not self.ready:
            return False
        try:
            payload = encode_message(message)
            self._writer.write(payload)
        except (ConnectionError, OSError, RuntimeError):
            self._writer.close()
            return False
        self.sent_count += 1
        self.last_outbound = self._clip(payload)
        self.last_outbound_at = time.time()
        return True

    @staticmethod
    def _clip(payload: bytes) -> str:
        text = payload.decode("utf-8", "replace").strip()
        if len(text) > _MAX_TEXT:
            return text[:_MAX_TEXT] + "… [truncated]"
        return text

    def publish(self, snapshot: SimulationSnapshot) -> None:
        if snapshot.trains:
            self.send_message(make_train_state(snapshot.trains[0]))

    def close(self) -> None:
        self._writer.close()
