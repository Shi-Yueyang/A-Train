# Train Simulator Architecture Design Document

**Primary goal:** Simple, deterministic, testable, cross-platform train simulation that communicates with external ATP processes via a browser-based UI.

---

# 1. Overview

## 1.1 Goals

The system shall:

* Run on **Linux and Windows**.
* Simulate one train.
* Support the train with **one or two cabs**.
* Communicate with external ATP processes using **TCP**.
* Use a **text-based protocol** for easy debugging.
* Transport arbitrary binary BTM datagrams.
* Provide a simple **web UI**, not high-end 3D graphics.
* Run completely **headless** for automated testing.
* Make it easy to add new train types.

Non-goals for the initial version:

* ATP implementation.
* High-fidelity 3D rendering.
* Multiplayer.
* Distributed simulation.
* Extremely high-performance physics.
* Real-world safety certification.
* ATP fail-safe / fault-tolerance behavior.
* Track topology beyond a single linear track.

## 1.2 High-Level Architecture

```text
                         ┌──────────────────────┐
                         │       Browser        │
                         │                      │
                         │ HTML / TypeScript    │
                         │ SVG / CSS            │
                         └──────────┬───────────┘
                                    │
                              HTTP / WebSocket
                                    │
                                    ▼
┌──────────────────────────────────────────────────────────────────┐
│                       SIMULATOR PROCESS                           │
│                                                                  │
│  ┌────────────────────────────────────────────────────────────┐  │
│  │                     Web API Server                         │  │
│  │                    FastAPI + WebSocket                     │  │
│  └──────────────────────────┬─────────────────────────────────┘  │
│                             │                                    │
│  ┌──────────────────────────▼─────────────────────────────────┐  │
│  │                     Simulation Core                        │  │
│  │                                                            │  │
│  │  State Machine + Fixed-Step Clock                           │  │
│  │  Command Queue                                               │  │
│  │  Train Models + Read-Only State Snapshots                   │  │
│  └──────────────────────────┬─────────────────────────────────┘  │
│                             │                                    │
│                    ┌────────┴─────────┐                          │
│                    │ ATP Manager      │                          │
│                    │ snapshots/commands│                         │
│                    └────────┬─────────┘                          │
│                             │                                    │
│                 ┌───────────┴───────────┐                        │
│                 │                       │                        │
│          ATP Connection A       ATP Connection B                 │
│                 │                       │                        │
│              TCP Server             TCP Server                    │
└─────────────────┼───────────────────────┼────────────────────────┘
                  │                       │
                  │ TCP                   │ TCP
                  ▼                       ▼
          ┌───────────────┐       ┌───────────────┐
          │ ATP Process A │       │ ATP Process B │
          │     Cab 1     │       │     Cab 2     │
          └───────────────┘       └───────────────┘
```

The central architectural principle is:

> **The Simulator Core owns the simulated physical world. ATP processes observe the world and issue commands through a defined protocol.**

ATP never directly accesses simulator objects.

## 1.3 Process Architecture

There are three categories of processes.

**Simulator process** is organised in three layers (the same split as the
repository structure in §7.2):

* **Domain model** — train aggregates (physics, controls, and native cab
  activation state, §3.2), train-local equipment (doors, BTM, ATP protection,
  §3.5), and the world model (linear track and signals).
* **Simulation core** — simulation state machine and fixed-step clock,
  serialized command processing, and read-only state snapshots.
* **Adapters** (in-process) — ATP connections and the Web API. They translate
  external protocols into core commands and never touch domain objects
  directly.

**External ATP processes** — ATP is an external system, not implemented by this project. Each ATP process connects to A-Train over TCP; message `cab_id` fields select cab-scoped actions:

```text
Train
│
├── Cab 1
│   └── External ATP Process 1
│
└── Cab 2
    └── External ATP Process 2
```

The simulator listens for ATP connections and communicates via TCP/NDJSON. ATP processes are independent. A failure of one should not crash the simulator. ATP clients may reconnect after a drop. No fail-safe behavior (e.g. automatic deceleration on ATP loss) is defined; see non-goals.

**Browser** is a presentation and control client. It must not contain core simulation logic.

```text
Browser
   │
   ├── display state
  ├── submit commands
   └── control simulation
```

# 2. Simulation

## 2.1 Responsibilities

The Simulation Core owns simulation time and the ordered update of the
simulated world. It exposes commands to run, pause, reset, and select the time
mode. It does not contain HTTP, WebSocket, or TCP connection handling; those
adapters submit commands to the core and publish state produced by it.

The core is the sole writer of train state. Browser controls and ATP input are
converted into commands. Control commands are applied immediately by the core
loop.

## 2.2 Simulation State

```text
STOPPED --run--> RUNNING --pause--> PAUSED
   ^                 |                 |
   |------ reset ----+------ reset -----+
```

| State       | Meaning                                                  |
| ----------- | -------------------------------------------------------- |
| `STOPPED` | No simulation time advances.                             |
| `RUNNING` | The core advances simulation time and updates the world. |
| `PAUSED`  | World state and simulation time are frozen.              |

`run` is idempotent while already running, and `pause` is idempotent while
paused or stopped. `reset` restores the simulator's initial world state, sets
simulation time to zero, and leaves the core stopped.

## 2.3 Clock and Time Modes

Simulation time is measured in seconds from reset:

```text
simulation_time = 0.0 at reset
```

