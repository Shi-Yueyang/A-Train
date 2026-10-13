"""Unit tests for the pure CTCS balise telegram codec (docs/btm-telegram.md).

Bit-level golden vectors are built from the CTCS frame table (50-bit header +
772-bit user packet area + 8-bit ``1111 1111`` information-end field, zero
padding to the fixed 830-bit frame) and the packet tables in
``a_train.telegram.packets``: MSB-first, transmission order left to right.
"""

from __future__ import annotations

import base64

import pytest

from a_train.telegram import TelegramError, encode_telegram


def bits(*fields: tuple[int, int]) -> str:
    return "".join(f"{value:0{width}b}" for value, width in fields)


def stream_bits(data: bytes) -> str:
    return "".join(f"{b:08b}" for b in data)


HEADER = bits((1, 1), (3, 7), (0, 1), (0, 3), (0, 3), (0, 2), (255, 8), (0, 10), (0, 14), (0, 1))
EOT = bits((0xFF, 8))

PACKET_41 = {
    "packet": 41,
    "q_dir": 1,
    "l_packet": 40,
    "q_scale": 0,
    "d_leveltr": 1234,
    "m_leveltr": 2,
    "nid_stm": None,
    "l_ackleveltr": 5,
    "n_iter": 0,
    "transitions": [],
}

TELEGRAM_HEADER = {
    "q_updown": 1,
    "m_version": 3,
    "q_media": 0,
    "n_pig": 0,
    "n_total": 0,
    "m_dup": 0,
    "m_mcount": 255,
    "nid_c": 0,
    "nid_bg": 0,
    "q_link": False,
}


def telegram(packet: dict = PACKET_41, **updates: object) -> dict:
    return {**TELEGRAM_HEADER, "packets": [packet], **updates}


PKT41 = bits(
    (41, 8),  # NID_PACKET
    (1, 2),  # q_dir
    (40, 13),  # L_PACKET: legacy bits-after value (structural-only, see docs §6)
    (0, 2),  # q_scale
    (1234, 15),  # d_leveltr
    (2, 3),  # m_leveltr
    (5, 15),  # l_ackleveltr
    (0, 5),  # N_ITER
)

# Golden frame for PACKET_41 with header defaults (104 bytes).
GOLDEN_41 = "83007f8000000a501401349000507f80" + "00" * 88


def test_minimal_packet_41_structural_bits() -> None:
    data = encode_telegram(telegram())
    content = HEADER + PKT41 + EOT
    assert len(content) == 121
    assert stream_bits(data)[: len(content)] == content
    assert set(stream_bits(data)[len(content) :]) == {"0"}


def test_minimal_packet_41_golden_bytes() -> None:
    data = encode_telegram(telegram())
    assert data.hex() == GOLDEN_41
    assert len(data) == 104  # fixed 830-bit frame


def test_packet_41_repeat_group_l_packet_and_count() -> None:
    repeats = [{"m_leveltr": i + 2, "nid_stm": None, "l_ackleveltr": 100 * i} for i in range(2)]
    data = encode_telegram(
        telegram({**PACKET_41, "l_packet": 76, "n_iter": 2, "transitions": repeats})
    )
    body = bits((0, 2), (1234, 15), (2, 3), (5, 15))
    body += bits((2, 5))
    for item in repeats:
        body += bits((item["m_leveltr"], 3), (item["l_ackleveltr"], 15))
    packet = bits((41, 8), (1, 2), (76, 13)) + body
    assert packet in stream_bits(data)


def test_packet_41_conditional_nid_stm_and_repeats() -> None:
    packet = {
        "packet": 41,
        "q_dir": 1,
        "l_packet": 92,
        "q_scale": 0,
        "d_leveltr": 1234,
        "m_leveltr": 1,
        "nid_stm": 7,
        "l_ackleveltr": 5,
        "n_iter": 2,
        "transitions": [
            {"m_leveltr": 3, "nid_stm": None, "l_ackleveltr": 9},
            {"m_leveltr": 1, "nid_stm": 12, "l_ackleveltr": 3},
        ],
    }
    packet["transitions"][0]["nid_stm"] = None
    data = encode_telegram(telegram(packet))
    body = bits((0, 2), (1234, 15), (1, 3), (7, 8), (5, 15))
    body += bits((2, 5))
    body += bits((3, 3), (9, 15))
    body += bits((1, 3), (12, 8), (3, 15))
    packet_bits = bits((41, 8), (1, 2), (92, 13)) + body
    stream = stream_bits(data)
    assert HEADER in stream
    assert packet_bits in stream
    assert packet_bits + EOT in stream


