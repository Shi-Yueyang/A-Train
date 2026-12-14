# A-Train BTM Telegram Encoding (JSON to CTCS Balise Frame User Data)

This document specifies the JSON contract accepted by the simulator's BTM
equipment endpoint and the CTCS transponder telegram bit stream it produces,
as implemented by `src/a_train/telegram/`. Encoding happens at the adapter
edge; everything downstream (train model, BTM equipment, snapshots, ATP wire
protocol) keeps treating the payload as opaque bytes (architectural.md §7.3).

## 1. Endpoint

`POST /api/trains/{train_id}/equipment/{btm_key}/control` (web-api.md) with a
`telegram` param instead of the raw base64 `data` field:

```json
{
  "params": {
    "cab_id": 1,
    "telegram": {
      "q_updown": 1,
      "m_version": 3,
      "q_media": 0,
      "n_pig": 0,
      "n_total": 0,
      "m_dup": 0,
      "m_mcount": 255,
      "nid_c": 0,
      "nid_bg": 0,
      "q_link": false,
      "packets": [
        { "packet": 41, "q_dir": 1, "l_packet": 63, "q_scale": 0, "d_leveltr": 1234, "m_leveltr": 2, "nid_stm": null, "l_ackleveltr": 5, "n_iter": 0, "transitions": [] }
      ]
    }
  }
}
```

- `telegram` is accepted only for equipment of type `btm`; `telegram` and
  `data` are mutually exclusive.
- Any validation failure returns **HTTP 400** whose `detail` starts with the
  offending JSON field path (e.g.
  `telegram.packets[0].d_leveltr: value 32768 out of range for 15 bits (0-32767)`);
  the simulation state is unchanged.
- On success the encoded bytes are delivered exactly like a `data` payload:
  `payload_b64` in the equipment snapshot and in the next `TRAIN_STATE`
  (obs-api.md §3.1).
- The raw `data` base64 field remains the authoritative escape hatch for
  test vectors, vendor formats, or anything this encoder cannot express.

All field values are **raw coded integers** exactly as printed in the frame
and packet tables. The caller must provide every header field and every
variable packet field, including explicit `null` values for inactive
conditional fields and empty repeat lists. The encoder translates the supplied
values to binary; it does not apply defaults, enums, unit offsets, or scaling.

## 2. Frame layout

Fixed 830-bit frame (104 output bytes), MSB first, transmission order left
to right:

| Section                    | Bits | Notes                                          |
| -------------------------- | ---: | ---------------------------------------------- |
| Frame header (§3)          |   50 | `Q_UPDOWN` … `Q_LINK`                          |
| User packet area (§4)       |  772 | packets in caller order, zero-padded           |
| Information end            |    8 | `1111 1111` marks the end of the frame         |

- Each packet is self-delimiting: `NID_PACKET` (8 bits) + `Q_DIR` (2 bits) +
  `L_PACKET` (13 bits) + packet fields. `L_PACKET` is caller-supplied and
  written verbatim; the STCS ATP requires it to be the **whole-packet
  length** — from `NID_PACKET` through the last field (see §6).
- Content that does not fit the 772-bit user packet area is rejected.
- Output padding: the frame is already a whole number of bytes (830 bits →
  104 bytes; the last 6 bits belong to the zero padding).
- Air-interface channel coding (scrambling, 10-to-11 symbols, check bits)
  is **not** applied: a BTM delivers unshaped frame user data to ATP.

## 3. Header fields

All 50 header bits in transmission order; every field is settable, with the
defaults below encoding an uplink balise telegram.

| Field        | Bits | Required | Notes                                                          |
| ------------ | ---: | :------: | -------------------------------------------------------------- |
| `q_updown`   |    1 | yes | Direction: `0` = train-to-track (车对地), `1` = track-to-train (地对车). |
| `m_version`  |    7 | yes | Language/code version (`0010000` = V1.0).                      |
| `q_media`    |    1 | yes | Medium: `0` = balise (应答器), `1` = loop (环线).              |
| `n_pig`      |    3 | yes | Position in group, offset-coded.                              |
| `n_total`    |    3 | yes | Balises in group, offset-coded.                               |
| `m_dup`      |    2 | yes | `00` different, `01` same as next, `10` same as previous.      |
| `m_mcount`   |    8 | yes | Message counter (0-255).                                       |
| `nid_c`      |   10 | yes | Region code (high 7 = region, low 3 = sub-region).             |
| `nid_bg`     |   14 | yes | Balise identity (high 6 = station, low 8 = balise number).     |
| `q_link`     |    1 | yes | `1` = balise group is linked.                                  |

The values above are raw coded integers; the offset and split semantics stay
with the caller, exactly as in the standard tables.