While the core is running, each update calculates a non-negative elapsed
monotonic wall-clock duration `wall_delta`. The core never uses calendar time
for simulation calculations.

| Mode         | Time advancement                                                          |
| ------------ | ------------------------------------------------------------------------- |
| `REALTIME` | `simulation_delta = wall_delta`                                         |
| `SCALED`   | `simulation_delta = wall_delta * time_multiplier`                       |
| `MANUAL`   | Simulation time advances only through an explicit`step(delta)` command. |

`time_multiplier` is a positive finite number. `1.0` is real time, values
greater than `1.0` accelerate the simulation, and values between `0` and `1.0`
slow it down. `MANUAL` mode makes automated tests independent of scheduling
latency and machine speed.

To prevent a stalled process or debugger break from producing an unexpectedly
large physics update, wall-clock updates are subdivided into fixed simulation
steps. The initial implementation uses a configurable fixed step of `0.05 s`.
Any remaining fractional duration is retained for the next update. The same
fixed-step path is used for real-time, scaled, and manual advancement.

## 2.4 Update Cycle

All simulation mutations occur on one simulation execution context. Network
readers and browser handlers may run concurrently, but enqueue commands rather
than changing world objects directly. This gives the core a deterministic order
of operations and avoids locking inside train physics.

The core processes control commands as soon as it receives them. These are
`run`, `pause`, `reset`, `set_time_mode`, and manual step requests. A control
command updates state and produces a snapshot immediately; it does not wait
for a physics step.

For every nominal fixed simulation step, the core performs the following
sequence.

```text
1. Apply queued ATP and train-control commands in arrival order.
2. Advance simulation time by the nominal fixed-step duration.
3. Update the train's equipment and physics.
4. Produce a state snapshot for the Web API and ATP Manager.
```

The snapshot is read-only and includes the current simulation state, mode,
time multiplier, simulation time, and train state. The core also produces a
snapshot after every control-state transition. The Web API may publish
snapshots at a lower display rate, but it must not alter their contents or
advance the simulation.

The initial core API is:

```text
run()
pause()
reset()
set_time_mode(mode, time_multiplier=None)
step(delta)                 # valid only in MANUAL mode
submit_command(command)
get_snapshot()
```

`step(delta)` accepts a non-negative duration and returns only after all whole
fixed steps have been processed. This is the primary interface for
deterministic headless tests.

## 2.5 Implementation Guide

Implement `SimulationCore` as the orchestration module for clock, commands,
train models, and snapshots. Put physics in `train.py` and protocol parsing
and transport in `atp.py`; neither module advances simulation time.

Startup may load one declarative JSON train configuration through the CLI. The
configuration boundary converts the file into the typed `TrainConfig` and
`EquipmentConfig` objects before `bootstrap.py` creates the application. JSON
and environment-variable parsing must remain outside the domain and
simulation layers. The current simulator still supports exactly one train;
the file's `equipment` array replaces the default equipment set when present.
An equipment entry with `enabled: false` is not installed and is absent from
the train aggregate and published snapshots; omitted `enabled` values default
to true.

### Data Types and Ownership

Define `SimulationState` and `TimeMode` as `Enum` types. Define `Command` and
`SimulationSnapshot` as frozen `dataclass` types. Keep mutable world state
private to `SimulationCore`.

`get_snapshot()` returns a newly constructed `SimulationSnapshot` containing
only scalar values, immutable tuples, and frozen nested snapshot dataclasses.
It never returns a train object, list, dictionary, or other mutable internal
collection.

### Core Loop

Run `SimulationCore` and all FastAPI, WebSocket, and TCP adapter tasks on one
`asyncio` event loop. Start exactly one `SimulationCore.run_loop()` task; it
is the sole simulation execution context. Adapters submit frozen commands to
an `asyncio.Queue[Command]`, and only `run_loop()` consumes that queue or
mutates world state. Code running outside the event loop must schedule queue
writes with `loop.call_soon_threadsafe()`.

While stopped, paused, or in `MANUAL` mode, `run_loop()` waits for the next
command. While running in a wall-clock mode, it waits for either the next
command or the next nominal fixed-step deadline. It applies control commands
immediately. It buffers ATP and train-control commands until the next nominal
fixed-step boundary, where it applies them in enqueue-sequence order.

For real-time modes, measure elapsed duration with `time.monotonic()`, apply
the active multiplier, and add the result to an accumulator. While the
accumulator contains at least one fixed step, execute the Chapter 2 update
cycle and subtract that step. Reset the monotonic-clock reference whenever the
core pauses, stops, or changes time mode so paused time is never accumulated.

In `MANUAL` mode, `step(delta)` enqueues a `StepCommand(delta)` and awaits its
completion result. `run_loop()` handles that command immediately, adds `delta`
to the same accumulator used by wall-clock modes, completes every resulting
nominal fixed step, then resolves the result. This keeps manual and wall-clock
execution on exactly the same code path.

### Commands and Snapshots

Define the command types `RunCommand`, `PauseCommand`, `ResetCommand`,
`SetTimeModeCommand`, `StepCommand`, and
`TrainControlCommand`. Assign each command a monotonically increasing enqueue
sequence and process commands in that sequence. Return a structured command
result for invalid input; do not let adapter
exceptions enter `run_loop()`.