def test_header_defaults_and_overrides() -> None:
    data = encode_telegram(telegram(m_version=5, nid_c=83, nid_bg=1000))
    stream = stream_bits(data)
    assert stream[:1] == "1"  # q_updown default uplink
    assert int(stream[1:8], 2) == 5
    assert stream[8] == "0"  # q_media default balise
    assert int(stream[12:15], 2) == 0  # n_total default (000 = one balise)
    assert int(stream[17:25], 2) == 255  # m_mcount default
    assert int(stream[25:35], 2) == 83
    assert int(stream[35:49], 2) == 1000
    assert stream[49] == "0"  # q_link default


def test_q_updown_and_q_media_are_settable() -> None:
    data = encode_telegram(telegram(q_updown=0, q_media=1))
    stream = stream_bits(data)
    assert stream[:1] == "0"  # downlink
    assert stream[8] == "1"  # loop medium


def test_q_link_sets_bit() -> None:
    data = encode_telegram(telegram(q_link=True))
    assert stream_bits(data)[49] == "1"


def test_content_beyond_frame_is_rejected() -> None:
    with pytest.raises(TelegramError, match="exceeds the 830-bit frame"):
        encode_telegram({**TELEGRAM_HEADER, "packets": [PACKET_41] * 60})


def test_unregistered_packet_is_rejected() -> None:
    with pytest.raises(
        TelegramError, match=r"telegram\.packets\[0\]\.packet: unknown packet number 3"
    ):
        encode_telegram(telegram(packet={"packet": 3}))


def test_packet_21_registered_bare_packet_fails_on_first_field() -> None:
    # The negative control of the old "packet 21 unknown" test: 21 is now
    # dispatched, so validation stops at the first missing field, not the
    # packet number.
    with pytest.raises(
        TelegramError, match=r"telegram\.packets\[0\]\.q_dir: missing required field"
    ):
        encode_telegram(telegram(packet={"packet": 21}))


def test_missing_required_field() -> None:
    with pytest.raises(
        TelegramError, match=r"telegram\.packets\[0\]\.l_packet: missing required field"
    ):
        encode_telegram(telegram(packet={"packet": 41, "q_dir": 2}))


def test_conditional_nid_stm_required_with_ntc_level() -> None:
    with pytest.raises(TelegramError, match=r"nid_stm: missing required field"):
        encode_telegram(
            telegram(
                {
                    "packet": 41,
                    "q_dir": 1,
                    "l_packet": 40,
                    "q_scale": 0,
                    "d_leveltr": 1,
                    "m_leveltr": 1,
                    "l_ackleveltr": 0,
                    "transitions": [],
                }
            )
        )


def test_l_packet_is_written_exactly_as_supplied() -> None:
    data = encode_telegram(telegram({**PACKET_41, "l_packet": 123}))
    packet_start = len(HEADER)
    assert stream_bits(data)[packet_start + 10 : packet_start + 23] == f"{123:013b}"


def test_conditional_nid_stm_must_be_null_when_level_not_ntc() -> None:
    packet = {**PACKET_41, "nid_stm": 9}
    with pytest.raises(TelegramError, match=r"nid_stm: must be null"):
        encode_telegram(telegram(packet))


def test_conditional_nid_stm_null_when_level_not_ntc() -> None:
    data = encode_telegram(telegram(PACKET_41))
    body = bits((0, 2), (1234, 15), (2, 3), (5, 15))
    packet_bits = bits((41, 10), (1, 2), (len(body) + 5, 13)) + body + bits((0, 5))
    assert packet_bits in stream_bits(data)


def test_field_out_of_range() -> None:
    with pytest.raises(TelegramError, match=r"d_leveltr: value 32768 out of range for 15 bits"):
        encode_telegram(telegram({**PACKET_41, "d_leveltr": 32768}))


