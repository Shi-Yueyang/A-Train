"""OBS (on-board subsystem) equipment family.

OBS devices are always cab-scoped — this base narrows ``cab_id`` from the
train-wide ``int | None`` contract to ``int`` and owns the shared key/cab
plumbing — and their state reaches the OBS TCP peer wire (obs-api.md §3).
Family membership is declared by inheritance: the registry derives
``OBS_TYPES`` from the class tree, so adapters select OBS devices by
declaration instead of type-name string prefixes.

The family also owns the protocol-signal vocabulary and machinery:
``SignalDefinition`` names a boolean signal with an optional ``derive`` rule
built from the ``Invert``/``Or``/``Nand``/``Follow`` operations, and ``SignalStore``
turns one definition table into the asserted store with bit-string/named-map
ingestion, individual blocking (settle-on-block, shine-through-on-unblock),
the read-time derivation fold, packed-bit and ``SignalState`` projection, and
table-default reset. The algebra and store lifecycle are shared; where names
resolve (which maps a device holds, and in what precedence) stays each
device's own choice via the store's ``resolve`` hook — STCS ATP is currently
the only user (architectural.md §3.6).
"""

from __future__ import annotations

from abc import ABC
from collections.abc import Callable, Container, Mapping
from dataclasses import dataclass
from typing import Generic, TypeVar

from ...controls import EquipmentControl
from ...snapshots import SignalState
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


# -- Protocol-signal vocabulary ------------------------------------------------


@dataclass(frozen=True)
class Invert:
    """Derived signal: ``not`` one named signal."""

    source: str


@dataclass(frozen=True)
class Or:
    """Derived signal: ``any of`` the named signals."""

    sources: tuple[str, ...]


@dataclass(frozen=True)
class Nand:
    """Derived signal: high unless all named signals are high."""

    sources: tuple[str, ...]


@dataclass(frozen=True)
class Follow:
    """Derived signal: mirrors the current value of one named signal."""

    source: str


Derivation = Invert | Or | Nand | Follow


@dataclass(frozen=True)
class SignalDefinition:
    """One named boolean signal at a protocol-defined bit position.

    ``derive`` declares the rule that derives this bit's value at read time;
    rows without a rule are plain asserted signals the operator owns.
    """

    name: str
    default: bool = False
    derive: Derivation | None = None

    @property
    def blockable(self) -> bool:
        return self.derive is not None


def evaluate_signal(rule: Derivation, read: Callable[[str], bool]) -> bool:
    """Fold one derivation over ``read``, which resolves signal names.

    Pure over the given lookup: the caller owns precedence between whatever
    state maps a name may exist in.
    """

    if isinstance(rule, Invert):
        return not read(rule.source)
    if isinstance(rule, Follow):
        return read(rule.source)
    if isinstance(rule, Nand):
        return not all(read(source) for source in rule.sources)
    return any(read(source) for source in rule.sources)


# -- Signal store ----------------------------------------------------------------
#
# ``name`` is the device's signal-name vocabulary in error messages
# (``stcs_atp`` renders "unknown stcs_atp signal: …").


Resolve = Callable[[str, Mapping[str, bool]], bool]


