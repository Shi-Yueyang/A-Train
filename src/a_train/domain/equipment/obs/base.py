"""OBS (on-board subsystem) equipment family.

OBS devices are always cab-scoped — this base narrows ``cab_id`` from the
train-wide ``int | None`` contract to ``int`` and owns the shared key/cab
plumbing — and their state reaches the OBS TCP peer wire (obs-api.md §3).
Family membership is declared by inheritance: the registry derives
``OBS_TYPES`` from the class tree, so adapters select OBS devices by
declaration instead of type-name string prefixes.
"""

from __future__ import annotations

from abc import ABC
from typing import Generic, TypeVar

from ...controls import EquipmentControl
from ..base import Equipment

EquipmentControlT = TypeVar("EquipmentControlT", bound=EquipmentControl)


class ObsEquipment(Equipment[EquipmentControlT], ABC, Generic[EquipmentControlT]):
    """Base for every cab-scoped device published to the OBS peer."""

    def __init__(self, key: str, *, cab_id: int) -> None:
        self._key = key
        self._cab_id = cab_id

    @property
    def key(self) -> str:
        return self._key

    @property
    def cab_id(self) -> int:
        """OBS devices belong to one cab; there is no train-wide member."""
        return self._cab_id