def test_boolean_rejected_for_coded_integers() -> None:
    with pytest.raises(TelegramError, match=r"l_ackleveltr: must be an integer coded value"):
        encode_telegram(telegram({**PACKET_41, "l_ackleveltr": True}))


def test_unknown_packet_field_lists_expectations() -> None:
    with pytest.raises(TelegramError, match=r"unknown_field: unknown field"):
        encode_telegram(telegram({**PACKET_41, "unknown_field": 0}))


def test_removed_etcs_fields_rejected() -> None:
    with pytest.raises(TelegramError, match="telegram.format: unknown field"):
        encode_telegram({**telegram(), "format": "ctcs"})
    with pytest.raises(TelegramError, match="telegram.form: unknown field"):
        encode_telegram({**telegram(), "form": "long"})


def test_unknown_telegram_field() -> None:
    with pytest.raises(TelegramError, match=r"telegram.q_direction: unknown field"):
        encode_telegram({**telegram(), "q_direction": 0})


def test_group_items_must_be_objects() -> None:
    with pytest.raises(TelegramError, match=r"transitions\[1\]: must be an object"):
        encode_telegram(
            telegram(
                {
                    **PACKET_41,
                    "transitions": [
                        {"m_leveltr": 2, "nid_stm": None, "l_ackleveltr": 1},
                        5,
                    ],
                }
            )
        )


def test_group_exceeding_count_width() -> None:
    items = [{"m_leveltr": 2, "nid_stm": None, "l_ackleveltr": 0} for _ in range(32)]
    with pytest.raises(TelegramError, match=r"transitions: too many items for 5-bit count"):
        encode_telegram(telegram({**PACKET_41, "transitions": items}))


def test_empty_or_missing_packets_rejected() -> None:
    with pytest.raises(TelegramError, match="non-empty list"):
        encode_telegram({**TELEGRAM_HEADER, "packets": []})
    with pytest.raises(TelegramError, match="non-empty list"):
        encode_telegram(TELEGRAM_HEADER)


# --- Packets 21 (gradient), 27 (static speed), C1-in-E44 (track sections) ---
#
# The minimal fixtures below encode the enter-fs-mode line data: a flat
# 3000 m mainline at 120 km/h, three 500 m track circuits at 1700 Hz, one
# linked balise group. Their triple, assembled into the 2026-10-05 bench
# telegram header, must reproduce KNOWN_GOOD_LINE_DATA_B64 byte for byte —
# the payload the SUT accepted (PACKET_SPLIT_ERROR=0, NVALID_VARIABLE=0,
# PS->FS in the same cycle).

PACKET_21 = {
    "packet": 21,
    "q_dir": 2,
    "l_packet": 78,
    "q_scale": 1,
    "d_gradient": 0,
    "q_gdir": 0,
    "g_a": 0,
    "n_iter": 1,
    "gradients": [{"d_gradient": 3000, "q_gdir": 0, "g_a": 255}],
}

PACKET_27 = {
    "packet": 27,
    "q_dir": 2,
    "l_packet": 86,
    "q_scale": 1,
    "d_static": 0,
    "v_static": 24,
    "q_front": 0,
    "n_iter_diff": 0,
    "diffs": [],
    "n_iter_ssp": 1,
    "ssps": [{"d_static": 3000, "v_static": 127, "q_front": 0, "n_iter_diff": 0, "diffs": []}],
}

PACKET_C1 = {
    "packet": 44,
    "q_dir": 2,
    "l_packet": 141,
    "nid_xuser": 1,
    "q_dir_xuser": 2,
    "l_packet_xuser": 118,
    "q_scale": 1,
    "d_signal": 0,
    "nid_signal": 0,
    "nid_frequency": 1,
    "l_section": 500,
    "n_iter": 2,
    "sections": [
        {"nid_signal": 0, "nid_frequency": 1, "l_section": 500},
        {"nid_signal": 0, "nid_frequency": 1, "l_section": 500},
    ],
}

LINE_DATA_HEADER = {
    "q_updown": 1,
    "m_version": 16,  # V1.0 as accepted by the SUT (not the legacy test default 3)
    "q_media": 0,
    "n_pig": 0,
    "n_total": 0,
    "m_dup": 0,
    "m_mcount": 255,
    "nid_c": 2,
    "nid_bg": 520,
    "q_link": True,
}