Build one snapshot at the end of each nominal fixed step and after every
control-state transition. Publish it to a bounded
`asyncio.Queue[SimulationSnapshot]` owned by each subscriber task.
When a subscriber queue is full, discard its oldest snapshot before adding the
new one. WebSocket and ATP publisher tasks consume their own queues; they
never perform network I/O in `run_loop()`, so a slow client cannot delay
physics.

### Test Strategy

Use integration tests only. Each test starts the application through
`bootstrap.py` with its real `SimulationCore`, FastAPI application, WebSocket
publisher, and ATP adapter. Replace external ATP processes with controllable
test TCP clients that connect to A-Train and speak the production NDJSON
protocol.

Each integration test configures the required initial state, selects `MANUAL`
mode through the REST API, advances time through `POST /api/simulation/step`,
and verifies observable behavior through REST responses, WebSocket snapshots,
and the test ATP client's received and sent protocol messages. Tests must not
access core or domain objects directly.

The integration suite must cover complete workflows for run/pause/reset,
real-time multiplier configuration, train movement, BTM transmission, and ATP
state commands. Each test uses a fixed random seed so a failure can be
reproduced exactly.

# 3. Train Model

Equipment is modeled as a flat collection of uniquely keyed instances. Each
instance has a behavior `type` and an instance `key`; train-scoped equipment
such as `left_door` and `right_door`, and cab-scoped equipment such as `btm_1`
and `driving_system_1`, use the same addressing model. Snapshots preserve this shape as an array of `{type, key,
state}` entries. Adapters address equipment by key and do not infer identity
from list position or an implicit slot.

## 3.1 Responsibility and Boundary

The train model owns mutable train state and converts accepted control commands
into physical motion. Train-facing equipment acts on that motion only through
reference-free intents resolved by the train aggregate: driving systems assert
the driver request that overwrites the legacy drive-demand lever while
engaged, and an asserted ATP protection brake applies as a motion-opposing
constraint the driver cannot clear. It does not know whether a command originated from the
browser, an ATP process, or a test. Adapters identify the train and cab, then
submit a transport-neutral command to the simulation core.

The model must not expose mutable state to adapters. The core reads immutable
snapshots for publication, and only the core invokes the train's per-step
update method.

ATP requests train actions; it never sets position, speed, or acceleration
directly. The train model determines the physical result of drive requests.

## 3.2 Configuration and State

The simulator has one train with immutable configuration and mutable runtime
state. `train_id` remains its stable identity for snapshots and ATP messages.

| Category       | Required values                                                                                                            |
| -------------- | -------------------------------------------------------------------------------------------------------------------------- |
| Configuration  | Train ID, one or two cab IDs, each cab's track facing (`+1`/`-1`), initial cab activation flags, initial position, maximum traction acceleration, and maximum deceleration. |
| Physical state | Position in metres, signed speed in metres per second, and signed acceleration in metres per second squared.               |
| Control state  | Signed drive-demand lever, each cab's activation flag, and each cab's key-inserted flag. Door state and driver-room handle state live in equipment (§3.5). |

Cab activation and key insertion are native train state owned directly by the
train aggregate and published as one `{cab_id, active, key, facing}` entry per configured cab in every
train snapshot; it is not equipment. Each cab's facing is immutable
configuration describing which way the driver room looks along the track: the
default is the first cab facing track-increasing and the second cab facing the
opposite way. The cab facing and initial physical
state are supplied by simulator configuration. `reset` restores those
configured values and clears all control state, including each cab's
activation flag, the door state, and the driving-system handle positions.

Acceleration limits are positive, finite, per-train configuration values.
Drive demand is a signed, normalized lever in `[-1.0, 1.0]`: positive scales
the maximum traction acceleration, negative scales the maximum deceleration as
a brake-style force. Movement is reversible along the single linear track:
signed speed and position may become negative, driven by the driving system's
traction (see §3.3 and §3.5); the legacy drive-demand lever itself never moves
a standing train rearward, and the driving system overwrites it for any step
while engaged.

## 3.3 Controls

The train accepts these normalized commands from any configured cab. Cabs
carry no authority; a cab's activation flag never affects control acceptance
or dynamics:

| Command              | Range or value     | Effect                                                                                                  |
| -------------------- | ------------------ | ------------------------------------------------------------------------------------------------------- |
| Drive demand         | `-1.0` to `1.0` | Signed normalized force lever: positive requests a proportion of maximum traction acceleration, negative requests a proportion of maximum deceleration as a brake-style force that never moves a standing train rearward. Overwritten for any step while a driving system is engaged (§3.5). |
| Cab activation       | True or false      | Sets the native activation flag of the cab identified by the command.                                   |
| Door command         | Open or close      | Changes the train door state.                                                                            |

## 3.4 Per-Step Dynamics

The simulation core updates the train once for each fixed simulation step. For
a step duration `dt`, the train resolves one
signed acceleration value. With no engaged driver intent, it resolves from
the signed drive demand:

1. If drive demand is greater than zero, use maximum traction acceleration scaled by the demand.
2. Otherwise, if drive demand is less than zero, use negative maximum deceleration scaled by the demand magnitude, except at standstill where the brake-style lever produces no force.
3. Otherwise, use zero acceleration.

