# A-Train OBS Protocol Specification

This document specifies the wire protocol between the simulator and external
OBS (on-board observation and protection) processes, as **implemented** by
`src/a_train/adapters/atp/` (`protocol.py` framing and builders,
`connection.py` transport, `manager.py` dispatch). The architectural boundary it enforces --
"ATP requests, physics decides" -- is in `architectural.md` §4.1. The
browser-facing HTTP/WebSocket API is a separate contract (`web-api.md`).

---

## 1. Transport and Connection

### 1.1 Roles and topology

| Aspect          | Rule                                                                                                      |
| --------------- | --------------------------------------------------------------------------------------------------------- |
| Transport       | TCP, one persistent connection per OBS peer.                                                             |
| TCP server      | The **simulator** accepts OBS client connections on each configured listener.                            |
| TCP client      | The **OBS process** connects to A-Train and keeps the connection open.                                   |
| Stream content  | NDJSON: one UTF-8 JSON object per line, terminated by `\n`.                                               |
| Equipment target | The `cab` field in each command payload selects the cab for cab-scoped actions.                           |

The channel is live the moment TCP opens, and the simulator starts publishing
immediately. Every connected OBS peer receives the **same** whole-train
broadcast: all channels carry byte-identical messages.

### 1.2 Framing rules

- Every message is a single JSON **object** on one line; the newline is the
  message delimiter.
- The object must contain a string `"type"` field; anything else (invalid
  JSON, non-object, missing `type`) is answered with an `ERROR`
  (`malformed_message`, §5.1) and the connection stays up.
- A line longer than 64 KiB is a stream error: the session is dropped and the
  OBS client may reconnect.

### 1.3 Channel lifecycle

```text
A-Train listener: STOPPED ──start()──> READY ──shutdown──> STOPPED
OBS client:       disconnected ──TCP open──> connected ──close/error──> disconnected
```

`GET /api/atp/status` reports listener readiness and the number of connected
OBS clients (§6.2). Listener `READY` indicates that A-Train is accepting
connections. The same response carries per-session telemetry — peer address,
socket state, message counters, and the last raw NDJSON line in each
direction — for every open OBS connection.

### 1.4 Reconnection and backoff

OBS owns reconnect policy and may retry after a failed connection or dropped
session. A-Train remains listening and accepts each new connection.

On every accepted connection the simulator publishes the latest snapshot
immediately, so a reconnected OBS peer is brought up to date.

### 1.5 Dead-link detection

Link failure detection is TCP-based: a closed or reset socket ends the
session. A-Train continues listening; the OBS client may reconnect (§1.4).

---

## 2. Message Conventions

### 2.1 Envelope

Every message is a JSON object whose `type` selects its meaning:

```json
{ "type": "<lowercase message name>", ...fields }
```

Unrecognized inbound `type` values receive `ERROR unknown_message_type`
(§5.1).

### 2.2 Identity fields

The simulator hosts one configured train. Every inbound `OBS_COMMAND`
requires `cab`, which selects the target for cab-scoped actions. Outbound
`TRAIN_STATE` equipment entries also carry `cab`, allowing each peer to
select the instances it needs from the shared broadcast. Invalid or missing
`cab` values are rejected (`invalid_obs_command`, §5.1).

### 2.3 Units

```text
x_m             m     position: distance from a fixed origin on a single linear track
v_mps           m/s   speed, signed
a_mps2          m/s²  acceleration
drive           dimensionless, [-1.0, 1.0]
```

Kinematic wire fields embed their unit in the name (`_m`, `_mps`, `_mps2`).

### 2.4 Message catalog

| Type        | Wire value        | Direction        | Trigger                                                                             | Spec  |
| ----------- | ----------------- | ---------------- | ----------------------------------------------------------------------------------- | ----- |
| TRAIN_STATE | `"train_state"`     | simulator → OBS | Cyclic: every published core snapshot.                                              | §3.1 |
| OBS_COMMAND | `"cmd"`       | OBS → simulator | Whenever OBS wants to move the train, work the doors, or assert protection signals. | §4.1 |
| ERROR (in)  | `"error"`       | OBS → simulator | OBS reports its own problem; logged only.                                           | §4.3 |
| ERROR (out) | `"error"`       | simulator → OBS | Reply to any rejected or malformed input.                                           | §5   |

