# A-Train Startup Configuration Schema

Everything the app needs at launch lives in **one flat JSON file**, passed as
the single optional CLI argument:

```bash
a-train train.json          # explicit file
python -m a_train train.json
a-train                     # auto-discover (see §1)
```

There are no other CLI options. Validation is all-or-nothing: any violation
prints `error: <detail>` and exits with code 2 before the server starts.

## 1. File selection

With no argument the current directory is searched:

1. `train.json` (exact name) wins if present.
2. Otherwise the **alphabetically first** `train.*.json`.
3. Neither found → exit 2.

## 2. Top-level keys

| Key | Type | Default | Meaning |
| --- | ---- | ------- | ------- |
| `train_id` | string | **required** | Stable identifier of the one hosted train. |
| `cabs` | array | **required** | Cab roster (§3). Non-empty. |
| `physics` | object | **required** | Acceleration limits and initial state (§4). |
| `equipment` | array | standard fit | Equipment instances (§5). Omit for one BTM + driving system + STCS ATP duo per cab plus two doors. |
| `obs_host` | string \| array of strings | none | OBS listener addresses to bind (§6). Empty or omitted → no OBS listener. |
| `web_host` | string | `"127.0.0.1:8000"` | `host:port` for the REST/WebSocket/web UI server. |
| `reload` | boolean | `false` | Uvicorn source-reload (development only; ignored by a frozen `.exe`). |
| `log_level` | string | `"INFO"` | `CRITICAL`/`ERROR`/`WARNING`/`INFO`/`DEBUG`, case-insensitive. |
| `auto_run` | boolean | `true` | `true`: the core is RUNNING in REALTIME from launch and re-enters RUNNING on every simulation reset. `false`: boot stopped. |

Unknown keys are rejected (a legacy nested `train`/`atp` shape gets a hint in
the error).

## 3. `cabs[]`

| Field | Type | Default | Validation |
| ----- | ---- | ------- | ---------- |
| `cab_id` | int | **required** | 1–10000, unique across the list. |
| `facing` | string | `"forward"` | `"forward"` or `"backward"`. |
| `active` | boolean | `false` | **Exactly one cab** must be `true`. |
| `key_inserted` | boolean | `false` | `simulation/reset` restores these configured values. |

## 4. `physics`

| Field | Type | Default | Validation |
| ----- | ---- | ------- | ---------- |
| `max_traction_accel` | number | **required** | Finite m/s². |
| `max_decel` | number | **required** | Finite m/s² (brake-style, magnitude). |
| `initial_position` | number | `0.0` | Finite m along the linear track. |
| `initial_speed` | number | `0.0` | Finite m/s; negative = rearward. |

## 5. `equipment[]`

One entry per instance. `key` must **not** be provided — it is generated:
`<type>_<cab_id>` for cab-scoped entries, `<side>_door` for doors, else the
bare type; collisions get `_2`, `_3`, … suffixes. Cab-scoped equipment must be
unique by `(type, cab_id)` among enabled entries (this pair also addresses
instances on the OBS wire).

| Field | Type | Default | Notes |
| ----- | ---- | ------- | ----- |
| `type` | string | **required** | One of the registered types (§5.1). |
| `enabled` | boolean | `true` | `false` leaves the instance out of the train (config keeps it). |
| `cab_id` | int | — | Top-level shorthand for `params.cab_id`; must reference a configured cab. |
| `side` | string | — | Door-only shorthand for `params.side`. |
| `params` | object | `{}` | Factory parameters per type (§5.1). Conflicting shorthands are errors. |

Unknown `params` names fail construction at startup.

### 5.1 Types and their params

| Type | `cab_id` | Params (beyond `cab_id`) |
| ---- | -------- | ------------------------ |
| `door` | train-wide | `side`: `"left"`/`"right"` (pure wiring choice, see §5.2); `initial_state`: `"closed"` (default) / `"open"`. |
| `btm` | required | — |
| `loco_sig` | required | `initial_low_frequency`, `initial_carry_frequency`: code names from the published choice tables (web-api.md); omit for never-read (`null`). |
| `driving_system` | required | `facing`: `1`/`-1`, defaults to the cab facing; `initial_mode`/`initial_direction`: `"off"` default; `initial_acceleration`: `0.0` default. Control laws (`hold_speed`, `stopping_envelope`) are selected at runtime, not here. |
| `switch_box` | required | `initial_position`: `"c2"` default (`"auto"`/`"cbtc"`); `initial_c2_authorized`, `initial_cbtc_authorized`: `false` default. |
| `obs_stcs_atp_duo` | required | — |
| `obs_stcs_atp_solo` | required | — |
| `pusu_atp` | required | — |

### 5.2 Omitting `equipment` (standard fit)

Without the key the train is built with: `left_door`, `right_door`, and per
cab one `btm`, one `driving_system`, and one `obs_stcs_atp_duo`. Any explicit
`equipment` list fully replaces this set (no merge).

## 6. `obs_host`

A `host:port` string, several comma-separated in one string, or a list of
either — all are flattened into the listener set A-Train **binds** (OBS peers
connect to it):

```json
"obs_host": "127.0.0.1:8102"
"obs_host": "0.0.0.0:8102,127.0.0.1:8103"
"obs_host": ["0.0.0.0:8102", "127.0.0.1:8103"]
```

Ports must be 1–65535. Connections carry **no cab binding**: every peer gets
the whole-train `TRAIN_STATE` broadcast and may command any cab via the `cab`
field of its `cmd` messages (obs-api.md).

## 7. Full example

```json
{
  "train_id": "TRAIN001",
  "cabs": [
    {"cab_id": 1, "facing": "forward", "active": true, "key_inserted": true},
    {"cab_id": 2, "facing": "backward", "active": false}
  ],
  "physics": {
    "max_traction_accel": 1.5,
    "max_decel": 2.0,
    "initial_position": 0.0,
    "initial_speed": 0.0
  },
  "equipment": [
    {"type": "door", "params": {"side": "left"}},
    {"type": "door", "params": {"side": "right"}},
    {"type": "btm", "cab_id": 1},
    {"type": "btm", "cab_id": 2},
    {"type": "driving_system", "cab_id": 1},
    {"type": "driving_system", "cab_id": 2},
    {"type": "loco_sig", "cab_id": 1, "params": {"initial_low_frequency": "LU", "initial_carry_frequency": "2601.4"}},
    {"type": "obs_stcs_atp_duo", "cab_id": 1},
    {"type": "obs_stcs_atp_duo", "cab_id": 2},
    {"type": "switch_box", "cab_id": 1},
    {"type": "pusu_atp", "cab_id": 2, "enabled": false}
  ],
  "obs_host": "127.0.0.1:8102",
  "web_host": "127.0.0.1:8101",
  "reload": false,
  "log_level": "INFO",
  "auto_run": true
}
```

(Ready-made references in the repo: `docs/train.json`, `train.pusu.json`.)

## 8. Internals worth knowing

- The parsed train, listeners, and `auto_run` are handed to the uvicorn
  factory (and any reload subprocess) through the `A_TRAIN_CONFIG`
  **environment variable**. It is an internal handoff; don't set it by hand.
- `web_host`/`reload`/`log_level` are CLI-file concerns and never enter the
  handoff; a train configured purely from `A_TRAIN_CONFIG` (no file) uses
  defaults for them.
- The web demo UI is served from the same `web_host`; its cards are driven by
  REST + `/ws` snapshots and hold no simulation logic (see README for the
  frozen-executable asset layout).
