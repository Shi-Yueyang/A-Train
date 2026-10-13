"""CTCS balise packet tables and packet encoder.

The supported packets are 21 (gradient profile 坡度信息包), 27 (static speed
profile 线路允许速度信息包), 41 (level transition order 等级转换信息包) and
44 with ``NID_XUSER`` 1 (C1-in-E44, CTCS-1 track sections 轨道电路信息包),
per the project owner's packet tables and the SUT headers in
``CVC-Noir/Source/ATP_CODE/BTM/BTM_PACKETS/*_define.h``. Each packet is
framed on the wire as ``NID_PACKET`` (8 bits), ``Q_DIR`` (2 bits), then the
13-bit ``L_PACKET``. ``L_PACKET`` is a caller-supplied raw value written
verbatim; the SUT's ``BTM_parse_and_check_*`` require it to be the
whole-packet length (``NID_PACKET`` through the last field).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from .bits import BitWriter
from .errors import TelegramError
from .fields import Conditional, Group, Scalar, reject_unknown, require_int

NID_PACKET_WIDTH = 8
L_PACKET_WIDTH = 13


@dataclass(frozen=True)
class PacketSpec:
    number: int
    before_l_packet: tuple[Scalar | Conditional, ...]
    after_l_packet: tuple[Scalar | Conditional, ...]
    group: Group

    def allowed_fields(self) -> set[str]:
        names = {element.name for element in self.before_l_packet}
        names |= {element.name for element in self.after_l_packet}
        names |= {self.group.json_key}
        return names


@dataclass(frozen=True)
class Transition:
    """One normalized Packet 41 repeated transition item."""

    m_leveltr: int
    nid_stm: int | None
    l_ackleveltr: int


@dataclass(frozen=True)
class Packet41:
    """Validated, typed Packet 41 data before bit encoding."""

    packet: Literal[41]
    q_dir: int
    l_packet: int
    q_scale: int
    d_leveltr: int
    m_leveltr: int
    nid_stm: int | None
    l_ackleveltr: int
    n_iter: int
    transitions: tuple[Transition, ...]


@dataclass(frozen=True)
class GradientItem:
    """One repeated Packet 21 gradient segment."""

    d_gradient: int
    q_gdir: int
    g_a: int


@dataclass(frozen=True)
class Packet21:
    """Validated, typed Packet 21 data before bit encoding."""

    packet: Literal[21]
    q_dir: int
    l_packet: int
    q_scale: int
    d_gradient: int
    q_gdir: int
    g_a: int
    n_iter: int
    gradients: tuple[GradientItem, ...]


@dataclass(frozen=True)
class DiffItem:
    """One repeated Packet 27 speed difference for a track-type category."""

    nc_diff: int
    v_diff: int


@dataclass(frozen=True)
class SpeedItem:
    """One repeated Packet 27 static speed profile segment (with its own
    nested train-type differences)."""

    d_static: int
    v_static: int
    q_front: int
    n_iter_diff: int
    diffs: tuple[DiffItem, ...]


@dataclass(frozen=True)
class Packet27:
    """Validated, typed Packet 27 data before bit encoding. Repetition is
    two-level: header ``diffs`` plus per-SSP nested ``diffs``."""

    packet: Literal[27]
    q_dir: int
    l_packet: int
    q_scale: int
    d_static: int
    v_static: int
    q_front: int
    n_iter_diff: int
    diffs: tuple[DiffItem, ...]
    n_iter_ssp: int
    ssps: tuple[SpeedItem, ...]


@dataclass(frozen=True)
class SectionItem:
    """One repeated C1-in-E44 track circuit section."""

    nid_signal: int
    nid_frequency: int
    l_section: int


@dataclass(frozen=True)
class PacketC1:
    """Validated, typed C1-in-E44 (NID_PACKET 44, NID_XUSER 1) data before
    bit encoding. The SUT additionally checks
    ``l_packet == l_packet_xuser + 8 + 2 + 13`` at telegram split time."""

    packet: Literal[44]
    q_dir: int
    l_packet: int
    nid_xuser: int
    q_dir_xuser: int
    l_packet_xuser: int
    q_scale: int
    d_signal: int
    nid_signal: int
    nid_frequency: int
    l_section: int
    n_iter: int
    sections: tuple[SectionItem, ...]


Packet = Packet41 | Packet21 | Packet27 | PacketC1
PacketParser = Callable[[Mapping[str, Any], str], Packet]
PacketEncoder = Callable[[Packet, BitWriter, str], None]


@dataclass(frozen=True)
class PacketCodec:
    parse: PacketParser
    encode: PacketEncoder


# Packet 41 - level transition order. NID_STM (non-ETCS level, e.g. CTCS
# 0/1/2) is transmitted only when the accompanying M_LEVELTR is STM (coded 1).
LEVEL_TRANSITION_ORDER = PacketSpec(
    number=41,
    before_l_packet=(Scalar("q_dir", 2),),
    after_l_packet=(
        Scalar("q_scale", 2),
        Scalar("d_leveltr", 15),
        Scalar("m_leveltr", 3),
        Conditional("nid_stm", 8, depends_on="m_leveltr", depends_value=1),
        Scalar("l_ackleveltr", 15),
    ),
    group=Group(
        json_key="transitions",
        count_width=5,
        item=(
            Scalar("m_leveltr", 3),
            Conditional("nid_stm", 8, depends_on="m_leveltr", depends_value=1),
            Scalar("l_ackleveltr", 15),
        ),
    ),
)


# Packet 21 - gradient profile. The SUT (btm_etcs21_parse.c) requires the
# last G_A to be the 255 END marker; the encoder does not check that.
GRADIENT_PROFILE = PacketSpec(
    number=21,
    before_l_packet=(Scalar("q_dir", 2),),
    after_l_packet=(
        Scalar("q_scale", 2),
        Scalar("d_gradient", 15),
        Scalar("q_gdir", 1),
        Scalar("g_a", 8),
    ),
    group=Group(
        json_key="gradients",
        count_width=5,
        item=(
            Scalar("d_gradient", 15),
            Scalar("q_gdir", 1),
            Scalar("g_a", 8),
        ),
    ),
)


# Packet 27 - static speed profile. The spec below describes the header
# fields and the top-level repeat groups; each `ssps` item additionally
# carries a nested (N_ITER_DIFF (5), then (NC_DIFF (4), V_DIFF (7)) times)
# difference list, hand-written in _parse_packet27 / _encode_packet27. The
# SUT (btm_etcs27_parse.c) requires the last V_STATIC to be the 127 END
# marker; the encoder does not check that.
SPEED_PROFILE = PacketSpec(
    number=27,
    before_l_packet=(Scalar("q_dir", 2),),
    after_l_packet=(
        Scalar("q_scale", 2),
        Scalar("d_static", 15),
        Scalar("v_static", 7),
        Scalar("q_front", 1),
        Scalar("n_iter_diff", 5),
    ),
    group=Group(
        json_key="ssps",
        count_width=5,
        item=(
            Scalar("d_static", 15),
            Scalar("v_static", 7),
            Scalar("q_front", 1),
            Scalar("n_iter_diff", 5),
        ),
    ),
)


# Packet 44, NID_XUSER 1 - C1-in-E44 CTCS-1 track sections (轨道电路信息包).
# The xuser sub-header (NID_XUSER / Q_DIR_XUSER / L_PACKET_XUSER) sits
# between L_PACKET and the CTCS-1 body.
CTCS1_SECTIONS = PacketSpec(
    number=44,
    before_l_packet=(Scalar("q_dir", 2),),
    after_l_packet=(
        Scalar("nid_xuser", 9),
        Scalar("q_dir_xuser", 2),
        Scalar("l_packet_xuser", 13),
        Scalar("q_scale", 2),
        Scalar("d_signal", 15),
        Scalar("nid_signal", 4),
        Scalar("nid_frequency", 5),
        Scalar("l_section", 15),
    ),
    group=Group(
        json_key="sections",
        count_width=5,
        item=(
            Scalar("nid_signal", 4),
            Scalar("nid_frequency", 5),
            Scalar("l_section", 15),
        ),
    ),
)


def _parse_packet41(data: Mapping[str, Any], path: str) -> Packet41:
    """Validate a complete JSON packet into typed Packet 41 data."""
    spec = LEVEL_TRANSITION_ORDER
    reject_unknown(data, {"packet", "l_packet", "n_iter"} | spec.allowed_fields(), path)

    def value(name: str, width: int) -> int:
        if name not in data:
            raise TelegramError(f"{path}.{name}", "missing required field")
        return require_int(data, name, path, width)

    q_dir = value("q_dir", 2)
    l_packet = value("l_packet", L_PACKET_WIDTH)
    q_scale = value("q_scale", 2)
    d_leveltr = value("d_leveltr", 15)
    m_leveltr = value("m_leveltr", 3)
    if "nid_stm" not in data:
        raise TelegramError(f"{path}.nid_stm", "missing required field")
    nid_stm = None
    if m_leveltr == 1:
        nid_stm = require_int(data, "nid_stm", path, 8)
    elif data["nid_stm"] is not None:
        raise TelegramError(f"{path}.nid_stm", "must be null while m_leveltr != 1")
    if "transitions" not in data:
        raise TelegramError(f"{path}.transitions", "missing required field")
    transitions_data = data["transitions"]
    if not isinstance(transitions_data, list):
        raise TelegramError(f"{path}.transitions", "must be a list of items")
    if len(transitions_data) >= (1 << 5):
        raise TelegramError(
            f"{path}.transitions",
            "too many items for 5-bit count (max 31)",
        )
    transitions: list[Transition] = []
    for index, item in enumerate(transitions_data):
        item_path = f"{path}.transitions[{index}]"
        if not isinstance(item, Mapping):
            raise TelegramError(item_path, "must be an object")
        reject_unknown(item, {"m_leveltr", "nid_stm", "l_ackleveltr"}, item_path)
        item_level = value_from(item, "m_leveltr", 3, item_path)
        if item_level == 1 and "nid_stm" not in item:
            raise TelegramError(f"{item_path}.nid_stm", "required while m_leveltr == 1")
        if "nid_stm" not in item:
            raise TelegramError(f"{item_path}.nid_stm", "missing required field")
        if item_level == 1:
            item_nid_stm = value_from(item, "nid_stm", 8, item_path)
        else:
            if item["nid_stm"] is not None:
                raise TelegramError(f"{item_path}.nid_stm", "must be null while m_leveltr != 1")
            item_nid_stm = None
        transitions.append(
            Transition(
                m_leveltr=item_level,
                nid_stm=item_nid_stm,
                l_ackleveltr=value_from(item, "l_ackleveltr", 15, item_path),
            )
        )
    return Packet41(
        packet=41,
        q_dir=q_dir,
        l_packet=l_packet,
        q_scale=q_scale,
        d_leveltr=d_leveltr,
        m_leveltr=m_leveltr,
        nid_stm=nid_stm,
        l_ackleveltr=value("l_ackleveltr", 15),
        n_iter=value("n_iter", 5),
        transitions=tuple(transitions),
    )


def _required_list(data: Mapping[str, Any], key: str, path: str, count_width: int) -> list:
    """Validate a supplied repeat group: present, a list, fits the count."""
    if key not in data:
        raise TelegramError(f"{path}.{key}", "missing required field")
    items = data[key]
    if not isinstance(items, list):
        raise TelegramError(f"{path}.{key}", "must be a list of items")
    if len(items) >= (1 << count_width):
        raise TelegramError(
            f"{path}.{key}",
            f"too many items for {count_width}-bit count (max {(1 << count_width) - 1})",
        )
    return items


def _parse_diffs(items: list, path: str) -> tuple[DiffItem, ...]:
    """Validate a Packet 27 (NC_DIFF, V_DIFF) difference list."""
    diffs: list[DiffItem] = []
    for index, item in enumerate(items):
        item_path = f"{path}[{index}]"
        if not isinstance(item, Mapping):
            raise TelegramError(item_path, "must be an object")
        reject_unknown(item, {"nc_diff", "v_diff"}, item_path)
        diffs.append(
            DiffItem(
                nc_diff=value_from(item, "nc_diff", 4, item_path),
                v_diff=value_from(item, "v_diff", 7, item_path),
            )
        )
    return tuple(diffs)


def _parse_packet21(data: Mapping[str, Any], path: str) -> Packet21:
    """Validate a complete JSON packet into typed Packet 21 data."""
    spec = GRADIENT_PROFILE
    reject_unknown(data, {"packet", "l_packet", "n_iter", "gradients"} | spec.allowed_fields(), path)
    q_dir = value_from(data, "q_dir", 2, path)
    l_packet = value_from(data, "l_packet", L_PACKET_WIDTH, path)
    q_scale = value_from(data, "q_scale", 2, path)
    d_gradient = value_from(data, "d_gradient", 15, path)
    q_gdir = value_from(data, "q_gdir", 1, path)
    g_a = value_from(data, "g_a", 8, path)
    n_iter = value_from(data, "n_iter", 5, path)
    gradients_data = _required_list(data, "gradients", path, 5)
    gradients: list[GradientItem] = []
    for index, item in enumerate(gradients_data):
        item_path = f"{path}.gradients[{index}]"
        if not isinstance(item, Mapping):
            raise TelegramError(item_path, "must be an object")
        reject_unknown(item, {"d_gradient", "q_gdir", "g_a"}, item_path)
        gradients.append(
            GradientItem(
                d_gradient=value_from(item, "d_gradient", 15, item_path),
                q_gdir=value_from(item, "q_gdir", 1, item_path),
                g_a=value_from(item, "g_a", 8, item_path),
            )
        )
    return Packet21(
        packet=21,
        q_dir=q_dir,
        l_packet=l_packet,
        q_scale=q_scale,
        d_gradient=d_gradient,
        q_gdir=q_gdir,
        g_a=g_a,
        n_iter=n_iter,
        gradients=tuple(gradients),
    )


def _parse_packet27(data: Mapping[str, Any], path: str) -> Packet27:
    """Validate a complete JSON packet into typed Packet 27 data."""
    spec = SPEED_PROFILE
    reject_unknown(
        data,
        {"packet", "l_packet", "n_iter_diff", "n_iter_ssp", "diffs", "ssps"}
        | spec.allowed_fields(),
        path,
    )
    q_dir = value_from(data, "q_dir", 2, path)
    l_packet = value_from(data, "l_packet", L_PACKET_WIDTH, path)
    q_scale = value_from(data, "q_scale", 2, path)
    d_static = value_from(data, "d_static", 15, path)
    v_static = value_from(data, "v_static", 7, path)
    q_front = value_from(data, "q_front", 1, path)
    n_iter_diff = value_from(data, "n_iter_diff", 5, path)
    diffs = _parse_diffs(_required_list(data, "diffs", path, 5), f"{path}.diffs")
    n_iter_ssp = value_from(data, "n_iter_ssp", 5, path)
    ssps_data = _required_list(data, "ssps", path, 5)
    ssps: list[SpeedItem] = []
    for index, item in enumerate(ssps_data):
        item_path = f"{path}.ssps[{index}]"
        if not isinstance(item, Mapping):
            raise TelegramError(item_path, "must be an object")
        reject_unknown(item, {"d_static", "v_static", "q_front", "n_iter_diff", "diffs"}, item_path)
        item_diffs = _parse_diffs(
            _required_list(item, "diffs", item_path, 5), f"{item_path}.diffs"
        )
        ssps.append(
            SpeedItem(
                d_static=value_from(item, "d_static", 15, item_path),
                v_static=value_from(item, "v_static", 7, item_path),
                q_front=value_from(item, "q_front", 1, item_path),
                n_iter_diff=value_from(item, "n_iter_diff", 5, item_path),
                diffs=item_diffs,
            )
        )
    return Packet27(
        packet=27,
        q_dir=q_dir,
        l_packet=l_packet,
        q_scale=q_scale,
        d_static=d_static,
        v_static=v_static,
        q_front=q_front,
        n_iter_diff=n_iter_diff,
        diffs=diffs,
        n_iter_ssp=n_iter_ssp,
        ssps=tuple(ssps),
    )


def _parse_packet_c1(data: Mapping[str, Any], path: str) -> PacketC1:
    """Validate a complete JSON packet into typed C1-in-E44 data."""
    spec = CTCS1_SECTIONS
    reject_unknown(data, {"packet", "l_packet", "l_packet_xuser", "n_iter", "sections"} | spec.allowed_fields(), path)
    q_dir = value_from(data, "q_dir", 2, path)
    l_packet = value_from(data, "l_packet", L_PACKET_WIDTH, path)
    nid_xuser = value_from(data, "nid_xuser", 9, path)
    q_dir_xuser = value_from(data, "q_dir_xuser", 2, path)
    l_packet_xuser = value_from(data, "l_packet_xuser", L_PACKET_WIDTH, path)
    q_scale = value_from(data, "q_scale", 2, path)
    d_signal = value_from(data, "d_signal", 15, path)
    nid_signal = value_from(data, "nid_signal", 4, path)
    nid_frequency = value_from(data, "nid_frequency", 5, path)
    l_section = value_from(data, "l_section", 15, path)
    n_iter = value_from(data, "n_iter", 5, path)
    sections_data = _required_list(data, "sections", path, 5)
    sections: list[SectionItem] = []
    for index, item in enumerate(sections_data):
        item_path = f"{path}.sections[{index}]"
        if not isinstance(item, Mapping):
            raise TelegramError(item_path, "must be an object")
        reject_unknown(item, {"nid_signal", "nid_frequency", "l_section"}, item_path)
        sections.append(
            SectionItem(
                nid_signal=value_from(item, "nid_signal", 4, item_path),
                nid_frequency=value_from(item, "nid_frequency", 5, item_path),
                l_section=value_from(item, "l_section", 15, item_path),
            )
        )
    return PacketC1(
        packet=44,
        q_dir=q_dir,
        l_packet=l_packet,
        nid_xuser=nid_xuser,
        q_dir_xuser=q_dir_xuser,
        l_packet_xuser=l_packet_xuser,
        q_scale=q_scale,
        d_signal=d_signal,
        nid_signal=nid_signal,
        nid_frequency=nid_frequency,
        l_section=l_section,
        n_iter=n_iter,
        sections=tuple(sections),
    )


def parse_packet(data: Mapping[str, Any], path: str) -> Packet:
    """Validate a complete JSON packet through its registered codec."""
    if not isinstance(data, Mapping):
        raise TelegramError(path, "packet must be an object")
    number = data.get("packet")
    if isinstance(number, bool) or not isinstance(number, int):
        raise TelegramError(f"{path}.packet", "must be an integer packet number")
    codec = PACKET_CODECS.get(number)
    if codec is None:
        supported = sorted(PACKET_CODECS)
        raise TelegramError(
            f"{path}.packet", f"unknown packet number {number} (supported: {supported})"
        )
    return codec.parse(data, path)


def value_from(data: Mapping[str, Any], name: str, width: int, path: str) -> int:
    if name not in data:
        raise TelegramError(f"{path}.{name}", "missing required field")
    return require_int(data, name, path, width)


def _encode_packet41(packet: Packet41, writer: BitWriter, path: str) -> None:
    """Encode typed Packet 41 data."""
    writer.write(packet.packet, NID_PACKET_WIDTH)
    writer.write(packet.q_dir, 2)
    writer.write(packet.l_packet, L_PACKET_WIDTH)
    writer.write(packet.q_scale, 2)
    writer.write(packet.d_leveltr, 15)
    writer.write(packet.m_leveltr, 3)
    if packet.m_leveltr == 1:
        writer.write(packet.nid_stm, 8)
    writer.write(packet.l_ackleveltr, 15)
    writer.write(packet.n_iter, 5)
    for item in packet.transitions:
        writer.write(item.m_leveltr, 3)
        if item.m_leveltr == 1:
            writer.write(item.nid_stm, 8)
        writer.write(item.l_ackleveltr, 15)


def _encode_packet21(packet: Packet21, writer: BitWriter, path: str) -> None:
    """Encode typed Packet 21 data."""
    writer.write(packet.packet, NID_PACKET_WIDTH)
    writer.write(packet.q_dir, 2)
    writer.write(packet.l_packet, L_PACKET_WIDTH)
    writer.write(packet.q_scale, 2)
    writer.write(packet.d_gradient, 15)
    writer.write(packet.q_gdir, 1)
    writer.write(packet.g_a, 8)
    writer.write(packet.n_iter, 5)
    for item in packet.gradients:
        writer.write(item.d_gradient, 15)
        writer.write(item.q_gdir, 1)
        writer.write(item.g_a, 8)


def _encode_diffs(diffs: tuple[DiffItem, ...], writer: BitWriter) -> None:
    for item in diffs:
        writer.write(item.nc_diff, 4)
        writer.write(item.v_diff, 7)


def _encode_packet27(packet: Packet27, writer: BitWriter, path: str) -> None:
    """Encode typed Packet 27 data (two-level repetition, SUT wire order)."""
    writer.write(packet.packet, NID_PACKET_WIDTH)
    writer.write(packet.q_dir, 2)
    writer.write(packet.l_packet, L_PACKET_WIDTH)
    writer.write(packet.q_scale, 2)
    writer.write(packet.d_static, 15)
    writer.write(packet.v_static, 7)
    writer.write(packet.q_front, 1)
    writer.write(packet.n_iter_diff, 5)
    _encode_diffs(packet.diffs, writer)
    writer.write(packet.n_iter_ssp, 5)
    for ssp in packet.ssps:
        writer.write(ssp.d_static, 15)
        writer.write(ssp.v_static, 7)
        writer.write(ssp.q_front, 1)
        writer.write(ssp.n_iter_diff, 5)
        _encode_diffs(ssp.diffs, writer)


def _encode_packet_c1(packet: PacketC1, writer: BitWriter, path: str) -> None:
    """Encode typed C1-in-E44 data."""
    writer.write(packet.packet, NID_PACKET_WIDTH)
    writer.write(packet.q_dir, 2)
    writer.write(packet.l_packet, L_PACKET_WIDTH)
    writer.write(packet.nid_xuser, 9)
    writer.write(packet.q_dir_xuser, 2)
    writer.write(packet.l_packet_xuser, L_PACKET_WIDTH)
    writer.write(packet.q_scale, 2)
    writer.write(packet.d_signal, 15)
    writer.write(packet.nid_signal, 4)
    writer.write(packet.nid_frequency, 5)
    writer.write(packet.l_section, 15)
    writer.write(packet.n_iter, 5)
    for section in packet.sections:
        writer.write(section.nid_signal, 4)
        writer.write(section.nid_frequency, 5)
        writer.write(section.l_section, 15)


PACKET_CODECS: dict[int, PacketCodec] = {
    LEVEL_TRANSITION_ORDER.number: PacketCodec(
        parse=_parse_packet41,
        encode=_encode_packet41,
    ),
    GRADIENT_PROFILE.number: PacketCodec(
        parse=_parse_packet21,
        encode=_encode_packet21,
    ),
    SPEED_PROFILE.number: PacketCodec(
        parse=_parse_packet27,
        encode=_encode_packet27,
    ),
    CTCS1_SECTIONS.number: PacketCodec(
        parse=_parse_packet_c1,
        encode=_encode_packet_c1,
    ),
}


def encode_packet(packet: Packet, writer: BitWriter, path: str) -> None:
    """Encode a validated typed packet."""
    codec = PACKET_CODECS.get(packet.packet)
    if codec is None:
        supported = sorted(PACKET_CODECS)
        raise TelegramError(
            f"{path}.packet", f"unknown packet number {packet.packet} (supported: {supported})"
        )
    codec.encode(packet, writer, path)