These message families define the protocol. Unknown inbound `type` values
receive an `ERROR` response (§5.1).

---

## 3. Simulator → OBS Messages

See the equipment field table for the `TRAIN_STATE.equipments` entry schema.

### 3.1 TRAIN_STATE — cyclic world observation

Sent once per READY peer for every snapshot the core publishes (after each
fixed simulation step while running, and after each immediately-applied
control). All peers receive the same whole-train content.

```json
{
  "type": "train_state",
  "v_mps": 22.31,
  "a_mps2": -0.15,
  "x_m": 15320.40,
  "dir": "forward",
  "equipments": [
    { "type": "btm", "cab": 1, "state": { "b64": null, "cnt": 0 } },
    { "type": "loco_sig", "cab": 1, "state": { "low_freq": "LU", "carry_freq": "2600" } },
    { "type": "obs_stcs_atp_duo", "cab": 1, "state": {
        "digital_out": "110110000000000000000000000000"
    } }
  ]
}
```

| Field            | Type   | Notes                                                                                                                                                  |
| ---------------- | ------ | ------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `v_mps`      | number | m/s, signed: negative means rearward travel.                                       |
| `a_mps2`     | number | m/s² of the last integrated step.                                                  |
| `x_m`        | number | m along the linear track from the fixed origin; may decrease with rearward motion. |
| `dir`        | string | Derived from the speed sign: `"forward"`, `"backward"`, or `"stopped"`.            |
| `equipments` | array  | Whole-train equipment entries. See the equipment field table below.                |

#### Equipment entry fields

| Field | Type |
| ----- | ---- |
| `type` | string |
| `cab` | integer |
| `state` | object |

Field names in the following equipment tables are relative to that entry's
`state` object. The entries published here are exactly the declared OBS
family (architectural.md §3.5): a device joins the wire by subclassing
`ObsEquipment` in `domain/equipment/obs/`, and `OBS_TYPES` is derived from
the class tree — no type-name prefix matching.

#### BTM (`btm`) state fields

| State field | Type |
| ----------- | ---- |
| `b64` | string or `null` |
| `cnt` | integer |

#### Loco signaling (`loco_sig`) state fields

The loco-signaling entry ships as the `loco_sig` OBS-family equipment
(track-circuit reader): one entry per fitted cab joins the `equipments`
array alongside `btm` and the STCS ATP entries, carrying that cab's
`loco_sig` instance values.

| State field | Type | Notes |
| ----------- | ---- | ----- |
| `low_freq` | string or `null` | Low-frequency code, e.g. `"LU"`. `null` = never read since reset. Choice table in web-api.md. |
| `carry_freq` | string or `null` | Carrier frequency, e.g. `"1701.4"`; `""` = no carrier (no-code section). `null` = never read. |

Configured per cab with `{"type": "loco_sig", "cab_id": n}` (optional
`params.initial_low_frequency` / `params.initial_carry_frequency`); driven
through the REST equipment control endpoint (web-api.md).

#### STCS ATP Duo (`obs_stcs_atp_duo`) state fields

| State field | Type | Notes |
| ----------- | ---- | ----- |
| `digital_out` | string | Packed train-out feedback bits (§4.2). |

The named state maps (`train_in`, `train_out`, with `name`/`value`/
`blockable`/`blocked` per entry), the last raw command, and its time are
internal train state observable through the REST/WebSocket API
(`web-api.md`); OBS receives only the packed `digital_out` line.

#### STCS ATP Solo (`obs_stcs_atp_solo`) state fields

| State field | Type | Notes |
| ----------- | ---- | ----- |
| `digital_out` | string | Packed train-out feedback bits (§4.2). |

Same as Duo: only the packed `digital_out` line is sent; the named state
maps stay in the REST/WebSocket API.

#### Pusu ATP (`pusu_atp`) state fields

