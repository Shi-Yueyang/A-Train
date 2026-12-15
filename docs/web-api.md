# A-Train HTTP / WebSocket API Specification

This document specifies the browser-facing API as **implemented** by
`src/a_train/adapters/api/`. It is the contract for the web client and for
automation (§6.1): every GUI operation has an equivalent REST call, and the
browser never touches simulator internals.

## Conventions

- Base URL: the host the app is run on, e.g. `http://127.0.0.1:8000`.
- All request and response bodies are JSON (`Content-Type: application/json`).
- All mutating endpoints submit commands to the `SimulationCore`; they never
  modify world objects directly (§2.1).
- An invalid command returns **HTTP 400** with `{"detail": "<error message>"}`
  and leaves the simulation state unchanged. Unknown train IDs return 400 for
  commands (the core reports them) and 404 for reads.
- Unknown extra fields in a request body are ignored.
- Units: position in metres, speed in m/s, acceleration in m/s², all times in
  seconds. The nominal fixed step is `0.05 s` (§2.3).

### Enums

`simulation_state` (§2.2):

| Value       | Meaning                           |
| ----------- | --------------------------------- |
| `STOPPED` | No simulation time advances.      |
| `RUNNING` | The core advances time and world. |
| `PAUSED`  | World state and time are frozen.  |

`time_mode` (§2.3):

| Value        | Time advancement                                |
| ------------ | ----------------------------------------------- |
| `REALTIME` | `simulation_delta = wall_delta`               |
| `SCALED`   | `simulation_delta = wall_delta * multiplier`  |
| `MANUAL`   | Advances only via`POST /api/simulation/step`. |

## Cab representation

Cab activation is native train state, not equipment. The train exposes
`cabs`: one `{ "cab_id": int, "active": bool, "key": bool, "facing": string }` entry per
configured cab, in configured order. `facing` is the cab's immutable track
facing (`"forward"` drives toward increasing position, `"backward"` toward
decreasing); the driving system maps its cab-relative direction handle through
it. It changes through `POST /api/trains/{train_id}/commands` with `cab_id`
plus `active`.

## Equipment representation

The train exposes equipment as a flat array of independently addressed
instances. Each entry has a behavior `type`, a unique instance `key`, a
type-specific `state` object, and `cab_id` -- the owning cab for cab-scoped
equipment (`null` for train-level instances such as doors). `cab_id` is
informational in the Web API; `key` remains the address for equipment
commands:

```json
{
  "equipment": [
    { "type": "door", "key": "left_door", "cab_id": null, "state": { "state": "closed" } },
    { "type": "door", "key": "right_door", "cab_id": null, "state": { "state": "closed" } },
    { "type": "btm", "key": "btm_1", "cab_id": 1, "state": { "cab_id": 1, "payload_b64": null, "received_count": 0 } },
    { "type": "driving_system", "key": "driving_system_1", "cab_id": 1, "state": { "cab_id": 1, "facing": "forward", "control_mode": "manual", "mode": "off", "direction": "off", "acceleration": 0.0, "target_speed": null, "target_position": null, "max_speed": null, "speed_gain": null, "manual_mode": "off", "manual_direction": "off", "manual_acceleration": 0.0, "law": null, "control_options": [ { "value": "manual", "label": "Manual", "targets": [] }, { "value": "hold_speed", "label": "Hold speed", "targets": ["target_speed"] }, { "value": "stopping_envelope", "label": "Stopping envelope", "targets": ["target_position", "max_speed", "speed_gain"] } ] } },
    { "type": "driving_system", "key": "driving_system_2", "cab_id": 2, "state": { "cab_id": 2, "facing": "backward", "control_mode": "manual", "mode": "off", "direction": "off", "acceleration": 0.0, "target_speed": null, "target_position": null, "max_speed": null, "speed_gain": null, "manual_mode": "off", "manual_direction": "off", "manual_acceleration": 0.0, "law": null, "control_options": [ { "value": "manual", "label": "Manual", "targets": [] }, { "value": "hold_speed", "label": "Hold speed", "targets": ["target_speed"] }, { "value": "stopping_envelope", "label": "Stopping envelope", "targets": ["target_position", "max_speed", "speed_gain"] } ] } },
    { "type": "switch_box", "key": "switch_box_1", "cab_id": 1, "state": { "cab_id": 1, "position": "c2", "c2_authorized": false, "cbtc_authorized": false } },
    { "type": "obs_stcs_atp_duo", "key": "obs_stcs_atp_duo_1", "cab_id": 1, "state": {
        "last_command": null,
        "last_command_time": null,
        "train_out_signal": "110110000000000000000000000000",
        "train_in_states": [ { "name": "emergency_brake_1", "value": false, "blockable": false, "blocked": false } ],
        "train_out_states": [ { "name": "emergency_brake_1_inner_feedback", "value": true, "blockable": true, "blocked": false } ]
    } }
  ]
}
```