class SignalStore:
    """The asserted store for one ``SignalDefinition`` table.

    Holds exactly what has been *asserted* (bit strings, named maps, internal
    mirrors, settled blocks) — derivation is evaluated as a pure fold at read
    time (``effective``), in table declaration order, so mutation paths carry
    no recompute obligation (architectural.md §3.6). ``resolve(name, view)``
    is the device's name-precedence hook for derivation sources that live
    outside this store (``view`` is the partially folded store); it defaults
    to this store alone. Every mutator validates its whole input before
    touching state (all-or-nothing).
    """

    def __init__(
        self,
        definitions: tuple[SignalDefinition, ...],
        *,
        resolve: Resolve | None = None,
        name: str = "signal",
    ) -> None:
        self._definitions = definitions
        self._by_name = {definition.name: definition for definition in definitions}
        self._resolve = resolve if resolve is not None else _self_view
        self._name = name
        self._asserted: dict[str, bool] = {}
        self._blocked: set[str] = set()
        self.reset()

    @property
    def definitions(self) -> tuple[SignalDefinition, ...]:
        return self._definitions

    @property
    def values(self) -> Mapping[str, bool]:
        """The asserted store, un-folded."""

        return dict(self._asserted)

    @property
    def blocked(self) -> frozenset[str]:
        return frozenset(self._blocked)

    def blocked_after(
        self, block: tuple[str, ...] | None, unblock: tuple[str, ...] | None
    ) -> frozenset[str]:
        """What would be blocked once ``block``/``unblock`` are applied."""

        return (self._blocked | set(block or ())) - set(unblock or ())

    def definition(self, signal_name: str) -> SignalDefinition:
        try:
            return self._by_name[signal_name]
        except KeyError:
            raise ValueError(f"unknown {self._name} signal: {signal_name}") from None

    def __contains__(self, signal_name: str) -> bool:
        return signal_name in self._asserted

    def get(self, signal_name: str, default: bool = False) -> bool:
        return self._asserted.get(signal_name, default)

    # -- writes (validated whole, then applied) ---

    def apply_bits(self, bits: str, field: str) -> None:
        """Assert a packed ``'0'``/``'1'`` string over the table in order.

        A short string leaves trailing rows unchanged; extra bits are ignored.
        """

        self.validate_bits(bits, field)
        for definition, bit in zip(self._definitions, bits, strict=False):
            self._asserted[definition.name] = bit == "1"

    def validate_bits(self, bits: str, field: str) -> None:
        if not isinstance(bits, str) or not bits or any(bit not in "01" for bit in bits):
            raise ValueError(f"{self._name} {field} must be a non-empty string of '0' and '1'")

    def apply_named(self, updates: Mapping[str, bool], field: str) -> None:
        self.validate_named(updates, field)
        self._asserted.update(updates)

    def validate_named(
        self,
        updates: Mapping[str, bool],
        field: str,
        *,
        blocked_after: Container[str] | None = None,
    ) -> None:
        """Reject unknown names / non-bool values / unblocked derived rows.

        A manual assertion to an unblocked ``derive`` row would be overwritten
        by the read-time fold, so it is refused unless the row is (or is about
        to be, via ``blocked_after``) blocked.
        """

        if not isinstance(updates, dict) or not updates:
            raise ValueError(f"{self._name} {field} must be a non-empty object")
        for signal_name, value in updates.items():
            if signal_name not in self._by_name:
                raise ValueError(f"unknown {self._name} signal in {field}: {signal_name}")
            if not isinstance(value, bool):
                raise ValueError(f"{self._name} {field} values must be booleans")
            if blocked_after is not None:
                if self._by_name[signal_name].blockable and signal_name not in blocked_after:
                    raise ValueError(
                        f"derived {self._name} signal must be blocked before manual update: "
                        f"{signal_name}"
                    )

    def set_if_known(self, signal_name: str, value: bool) -> None:
        """Mirrors from train facts target rows a variant may not define;
        names outside this table are ignored (store guard)."""

        if signal_name in self._asserted:
            self._asserted[signal_name] = value

    def apply_blocks(self, block: tuple[str, ...] | None, unblock: tuple[str, ...] | None) -> None:
        """Freeze or resume individual derived rows (all-or-nothing).

        Only a newly blocked row settles: its current derived value is written
        into the asserted store — the one timing decision — so manual
        assertions then stick while shielded. Unblocking lets the rule shine
        through again immediately.
        """

        block_names = tuple(block or ())
        unblock_names = tuple(unblock or ())
        for signal_name in block_names + unblock_names:
            if not self.definition(signal_name).blockable:
                raise ValueError(f"{self._name} signal is not blockable: {signal_name}")
        if block_names:
            settled = self.effective()
            for signal_name in block_names:
                if signal_name not in self._blocked:
                    self._asserted[signal_name] = settled[signal_name]
        self._blocked.update(block_names)
        self._blocked.difference_update(unblock_names)

    # -- reads ---

    def effective(self) -> dict[str, bool]:
        """The table as every reader sees it: asserted values with unblocked
        derived rows folded in table (declaration) order, so a rule may
        reference an earlier output row. Pure: mutates nothing."""

        view = dict(self._asserted)
        for definition in self._definitions:
            if definition.derive is not None and definition.name not in self._blocked:
                view[definition.name] = evaluate_signal(
                    definition.derive, lambda source: self._resolve(source, view)
                )
        return view

    def pack(self, view: Mapping[str, bool] | None = None) -> str:
        """The table as one bit string in declaration order."""

        resolved = self.effective() if view is None else view
        return "".join("1" if resolved[d.name] else "0" for d in self._definitions)

    def rows(self, view: Mapping[str, bool] | None = None) -> tuple[SignalState, ...]:
        """The table as named snapshot rows with block state reported."""

        resolved = self.effective() if view is None else view
        return tuple(
            SignalState(
                name=definition.name,
                value=resolved[definition.name],
                blockable=definition.blockable,
                blocked=definition.name in self._blocked,
            )
            for definition in self._definitions
        )

    def reset(self) -> None:
        self._asserted = {definition.name: definition.default for definition in self._definitions}
        self._blocked.clear()


def _self_view(name: str, view: Mapping[str, bool]) -> bool:
    return view.get(name, False)
