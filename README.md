# A-Train Simulator

A-Train is a deterministic, headless single-train simulator written in Python. It owns
the simulated physical world, advances it on a fixed-step clock driven by a
single `SimulationCore` event loop, and communicates with external ATP
(Automatic Train Protection) processes over TCP using a text-based NDJSON
protocol. A thin browser client connects to a FastAPI REST/WebSocket API to
display live state and submit commands; the UI contains no simulation logic.
Manual stepping runs deterministically, so results do not depend on wall-clock
timing.

## Setup

Requires Python 3.10+.

With [uv](https://docs.astral.sh/uv/):

```bash
uv venv
uv pip install -e '.[dev]'
```

Without uv, using the standard library `venv` and `pip`:

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e '.[dev]'
```

Run subsequent commands (`python -m a_train ...`, `pytest`, `ruff`, ...) inside
the activated virtual environment.

## Run

The app takes one argument: the startup JSON file. All options — HTTP bind,
log level, reload, OBS listener, and the train itself — live inside it.

```bash
python -m a_train train.json
```

Set `"log_level": "DEBUG"` in the file to show debug records, including BTM
API payload logs. With the example config's `"web_host": "127.0.0.1:8101"`,
open http://127.0.0.1:8101/ for the browser demo.

```bash
curl http://127.0.0.1:8101/api/status
```

## OBS

The simulator hosts one configured train and listens for external OBS peers
on the address or addresses in the `obs_host` string of the startup file (see
below). OBS connects to A-Train. Connections carry no cab binding: every
connected peer receives the identical whole-train `TRAIN_STATE` broadcast, and
every peer may command any cab by putting `cab` in its `"cmd"` messages.

See [docs/obs-api.md](docs/obs-api.md) for the NDJSON protocol.

## Train configuration

Define the train, its equipment, its OBS listener, and the server options
declaratively in the single startup JSON file:

```bash
python -m a_train train.json
```

The file is flat: train fields (`train_id`, `cabs`, `physics`, `equipment`),
the optional `obs_host` `host:port` string, and the server options
`web_host` (default `"127.0.0.1:8000"`), `reload` (default `false`), and
`log_level` (`DEBUG`/`INFO`/`WARNING`/`ERROR`/`CRITICAL`, default `INFO`). For
example:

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
		{"type": "obs_stcs_atp_duo", "cab_id": 1, "params": {"analogue_channels": 2}},
		{"type": "switch_box", "cab_id": 1}
	],
	"obs_host": "127.0.0.1:8102",
	"web_host": "127.0.0.1:8101",
	"log_level": "INFO"
}
```

Cab entries may set `key_inserted` to `true` to start with the key inserted;
omitted values default to `false`. Reset restores each cab's configured key
state. Equipment keys are generated internally as unique REST addresses; cab-scoped
equipment must be unique by `(type, cab_id)`, which is also how OBS wire
messages address instances. `obs_stcs_atp_*` instances accept an
`analogue_channels` param (default 0) sizing their zero-filled
`analogue_out` feedback array. The switch box owns its authorization states;
CBTC switch logic connects over the same HTTP server at `/ws/cbtc`. The
supported equipment types are `door`, `btm`, `driving_system`,
`obs_stcs_atp_duo`, `obs_stcs_atp_solo`, and `switch_box`. A `driving_system`
selects its speed-planning control law at runtime through `control_mode`
(`manual` or a registered law name, currently `hold_speed` or
`stopping_envelope`).
Each equipment entry may include `"enabled": false` to leave that equipment
out of the installed train;
omitted `enabled` values default to `true`. Equipment configuration is
validated before the server starts. The optional `obs_host` is one or more
comma-separated `host:port` addresses for A-Train to bind (e.g.
`"127.0.0.1:8101,127.0.0.1:8102"`); OBS clients connect to those addresses.
Peers are not bound to cabs. A missing or empty `obs_host` starts without an
OBS listener.

## Checks

```bash
pytest
ruff check .
ruff format --check .
```

See [docs/web-api.md](docs/web-api.md) for REST/WebSocket details,
[docs/architectural.md](docs/architectural.md) for the design, and
[docs/btm-telegram.md](docs/btm-telegram.md) for the JSON BTM telegram encoder (CTCS frame)
(`POST /api/trains/{id}/equipment/btm_1/control` with a `telegram` param).
[docs/ashley.md](docs/ashley.md) is the superseded process-supervisor
design; [docs/supervision.md](docs/supervision.md) is the current decision:
native OS supervisors plus a thin cross-host control/monitoring shim (not
implemented).