| State field | Type | Notes |
| ----------- | ---- | ----- |
| `digital_out` | string | Packed train-out feedback bits (§4.2). |

Same shape as the STCS variants: only the packed `digital_out` line ships;
the named state maps and last raw command stay in the REST/WebSocket API.

The train-in and train-out signal names and bit meanings are listed in §4.2.

`TRAIN_STATE` provides OBS with a read-only observation for protection
decisions. OBS acts on the train through `OBS_COMMAND` (§4.1; architectural
boundary §4.1 of `architectural.md`).

A BTM delivery is made through the simulator's REST equipment endpoint
(`web-api.md`, `POST /api/trains/{id}/equipment/btm_1/control`), and the latest BTM
state appears in the next published `TRAIN_STATE`.

---

## 4. OBS → Simulator Messages

### 4.1 OBS_COMMAND — the only inbound action

OBS requests a normalized train action and identifies the target cab in the
message. The physics determines the result.

```json
{
  "type": "cmd",
  "cab": 1,
  "drive": -1.0,
  "door": "close",
  "atp_signal": "0001000"
}
```

| Field          | Type   | Required                                                            | Validation                                                  |
| -------------- | ------ | ------------------------------------------------------------------- | ----------------------------------------------------------- |
| `cab`        | int    | **yes**                                                             | Positive integer matching a configured cab; the core validates the target (§4.1 step 4). |
| `drive`      | number | At least one of `drive`, `door`, or `atp_signal` is required        | Finite JSON number in `[-1.0, 1.0]`.                  |
| `door`       | string | At least one of `drive`, `door`, or `atp_signal` is required        | Exactly `"open"` or `"close"`.                         |
| `atp_signal` | string | At least one of `drive`, `door`, or `atp_signal` is required        | Non-empty string containing only `"0"` and `"1"` (§4.2). |

Processing pipeline (manager → core):

1. Validate framing and fields (fail → `ERROR invalid_obs_command`, nothing
   applied).
2. Map to the transport-neutral commands the REST API uses, stamping the
   domain train identity from the core:
   - `drive` → `TrainControlCommand(train, TrainControl(cab, drive))`
   - `door` → two `EquipmentCommand` values targeting `left_door` and `right_door` with the same command
   - `atp_signal` → one ATP panel command (the cab's first fitted `obs_stcs_atp_*` or `pusu_atp` instance) targeting the named `cab`, containing the raw signal (§4.2)
      A message may carry several fields; each contributes its commands in the
      order listed above.
3. Submit to `SimulationCore`'s command queue. Only `run_loop()` consumes the
   queue; OBS commands interleave with browser commands in arrival order and
   are applied at the same point in the update cycle (immediately, then on
   every fixed step).
4. If the core rejects a command, the OBS peer receives
   `ERROR command_rejected`. Other commands in the same message are
   processed independently.

Semantics of the two controls:

- `drive`: signed normalized lever. Positive values scale the traction
  limit; negative values scale the deceleration limit as a brake-style force
  that clamps at zero speed and holds a standing train at rest. The demand
  persists until the next command. An engaged driving system takes priority
  over the legacy lever; the stored lever demand applies again when all
  driving systems are disengaged.
- `door`: sets the train-level door equipment state immediately; door state
  and movement are independent in this version.

Any peer may command any configured cab. The `cab` field selects the target
equipment and control. All peers have equal authority (§3.3 of
`architectural.md`).

### 4.2 atp_signal — binary protection signals

`atp_signal` is an ordered bit string, e.g. `"0001000"`, with bit index 0 at
the left. A `1` activates the corresponding state and a `0` clears it.
Positions omitted from a shorter string retain their current values. Reset
clears train-in states. Bits beyond the selected equipment layout are ignored.
The layout is the addressed cab's panel table — STCS Duo/Solo or Pusu (the
per-panel bit tables below).