Equipment commands address the instance directly through
`POST /api/trains/{train_id}/equipment/{equipment_key}/control`, carrying the
instance's control fields in a `params` object. There is no implicit slot or
type grouping.

## Endpoints

### GET /api/status

Returns the current control state.

**Response 200** (`StatusResponse`):

```json
{
  "simulation_state": "STOPPED",
  "simulation_time": 0.0,
  "time_mode": "MANUAL",
  "time_multiplier": 1.0
}
```

| Field                | Type           | Notes                                    |
| -------------------- | -------------- | ---------------------------------------- |
| `simulation_state` | string enum    | `STOPPED` / `RUNNING` / `PAUSED`   |
| `simulation_time`  | number         | Seconds since reset.                     |
| `time_mode`        | string enum    | `REALTIME` / `SCALED` / `MANUAL`   |
| `time_multiplier`  | number or null | Only meaningful while in`SCALED` mode. |

### POST /api/simulation/start

Runs the core. Idempotent while already running. Body: none.

**Response 200**: `StatusResponse` after the transition.

### GET /api/atp/status

Read-only view of each configured A-Train ATP listener and each live OBS
peer session (obs-api.md §6.2). `connections` is empty when no ATP listeners
are configured. Channels carry no cab binding, so entries name the local
listener address and current number of connected ATP clients. `sessions`
lists adapter-local telemetry for every currently open peer connection
(empty after shutdown or when no peer is connected); it never appears in
simulation snapshots.

**Response 200**:

```json
{
  "connections": [
    {
      "host": "127.0.0.1",
      "port": 9101,
      "state": "READY",
      "ready": true,
      "active_peers": 1
    }
  ],
  "sessions": [
    {
      "peer": "127.0.0.1:54321",
      "host": "127.0.0.1",
      "port": 54321,
      "state": "READY",
      "connected_at": 1765800000.5,
      "received_count": 3,
      "sent_count": 148,
      "last_inbound": "{\"type\":\"cmd\",\"cab\":1,\"v_mps\":20}",
      "last_inbound_at": 1765800002.1,
      "last_outbound": "{\"type\":\"train_state\",\"v_mps\":20.1,...}",
      "last_outbound_at": 1765800002.3
    }
  ]
}
```

`connections[]` fields:

| Field   | Type   | Notes                                                                     |
| ------- | ------ | ------------------------------------------------------------------------- |
| `host`         | string | Local address A-Train binds. |
| `port`         | int    | Local TCP port A-Train binds. |
| `state`        | string | `READY` while the listener is active; otherwise `STOPPED`. |
| `ready`        | bool   | True while A-Train is accepting TCP connections. |
| `active_peers` | int    | Number of currently connected ATP clients. |

`sessions[]` fields:

| Field | Type | Notes |
| ----- | ---- | ----- |
| `peer` | string | Remote address as `host:port`. |
| `host`, `port` | string, int | Remote (OBS client) address. |
| `state` | string | `READY` while the socket is open; otherwise `CLOSED`. |
| `connected_at` | number | POSIX seconds at acceptance. |
| `received_count` | int | NDJSON lines read from the peer (including malformed ones). |
| `sent_count` | int | NDJSON messages written to the peer. |
| `last_inbound` / `last_outbound` | string or null | Raw last wire text in that direction, truncated to 4096 chars; null until the first message. |
| `last_inbound_at` / `last_outbound_at` | number or null | POSIX seconds of that message. |