# The SUT-accepted 2026-10-05 enter-fs-mode telegram (btm_line_data.py
# --selftest oracle), 104 bytes.
KNOWN_GOOD_LINE_DATA_B64 = (
    "kAB/gEEERWAnIAAAARdw/xuArIAAMABF3H8AsgRoBgOyAAACB9BAED6AED6f4AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
)


def test_enter_fs_mode_triple_golden_bytes() -> None:
    data = encode_telegram({**LINE_DATA_HEADER, "packets": [PACKET_21, PACKET_27, PACKET_C1]})
    assert base64.b64encode(data).decode() == KNOWN_GOOD_LINE_DATA_B64
    assert len(data) == 104


def test_packet_21_structural_bits() -> None:
    data = encode_telegram({**LINE_DATA_HEADER, "packets": [PACKET_21]})
    packet = bits(
        (21, 8), (2, 2), (78, 13), (1, 2), (0, 15), (0, 1), (0, 8), (1, 5), (3000, 15), (0, 1), (255, 8)
    )
    assert packet + EOT in stream_bits(data)[50:]


def test_packet_21_empty_group_and_multi_item() -> None:
    packet = {**PACKET_21, "l_packet": 48, "n_iter": 0, "gradients": []}
    data = encode_telegram({**LINE_DATA_HEADER, "packets": [packet]})
    head = bits((21, 8), (2, 2), (48, 13), (1, 2), (0, 15), (0, 1), (0, 8), (0, 5))
    assert head + EOT in stream_bits(data)[50:]
    repeats = [{"d_gradient": 800, "q_gdir": 1, "g_a": 5}, {"d_gradient": 1500, "q_gdir": 0, "g_a": 255}]
    data = encode_telegram(
        {**LINE_DATA_HEADER, "packets": [{**PACKET_21, "n_iter": 2, "gradients": repeats}]}
    )
    body = bits((2, 5)) + bits((800, 15), (1, 1), (5, 8)) + bits((1500, 15), (0, 1), (255, 8))
    assert body in stream_bits(data)


def test_packet_27_structural_bits_with_nested_diffs() -> None:
    packet = {
        **PACKET_27,
        "n_iter_diff": 1,
        "diffs": [{"nc_diff": 3, "v_diff": 10}],
        "ssps": [{"d_static": 3000, "v_static": 127, "q_front": 0, "n_iter_diff": 1,
                  "diffs": [{"nc_diff": 1, "v_diff": 7}]}],
    }
    data = encode_telegram({**LINE_DATA_HEADER, "packets": [packet]})
    packet_bits = bits(
        (27, 8), (2, 2), (86, 13), (1, 2), (0, 15), (24, 7), (0, 1),
        (1, 5), (3, 4), (10, 7),  # header diff list
        (1, 5),  # n_iter_ssp
        (3000, 15), (127, 7), (0, 1), (1, 5), (1, 4), (7, 7),  # SSP + nested diffs
    )
    assert packet_bits + EOT in stream_bits(data)[50:]


def test_packet_27_empty_groups() -> None:
    data = encode_telegram({**LINE_DATA_HEADER, "packets": [PACKET_27]})
    packet_bits = bits(
        (27, 8), (2, 2), (86, 13), (1, 2), (0, 15), (24, 7), (0, 1), (0, 5), (1, 5),
        (3000, 15), (127, 7), (0, 1), (0, 5),
    )
    assert packet_bits + EOT in stream_bits(data)[50:]


def test_packet_c1_structural_bits() -> None:
    data = encode_telegram({**LINE_DATA_HEADER, "packets": [PACKET_C1]})
    packet_bits = bits(
        (44, 8), (2, 2), (141, 13), (1, 9), (2, 2), (118, 13),
        (1, 2), (0, 15), (0, 4), (1, 5), (500, 15), (2, 5),
        (0, 4), (1, 5), (500, 15), (0, 4), (1, 5), (500, 15),
    )
    assert packet_bits + EOT in stream_bits(data)[50:]