Protection braking follows fail-safe wiring levels: the `emergency_brake_*`
and `maximum_service_brake_7` lines command braking when low and the
`service_brake_*` lines when high, and every brake row actuates only while
`cut_off_traction` is high. Each STCS instance re-asserts its actuated effort
on every intent pass; efforts sum across rows and instances, clamp to a
train-total brake of 1.0, oppose the current motion, and produce no force at
standstill.

##### Duo train-in bits

| Bit index | Train-in state | Meaning |
| --------- | -------------- | ------- |
| 0 | `emergency_brake_1` | Emergency brake 1 line, active-low: while `cut_off_traction` is high, `0` commands 0.7 protection-brake effort; `1` releases it. |
| 1 | `emergency_brake_2` | Emergency brake 2 line, active-low: while `cut_off_traction` is high, `0` commands 0.7 protection-brake effort; `1` releases it. |
| 2 | `maximum_service_brake_7` | Maximum service brake line, active-low: while `cut_off_traction` is high, `0` commands 0.7 motion-opposing protection-brake effort alongside the driver — zero force at standstill, the train stops within a step; `1` releases it. |
| 3 | `ato_enable` | ATO enable assertion. |
| 4 | `turnback_activation` | Turnback activation assertion. |
| 5 | `powerless_passed_command` | Powerless-passed command assertion. |
| 6 | `cut_off_traction` | Resets the addressed cab's driving system to `off` / `off` / `0.0` and sets legacy drive demand to zero during equipment-intent resolution and before each physics step. Once cleared, the driving system can be commanded again; drive demand remains zero until explicitly changed. While high it also gates the protection-brake actuation of the emergency- and service-brake lines. |
| 7 | `service_brake_4` | Service brake 4 line, active-high: while `cut_off_traction` is high, `1` commands 0.4 protection-brake effort; `0` releases it. |
| 8 | `service_brake_1` | Service brake 1 line, active-high: while `cut_off_traction` is high, `1` commands 0.1 protection-brake effort; `0` releases it. |
| 9 | `open_left_door_permit_1` | Left-door opening permit 1 assertion. |
| 10 | `open_left_door_permit_2` | Left-door opening permit 2 assertion. |
| 11 | `open_right_door_permit_1` | Right-door opening permit 1 assertion. |
| 12 | `open_right_door_permit_2` | Right-door opening permit 2 assertion. |
| 13 | `powerless_passed_select` | Powerless-passed selection assertion. |
| 14 | `c2_authorized` | C2 authorization assertion. |
| 15 | `c2_zero_speed` | C2 zero-speed assertion. |
| 16 | `turnback_indicator` | Turnback indicator assertion. |

##### Solo train-in bits

| Bit index | Train-in state | Meaning |
| --------- | -------------- | ------- |
| 0 | `emergency_brake_1` | Emergency brake 1 line, active-low: while `cut_off_traction` is high, `0` commands 0.7 protection-brake effort; `1` releases it. |
| 1 | `emergency_brake_2` | Emergency brake 2 line, active-low: while `cut_off_traction` is high, `0` commands 0.7 protection-brake effort; `1` releases it. |
| 2 | `maximum_service_brake_7` | Maximum service brake line, active-low: while `cut_off_traction` is high, `0` commands 0.7 motion-opposing protection-brake effort alongside the driver — zero force at standstill, the train stops within a step; `1` releases it. |
| 3 | `ato_enable` | ATO enable assertion. |
| 4 | `turnback_activation` | Turnback activation assertion. |
| 5 | `powerless_passed_command` | Powerless-passed command assertion. |
| 6 | `cut_off_traction` | Resets the addressed cab's driving system to `off` / `off` / `0.0` and sets legacy drive demand to zero during equipment-intent resolution and before each physics step. Once cleared, the driving system can be commanded again; drive demand remains zero until explicitly changed. While high it also gates the protection-brake actuation of the emergency- and service-brake lines. |
| 7 | `service_brake_4` | Service brake 4 line, active-high: while `cut_off_traction` is high, `1` commands 0.4 protection-brake effort; `0` releases it. |
| 8 | `service_brake_1` | Service brake 1 line, active-high: while `cut_off_traction` is high, `1` commands 0.1 protection-brake effort; `0` releases it. |
| 9 | `powerless_passed_select` | Powerless-passed selection assertion. |
| 10 | `open_left_door_permit_1` | Left-door opening permit 1 assertion. |
| 11 | `open_left_door_permit_2` | Left-door opening permit 2 assertion. |
| 12 | `open_right_door_permit_1` | Right-door opening permit 1 assertion. |
| 13 | `open_right_door_permit_2` | Right-door opening permit 2 assertion. |
| 14 | `turnback_indicator` | Turnback indicator assertion. |