Message rates are not published: poll this endpoint and diff the counters.

### POST /api/simulation/pause

Pauses the core. Idempotent while paused or stopped. Body: none.

**Response 200**: `StatusResponse`.

### POST /api/simulation/reset

Restores the configured initial world state, sets `simulation_time` to `0.0`,
clears all control, equipment, and link-cut state, and leaves the core
`STOPPED` — or re-enters `RUNNING` under `auto_run`, the default startup
policy (set `"auto_run": false` in the startup config to boot and stay
stopped).
Body: none.

**Response 200**: `StatusResponse`.

### POST /api/simulation/time-mode

Selects the time mode. Resets the wall-clock reference so paused time is never
accumulated (§2.5).

**Request body** (`TimeModeRequest`):

```json
{ "mode": "SCALED", "time_multiplier": 2.0 }
```

| Field               | Type           | Notes                                                |
| ------------------- | -------------- | ---------------------------------------------------- |
| `mode`            | string enum    | `REALTIME` / `SCALED` / `MANUAL`.              |
| `time_multiplier` | number or null | Required for`SCALED`; must be positive and finite. |

**Response 200**: `StatusResponse`.

**Errors**: 400 unknown mode; missing or invalid multiplier for `SCALED`.

### POST /api/simulation/step

Advances simulation time in `MANUAL` mode only. The request returns after all
whole fixed steps for `delta` have been processed (fractional remainder is
retained in the accumulator, §2.3).

**Request body** (`StepRequest`):

```json
{ "delta": 0.5 }
```

| Field     | Type   | Notes                         |
| --------- | ------ | ----------------------------- |
| `delta` | number | Non-negative, finite seconds. |

**Response 200**: `StatusResponse`.

**Errors**: 400 not in `MANUAL` mode; negative or non-finite `delta`.

### GET /api/trains

Returns the single configured train in the response envelope retained for the
WebSocket contract.

**Response 200**:

```json
{ "trains": [ { "train_id": "TRAIN001", "...": "..." } ] }
```