@pytest.mark.parametrize(
    "packet",
    [{**PACKET_21, "l_packet": 111}, {**PACKET_27, "l_packet": 112},
     {**PACKET_C1, "l_packet": 113, "l_packet_xuser": 90}],
    ids=["21", "27", "c1"],
)
def test_line_data_l_packet_written_exactly_as_supplied(packet: dict) -> None:
    data = encode_telegram({**LINE_DATA_HEADER, "packets": [packet]})
    start = 50
    assert stream_bits(data)[start + 10 : start + 23] == f"{packet['l_packet']:013b}"
    if "l_packet_xuser" in packet:
        assert stream_bits(data)[start + 34 : start + 47] == f"{packet['l_packet_xuser']:013b}"


@pytest.mark.parametrize(
    ("packet", "key"),
    [
        (PACKET_21, "q_dir"), (PACKET_21, "l_packet"), (PACKET_21, "q_scale"),
        (PACKET_21, "d_gradient"), (PACKET_21, "q_gdir"), (PACKET_21, "g_a"),
        (PACKET_21, "n_iter"), (PACKET_21, "gradients"),
        (PACKET_27, "q_dir"), (PACKET_27, "l_packet"), (PACKET_27, "q_scale"),
        (PACKET_27, "d_static"), (PACKET_27, "v_static"), (PACKET_27, "q_front"),
        (PACKET_27, "n_iter_diff"), (PACKET_27, "diffs"), (PACKET_27, "n_iter_ssp"),
        (PACKET_27, "ssps"),
        (PACKET_C1, "q_dir"), (PACKET_C1, "l_packet"), (PACKET_C1, "nid_xuser"),
        (PACKET_C1, "q_dir_xuser"), (PACKET_C1, "l_packet_xuser"), (PACKET_C1, "q_scale"),
        (PACKET_C1, "d_signal"), (PACKET_C1, "nid_signal"), (PACKET_C1, "nid_frequency"),
        (PACKET_C1, "l_section"), (PACKET_C1, "n_iter"), (PACKET_C1, "sections"),
    ],
    ids=[f"21:{k}" for k in ("q_dir", "l_packet", "q_scale", "d_gradient", "q_gdir", "g_a", "n_iter", "gradients")]
    + [f"27:{k}" for k in ("q_dir", "l_packet", "q_scale", "d_static", "v_static", "q_front", "n_iter_diff", "diffs", "n_iter_ssp", "ssps")]
    + [f"c1:{k}" for k in ("q_dir", "l_packet", "nid_xuser", "q_dir_xuser", "l_packet_xuser", "q_scale", "d_signal", "nid_signal", "nid_frequency", "l_section", "n_iter", "sections")],
)
def test_line_data_missing_field(packet: dict, key: str) -> None:
    stripped = {k: v for k, v in packet.items() if k != key}
    with pytest.raises(TelegramError, match=rf"telegram\.packets\[0\]\.{key}: missing required field"):
        encode_telegram({**LINE_DATA_HEADER, "packets": [stripped]})


@pytest.mark.parametrize(
    ("packet", "expect"),
    [
        ({**PACKET_21, "extra": 0}, r"telegram\.packets\[0\]\.extra: unknown field"),
        ({**PACKET_27, "extra": 0}, r"telegram\.packets\[0\]\.extra: unknown field"),
        ({**PACKET_C1, "extra": 0}, r"telegram\.packets\[0\]\.extra: unknown field"),
        ({**PACKET_21, "gradients": [{**PACKET_21["gradients"][0], "extra": 0}]}, r"gradients\[0\]\.extra: unknown field"),
        ({**PACKET_27, "ssps": [{**PACKET_27["ssps"][0], "extra": 0}]}, r"ssps\[0\]\.extra: unknown field"),
        ({"packet": 27, **{k: v for k, v in PACKET_27.items() if k != "packet"},
          "ssps": [{**PACKET_27["ssps"][0], "diffs": [{"nc_diff": 0, "v_diff": 0, "extra": 0}]}],
          "n_iter_ssp": 1}, r"ssps\[0\]\.diffs\[0\]\.extra: unknown field"),
        ({**PACKET_C1, "sections": [{**PACKET_C1["sections"][0], "extra": 0}]}, r"sections\[0\]\.extra: unknown field"),
    ],
    ids=["21-pkt", "27-pkt", "c1-pkt", "21-item", "27-ssp-item", "27-nested-diff-item", "c1-item"],
)
def test_line_data_unknown_field(packet: dict, expect: str) -> None:
    with pytest.raises(TelegramError, match=expect):
        encode_telegram({**LINE_DATA_HEADER, "packets": [packet]})