While any driving system or ATP protection brake is engaged, the train
instead resolves the net signed traction effort (each mapped through its
cab's facing into track-relative terms) against the traction limit plus the
net brake effort against the deceleration limit; a brake force always opposes
the current motion and is zero at standstill. The legacy lever is overwritten
for such a step but its value persists.

The model integrates the resolved acceleration over `dt` with signed speed and
updates position using the average of the prior and resulting speed. Motion is
reversible: a force applied at standstill starts moving the train in its own
direction, so rearward traction decreases position. When the net force carries
the train across zero speed within a step, the model clamps speed to zero and
uses only the distance travelled before stopping, in either direction.

Acceleration recorded in the public snapshot is the acceleration actually
applied during that step. At standstill with no effective drive command, it
is zero. Snapshot `direction` is derived from the speed sign: `"forward"`,
`"backward"`, or `"stopped"` at zero speed.

## 3.5 Train-Facing Equipment Boundary

Doors, BTM, ATP protection state, and each cab's driving system are
train-local equipment. Each switch box owns its physical selector position
and authorization states. The external switch logic WebSocket adapter submits
`cbtc-out` authorization changes through the core to the matching cab's switch
box.
The selector and authorization states drive the four STCS
`c2_control_state_*` bits: C2 position asserts the two `*_1_*` bits, CBTC
position asserts the two `*_2_*` bits, and AUTO selects a pair only when its
authorization is exclusively true. With both authorizations equal in AUTO,
all four bits are low. Their state may be included in a train snapshot, but
their transport and protocol handling remain outside the train model. Cab
activation is not equipment; it is native train state owned by the aggregate
(§3.2) and addressed through train controls, not the equipment endpoint.

Each cab's driving system represents the real driver room: a mode handle
(`traction` / `off` / `brake`), a direction handle (`forward` / `off` /
`backward`, cab-relative), and a continuous acceleration handle
(`[0.0, 1.0]`). The handles have no interlock; their "off" positions are the
mutual neutral states. The system maps its handles through the cab's immutable
track facing and asserts the result to the train through a `train`-target
intent while its mode handle is engaged, overwriting the legacy drive-demand
lever; a released (off) intent lapses and the lever applies again. Engaged
systems of several cabs act additively; cabs still carry no authority. Each
driving system also asserts its effective handle positions as a
`handle_position` fact on its own terminal, the same pattern as door state;
panels that subscribe mirror it as they see fit (§3.6).
The separate `control_mode` selects `manual` or an installed speed-planning
control law — a registered name such as `stopping_envelope`; it does not
change the meaning of the physical handle `mode`. Each law declares its
operator-facing label and the target fields it consumes, and the equipment
publishes manual plus every registered law as `control_options` so clients
build their controls from state. Manual handle positions are retained while
an armed law updates the effective handles. The `hold_speed` law tracks a
signed `target_speed` setpoint; a cab-relative rearward setpoint reverses
the train under the operator's explicit demand — reversing is the operator
commanding here, which is what the position law's no-reverse rule forbids
the controller from choosing on its own. The `stopping_envelope` law
drives to an absolute track position ahead of its cab's facing, uses
`max_speed` as a speed cap, and reduces its speed target according to a
stopping-speed envelope. Its proportional speed-tracking gain is configurable
as `speed_gain` (default `4.0` 1/s), and it demands zero speed within 0.05 m
of the target.
A position behind the facing — commanded deliberately or overtaken by
momentum — is never reversed toward: the law brakes a moving train to a
standstill, settling slightly past the target being accepted, then the
handles hold neutral, and the law never asserts cab-rearward traction. The
automatic controller maps its bounded acceleration request into the same
traction/brake and direction handles as manual control, so the existing
cab-facing and train-intent path remains in use. In automatic control, the
direction handle follows the train's current travel direction relative to the
cab while moving, including during braking and when holding speed; at
standstill it is off unless traction is being applied to start in a direction.
While that STCS instance's `cut_off_traction` input is high, it continuously
resets the driving system on the same cab to `off` / `off` / `0.0` and asserts
zero train-wide legacy drive demand. Within that same gate it actuates
protection brakes from its train-in levels — `emergency_brake_1`,
`emergency_brake_2`, and `maximum_service_brake_7` command 0.7 effort while
low (active-low fail-safe lines), `service_brake_4` and `service_brake_1`
command 0.4 and 0.1 while high — as ordinary driver intents re-asserted every
pass, summed with the driving systems and clamped to one train-wide brake
effort. Both effects route through the train
aggregate and respect their source-to-target link cuts. The drive-demand
assertion takes effect on equipment-intent resolution, including before each
physics step. When the input goes low, the driving system can be commanded
again; drive demand stays zero until explicitly changed.

BTM payloads are opaque byte arrays. The train model can receive a BTM
delivery request for a cab, but does not interpret its contents; the ATP
adapter delivers the payload over the protocol.

The switch box is a cab-scoped three-position selector (`c2`, `auto`, or
`cbtc`) with independent boolean `c2_authorized` and `cbtc_authorized`
states. It mirrors its physical position one-hot to STCS ATP, so selecting
`auto` asserts `system_switch_auto` regardless of either authorization flag.
Those flags do not change the selector position. The matching STCS ATP
instance can assert its `c2_authorized` train-input signal back to the switch
box through an equipment intent. Both directions are ordinary physical wires
and therefore participate in link cuts.

Equipment published to the OBS peer forms the OBS family, based at
`domain/equipment/obs/`. A family member subclasses `ObsEquipment` — its own
module may sit in `obs/` (the STCS ATP variants, Pusu ATP) or beside the
base (BTM,
LocoSig) — which narrows `cab_id` to `int` (OBS devices are always cab-scoped)
and owns the shared key/cab plumbing. The base also owns the protocol-signal
machinery: `SignalDefinition` rows with the `Invert`/`Or`/`Nand`/`Follow` derivation
algebra, and a composable `SignalStore` carrying the asserted store, bit-string
and named-map ingestion, settle-on-block freezing, the read-time fold, packed
and named snapshot projection, and table-default reset. Each device keeps its
own name-resolution precedence (which map a name may live in) via the store's
`resolve` hook. The registry derives `OBS_TYPES` from
the class tree, plus `ATP_COMMAND_TYPES` from the controls that declare the
raw ATP command field, so
adapters address families by declaration — never by type-name string
prefixes. Future OBS devices join the wire by inheriting `ObsEquipment`
alone.

## 3.6 Implementation Guide

Implement the train model in `domain/train.py` as the aggregate that owns one
train's mutable state. Keep calculations that do not require aggregate state
in `domain/physics.py`, keep cab activation and facing state on the aggregate
itself, and
keep door, BTM, ATP-brake, and driving-system behavior in `domain/equipment/`. The
simulation core calls only a
small aggregate API:

```text
apply_control(command)
set_equipment(control)      # key + params, mapped onto CONTROL_TYPE
control_schema(key)
replace/add/remove_link_cuts(cuts)
step(dt)
get_snapshot()
reset()
```

`apply_control(command)` validates the command's train and cab identity,
updates requested control state, and returns a structured result. It does not
advance time or mutate position, speed, or acceleration. `step(dt)` is the
aggregate coordination point: it builds an immutable train-motion observation
from the current position, speed, and acceleration limits, calls each
equipment's `step(dt, motion)` hook, then collects and resolves
reference-free intents before integrating the physical state. This lets
feedback equipment update its own effective outputs for the current physics
step without receiving mutable train access.
The resolver applies `train`-target `TrainControl` intents as train controls,
rebuilds its driver-input set from the `train`-target driver intents in the
current batch (state assertions: an absent input lapses, so a released
protection brake or a returned-to-off driving handle stops affecting the
next step), and delivers fact-terminal intents to each subscriber's
`receive_fact()` (e.g. door, handle, and switch-box facts into
the matching `obs_stcs_atp_duo_<cab_id>` panel), skipping every delivery over
a cut physical wire (§3.7); it also runs after every accepted equipment
control, after reset, and once at construction. `get_snapshot()` returns a newly constructed immutable train snapshot; it
never exposes the aggregate or mutable equipment objects.

Represent configuration with frozen dataclasses and runtime state with private
mutable dataclasses. Validate all numeric configuration and control inputs at
the boundary: values must be finite, acceleration limits must be positive, and
normalized demands must be in the inclusive range `-1.0` through `1.0`.

### Physics Integration

`physics.py` should provide pure functions for resolving acceleration and
integrating reversible signed motion. The aggregate supplies the prior
physical state, effective control state, configured limits, and `dt`; the
functions return the resulting physical state without side effects. Keep the
stop-within-a-step calculation in this module so every train type applies the
same zero-crossing clamping rule.

The first implementation should use constant acceleration over a fixed step.
For a train with initial speed $v_0$, resolved signed acceleration $a$, and step
duration $dt$, calculate the unconstrained speed as:

$$
v_1 = v_0 + a \cdot dt
$$

When the force does not carry the train across zero ($v_0 \cdot v_1 \geq 0$,
which includes starting from standstill in either direction), advance position
using:

$$
x_1 = x_0 + \frac{v_0 + v_1}{2} \cdot dt
$$

When the net force would cross zero speed within the step, calculate the
stopping duration $t_{stop} = -v_0 / a$, advance only for $t_{stop}$, and
return zero speed and zero acceleration. This makes manual and wall-clock
modes share identical train movement behavior.

### Extensible Equipment

Model each train-facing equipment capability behind a narrow interface owned
by the train aggregate. An equipment component may keep private mutable state,
accept plain-value controls or deliveries, and create its own immutable
snapshot. It must not import adapters, access the simulation clock,
or modify train physical state directly.

The interface is nominal: every component inherits the `Equipment` abstract
base, bound to its control type (`class Door(Equipment[DoorControl])`), so an
incomplete lifecycle fails at instantiation, not at first use. `apply_control`,
`read_state`, `reset`, `type`, `key`, and `cab_id` (train-wide units declare
`cab_id = None`) are abstract; `step` and `emit_intents` carry neutral
defaults. Wiring is declared as class metadata in the **fact-broadcast**
direction (§3.5 doctrine: a source states what happened, a target decides
what it means): `EMITS` lists the producer-named fact terminals whose facts
the component asserts — each fact type is the producer's own output state,
never a consumer's control type — and `SUBSCRIBES` lists the terminals whose
facts it interprets via `receive_fact`. The one deliberate exception is the
`train` target: effort requests (`DriverControl`, `TrainControl`) are
targeted demands, because an actuator command names its actuator by physical
necessity. Cab-state mirroring is a second nominal capability: components
that observe cab activation inherit `CabStateObserver` and implement
`observe_cab_state`. Fact types and terminal names live in one vocabulary,
`domain/facts.py`; the aggregate validates declared terminals against it at
construction, expands terminals to installed subscribers at delivery, and
rejects a payload whose type does not match its terminal, so a mis-declared
wire is a construction error, never a silently dropped fact. A new consumer
of an existing fact adds a subscription and changes nothing in any producer.

```text
Equipment component (ABC, generic over its control type)
  type, key, cab_id             # identity and cab scope (None = train-wide)
  EMITS, SUBSCRIBES             # declared fact-terminal wiring
  apply_control(...)            # receives the component's typed control object
  step(dt, motion)              # tick hook with an immutable motion observation
  emit_intents()                # facts on own terminals + requests to the train
  receive_fact(topic, fact)     # interpret subscribed terminals' facts
  read_state()
  reset()
```

An intent identifies a source equipment key, a terminal name (or the
reserved `train` / `all_equipments` native targets), and a payload: a state
fact for equipment terminals, a control for train requests, `CabStateControl`
for the cab broadcast. A known terminal with no fitted subscriber expands to
nothing — an optional device simply is not wired (§3.7) — while an unknown
target raises. Equipment never holds references to
other equipment and never applies an intent itself. The aggregate coordinates
components in a documented, stable order: apply accepted controls, call
equipment step hooks with the same pre-integration motion state, collect and
resolve intents, advance train dynamics, then construct the snapshot. New
equipment such as vigilance, pantograph control, or passenger systems can be
added by implementing this interface and extending the aggregate's
configuration and snapshot types. Do not add protocol-specific behavior to an
equipment component; adapters translate protocol data into equipment commands
and publish snapshot data.

The driving system's speed planning is isolated behind a replaceable
`DrivingLaw` interface in the `domain/control_laws/` package — one module per
law plus an explicit `CONTROL_LAWS` registry, mirroring the equipment
factory table — armed at runtime through `control_mode`; the registered set
is manual plus one entry per law. Laws read one frozen `LawInput`
observation (motion, declared targets, cab facing; future observables such
as movement authority or gradient arrive as optional fields without
touching any existing law's signature) and live outside the equipment
package because they are planning rules, not wired components.
Each law declares its label and target fields, and the equipment validates
every command against the armed law's declared targets, rejecting unknown
law names and foreign targets at the boundary. The driving system keeps the
driver-room actuator mapping: the law returns one bounded signed
acceleration request in track terms, and the equipment translates it into
traction/brake and direction handles, facing, intents, and link-cut
behavior. A law is instantiated fresh when armed (so switching laws cannot
leak planner state), may hold per-instance state while armed, and is
released to manual — with its targets cleared — by a manual command or
equipment reset.

When an equipment protocol derives its own output signals from state it holds
(the STCS ATP brake feedbacks and sleep), express the
derivations as declarative rows on the equipment's signal table and evaluate
them in one generic read-time fold over the asserted store; do not special-case
variants in code and leave mutation paths with no recompute obligation. Each
derivation is individually blockable through the control surface: blocking
settles the current derived value into the asserted store — the component's one
timing decision — so manual assertions then stick while the rule is shielded,
and unblocking lets the rule shine through again immediately, mirroring the
stale-not-zeroed wire doctrine of §3.7. Block state is ordinary equipment
control state: it arrives only through typed controls on the command queue, is
cleared by `reset()`, and is reported in signal snapshots.

Keep snapshot extensions backward-compatible: add an optional frozen nested
snapshot for new equipment rather than changing existing physical-state field
meanings. This lets the WebSocket and ATP adapters evolve independently while
the simulation core continues to treat each train as one aggregate.

## 3.7 Physical Link Cuts (Equipment Wire Faults)

The aggregate owns one more piece of world state: the set of **cut physical
wires**. A wire is the concrete pair (intent source, intent recipient), where
the source is an equipment key or a `cab_<id>` broadcast source and the
recipient is one concrete equipment key or `train`. Grouped intent targets
(`all_equipments`, the fact terminals) are expanded to their
concrete recipients at delivery time, so cutting e.g.
`left_door -> obs_stcs_atp_duo_1` leaves the parallel `left_door ->
obs_stcs_atp_duo_2` wire delivering.

A cut delivery is a dropped message, not a zeroed one: the recipient keeps its
last delivered value while the wire is cut (stale-signal semantics), and
because every intent re-asserts current state, a restored wire self-heals on
its next delivery. `reset()` clears all cuts. Cut requests are validated
against the installed equipment and configured cabs, all-or-nothing, and
arrive only through the command queue like every other control, so
determinism is preserved. Cuts are equipment-wire state and are reported in
the train snapshot (`link_cuts`), never on the ATP channel.

This gives test rigs a hardware-fault model -- a dead actuator wire, a frozen
feedback line, or an ATP protection brake that cannot reach the train --
without equipment classes knowing about it.

---

# 4. ATP Protocol

## 4.1 ATP Interface

The ATP interface is a strict boundary.

```text
                    TRAIN
                       │
                       │
                   TCP / NDJSON
                       │
               ┌───────▼────────┐
               │ ATP Process    │
               └────────────────┘
```

ATP communicates directly with the simulator through the protocol. ATP never receives Python/C++/Java objects.

ATP must never directly modify the train's physical state. For example:

```text
ATP
 │
 │ drive demand = -1.0
 ▼
Train Control
 │
 ▼
Decelerating Force
 │
 ▼
Train Physics
 │
 ▼
Speed / acceleration
```

Not:

```text
ATP
 │
 └── train.speed = 0
```

This maintains a clean separation between control and physical simulation.

## 4.2 Protocol Specification

The wire protocol itself -- transport and framing, connection lifecycle and
reconnection, the full message catalog with field-level definitions
(`TRAIN_STATE`, `ATP_COMMAND`, `ERROR`), validation and error codes,
configuration and observability -- is specified in
**[`obs-api.md`](obs-api.md)**, which mirrors the implementation in
`src/a_train/adapters/atp/`.

In one paragraph: A-Train listens on every configured ATP address, streams
`train_state` observations with the current per-cab BTM entry embedded in the
snapshot to each connected ATP process, and accepts `atp_command` action
requests from ATP, mapping them onto the same transport-neutral core commands
the Web API submits. Invalid input is answered with `ERROR` without affecting
the simulation. The interface boundary that makes this safe is §4.1: ATP
requests, physics decides.

---

# 5. Web & API

## 5.1 Web Architecture

The web UI is a **test tool for the public API**: it must not apply any
restriction the API itself does not impose. Whatever the REST API can do must
be reachable from the page, addressed the same way the API addresses it —
equipment by instance key (every `driving_system_1`, `driving_system_2`, `left_door`, …
gets its own control), not through UI-only scoping such as a selector that
hides sibling instances. The UI mirrors API validation errors but never
pre-validates, gates, or aggregates commands the API accepts separately.

The web UI should communicate only with the simulator.

```text
Browser
   │
   ├── HTTP → REST API
   │
   └── WebSocket → live state
                       │
                       ▼
                  Simulator Core
```

The browser does **not** communicate directly with ATP.

The external switch-logic client has a separate WebSocket protocol at
`/ws/cbtc`. Its adapter reads the matching switch-box snapshot and submits
`cbtc-out` updates as commands through the core; it does not share the
dashboard's `/ws` message contract.

## 5.2 REST API

Example endpoints:

```text
GET    /api/status
GET    /api/trains
GET    /api/trains/{id}

POST   /api/simulation/start
POST   /api/simulation/pause
POST   /api/simulation/step
POST   /api/simulation/reset
POST   /api/simulation/time-mode

POST   /api/signals/{id}
POST   /api/trains/{id}/commands
POST   /api/trains/{id}/equipment/{key}/control
GET    /api/trains/{id}/equipment/{key}/control-schema
```

`POST /api/trains/{id}/equipment/{key}/control` is the generic equipment
boundary: the body carries a `params` object of exactly the addressed
instance type's control fields, which the aggregate maps onto that type
(`CONTROL_TYPE`), so no per-equipment branching lives in the adapter. The
field list, types, and transport coercions are published per instance by
`GET .../control-schema`, derived from the same control dataclass. Commands
are applied immediately by the core. See `web-api.md` for the per-equipment
fields.

`POST /api/simulation/start` invokes the core's idempotent `run()` command.
`POST /api/simulation/time-mode` accepts a mode and, for `SCALED` mode, a
positive `time_multiplier`. `POST /api/simulation/step` accepts a non-negative
`delta` and is valid only in `MANUAL` mode. The API submits these commands to
the core; it does not modify simulation objects directly.

Example:

```http
POST /api/trains/TRAIN001/equipment/btm_1/control
```

```json
{
  "params": {
    "cab_id": 1,
    "data": "ASOk/wCBcg=="
  }
}
```

## 5.3 WebSocket

WebSocket provides live state updates.

```text
Simulator ───────────────> Browser

{
  "type": "state",
  "time": 123.45,
  "trains": [...]
}
```

The UI can update train position, speed, signals, BTM, and faults without polling continuously.

The state message includes `simulation_state`, `simulation_time`, `time_mode`,
`time_multiplier`, and world state.

---

# 6. Testing & Automation

## 6.1 Automation

Automation must not depend on the web UI.

The preferred hierarchy is:

```text
              Simulator Core
                    │
       ┌────────────┼────────────┐
       ▼            ▼            ▼
      CLI          REST       Python API
       │            │            │
       └────────────┼────────────┘
                    ▼
                 Testing
```

A test should be able to do:

```text
Select MANUAL mode
      ↓
Advance time with step(delta)
      ↓
Submit signal or train command
      ↓
Check ATP output
      ↓
PASS / FAIL
```

without opening a browser.

## 6.2 Recording

**Not implemented** (removed from Phase 3.2 scope; see TODO deferred list).
The original intent stands: record important Train ↔ ATP traffic as NDJSON
for debugging and audit, one line per message carrying simulation time,
direction, message type, and train/cab identity. Note the key collision to
resolve on re-addition: `train_state` carries its own `direction` field.

---

# 7. Implementation

## 7.1 Technology Stack

**Backend** — Python:

```text
Python
├── FastAPI
├── asyncio
├── SQLite
└── pytest
```

**Frontend** — TypeScript:

```text
TypeScript
HTML
CSS
SVG
WebSocket
```

No React is required initially. The UI can be a simple static web application.

## 7.2 Repository Structure

```text
train-simulator/
│
├── src/a_train/
│   ├── __init__.py                 # Public package version and exports only.
│   ├── __main__.py                 # `python -m a_train` command-line entry point.
│   ├── config.py                   # JSON startup configuration for trains and ATP endpoints.
│   ├── bootstrap.py                # Creates the core and adapters; owns process startup and shutdown.
│   │
│   ├── simulation/                 # Simulation-time orchestration; no HTTP or TCP handling.
│   │   ├── __init__.py             # Public simulation-core API.
│   │   ├── clock.py                # Fixed-step accumulator and monotonic wall-clock conversion.
│   │   ├── commands.py             # Frozen command types and command-result types.
│   │   ├── core.py                 # Single `run_loop()` owner of mutable world state.
│   │   └── snapshots.py            # Frozen, transport-neutral simulation snapshot types.
│   │
│   ├── domain/                     # Train-world rules; independent of time loop and external transports.
│   │   ├── __init__.py             # Public domain types.
│   │   ├── train.py                # Train aggregate and stable per-step update entry point.
│   │   ├── physics.py              # Drive force, acceleration, speed, and position calculations.
│   │   ├── facts.py                # Producer-named fact terminals and fact types (the equipment state bus vocabulary).
│   │   ├── equipment/              # Doors, BTM, LocoSig, driving systems, ATP-brake, and switch-box equipment.
│   │   │   └── obs/                # OBS family: cab-scoped devices published to the OBS peer (`ObsEquipment`).
│   │   ├── control_laws/           # Speed-planning laws and the explicit CONTROL_LAWS registry.
│   │   ├── motion.py               # Frozen TrainMotion observation shared by equipment and laws.
│   │   └── signals.py              # Linear-track signal state and signal-aspect rules.
│   │
│   ├── telegram/                   # Pure CTCS balise telegram codec (JSON object to frame user-data bytes).
│   │   ├── bits.py                 # MSB-first bit writer.
│   │   ├── fields.py               # Declarative field elements (scalar, conditional, repeat group).
│   │   ├── packets.py              # Packet table (41) and packet framing.
│   │   └── telegram.py             # Balise header, packet sequence, terminator, padding.
│   │
│   ├── adapters/                   # I/O boundaries that translate external data into core commands.
│   │   ├── __init__.py             # Adapter package marker; no runtime behavior.
│   │   ├── api/
│   │   │   ├── __init__.py         # FastAPI application factory export.
│   │   │   ├── app.py              # FastAPI construction, lifespan, and dependency wiring.
│   │   │   ├── routes.py           # REST request handlers that submit core commands.
│   │   │   ├── websocket.py        # Snapshot-to-browser WebSocket publisher task.
│   │   │   ├── switch_logic_websocket.py # External CBTC switch-logic protocol.
│   │   │   └── schemas.py          # HTTP request and response validation models.
│   │   └── atp/
│   │       ├── __init__.py         # ATP adapter public exports.
│   │       ├── protocol.py         # NDJSON encode/decode and protocol-message validation.
│   │       ├── connection.py       # Accepted ATP TCP session and framed message publishing.
│   │       └── manager.py          # Hosts listeners and bridges snapshots and ATP commands.
│
├── web/                            # Static browser client; contains no simulation rules.
│   ├── index.html                  # Application document and static asset entry point.
│   ├── app.ts                      # UI state, REST controls, and WebSocket consumption.
│   └── style.css                   # Browser presentation styles.
│
├── tests/                          # End-to-end integration tests only.
│   ├── conftest.py                 # Starts the complete application and test ATP client.
│   ├── support/
│   │   ├── app.py                  # Application lifecycle and REST/WebSocket test client helpers.
│   │   └── atp_server.py           # Controllable production-protocol ATP test client.
│   ├── test_simulation_control.py  # Run, pause, reset, manual stepping, and time-mode workflows.
│   ├── test_train_movement.py      # Train physics and signal behavior observed through the public API.
│   ├── test_atp_integration.py     # Train-state publication and ATP-command application over TCP/NDJSON.
│   ├── test_btm_integration.py     # End-to-end BTM delivery to an ATP peer.
│   └── test_websocket_state.py     # Public state snapshots delivered through WebSocket.
│
├── docs/
│   ├── architectural.md            # System architecture and module contracts.
│   ├── obs-api.md                  # ATP TCP/NDJSON wire protocol contract.
│   ├── web-api.md                  # Implemented HTTP/WebSocket API contract.
│   ├── btm-telegram.md             # JSON-to-CTCS balise telegram encoding contract.
│   └── TODO.md                     # Deferred implementation work.
│
├── pyproject.toml                  # Build metadata, dependencies, tooling, and test configuration.
└── README.md                       # Installation, running, and development instructions.
```

Dependency direction is strictly inward:

```text
adapters -------------> simulation -> domain
adapters -------------> telegram   (pure codec; telegram imports nothing else)
bootstrap -----------> adapters, simulation
web ------------------> REST and WebSocket adapters
```

`domain` never imports `simulation`, `adapters`, `telegram`, or `web`.
`simulation` never imports `adapters`, `telegram`, or `web`.
`bootstrap.py` is the only
production module allowed to assemble these components and start background
tasks.

## 7.3 Design Principles

1. **Headless first** — The simulator must work without the browser.
2. **ATP is external** — ATP is an independent process and communicates only through the protocol.
3. **Protocol is a contract** — The protocol is documented independently of Python classes.
4. **BTM is opaque to the simulation** — the simulator transports BTM bytes and never interprets ATP-specific BTM semantics; the optional input-edge encoder (`telegram/`, docs/btm-telegram.md) only translates a caller's JSON object into bytes before the opaque path begins.
5. **Physics owns physical state** — ATP requests actions; the train model determines the physical result.
6. **GUI is replaceable** — The web UI is just another client.
7. **Everything should be automatable** — Every GUI operation should have an equivalent API/command.
8. **Deterministic simulation** — Simulation time should be independent from wall-clock time wherever practical.
9. **Record everything important** — Train ↔ ATP communication should be easily logged.