## 4. Packets

Supported `packet` numbers: **21** (gradient profile), **27** (static speed
profile), **41** (level transition order), **44** with `nid_xuser` 1
(C1-in-E44, CTCS-1 track sections).

### 4.1 Packet 41 — 等级转换信息包 (level transition order)

Every packet object requires `"packet": 41` plus the fields below. The encoder
writes each supplied value in transmission order:

| Field          | Bits | Value / meaning                                |
| -------------- | ---: | ---------------------------------------------- |
| `nid_packet`   |    8 | fixed `0010 1001` (= 41), written by the encoder |
| `q_dir`        |    2 | 验证方向 (see enums below)                     |
| `l_packet`     |   13 | 信息包位数: whole-packet length (§2, §6), supplied by caller |
| `q_scale`      |    2 | 距离/长度的分辨率 (see enums below)            |
| `d_leveltr`    |   15 | 到等级转换点的距离                             |
| `m_leveltr`    |    3 | 转换的列控等级                                 |
| `nid_stm`      |    8 | 转换的非 ETCS 等级, only while `m_leveltr == 1` (STM) |
| `l_ackleveltr` |   15 | 等级转换点外方确认区段长度                     |
| `n_iter`       |    5 | 包含等级转换点的数量, supplied by caller |
| `transitions`  |    N | repeated items (max 31)                        |

Each `transitions` item: `m_leveltr` (3), `nid_stm` (8, only when that
item's `m_leveltr == 1`; otherwise it must be explicitly `null`), `l_ackleveltr` (15,
等级转换点外方确认区段长度).

Enum values from the table (informational — the encoder accepts raw coded
integers and does not restrict enum membership):

- `q_dir`: `00` reverse valid, `01` forward valid, `10` both, `11` reserved.
- `q_scale`: `00` = 10 cm, `01` = 1 m, `10` = 10 m.
- `m_leveltr`: `000` ETCS-0, `001` STM, `010` ETCS-1, `011` ETCS-2
  (CTCS-3), `100` ETCS-3 (CTCS-4).
- `nid_stm`: `0000 0001` CTCS-0, `0000 0010` CTCS-1, `0000 0011` CTCS-2,
  `0001 0000` reserved.

### 4.2 Packet 21 — 坡度信息包 (gradient profile)

| Field        | Bits | Value / meaning                                |
| ------------ | ---: | ---------------------------------------------- |
| `nid_packet` |    8 | fixed `21`, written by the encoder             |
| `q_dir`      |    2 | 验证方向                                        |
| `l_packet`   |   13 | whole-packet length, supplied by caller        |
| `q_scale`    |    2 | 距离分辨率                                      |
| `d_gradient` |   15 | 变坡点距离                                      |
| `q_gdir`     |    1 | 坡度方向: `0` 下坡 (downhill), `1` 上坡 (uphill) |
| `g_a`        |    8 | 千分坡度                                       |
| `n_iter`     |    5 | 坡段数量, supplied by caller                    |
| `gradients`  |    N | repeated items (max 31)                        |

Each `gradients` item: `d_gradient` (15, 变坡点间距离/坡段长度), `q_gdir` (1),
`g_a` (8).

SUT acceptance notes (validated by the ATP, **not** by this encoder):
`g_a` must be ≤ 35 (‰) or exactly `255` (END marker), the **last item's
`g_a` must be 255** (`BTM_G_A_END` in `btm_etcs21_parse.c`), and uphill
`g_a` may not be 0.

### 4.3 Packet 27 — 线路允许速度信息包 (static speed profile)

Two-level repetition: a header difference list, then SSP segments each
carrying their own nested difference list.

| Field          | Bits | Value / meaning                             |
| -------------- | ---: | ------------------------------------------- |
| `nid_packet`   |    8 | fixed `27`, written by the encoder          |
| `q_dir`        |    2 | 验证方向                                     |
| `l_packet`     |   13 | whole-packet length, supplied by caller     |
| `q_scale`      |    2 | 距离分辨率                                   |
| `d_static`     |   15 | 限制速度起点距离                             |
| `v_static`     |    7 | 允许速度 (5 km/h steps)                      |
| `q_front`      |    1 | 速度标量方向                                  |
| `n_iter_diff`  |    5 | 头部列车类型数量 difference count            |
| `diffs`        |    N | header repeated items (max 31)              |
| `n_iter_ssp`   |    5 | 区段数量 SSP segment count                   |
| `ssps`         |    N | repeated SSP segments (max 31)              |