##### Duo train-out bits

| Bit | Train-out state | Meaning |
| ---: | --------------- | ------- |
| 0 | `emergency_brake_1_inner_feedback` | Derived: inverts the `emergency_brake_1` line level; high while that bit is `0` (that brake commanding). |
| 1 | `emergency_brake_2_inner_feedback` | Derived: inverts the `emergency_brake_2` line level; high while that bit is `0` (that brake commanding). |
| 2 | `emergency_brake_feedback` | Derived: NAND of the two emergency-brake line levels; low only while both bits are `1` (both released), high as soon as either is `0`. |
| 3 | `service_brake_7_feedback` | Derived: inverts the `maximum_service_brake_7` line level; high while that bit is `0` (that brake commanding). |
| 4 | `cab_activation` | Cab activation state. |
| 5 | `direction_handle_forward_1` | Forward direction handle state; same value as bit 6. |
| 6 | `direction_handle_forward_2` | Duplicate forward direction handle wire; same value as bit 5. |
| 7 | `direction_handle_backward` | Backward direction handle state. |
| 8 | `sleep_signal` | Active-low feedback for `cab_activation`. |
| 9 | `traction_handle_traction` | Traction handle state. |
| 10 | `traction_handle_brake` | Brake handle state. |
| 11 | `turnback_button` | Turnback button state; operator-set through the Web API. |
| 12 | `turnback_activation_feedback` | Active-low feedback for `turnback_activation`. |
| 13 | `left_door_open_button` | Left-door open button state; operator-set through the Web API. |
| 14 | `right_door_open_button` | Right-door open button state; operator-set through the Web API. |
| 15 | `left_door_close_button` | Left-door close button state; operator-set through the Web API. |
| 16 | `right_door_close_button` | Right-door close button state; operator-set through the Web API. |
| 17 | `key_activation` | Key activation state. |
| 18 | `left_door_open_permit_feedback` | Left-door opening permit feedback. |
| 19 | `right_door_open_permit_feedback` | Right-door opening permit feedback. |
| 20 | `door_state_1` | Left-door state; true while `left_door` is open. |
| 21 | `door_state_2` | Right-door state; true while `right_door` is open. |
| 22 | `cbtc_authorized_command` | CBTC control feedback; true while the switch box's CBTC control pair (bits 24 and 29) is asserted. |
| 23 | `c2_control_state_1_1` | First C2 control wire; asserted with bit 28 when C2 is selected, including AUTO when only C2 is authorized. |
| 24 | `c2_control_state_2_1` | First CBTC control wire; asserted with bit 29 when CBTC is selected, including AUTO when only CBTC is authorized. |
| 25 | `system_switch_c2` | Mirrors C2 switch-box position; operator-set through the Web API in operator-managed layouts. |
| 26 | `system_switch_auto` | Mirrors AUTO switch-box position; operator-set through the Web API in operator-managed layouts. |
| 27 | `system_switch_cbtc` | Mirrors CBTC switch-box position; operator-set through the Web API in operator-managed layouts. |
| 28 | `c2_control_state_1_2` | Second C2 control wire; mirrors bit 23. |
| 29 | `c2_control_state_2_2` | Second CBTC control wire; mirrors bit 24. |

##### Solo train-out bits