@pytest.mark.parametrize(
    ("packet", "match"),
    [
        ({**PACKET_21, "gradients": 5}, r"gradients: must be a list"),
        ({**PACKET_27, "diffs": "x"}, r"diffs: must be a list"),
        ({**PACKET_27, "ssps": [5]}, r"ssps\[0\]: must be an object"),
        ({**PACKET_27, "ssps": [{**PACKET_27["ssps"][0], "diffs": 5}]}, r"ssps\[0\]\.diffs: must be a list"),
        ({**PACKET_C1, "sections": [5]}, r"sections\[0\]: must be an object"),
    ],
    ids=["21-list", "27-list", "27-object", "27-nested-list", "c1-object"],
)
def test_line_data_group_shape_errors(packet: dict, match: str) -> None:
    with pytest.raises(TelegramError, match=rf"telegram\.packets\[0\]\.{match}"):
        encode_telegram({**LINE_DATA_HEADER, "packets": [packet]})


@pytest.mark.parametrize(
    ("packet", "items"),
    [
        ({**PACKET_21, "gradients": [{"d_gradient": 0, "q_gdir": 0, "g_a": 0}] * 32}, r"gradients: too many items"),
        ({**PACKET_27, "diffs": [{"nc_diff": 0, "v_diff": 0}] * 32}, r"diffs: too many items"),
        ({**PACKET_27, "ssps": [{**PACKET_27["ssps"][0], "diffs": [{"nc_diff": 0, "v_diff": 0}] * 32}]}, r"ssps\[0\]\.diffs: too many items"),
        ({**PACKET_C1, "sections": [{"nid_signal": 0, "nid_frequency": 0, "l_section": 0}] * 32}, r"sections: too many items"),
    ],
    ids=["gradients", "diffs", "nested-diffs", "sections"],
)
def test_line_data_too_many_items(packet: dict, items: str) -> None:
    with pytest.raises(TelegramError, match=rf"telegram\.packets\[0\]\.{items} for 5-bit count"):
        encode_telegram({**LINE_DATA_HEADER, "packets": [packet]})


def test_ssps_list_capped_at_31_too() -> None:
    items = [{**PACKET_27["ssps"][0]} for _ in range(32)]
    with pytest.raises(TelegramError, match=r"ssps: too many items for 5-bit count"):
        encode_telegram({**LINE_DATA_HEADER, "packets": [{**PACKET_27, "ssps": items}]})


@pytest.mark.parametrize(
    ("packet", "match"),
    [
        ({**PACKET_21, "g_a": True}, r"g_a: must be an integer coded value"),
        ({**PACKET_27, "v_static": True}, r"v_static: must be an integer coded value"),
        ({**PACKET_C1, "nid_frequency": True}, r"nid_frequency: must be an integer coded value"),
        ({**PACKET_21, "d_gradient": 32768}, r"d_gradient: value 32768 out of range for 15 bits"),
        ({**PACKET_27, "v_static": 128}, r"v_static: value 128 out of range for 7 bits"),
        ({**PACKET_27, "ssps": [{**PACKET_27["ssps"][0], "diffs": [{"nc_diff": 16, "v_diff": 0}]}]},
         r"ssps\[0\]\.diffs\[0\]\.nc_diff: value 16 out of range for 4 bits"),
        ({**PACKET_C1, "nid_xuser": 512}, r"nid_xuser: value 512 out of range for 9 bits"),
        ({**PACKET_C1, "l_section": 32768}, r"l_section: value 32768 out of range for 15 bits"),
        ({**PACKET_21, "gradients": [{"d_gradient": 0, "q_gdir": 2, "g_a": 0}]}, r"gradients\[0\]\.q_gdir: value 2 out of range for 1 bits"),
    ],
    ids=["bool-g_a", "bool-v_static", "bool-nid_frequency", "d_gradient", "v_static",
         "nc_diff", "nid_xuser", "l_section", "q_gdir"],
)
def test_line_data_value_errors(packet: dict, match: str) -> None:
    with pytest.raises(TelegramError, match=rf"telegram\.packets\[0\]\.{match}"):
        encode_telegram({**LINE_DATA_HEADER, "packets": [packet]})