Each `diffs` item: `nc_diff` (4, 列车类型), `v_diff` (7, 速度差). Each `ssps`
item: `d_static` (15), `v_static` (7), `q_front` (1), `n_iter_diff` (5), and
its own `diffs` list (same item shape as the header's, required even when
empty). Wire order per `BTM_parse_and_check_ETCS27`: header scalars →
`n_iter_diff` → header diffs → `n_iter_ssp` → per segment (scalars →
`n_iter_diff` → nested diffs).

SUT acceptance notes: `v_static` must be ≤ 120 or exactly `127` (END marker),
the **last segment's `v_static` must be 127** (`BTM_V_STATIC_END`);
`v_diff` must be < 121.

### 4.4 Packet 44, NID_XUSER 1 — C1 轨道电路信息包 (CTCS-1 track sections)

The CTCS-1 packet is wrapped in an ETCS-44 packet header plus a user-sub
header; both `l_packet` fields are caller-supplied raw values.

| Field             | Bits | Value / meaning                            |
| ----------------- | ---: | ------------------------------------------ |
| `nid_packet`      |    8 | fixed `44`, written by the encoder         |
| `q_dir`           |    2 | 验证方向                                    |
| `l_packet`        |   13 | whole-packet length (see union note below) |
| `nid_xuser`       |    9 | user ID: `1` = CTCS-1                      |
| `q_dir_xuser`     |    2 | 验证方向 (sub-header)                        |
| `l_packet_xuser`  |   13 | xuser body length, supplied by caller      |
| `q_scale`         |    2 | 距离分辨率                                  |
| `d_signal`        |   15 | 信号点距离                                  |
| `nid_signal`      |    4 | 信号类型 (first section)                     |
| `nid_frequency`   |    5 | 载频 (first section)                        |
| `l_section`       |   15 | 轨道电路长度 (first section)                 |
| `n_iter`          |    5 | 区段数量 additional sections, supplied by caller |
| `sections`        |    N | repeated section items (max 31)            |

Each `sections` item: `nid_signal` (4), `nid_frequency` (5), `l_section` (15).

SUT acceptance notes: the ATP checks the union
`l_packet == l_packet_xuser + 8 + 2 + 13` at telegram split time
(`Union_check_L_PACKET` in `btm_telegram.c`) and rejects `nid_signal ≥ 8`,
`nid_frequency ≥ 13`, and sideband mismatches in `btm_ctcs1_parse.c` — the
encoder writes what it is given.

## 5. Validation rules

- Unknown fields at any level (`telegram`, packet, item) are rejected —
  typos must not silently drop data.
- Integer fields must be JSON integers (not booleans, not strings) in
  `[0, 2^bits - 1]`.
- Missing required fields, `packet` numbers outside `[21, 27, 41, 44]`,
  oversized repeat lists, and content that exceeds the frame are rejected.
- Repeat lists must be supplied even when empty (`n_iter: 0` with
  `gradients: []` etc.); the count field and the list length are **not**
  cross-checked — a mismatch encodes silently and the SUT rejects the
  telegram.

## 6. Specification provenance and open checks

- Frame layout (§2, §3): the CTCS transponder telegram table supplied by
  the project owner (50-bit header, 772-bit user packet area, 8-bit
  `1111 1111` information-end field).
- Packet 41 (framing, widths, enums) is the CTCS level transition order
  table supplied by the project owner; it uses an 8-bit `NID_PACKET` and
  `NID_STM`, unlike the 10-bit `NID_PACKET`/`NID_NTC` of ETCS Baseline 3.
- Packets 21, 27, and 44/C1 (framing, widths) are taken from the SUT packet
  headers `CVC-Noir/Source/ATP_CODE/BTM/BTM_PACKETS/btm_etcs21_define.h`,
  `btm_etcs27_define.h`, `btm_ctcs1_define.h` (plus `BTM_GENERIC/btm_define.h`
  for shared widths), cross-verified against the SUT-accepted line-data
  telegram exercised on the bench 2026-10-05 and 2026-10-13; the
  `test_enter_fs_mode_triple_golden_bytes` vector pins byte-identity with
  that payload.
- `L_PACKET` convention (resolved by bench evidence): the STCS ATP requires
  the **whole-packet length** — `NID_PACKET` through the last field. Every
  `BTM_parse_and_check_*` asserts `l_packet == tmp_idx - start_idx`, and
  `Split_telegram_packets` advances by `l_packet` from the packet start.
  The encoder writes the caller-supplied value verbatim, so callers targeting
  this ATP must supply whole-packet lengths. The legacy packet-41 golden
  vectors in `tests/test_telegram_codec.py` carry bits-after values and are
  structural-only assertions — not ATP-accepted payloads.
- The ATP parses packets 21/27/44-C1 only from **linked** balise groups
  (`q_link: 1` in the telegram header); unlinked telegrams are refused
  upstream of the packet parsers (`btm_c2ato_packets_manager.c`).
