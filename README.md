# A-Train Simulator

Deterministic, headless, single-train simulator: fixed-step `SimulationCore`,
FastAPI REST/WebSocket server with a thin browser demo client, and a
TCP/NDJSON OBS (ATP) peer protocol. Manual stepping is wall-clock independent.

## Setup

```bash
uv venv
uv sync --extra dev
```

```bash
python -m venv .venv && .venv\Scripts\activate   # Windows (source .venv/bin/activate elsewhere)
pip install -e ".[dev]"
```

## Run

```bash
uv run a-train train.json
```

```bash
uv run a-train
```

No argument auto-discovers `train.json`, else the first `train.*.json`, in the
current directory. The one startup file carries the train, equipment, OBS
listeners, and server options — schema in [docs/configuration.md](docs/configuration.md).

## Use

```bash
curl http://127.0.0.1:8101/api/status
```

Browser demo (per the config's `web_host`): <http://127.0.0.1:8101/>.
OBS peers connect to the `obs_host` addresses; every peer receives the
whole-train broadcast and may command any cab ([docs/obs-api.md](docs/obs-api.md)).

## Check

```bash
uv run --extra dev pytest
uv run --extra dev ruff check .
uv run --extra dev ruff format --check .
```

## Package as a Windows .exe

PyInstaller onedir (folder layout — fast startup, no per-launch unpack;
`web/` is bundled and resolved from `_MEIPASS` when frozen):

```bash
uv run --extra build pyinstaller --noconfirm --clean --onedir --name a-train --icon assets/a_train.ico --add-data "web;web" --collect-all uvicorn packaging/entry.py
```

PyInstaller nests output in `dist/a-train/`; flatten it so the exe sits in
`dist/` next to `_internal/` (the exe only needs `_internal` beside it):

```powershell
move dist\a-train\* dist; remove dist\a-train -Recurse
```

Deploy and run anywhere without Python:

```powershell
xcopy /E /I dist D:\tools\a-train
copy train.pusu.json D:\tools\a-train\train.json
cd D:\tools\a-train; .\a-train.exe
```

The exe picks up `train.json` from its working directory (same discovery
rules), ignores `reload`, and needs a rebuild after backend changes. Ship the
whole folder. `build/` and `dist/` are gitignored.

## Docs

| File | Topic |
| ---- | ----- |
| [docs/configuration.md](docs/configuration.md) | Startup config file schema |
| [docs/web-api.md](docs/web-api.md) | REST / WebSocket contract |
| [docs/obs-api.md](docs/obs-api.md) | OBS TCP/NDJSON protocol |
| [docs/architectural.md](docs/architectural.md) | Layer design and boundaries |
| [docs/btm-telegram.md](docs/btm-telegram.md) | JSON BTM telegram encoder |
| [docs/supervision.md](docs/supervision.md) | Process supervision decision |