Items are `TrainResponse` objects (see [Response models](#response-models)).

### GET /api/trains/{train_id}

Reads one train.

**Response 200**: `TrainResponse`.

**Errors**: 404 unknown train.

### POST /api/trains/{train_id}/commands

Applies a normalized control through the train aggregate (§3.3). Control state
changes are accepted immediately; physical effects appear at the next fixed
step boundary.

**Request body** (`TrainControlRequest`):

```json
{ "cab_id": 1, "active": true, "key": true }
```

Train-wide drive demand can be submitted without selecting a cab:

```json
{ "drive_demand": 0.75 }
```

| Field            | Type           | Notes                                                                                                                                                             |
| ---------------- | -------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `cab_id`       | integer or null | Required for `active` and `key`; must be a configured cab. Omit for train-wide `drive_demand`. |
| `drive_demand` | number or null | Signed lever in `[-1.0, 1.0]`: positive drives (traction limit), negative decelerates toward zero (decel limit) and never moves a standing train rearward. Overwritten while any driving system is engaged. Omitted or null leaves it unchanged. |
| `active`       | bool or null   | Sets this cab's native activation flag; requires `cab_id`. Omitted or null leaves it unchanged; it never affects control acceptance or dynamics. |
| `key`          | bool or null   | Sets whether the key is inserted in this cab; requires `cab_id`. Omitted or null leaves it unchanged. |

**Response 200**: `TrainResponse`.

**Errors**: 400 unknown train; `cab_id` is not a configured cab; `drive_demand`
outside `[-1.0, 1.0]` or not finite.

### POST /api/trains/{train_id}/equipment/{equipment_key}/control

Sets train-facing equipment state on one instance (§3.5). `{key}` is the
unique instance key. Equipment changes are applied immediately by the core
(like train controls) and do not advance simulation time; driving-system
automatic targets affect dynamics on the next fixed step. Other equipment
does not directly affect train motion. The dispatcher validates `params`
against the addressed instance's published control schema (§3.5) and returns
400 with the component's error message on unknown fields, an empty `params`
object, or invalid values.

**Request body** (`EquipmentControlRequest`):

| Field    | Type   | Notes |
| -------- | ------ | ----- |
| `params` | object | Exactly the settable control fields of the addressed instance's equipment type, published by `GET .../control-schema` below. |

Fields by equipment type (the schema endpoint is authoritative for names,
types, and required-ness):

| Type | `params` fields |
| ---- | --------------- |
| `door` | `command`: `"open"` / `"close"` (required). |
| `btm` | `data`: base64 opaque payload (obs-api.md §3.2); invalid base64 → 400. `telegram`: complete JSON CTCS balise telegram encoded exactly as supplied (btm-telegram.md); mutually exclusive with `data`. `cab_id`: optional consistency check. |
| `loco_sig` | `low_frequency` / `carry_frequency`: closed string choice tables (obs-api.md §3.1); at least one required per request. |
| `obs_stcs_atp_duo` | `command` (raw ATP→train bit string), `train_out_signal`, `train_in_signals`, `train_out_signals`, `block`, `unblock`; semantics below. |
| `pusu_atp` | Same panel contract as `obs_stcs_atp_duo` over the Pusu bit layout (obs-api.md §4.2); the two `*_brake_feedback` rows are derived (blockable), handle rows mirror the driving system. |
| `driving_system` | `mode`, `direction`, `acceleration`, `control_mode`, and the law targets `target_speed`, `target_position`, `max_speed`, `speed_gain`; semantics below. |
| `switch_box` | `position`: `"c2"` / `"auto"` / `"cbtc"`; `c2_authorized` / `cbtc_authorized` booleans. |

For a structured BTM `telegram` request, the successful `200` response is the
updated `TrainResponse` plus an `encoded` object containing the exact payload
sent to the BTM:

```json
{
  "encoded": {
    "hex": "83 00 7f 80 ...",
    "b64": "gwB/gAAA..."
  }
}
```

The `hex` value is space-separated lowercase bytes. The `b64` value is the
same payload encoded as base64. Other equipment requests return the normal
`TrainResponse` without `encoded`.

**Semantics per equipment key**:

| Key      | Behavior                                                                                                                                                                                               |
| -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `left_door`, `right_door` | `command` `"open"` / `"close"` sets the selected door state. |
| `btm_1`, `btm_2` | Delivers opaque `data` to that BTM instance. |
| `loco_sig_<cab>` | Sets the cab's loco-signaling (track-circuit) reader coding. `low_frequency` must be one of `L2`, `L`, `LU`, `LU2`, `U`, `U2S`, `U2`, `U3`, `UUS`, `UU`, `HB`, `HU`, `H`, `L4`, `L5`, `No-code-H`, `No-code-B`; `carry_frequency` one of `""` (no carrier), `550`, `750`, `650`, `850`, `1701.4`, `1698.7`, `2301.4`, `2298.7`, `2001.4`, `1998.7`, `2601.4`, `2598.7`, `25A`, `25B`, `50A`, `50B`. Omitted fields keep their value; both omitted → 400. `null` (never read) until first set or configured `initial_low_frequency` / `initial_carry_frequency` params. The snapshot publishes both choice tables as `low_frequencies` / `carry_frequencies`, so clients build the selectors from published state instead of a hard-coded copy. |
| `obs_stcs_atp_duo_1`, `obs_stcs_atp_duo_2` | `command` is recorded as `last_command` on the addressed cab's STCS Duo instance, together with the wall-clock time of arrival as `last_command_time`. `train_in_signals` and `train_out_signals` apply sparse, named updates without changing omitted bits; train-in updates do not update `last_command`. An update to a derived train-out signal is accepted only while blocked. Bulk `train_out_signal` asserts train→ATP bits; derived feedbacks (brake feedbacks and sleep) and real-state mirrors (cab/key activation, door, driving-handle, switch-box position, and the four `c2_control_state_*` bits on a cab with a fitted switch box) are re-established and reject the override, while operator-owned signals (buttons, panel states, and those four bits on a cab without a switch box) take manual assertions as given. `block` freezes the simulator's derivation of named *derived* signals (snapshot rows with `blockable: true`): while blocked such a bit keeps its last value, manual updates stick, and ATP-side reactions to input bits are unaffected. `unblock` resumes derivation; the bit self-heals on the same application. Unknown signal names and non-blockable names in `block`/`unblock` are rejected 400, all-or-nothing. |
| `driving_system_1`, `driving_system_2` | In `manual` control mode, sets any subset of the three driver-room handles (no interlocks; each position is independently settable). A legacy request containing `mode`, `direction`, or `acceleration` without `control_mode` selects manual mode. While a cab's handle `mode` is `"traction"` or `"brake"`, that driving system **overwrites** the legacy `drive_demand` lever for every step. Any other `control_mode` arms a registered speed-planning control law — `hold_speed` tracks a signed `target_speed` setpoint, and `stopping_envelope` drives to the absolute `target_position` ahead of the cab's facing, slowing under a stopping-speed envelope, with `max_speed` as a cap, `speed_gain` as its configurable proportional speed-tracking gain (default `4.0` 1/s), and a 0.05 m arrival tolerance. A target behind the facing is accepted but not pursued: the law demands zero speed, braking to a stop and holding neutral, and never reverses, including after overshooting. A law is armed with its required targets; omitted optional parameters use the law's declared defaults. A follow-up request carrying only that law's targets (no `control_mode`) updates them in place, and targets belonging to no armed law are rejected 400. Automatic control updates effective handles before each physics step; while moving, the direction handle follows the train's travel direction relative to the cab, including during braking and speed holding. At standstill, it is off unless traction is being applied to start in a direction. `manual_*` snapshot fields retain the operator's stored handles. The snapshot publishes `law` (the currently armed control law, `null` in manual mode) and `control_options` — manual plus every registered law as `{value, label, targets}` — so clients build the control list and its fields from published state instead of a hard-coded copy. |
| `switch_box_<cab>` | `position` sets the cab's system-selection box to `"c2"`, `"auto"`, or `"cbtc"` (reset returns it to `"c2"`); the selected physical position is mirrored one-hot to STCS ATP, including `system_switch_auto` while set to `"auto"`. The four `c2_control_state_*` bits assert the C2 pair in C2 position, the CBTC pair in CBTC position, and in AUTO assert a pair only when its authorization is exclusively true; equal authorization values in AUTO set all four low. `c2_authorized` and `cbtc_authorized` are independent authorization states and do not alter the selector position. `cbtc_authorized` can be set through this equipment endpoint or the CBTC switch-logic WebSocket (`/ws/cbtc`). The matching STCS ATP instance feeds `c2_authorized` back to the box when its ATP input signal is true. On a cab with no fitted box the switch bits remain plain operator-asserted panel bits. |

While `cut_off_traction` is high on an STCS ATP instance, its same-cab driving system is continuously reset to `off` / `off` / `0.0`, and the train-wide legacy drive-demand lever is asserted to zero on equipment-intent resolution, including before each physics step. When the signal goes low, that driving system can be commanded again; drive demand remains zero until explicitly changed.

While high, the instance also actuates protection brakes from its train-in levels: `emergency_brake_1`, `emergency_brake_2`, and `maximum_service_brake_7` command 0.7 effort each while `0` (active-low), and `service_brake_4` and `service_brake_1` command 0.4 and 0.1 while `1`. These rows have no effect while `cut_off_traction` is low. Actuated efforts are re-asserted on every intent pass, sum across rows and STCS instances, clamp to a train-total brake of 1.0, oppose the current motion, and produce no force at standstill (obs-api.md §4.2).

**Example**:

```http
POST /api/trains/TRAIN001/equipment/left_door/control
Content-Type: application/json

{ "params": { "command": "open" } }
```

**Response 200**: `TrainResponse`.

**Errors**: 400 unknown train; unknown equipment key (no such equipment on the
train); unknown, empty, or invalid `params` fields for the target equipment.

### GET /api/trains/{train_id}/equipment/{equipment_key}/control-schema

Publishes the settable control fields of one equipment instance, generated
from its control dataclass (§3.5). Clients build control forms from this
instead of a hard-coded per-type field list.

**Response 200** (`ControlSchemaResponse`):

```json
{
  "fields": [
    { "name": "data", "type": "bytes", "required": true, "wire": "base64" },
    { "name": "cab_id", "type": "int", "required": false, "wire": null }
  ]
}
```

| Field | Type | Notes |
| ----- | ---- | ----- |
| `fields[].name` | string | Parameter name inside the `params` object of `POST .../control`. |
| `fields[].type` | string | One of `str`, `int`, `float`, `bool`, `bytes`, `dict`, `tuple`, `list`. |
| `fields[].required` | boolean | `true` when the field has no default; omitting it is a 400. |
| `fields[].wire` | string | Transport coercion the adapter applies — `"base64"` decodes a string to `bytes` — or `null`. |

**Errors**: 404 unknown train; 404 unknown equipment key.

### Link cuts (physical equipment wires)

A link cut drops every intent delivery over one concrete physical wire: an
intent `source` (equipment key or `cab_<id>` broadcast source) reaching a
`target` (equipment key or `"train"`). A cut wire is **stale, not zeroed**:
the recipient keeps its last delivered value until the wire is restored,
and restores self-heal on the next delivery (§3.7). Grouped feedback fans
out per physical wire: cutting `left_door -> obs_stcs_atp_duo_1` leaves
`left_door -> obs_stcs_atp_duo_2` live. `reset()` clears all cuts. The current
cut set is reported in every train snapshot as `link_cuts`.

| Method & Path                                          | Body / params                                   | Meaning                                |
| ------------------------------------------------------ | ----------------------------------------------- | -------------------------------------- |
| `PUT /api/trains/{train_id}/links`                     | `{ "cuts": [ { "source", "target" }, ... ] }`   | Replace the whole cut set; `[]` restores all. |
| `POST /api/trains/{train_id}/links/cut`                | `{ "source": "...", "target": "..." }`          | Cut one wire; already-cut is a no-op.  |
| `DELETE /api/trains/{train_id}/links/cut?source=&target=` | query params                                  | Restore one wire; restoring a live wire is a no-op. |

**Example**:

```http
POST /api/trains/TRAIN001/links/cut
Content-Type: application/json

{ "source": "left_door", "target": "obs_stcs_atp_duo_1" }
```

```http
DELETE /api/trains/TRAIN001/links/cut?source=left_door&target=obs_stcs_atp_duo_1
```

**Response 200**: `TrainResponse` reflecting the updated set.

**Errors**: 400 unknown source/target (not an installed equipment key or a
configured `cab_<id>`; targets additionally may be `"train"`), self-cut
(`source == target`). A `PUT` replaces all-or-nothing: an invalid set leaves
the previous cuts untouched.

## Response models

### StatusResponse

See `GET /api/status`.

### TrainResponse

A read-only snapshot of one train. Physical fields keep their names and
meanings across versions; equipment state is nested under `equipment`, keyed
by equipment type (§3.5).

```json
{
  "train_id": "TRAIN001",
  "cabs": [
    { "cab_id": 1, "active": true, "key": false, "facing": "forward" },
    { "cab_id": 2, "active": false, "key": true, "facing": "backward" }
  ],
  "speed": 0.5,
  "acceleration": 1.5,
  "position": 0.0125,
  "direction": "forward",
  "drive_demand": 1.0,
  "equipment": [
    { "type": "door", "key": "left_door", "state": { "state": "closed" } },
    { "type": "door", "key": "right_door", "state": { "state": "closed" } },
    { "type": "btm", "key": "btm_1", "state": { "cab_id": 1, "payload_b64": null, "received_count": 0 } },
    { "type": "driving_system", "key": "driving_1", "state": { "cab_id": 1, "facing": "forward", "mode": "off", "direction": "off", "acceleration": 0.0 } },
    { "type": "obs_stcs_atp_duo", "key": "obs_stcs_atp_duo_1", "state": {
        "last_command": null,
        "last_command_time": null,
        "train_out_signal": "110110000000000000000000000000",
        "train_in_states": [ { "name": "emergency_brake_1", "value": false, "blockable": false, "blocked": false } ],
        "train_out_states": [ { "name": "emergency_brake_1_inner_feedback", "value": true, "blockable": true, "blocked": false } ]
    } }
  ],
  "link_cuts": []
}
```

| Field            | Type   | Notes                                                           |
| ---------------- | ------ | --------------------------------------------------------------- |
| `train_id`     | string | Stable identifier.                                              |
| `cabs`         | array  | Native cab state: one `{cab_id, active, key, facing}` per configured cab, in configured order. `key` reports whether that cab's key is inserted. |
| `speed`        | number | m/s, signed: negative means rearward travel.                    |
| `acceleration` | number | m/s², the value actually applied during the last step (§3.4). |
| `position`     | number | m along the linear track; may decrease with rearward motion.   |
| `direction`    | string | Derived from the speed sign: `"forward"` (v > 0), `"backward"` (v < 0), `"stopped"` (v = 0). |
| `drive_demand` | number | The held legacy signed lever in`[-1.0, 1.0]`; without an engaged driving system, negative values decelerate toward (and clamp at) zero and never move a standing train rearward. Ignored for any step in which a driving system or the ATP protection brake is engaged, but its value persists. |
| `equipment`    | array | One `{type, key, state}` entry per equipment instance. |

| `link_cuts`    | array | Active physical wire cuts `{source, target}` (equipment-wire faults, "Link cuts" above and §3.7). |

**`equipment` entries**:

| Field | Shape | Notes |
| ----- | ----- | ----- |
| `type` | string | Equipment behavior type. |
| `key` | string | Unique equipment instance key. |
| `state` | object | Type-specific state. |

**`obs_stcs_atp_duo_<cab_id>` state**: each configured cab has its own STCS Duo instance.
`last_command` is the raw ATP bit string (null until the first `atp_signal` on
that cab); `last_command_time` is the wall-clock time in POSIX seconds (UTC)
at which the core applied that command (null until the first command, cleared
by reset); `train_in_states` and `train_out_states` are every
decoded signal as `{name, value, blockable, blocked}` in bit order (17 train-in, 30 train-out;
names and meanings in obs-api.md §4.2); `train_out_signal` is the train-out
state as one bit string. Each signal row's `blockable` is true exactly for the six train-out
signals whose value STCS derives from other signals it holds — the four brake
feedback rows, `turnback_activation_feedback`, and `sleep_signal` — and `blocked` reports the active freeze set through `block`/`unblock`
(cleared by `simulation/reset`). Every other row — train-in bits, asserted
real-state mirrors (door, cab/key, driving-handle, switch-box, and the four
`c2_control_state_*` rows when a switch box is fitted), and operator-owned
panel signals including those four rows on cabs without a switch box — is
`blockable: false`; freeze an asserted
mirror with its `source -> obs_stcs_atp_duo_<cab>` link cut (stale, not zeroed)
rather than with `block`. `door_state_1` / `door_state_2` mirror the
`left_door` / `right_door` open state. `direction_handle_forward_1` and
`direction_handle_forward_2` are duplicate bit wires of one
'direction handle forward' signal and always read identically (the
`_1`/`_2` suffix is not a cab index); `direction_handle_backward`,
`traction_handle_traction`, and `traction_handle_brake` mirror the cab's
remaining handle positions. All five are projected onto these rows at
ingest by that cab's own `driving_system_<cab>` feedback intent; a cut on
that wire leaves them stale and manually assertable until a delivery
after restore self-heals them. A fitted switch box asserts the
`c2_control_state_*` rows from its position and authorization: C2 asserts the
two `*_1_*` rows, CBTC asserts the two `*_2_*` rows, and AUTO asserts one pair
only when that system is exclusively authorized; equal authorization values
in AUTO leave all four rows low. `system_switch_c2` / `system_switch_auto` /
`system_switch_cbtc` mirror the fitted `switch_box_<cab>` one-hot; unfitted
cabs keep those rows and the `c2_control_state_*` rows operator-owned.

**`pusu_atp_<cab_id>` state**: same field shape as STCS Duo
(`last_command`, `last_command_time`, `train_out_signal`,
`train_in_states`, `train_out_states`) over the 8-input / 7-output Pusu
layout (obs-api.md §4.2). `emergency_brake_feedback` and
`service_brake_feedback` follow their train-in signals at read time and are
the only `blockable` rows; `direction_handle_mutual` (zero position),
`direction_handle_forward` / `direction_handle_backward` /
`traction_handle_traction` / `traction_handle_brake` mirror the cab's
`driving_system_<cab>` handle fact at ingest (stale-not-zeroed under a link
cut); the input rows are operator-asserted. The panel reports only — it emits no
train-facing intents yet.

Future addons add entries without changing existing physical fields; a train
without an equipment instance simply omits that entry.

**Immutability**: snapshots are read-only views; writing fields back through a
command body has no effect (extra fields are ignored).

## WebSocket /ws/cbtc

This endpoint serves the external CBTC switch-logic protocol. It is distinct
from the dashboard snapshot stream at `/ws` and uses the same HTTP server.
The client sends text JSON messages. A cab must have a configured switch box,
and only one client may be connected for a given cab; different cabs may
connect concurrently.

The client begins with:

```json
{ "type": "hello", "cab_id": 1 }
```

For a cab with a switch box, the server sends `hello_ack`, then the current
input state:

```json
{ "type": "hello_ack", "cab_id": 1 }
{ "type": "cbtc-in", "cbtc_active": false, "c2_authorized": false }
```

`cbtc_active` is true when the selector position is `cbtc`, or when the
position is `auto` and CBTC is authorized while C2 is not. `c2_authorized`
is read from the same cab's switch box. The server sends another complete
`cbtc-in` whenever either input changes.

The client reports its effective authorization with:

```json
{ "type": "cbtc-out", "cbtc_authorized": true }
```

The server applies `cbtc_authorized` directly to the same cab's switch box
through the simulation core. No response is sent for `cbtc-out`; any resulting
input-state change is published as `cbtc-in`.

If the cab has no switch box, or already has a connected switch-logic client,
the server closes with WebSocket code `1008` and does not send `hello_ack`.
Malformed JSON, unexpected message types, or invalid fields close with code
`1002`. Only `cbtc-out` is accepted after the handshake.

## WebSocket /ws

### Equipment contract

The equipment model is flat in every REST and WebSocket response. `equipment`
is an array of entries shaped as `{ "type": string, "key": string, "state":
object }`. The key uniquely identifies one instance, for example
`left_door`, `right_door`, `btm_1`, `driving_system_1`, or `obs_stcs_atp_duo_1`. Equipment
commands address that instance directly through
`/api/trains/{train_id}/equipment/{key}/control`; there is no implicit
type grouping or slot field.

One-way live state stream (simulator → browser, §5.3). The client receives:

1. the latest snapshot immediately after connecting;
2. one snapshot after every nominal fixed step while running or stepping;
3. one snapshot after every control-state transition (run / pause / reset /
   time mode).

**Message** (JSON object):

```json
{
  "simulation_state": "RUNNING",
  "simulation_time": 123.45,
  "time_mode": "SCALED",
  "time_multiplier": 2.0,
  "trains": [ { "train_id": "TRAIN001", "...": "..." } ]
}
```

`trains` items are the same `TrainResponse` shape as REST.

**Delivery semantics**: each client has its own bounded queue; when a client
falls behind, its **oldest undelivered snapshot is dropped**, so a slow
consumer never blocks physics or other clients. Treat the stream as
latest-state, not an event log. There is no application-level ping/pong; the
static demo client reconnects automatically on socket close.

## Static client

The static browser demo is served from `web/` at `/` (HTML at `/index.html`).
`/api/*`, `/ws`, and `/ws/cbtc` are registered before the static mount and are
never shadowed.

## Not implemented yet

Planned in `docs/architectural.md` §5.2 but absent from the current routes:

- `POST /api/signals/{id}` (linear-track signals, Phase 3+).
- The earlier `POST /api/btm/inject` proposal is superseded by the generic
  `POST /api/trains/{train_id}/equipment/{key}/control`.
- The ATP-side TCP/NDJSON protocol (`obs-api.md`) is separate from this HTTP API.