| Bit | Train-out state | Meaning |
| ---: | --------------- | ------- |
| 0 | `emergency_brake_1_inner_feedback` | Derived: inverts the `emergency_brake_1` line level; high while that bit is `0` (that brake commanding). |
| 1 | `emergency_brake_2_inner_feedback` | Derived: inverts the `emergency_brake_2` line level; high while that bit is `0` (that brake commanding). |
| 2 | `emergency_brake_feedback` | Derived: NAND of the two emergency-brake line levels; low only while both bits are `1` (both released), high as soon as either is `0`. |
| 3 | `service_brake_7_feedback` | Derived: inverts the `maximum_service_brake_7` line level; high while that bit is `0` (that brake commanding). |
| 4 | `cab_activation` | Cab activation state. |
| 5 | `direction_handle_forward_1` | Forward direction handle state; same value as bit 6. |
| 6 | `direction_handle_forward_2` | Duplicate forward direction handle wire; same value as bit 5. |
| 7 | `direction_handle_backward` | Backward direction handle state. |
| 8 | `sleep_signal` | Active-low feedback for `cab_activation`. |
| 9 | `traction_handle_traction` | Traction handle state. |
| 10 | `traction_handle_brake` | Brake handle state. |
| 11 | `turnback_button` | Turnback button state; operator-set through the Web API. |
| 12 | `turnback_activation_feedback` | Active-low feedback for `turnback_activation`. |
| 13 | `left_door_open_button` | Left-door open button state; operator-set through the Web API. |
| 14 | `right_door_open_button` | Right-door open button state; operator-set through the Web API. |
| 15 | `left_door_close_button` | Left-door close button state; operator-set through the Web API. |
| 16 | `right_door_close_button` | Right-door close button state; operator-set through the Web API. |
| 17 | `key_activation` | Key activation state. |
| 18 | `left_door_open_permit_feedback` | Left-door opening permit feedback. |
| 19 | `right_door_open_permit_feedback` | Right-door opening permit feedback. |
| 20 | `door_state_1` | Left-door state; true while `left_door` is open. |
| 21 | `door_state_2` | Right-door state; true while `right_door` is open. |

##### Pusu train-in bits

| Bit index | Train-in state | Meaning |
| --------- | -------------- | ------- |
| 0 | `emergency_brake` | Emergency brake assertion. |
| 1 | `service_brake` | Service brake assertion. |
| 2 | `cut_traction` | Traction-cut assertion; observed only, no train-facing logic yet. |
| 3 | `hold_pressure_no` | Hold-pressure normally-open contact. |
| 4 | `hold_pressure_nc` | Hold-pressure normally-closed contact. |
| 5 | `reduce_pressure_no` | Reduce-pressure normally-open contact. |
| 6 | `reduce_pressure_nc` | Reduce-pressure normally-closed contact. |
| 7 | `neutral_section_pass` | Neutral-section (phase break) passing assertion. |

##### Pusu train-out bits

| Bit | Train-out state | Meaning |
| ---: | --------------- | ------- |
| 0 | `direction_handle_mutual` | Direction-handle zero position (mutual use, no direction committed); mirrors the cab's driving-system handle fact. |
| 1 | `direction_handle_forward` | Forward direction handle state; mirrors the cab's driving-system handle fact. |
| 2 | `direction_handle_backward` | Backward direction handle state; mirrors the cab's driving-system handle fact. |
| 3 | `traction_handle_traction` | Traction handle state; mirrors the cab's driving-system handle fact. |
| 4 | `traction_handle_brake` | Brake handle state; mirrors the cab's driving-system handle fact. |
| 5 | `emergency_brake_feedback` | Derived: follows the `emergency_brake` input level; blockable. |
| 6 | `service_brake_feedback` | Derived: follows the `service_brake` input level; blockable. |

### 4.3 error (inbound)

OBS may report its own faults with the same envelope as §5:

```json
{ "type": "error", "code": "atp_internal", "detail": "..." }
```

The simulator logs the message (`WARNING`) and the session continues.

---

## 5. ERROR (simulator → OBS)

Any rejected inbound message receives a response when framing permits, while
the simulation and other connections continue.

```json
{
  "type": "error",
  "code": "invalid_obs_command",
  "detail": "drive must be a finite value in [-1.0, 1.0]"
}
```

| Field      | Type   | Notes                                   |
| ---------- | ------ | --------------------------------------- |
| `code`   | string | Machine-readable category, table below. |
| `detail` | string | Human-readable explanation.             |

The simulator sends each response on the connection that supplied the
request.

### 5.1 Code table

| Code                     | Raised when                                                       | Effect on session                                    |
| ------------------------ | ----------------------------------------------------------------- | ---------------------------------------------------- |
| `malformed_message`    | Invalid JSON, a non-object JSON value, or a missing/invalid `type` field. | Session continues.                            |
| `unknown_message_type` | Unrecognized `type` value (§2.4).                              | Session continues.                                   |
| `invalid_obs_command`  | Missing/invalid `cab` or a field validation failure (§4.1 step 1). | Nothing applied; session continues.                  |
| `command_rejected`     | The simulation core refused the resulting command (§4.1 step 4). | The other command of the same message still applies. |

---

## 6. Configuration and Observability

### 6.1 Configuring listeners

Listeners are configured in the flat startup file given as the CLI argument
(`a-train train.json`; when the argument is omitted, `train.json` or the
first `train.*.json` in the current directory is auto-selected), as the
top-level `obs_host` string of
`host:port` addresses for A-Train to bind (`README.md` shows the usage;
`config.py` defines validation):

```json
{
  "train_id": "TRAIN001",
  "cabs": [ ... ],
  "physics": { ... },
  "equipment": [ ... ],
  "obs_host": "127.0.0.1:9101,127.0.0.1:9102"
}
```

```bash
python -m a_train train.json
```

- `obs_host` is a `host:port` string; comma-separated parts configure several
  listeners. Unknown top-level keys fail startup; the whole file is validated
  before the server starts.
- Validation requires a non-empty host and a port from 1 to 65535.
  OBS connects to the configured addresses. Every accepted peer receives the
  same broadcast and may command any cab. Configure multiple listener
  addresses as needed. A missing or empty `obs_host` starts without a
  listener.

The same top level defines the train: `train_id`, `cabs`, `physics`, and
`equipment` instances.

### 6.2 Channel status

`GET /api/atp/status` reports each configured listener (`host`, `port`),
listener lifecycle (`READY` / `STOPPED`), a `ready` boolean, and `active_peers`,
plus a `sessions` array with live adapter-local telemetry per open OBS peer:
remote address, socket `state`, `connected_at`, `received_count`, `sent_count`,
and the truncated `last_inbound` / `last_outbound` wire text with timestamps.
Counters and last-message text stay in the ATP/API adapters and never enter
simulation snapshots. Rates are computed client-side by polling and diffing
the counters. See `web-api.md`.

---

## 7. Guarantees

- Messages on one channel arrive in submission order (TCP, single writer).
- OBS peer errors are contained to their own channels: bad input receives an
  error response, and bounded snapshot queues absorb slow draining by
  dropping the oldest snapshot. Physics advances independently of adapter
  I/O (architectural §2.6).
- Peer sessions open, close, and fail independently of the simulation loop
  and of one another.

---

## Appendix: Typical Session

```text
simulator starts (TCP server)            OBS process connects, channel READY
simulator ──> {"type":"train_state",...}              (every published snapshot)
simulator ──> {"type":"train_state",...}
OBS     ──> {"type":"cmd","cab":1,"drive":-1.0}
simulator ──> {"type":"train_state","a_mps2":-2.0,...}  (deceleration applied)
simulator ──> {"type":"train_state",...,"equipments":[...,{"type":"btm","cab":1,"state":{"b64":"ASOk/wCBcg==","cnt":1}}]}
OBS     ──> {"type":"cmd","cab":1,"door":"open","drive":0.5}
              (two commands: control, then equipment)
OBS     ──> {"type":"cmd","cab":1,"atp_signal":"0001000"}
              (protection bits asserted; state lands in the core)
simulator ──> {"type":"train_state",...,"equipments":[...,{"type":"obs_stcs_atp_duo","cab":1,"state":{"digital_out":"0110001111..."}}]}
simulator ──> {"type":"error","code":"invalid_obs_command",...}  (on a bad request)
```
