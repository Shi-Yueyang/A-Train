// A-Train browser demo client (Phase 2.5).
//
// A thin test client of the simulator (architectural.md §5.1): it adds no
// API restrictions. Equipment is addressed by instance key, cab activation
// and key by cab, and drive demand train-wide. It subscribes to the `/ws`
// snapshot stream so state updates continuously without polling and submits
// commands through the REST API. Rejected commands surface their error
// without changing the displayed state. The UI contains no simulation rules.

const API = "/api";
const BTM_INPUT_FORMATS = {
  raw: { label: "Raw hex bytes" },
  telegram: { label: "CTCS telegram JSON" },
};
const BTM_TELEGRAM_HEADER = {
  q_updown: 1,
  m_version: 16,
  q_media: 0,
  n_pig: 0,
  n_total: 0,
  m_dup: 0,
  m_mcount: 255,
  nid_c: 2,
  nid_bg: 520,
  q_link: true,
};
const BTM_TELEGRAM_EXAMPLES = {
  "21": {
    label: "Packet 21 - Gradient profile",
    telegram: {
      ...BTM_TELEGRAM_HEADER,
      packets: [
        {
          packet: 21,
          q_dir: 2,
          l_packet: 78,
          q_scale: 1,
          d_gradient: 0,
          q_gdir: 0,
          g_a: 0,
          n_iter: 1,
          gradients: [{ d_gradient: 3000, q_gdir: 0, g_a: 255 }],
        },
      ],
    },
  },
  "27": {
    label: "Packet 27 - Static speed profile",
    telegram: {
      ...BTM_TELEGRAM_HEADER,
      packets: [
        {
          packet: 27,
          q_dir: 2,
          l_packet: 86,
          q_scale: 1,
          d_static: 0,
          v_static: 24,
          q_front: 0,
          n_iter_diff: 0,
          diffs: [],
          n_iter_ssp: 1,
          ssps: [
            {
              d_static: 3000,
              v_static: 127,
              q_front: 0,
              n_iter_diff: 0,
              diffs: [],
            },
          ],
        },
      ],
    },
  },
  "41": {
    label: "Packet 41 - Level transition",
    telegram: {
      ...BTM_TELEGRAM_HEADER,
      packets: [
        {
          packet: 41,
          q_dir: 1,
          l_packet: 63,
          q_scale: 0,
          d_leveltr: 1234,
          m_leveltr: 2,
          nid_stm: null,
          l_ackleveltr: 5,
          n_iter: 0,
          transitions: [],
        },
      ],
    },
  },
  "44": {
    label: "Packet 44 / C1 - Track sections",
    telegram: {
      ...BTM_TELEGRAM_HEADER,
      packets: [
        {
          packet: 44,
          q_dir: 2,
          l_packet: 141,
          nid_xuser: 1,
          q_dir_xuser: 2,
          l_packet_xuser: 118,
          q_scale: 1,
          d_signal: 0,
          nid_signal: 0,
          nid_frequency: 1,
          l_section: 500,
          n_iter: 2,
          sections: [
            { nid_signal: 0, nid_frequency: 1, l_section: 500 },
            { nid_signal: 0, nid_frequency: 1, l_section: 500 },
          ],
        },
      ],
    },
  },
};
const state = {
  status: null,
  trains: [],
  selectedTrainId: null,
  error: null,
  notice: null,
  ws: "connecting",
  // Per-control unsaved-intent flags keyed by control id ("drive") or
  // equipment instance key ("driving_1"). A snapshot never overwrites a
  // control the operator has edited but not yet applied.
  dirty: {},
  // OBS sessions tab: poll timer plus per-session counter samples used to
  // derive receive/send rates between polls (adapter telemetry, wall clock).
  obs: { timer: null, samples: {} },
};

const $ = (id) => document.getElementById(id);

function hasTextSelectionWithin(element) {
  const selection = window.getSelection();
  if (!selection || selection.isCollapsed) return false;
  for (let index = 0; index < selection.rangeCount; index += 1) {
    if (selection.getRangeAt(index).intersectsNode(element)) return true;
  }
  return false;
}

function setLiveText(element, value) {
  const text = String(value);
  if (element.textContent === text || hasTextSelectionWithin(element)) return;
  element.textContent = text;
}

async function fetchJson(path, options) {
  const res = await fetch(API + path, options);
  let data = null;
  try {
    data = await res.json();
  } catch {
    data = null;
  }
  return { ok: res.ok, status: res.status, data };
}

function selectedTrain() {
  return state.trains.find((t) => t.train_id === state.selectedTrainId) || null;
}

function setState(status, trains) {
  state.status = status;
  state.trains = trains;
  state.error = null;
  state.notice = null;
  if (!trains.some((t) => t.train_id === state.selectedTrainId)) {
    state.selectedTrainId = trains[0] ? trains[0].train_id : null;
  }
  render();
}

function applySnapshot(snap) {
  setState(
    {
      simulation_state: snap.simulation_state,
      simulation_time: snap.simulation_time,
      time_mode: snap.time_mode,
      time_multiplier: snap.time_multiplier,
    },
    snap.trains || []
  );
}

async function refresh() {
  // REST fallback: initial load, and when the socket is not open.
  const [statusRes, trainsRes] = await Promise.all([
    fetchJson("/status"),
    fetchJson("/trains"),
  ]);
  if (statusRes.ok && trainsRes.ok) {
    setState(statusRes.data, (trainsRes.data && trainsRes.data.trains) || []);
  } else {
    render();
  }
}

async function postCommand(path, body, method = "POST") {
  const options = { method, headers: { "Content-Type": "application/json" } };
  if (method !== "GET" && method !== "DELETE") {
    options.body = JSON.stringify(body || {});
  }
  const res = await fetchJson(path, options);
  if (res.ok) {
    state.error = null;
    state.notice = "ok";
    // The resulting snapshot is delivered over /ws. Fall back to REST only if
    // the socket is not open.
    if (!ws || ws.readyState !== WebSocket.OPEN) {
      await refresh();
    } else {
      renderMessage();
    }
  } else {
    state.error =
      (res.data && res.data.detail) || `Request failed (HTTP ${res.status})`;
    state.notice = null;
    renderMessage();
  }
  return res.ok;
}

// Send one equipment instance's control params (web-api.md §3.5: the control
// body is { params: {...} } on POST /equipment/{key}/control).
function setEquipment(key, params) {
  return postCommand(
    `/trains/${state.selectedTrainId}/equipment/${key}/control`,
    { params }
  );
}

function fmt(n, d = 4) {
  return Number.isFinite(n) ? n.toFixed(d) : String(n);
}

// Render an epoch-seconds timestamp as local "HH:mm:ss-zzz".
function formatWallClock(epochSeconds) {
  const t = new Date(epochSeconds * 1000);
  const p2 = (n) => String(n).padStart(2, "0");
  const ms = String(t.getMilliseconds()).padStart(3, "0");
  return `${p2(t.getHours())}:${p2(t.getMinutes())}:${p2(t.getSeconds())}-${ms}`;
}

function hexToBase64(value) {
  const hex = value.replace(/\s+/g, "");
  if (!hex || hex.length % 2 !== 0 || !/^[0-9a-f]+$/i.test(hex)) {
    throw new Error("BTM payload must contain an even number of hexadecimal digits");
  }
  const bytes = new Uint8Array(hex.length / 2);
  for (let index = 0; index < bytes.length; index += 1) {
    bytes[index] = parseInt(hex.slice(index * 2, index * 2 + 2), 16);
  }
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary);
}

function renderBtmEncoding(input, preview) {
  const value = input.value;
  if (!value.trim()) {
    preview.textContent = "";
    return;
  }
  try {
    preview.textContent = `base64: ${hexToBase64(value)}`;
  } catch (error) {
    preview.textContent = error.message;
  }
}

function renderStatus() {
  const s = state.status;
  setLiveText($("sim-state"), s ? s.simulation_state : "—");
  setLiveText($("sim-time"), s ? fmt(s.simulation_time, 3) : "0.000");
  setLiveText($("sim-mode"), s ? s.time_mode : "—");
  setLiveText($("sim-mult"), s ? fmt(s.time_multiplier, 2) : "—");
}

function renderTrainState() {
  const sel = selectedTrain();
  const pre = $("train-state-pre");
  const equipmentEl = $("train-equipment");
  const stcsEl = $("train-stcs");
  if (!sel) {
    setLiveText(pre, "no trains");
    equipmentEl.replaceChildren();
    stcsEl.replaceChildren();
    syncCabCards([]);
    renderEquipmentControls([]);
    return;
  }
  const equipment = sel.equipment || [];
  const cabs = sel.cabs || [];
  const cabText = cabs
    .map(
      (c) =>
        `${c.cab_id}=${c.active ? "active" : "inactive"}, key=${c.key ? "inserted" : "removed"} (${c.facing})`
    )
    .join(", ");
  syncCabCards(cabs);
  const lines = [
    `train_id        ${sel.train_id}`,
    `cabs            ${cabText}`,
    `position        ${fmt(sel.position)} m`,
    `speed           ${fmt(sel.speed)} m/s`,
    `acceleration    ${fmt(sel.acceleration)} m/s^2`,
    `direction       ${sel.direction}`,
    `drive_demand    ${fmt(sel.drive_demand)}`,
  ];
  setLiveText(pre, lines.join("\n"));

  const isStcsAtp = (entry) =>
    entry.type === "obs_stcs_atp_duo" || entry.type === "obs_stcs_atp_solo";
  renderStcs(stcsEl, equipment.filter(isStcsAtp));
  renderEquipment(equipmentEl, equipment.filter((entry) => !isStcsAtp(entry)));
  syncSlider("drive", sel.drive_demand);
  renderEquipmentControls(equipment);
}

function buildCabCard(cab) {
  const card = document.createElement("article");
  card.className = "equipment-card cab-card";
  card.dataset.key = String(cab.cab_id);

  const heading = document.createElement("h3");
  heading.textContent = `Cab ${cab.cab_id}`;
  card.appendChild(heading);

  const status = document.createElement("p");
  status.className = "stcs-raw";
  card.appendChild(status);

  const controls = document.createElement("div");
  controls.className = "cab-switches";
  const active = document.createElement("input");
  active.type = "checkbox";
  active.setAttribute("aria-label", `Cab ${cab.cab_id} active`);
  active.onchange = () =>
    postCommand(`/trains/${state.selectedTrainId}/commands`, {
      cab_id: cab.cab_id,
      active: active.checked,
    });
  const keyInserted = document.createElement("input");
  keyInserted.type = "checkbox";
  keyInserted.setAttribute("aria-label", `Cab ${cab.cab_id} key inserted`);
  keyInserted.onchange = () =>
    postCommand(`/trains/${state.selectedTrainId}/commands`, {
      cab_id: cab.cab_id,
      key: keyInserted.checked,
    });
  controls.append(labeled("Active", active), labeled("Key inserted", keyInserted));
  card.appendChild(controls);
  card.widgets = { status, active, keyInserted };
  return makeControlCardCollapsible(card);
}

function syncCabCards(cabs) {
  const host = $("cab-panels");
  const signature = cabs.map((cab) => `${state.selectedTrainId}:${cab.cab_id}`).join(",");
  ensurePanels(host, signature, () => cabs.map(buildCabCard));
  for (const card of host.children) {
    const cab = cabs.find((entry) => String(entry.cab_id) === card.dataset.key);
    if (!cab) continue;
    card.widgets.active.checked = cab.active;
    card.widgets.keyInserted.checked = cab.key;
    setLiveText(
      card.widgets.status,
      `${cab.facing} · ${cab.active ? "active" : "inactive"} · key ${cab.key ? "inserted" : "removed"}`
    );
  }
}

// -- Instance-addressed equipment controls ------------------------------------
//
// One interactive card per equipment instance of the selected train. Cards
// are rebuilt only when the instance set changes, so live snapshots cannot
// steal focus; values are synced from each snapshot unless dirty.

const controlSignature = {};

let controlCardId = 0;

function makeControlCardCollapsible(card) {
  const heading = card.querySelector(":scope > h3");
  if (!heading) return card;
  const toggle = document.createElement("button");
  toggle.type = "button";
  toggle.className = "card-toggle";
  toggle.textContent = "-";
  toggle.setAttribute("aria-expanded", "true");
  toggle.setAttribute("aria-label", `Collapse ${heading.textContent}`);
  toggle.title = "Collapse card";
  toggle.onclick = () => {
    const collapsed = card.classList.toggle("is-collapsed");
    toggle.textContent = collapsed ? "+" : "-";
    toggle.setAttribute("aria-expanded", String(!collapsed));
    toggle.setAttribute("aria-label", `${collapsed ? "Expand" : "Collapse"} ${heading.dataset.label}`);
    toggle.title = collapsed ? "Expand card" : "Collapse card";
  };
  heading.dataset.label = heading.textContent;
  heading.replaceChildren(toggle, document.createTextNode(heading.dataset.label));
  toggle.setAttribute("aria-controls", `control-card-${controlCardId}`);
  card.id = `control-card-${controlCardId}`;
  controlCardId += 1;
  return card;
}

function ensurePanels(container, signature, rebuild) {
  if (controlSignature[container.id] === signature) return;
  controlSignature[container.id] = signature;
  for (const key of Object.keys(state.dirty)) {
    if (key !== "drive") delete state.dirty[key];
  }
  container.replaceChildren(...rebuild());
}

function byType(equipment, type) {
  return equipment.filter((entry) => entry.type === type);
}

function renderEquipmentControls(equipment) {
  const trainId = state.selectedTrainId;
  const prefix = (list) => list.map((e) => `${trainId}:${e.key}`).join(",");

  ensurePanels(
    $("driving-panels"),
    prefix(byType(equipment, "driving_system")),
    () => byType(equipment, "driving_system").map(buildDrivingCard)
  );
  ensurePanels(
    $("door-controls"),
    prefix(byType(equipment, "door")),
    () => byType(equipment, "door").map(buildDoorCard)
  );
  ensurePanels(
    $("switch-box-panels"),
    prefix(byType(equipment, "switch_box")),
    () => byType(equipment, "switch_box").map(buildSwitchBoxCard)
  );
  ensurePanels(
    $("btm-panels"),
    prefix(byType(equipment, "btm")),
    () => byType(equipment, "btm").map(buildBtmCard)
  );
  ensurePanels(
    $("loco-sig-panels"),
    prefix(byType(equipment, "loco_sig")),
    () => byType(equipment, "loco_sig").map(buildLocoSigCard)
  );
  syncDrivingPanels(equipment);
  syncDoorCards(equipment);
  syncSwitchBoxes(equipment);
  syncBtmCards(equipment);
  syncLocoSigCards(equipment);
}

function dirtyKey(key) {
  return `${state.selectedTrainId}:${key}`;
}

function selectEl(values, labels) {
  const sel = document.createElement("select");
  values.forEach((value, index) => {
    const option = document.createElement("option");
    option.value = value;
    option.textContent = labels ? labels[index] : value;
    sel.appendChild(option);
  });
  return sel;
}

function buildDrivingCard(entry) {
  const key = entry.key;
  const card = document.createElement("article");
  card.className = "equipment-card driving-card";
  card.dataset.key = key;

  const heading = document.createElement("h3");
  heading.textContent = key;
  card.appendChild(heading);

  const readout = document.createElement("p");
  readout.className = "stcs-raw";
  card.appendChild(readout);

  const row = document.createElement("div");
  row.className = "controls";
  // Control choices come from the published driving-system state, not a
  // hard-coded copy, so the API stays the single source of the option list.
  const controlOptions = entry.state?.control_options ?? [];
  const controlMode = selectEl(
    controlOptions.map((option) => option.value),
    controlOptions.map((option) => option.label)
  );
  const mode = selectEl(["off", "traction", "brake"], ["Off", "Traction", "Brake"]);
  const direction = selectEl(["off", "forward", "backward"], ["Off", "Forward", "Backward"]);
  const accel = document.createElement("input");
  accel.type = "range";
  accel.min = "0";
  accel.max = "1";
  accel.step = "0.01";
  accel.value = "0";
  const accelVal = document.createElement("output");
  accelVal.textContent = "0.00";
  const targetSpeed = document.createElement("input");
  targetSpeed.type = "number";
  targetSpeed.step = "0.1";
  targetSpeed.setAttribute("aria-label", "Target speed in metres per second");
  const targetPosition = document.createElement("input");
  targetPosition.type = "number";
  targetPosition.step = "0.1";
  targetPosition.setAttribute("aria-label", "Target position in metres");
  const maxSpeed = document.createElement("input");
  maxSpeed.type = "number";
  maxSpeed.min = "0.1";
  maxSpeed.step = "0.1";
  maxSpeed.setAttribute("aria-label", "Maximum speed in metres per second");
  const speedGain = document.createElement("input");
  speedGain.type = "number";
  speedGain.min = "0.1";
  speedGain.step = "0.1";
  speedGain.value = "4";
  speedGain.setAttribute("aria-label", "Speed tracking gain in inverse seconds");

  const markDirty = () => {
    state.dirty[dirtyKey(key)] = true;
    accelVal.textContent = fmt(parseFloat(accel.value), 2);
  };
  const controlModeField = labeled("Control", controlMode);
  controlModeField.className = "driving-field driving-control-mode";
  mode.onchange = markDirty;
  direction.onchange = markDirty;
  accel.oninput = markDirty;
  targetSpeed.oninput = markDirty;
  targetPosition.oninput = markDirty;
  maxSpeed.oninput = markDirty;
  speedGain.oninput = markDirty;
  const selectedOption = () =>
    controlOptions.find((option) => option.value === controlMode.value);
  // Field visibility follows the selected option's published targets.
  const syncModeFields = () => {
    const manual = controlMode.value === "manual";
    const targets = selectedOption()?.targets ?? [];
    modeField.hidden = !manual;
    directionField.hidden = !manual;
    accelerationField.hidden = !manual;
    speedField.hidden = !targets.includes("target_speed");
    positionField.hidden = !targets.includes("target_position");
    maxSpeedField.hidden = !targets.includes("max_speed");
    speedGainField.hidden = !targets.includes("speed_gain");
  };
  controlMode.onchange = () => {
    markDirty();
    syncModeFields();
  };

  const modeField = labeled("Mode", mode);
  modeField.className = "driving-field";
  const directionField = labeled("Direction", direction);
  directionField.className = "driving-field";
  const accelerationField = labeled("Acceleration", accel, accelVal);
  accelerationField.className = "driving-field driving-acceleration";
  const speedField = labeled("Target speed (m/s)", targetSpeed);
  speedField.className = "driving-field";
  const positionField = labeled("Target position (m)", targetPosition);
  positionField.className = "driving-field";
  const maxSpeedField = labeled("Max speed (m/s)", maxSpeed);
  maxSpeedField.className = "driving-field";
  const speedGainField = labeled("Speed gain (1/s)", speedGain);
  speedGainField.className = "driving-field";

  const apply = document.createElement("button");
  apply.textContent = "Apply Control";
  apply.onclick = async () => {
    const body = { control_mode: controlMode.value };
    if (controlMode.value === "manual") {
      body.mode = mode.value;
      body.direction = direction.value;
      body.acceleration = parseFloat(accel.value);
    } else {
      const targetInputs = {
        target_speed: targetSpeed,
        target_position: targetPosition,
        max_speed: maxSpeed,
        speed_gain: speedGain,
      };
      for (const name of selectedOption()?.targets ?? []) {
        body[name] = parseFloat(targetInputs[name].value);
      }
    }
    const ok = await setEquipment(key, body);
    if (ok) delete state.dirty[dirtyKey(key)];
  };

  const resetBtn = document.createElement("button");
  resetBtn.textContent = "Reset";
  resetBtn.onclick = async () => {
    await postCommand(`/trains/${state.selectedTrainId}/equipment/${key}/reset`, {});
  };

  row.append(
    controlModeField,
    modeField,
    directionField,
    accelerationField,
    speedField,
    positionField,
    maxSpeedField,
    speedGainField,
    apply,
    resetBtn
  );
  card.appendChild(row);
  card.widgets = {
    readout,
    controlMode,
    mode,
    direction,
    accel,
    accelVal,
    targetSpeed,
    targetPosition,
    maxSpeed,
    speedGain,
    syncModeFields,
  };
  syncModeFields();
  return makeControlCardCollapsible(card);
}

function labeled(text, ...controls) {
  const label = document.createElement("label");
  label.append(text);
  for (const control of controls) label.append(control);
  return label;
}

function syncDrivingPanels(equipment) {
  for (const card of $("driving-panels").children) {
    const entry = equipment.find((e) => e.key === card.dataset.key);
    if (!entry || !card.widgets) continue;
    const s = entry.state;
    const w = card.widgets;
    setLiveText(
      w.readout,
      `cab ${s.cab_id} - ${s.mode}/${s.direction}/${fmt(s.acceleration, 1)}`
    );
    if (state.dirty[dirtyKey(card.dataset.key)]) continue;
    w.controlMode.value = s.control_mode || "manual";
    w.mode.value = s.manual_mode || s.mode;
    w.direction.value = s.manual_direction || s.direction;
    w.accel.value = String(s.manual_acceleration ?? s.acceleration);
    w.targetSpeed.value = s.target_speed ?? "";
    w.targetPosition.value = s.target_position ?? "";
    w.maxSpeed.value = s.max_speed ?? "";
    w.speedGain.value = s.speed_gain ?? "4";
    setLiveText(w.accelVal, fmt(parseFloat(w.accel.value), 2));
    w.syncModeFields();
  }
}

function buildDoorCard(entry) {
  const key = entry.key;
  const card = document.createElement("article");
  card.className = "equipment-card";
  card.dataset.key = key;

  const heading = document.createElement("h3");
  heading.textContent = key;
  card.appendChild(heading);

  const readout = document.createElement("p");
  readout.className = "stcs-raw";
  card.appendChild(readout);

  const row = document.createElement("div");
  row.className = "controls";
  for (const command of ["open", "close"]) {
    const button = document.createElement("button");
    button.textContent = command === "open" ? "Open" : "Close";
    button.onclick = () =>
      setEquipment(key, { command });
    row.appendChild(button);
  }
  const resetBtn = document.createElement("button");
  resetBtn.textContent = "Reset";
  resetBtn.onclick = () =>
    postCommand(`/trains/${state.selectedTrainId}/equipment/${key}/reset`, {});
  row.appendChild(resetBtn);
  card.appendChild(row);
  card.widgets = { readout };
  return makeControlCardCollapsible(card);
}

function syncDoorCards(equipment) {
  for (const card of $("door-controls").children) {
    const entry = equipment.find((e) => e.key === card.dataset.key);
    if (!entry || !card.widgets) continue;
    setLiveText(card.widgets.readout, `state: ${entry.state.state}`);
  }
}

function buildSwitchBoxCard(entry) {
  const key = entry.key;
  const card = document.createElement("article");
  card.className = "equipment-card switch-box-card";
  card.dataset.key = key;

  const heading = document.createElement("h3");
  heading.textContent = key;
  card.appendChild(heading);

  const readout = document.createElement("p");
  readout.className = "stcs-raw";
  card.appendChild(readout);

  const row = document.createElement("div");
  row.className = "controls";
  const position = selectEl(["c2", "auto", "cbtc"], ["C2", "Auto", "CBTC"]);
  position.onchange = () =>
    setEquipment(key, { position: position.value });
  row.append(labeled("Switch position", position));
  const c2Authorized = document.createElement("input");
  c2Authorized.type = "checkbox";
  c2Authorized.setAttribute("aria-label", `${key} C2 authorized`);
  c2Authorized.onchange = () =>
    setEquipment(key, { c2_authorized: c2Authorized.checked });
  const cbtcAuthorized = document.createElement("input");
  cbtcAuthorized.type = "checkbox";
  cbtcAuthorized.setAttribute("aria-label", `${key} CBTC authorized`);
  cbtcAuthorized.onchange = () =>
    setEquipment(key, { cbtc_authorized: cbtcAuthorized.checked });
  row.append(
    labeled("C2 authorized", c2Authorized),
    labeled("CBTC authorized", cbtcAuthorized),
  );
  const resetBtn = document.createElement("button");
  resetBtn.textContent = "Reset";
  resetBtn.onclick = () =>
    postCommand(`/trains/${state.selectedTrainId}/equipment/${key}/reset`, {});
  row.appendChild(resetBtn);
  card.appendChild(row);

  card.widgets = { readout, position, c2Authorized, cbtcAuthorized };
  return makeControlCardCollapsible(card);
}

function syncSwitchBoxes(equipment) {
  for (const card of $("switch-box-panels") ? $("switch-box-panels").children : []) {
    const entry = equipment.find((e) => e.key === card.dataset.key);
    if (!entry || !card.widgets) continue;
    const s = entry.state;
    setLiveText(
      card.widgets.readout,
      `cab ${s.cab_id} - position ${s.position}`
    );
    card.widgets.position.value = s.position;
    card.widgets.c2Authorized.checked = s.c2_authorized;
    card.widgets.cbtcAuthorized.checked = s.cbtc_authorized;
  }
}

function buildBtmCard(entry) {
  const key = entry.key;
  const card = document.createElement("article");
  card.className = "equipment-card btm-card";
  card.dataset.key = key;

  const heading = document.createElement("h3");
  heading.textContent = key;
  card.appendChild(heading);

  const readout = document.createElement("p");
  readout.className = "stcs-raw";
  card.appendChild(readout);

  const modeLabel = document.createElement("label");
  modeLabel.className = "btm-mode-label";
  modeLabel.textContent = "Input format";
  const formatKeys = Object.keys(BTM_INPUT_FORMATS);
  const mode = selectEl(
    formatKeys,
    formatKeys.map((format) => BTM_INPUT_FORMATS[format].label)
  );
  modeLabel.appendChild(mode);
  card.appendChild(modeLabel);

  const exampleLabel = document.createElement("label");
  exampleLabel.className = "btm-mode-label";
  exampleLabel.textContent = "Load JSON example";
  const exampleKeys = Object.keys(BTM_TELEGRAM_EXAMPLES);
  const example = selectEl(
    ["", ...exampleKeys],
    ["Choose packet...", ...exampleKeys.map((key) => BTM_TELEGRAM_EXAMPLES[key].label)]
  );
  exampleLabel.appendChild(example);
  card.appendChild(exampleLabel);

  const payloadLabel = document.createElement("label");
  payloadLabel.className = "btm-payload-label";
  const payloadTitle = document.createElement("span");
  payloadLabel.appendChild(payloadTitle);
  const payload = document.createElement("textarea");
  payload.className = "btm-payload";
  payload.rows = 5;
  payload.placeholder = "01 23 a4 ff 00 81 72";
  payload.setAttribute("aria-label", `${key} payload (hex)`);
  const preview = document.createElement("output");
  preview.className = "btm-base64";
  preview.setAttribute("aria-live", "polite");
  const hint = document.createElement("small");
  hint.className = "btm-input-hint";
  payloadLabel.append(payload, preview);
  payloadLabel.appendChild(hint);
  card.appendChild(payloadLabel);

  const setInputMode = () => {
    const structured = mode.value === "telegram";
    payloadTitle.textContent = structured ? "CTCS telegram object" : "Payload (hex)";
    payload.placeholder = structured
      ? JSON.stringify(BTM_TELEGRAM_EXAMPLES["41"].telegram, null, 2)
      : "01 23 a4 ff 00 81 72";
    payload.setAttribute(
      "aria-label",
      `${key} ${structured ? "CTCS telegram JSON" : "payload (hex)"}`
    );
    exampleLabel.hidden = !structured;
    hint.textContent = structured
      ? "Supports packets 21, 27, 41, and 44 with nid_xuser 1 (C1). The complete telegram header is required."
      : "Hex bytes are converted to base64 before sending.";
    payload.oninput = () =>
      structured
        ? (preview.textContent = "")
        : renderBtmEncoding(payload, preview);
    if (structured && !payload.value.trim()) {
      payload.value = payload.placeholder;
    } else if (!structured && payload.value.trim().startsWith("{")) {
      payload.value = "";
    }
    payload.oninput();
  };
  mode.onchange = setInputMode;
  example.onchange = () => {
    const selected = BTM_TELEGRAM_EXAMPLES[example.value];
    if (!selected) return;
    payload.value = JSON.stringify(selected.telegram, null, 2);
    example.value = "";
    payload.oninput();
  };
  setInputMode();

  const clearBtn = document.createElement("button");
  clearBtn.textContent = "Clear";
  clearBtn.onclick = () => {
    payload.value = mode.value === "telegram" ? payload.placeholder : "";
    payload.oninput();
  };

  const row = document.createElement("div");
  row.className = "controls";
  const send = document.createElement("button");
  send.textContent = "Send";
  send.onclick = () =>
    mode.value === "telegram"
      ? sendBtmStructuredInput(key, payload.value)
      : sendBtmPayload(key, payload.value);
  const resetBtn = document.createElement("button");
  resetBtn.textContent = "Reset";
  resetBtn.onclick = () => postCommand(`/trains/${state.selectedTrainId}/equipment/${key}/reset`, {});
  row.append(send, clearBtn, resetBtn);
  card.appendChild(row);
  card.widgets = { readout };
  return makeControlCardCollapsible(card);
}

function syncBtmCards(equipment) {
  for (const card of $("btm-panels").children) {
    const entry = equipment.find((item) => item.key === card.dataset.key);
    if (!entry || !card.widgets) continue;
    const state = entry.state;
    setLiveText(
      card.widgets.readout,
      `cab ${state.cab_id} · received ${state.received_count}`
    );
  }
}

// Sentinel selector value for a loco_sig field the reader has not reported
// yet (snapshot null). It is not a member of either choice table, so a real
// change always carries a settable value; "" is a legitimate carrier level
// (no carrier) and must not be conflated with "unset".
const LOCO_SIG_UNSET = "__unset__";

function locoSigSelect(values, labels) {
  return selectEl(
    [LOCO_SIG_UNSET, ...values],
    ["— (not set)", ...labels]
  );
}

function locoSigLevelText(value, emptyLabel) {
  if (value == null) return "—";
  return value === "" ? emptyLabel : value;
}

function buildLocoSigCard(entry) {
  const key = entry.key;
  const card = document.createElement("article");
  card.className = "equipment-card loco-sig-card";
  card.dataset.key = key;

  const heading = document.createElement("h3");
  heading.textContent = key;
  card.appendChild(heading);

  const readout = document.createElement("p");
  readout.className = "stcs-raw";
  card.appendChild(readout);

  // Choice tables come from the published loco_sig state, so the API stays
  // the single source of the option list.
  const lowValues = entry.state?.low_frequencies ?? [];
  const carryValues = entry.state?.carry_frequencies ?? [];
  const low = locoSigSelect(lowValues, lowValues);
  const carry = locoSigSelect(
    carryValues,
    carryValues.map((value) => (value === "" ? "no carrier" : value))
  );
  low.onchange = () => {
    if (low.value !== LOCO_SIG_UNSET) setEquipment(key, { low_frequency: low.value });
  };
  carry.onchange = () => {
    if (carry.value !== LOCO_SIG_UNSET)
      setEquipment(key, { carry_frequency: carry.value });
  };

  const row = document.createElement("div");
  row.className = "controls";
  const resetBtn = document.createElement("button");
  resetBtn.textContent = "Reset";
  resetBtn.onclick = () =>
    postCommand(`/trains/${state.selectedTrainId}/equipment/${key}/reset`, {});
  row.append(labeled("Low frequency", low), labeled("Carrier", carry), resetBtn);
  card.appendChild(row);

  card.widgets = { readout, low, carry };
  return makeControlCardCollapsible(card);
}

function syncLocoSigCards(equipment) {
  for (const card of $("loco-sig-panels").children) {
    const entry = equipment.find((item) => item.key === card.dataset.key);
    if (!entry || !card.widgets) continue;
    const s = entry.state || {};
    setLiveText(
      card.widgets.readout,
      `cab ${s.cab_id} · low ${locoSigLevelText(s.low_frequency, "—")} · carrier ${locoSigLevelText(s.carry_frequency, "no carrier")}`
    );
    card.widgets.low.value = s.low_frequency ?? LOCO_SIG_UNSET;
    card.widgets.carry.value = s.carry_frequency ?? LOCO_SIG_UNSET;
  }
}

function renderLinksPanel(train) {
  const sourceSel = $("cut-source");
  const targetSel = $("cut-target");
  const list = $("cut-list");
  if (hasTextSelectionWithin(list)) return;
  if (!train) {
    list.replaceChildren();
    return;
  }
  const keys = (train.equipment || []).map((entry) => entry.key);
  fillOptions(sourceSel, [...(train.cabs || []).map((c) => `cab_${c.cab_id}`), ...keys]);
  fillOptions(targetSel, ["train", ...keys]);
  list.replaceChildren();
  const cuts = train.link_cuts || [];
  if (!cuts.length) {
    const empty = document.createElement("span");
    empty.className = "cut-empty";
    empty.textContent = "no cut wires";
    list.appendChild(empty);
    return;
  }
  for (const cut of cuts) {
    const row = document.createElement("div");
    row.className = "cut-row";
    const label = document.createElement("span");
    label.textContent = `${cut.source} → ${cut.target} (stale)`;
    const restore = document.createElement("button");
    restore.textContent = "Restore";
    restore.onclick = () =>
      postCommand(
        `/trains/${state.selectedTrainId}/links/cut?source=${encodeURIComponent(
          cut.source
        )}&target=${encodeURIComponent(cut.target)}`,
        null,
        "DELETE"
      );
    row.append(label, restore);
    list.appendChild(row);
  }
}

function fillOptions(select, values) {
  const previous = select.value;
  select.replaceChildren(
    ...values.map((value) => {
      const option = document.createElement("option");
      option.value = option.textContent = value;
      if (value === previous) option.selected = true;
      return option;
    })
  );
}

function renderEquipment(container, equipment) {
  if (hasTextSelectionWithin(container)) return;
  container.replaceChildren();
  if (!equipment.length) {
    const empty = document.createElement("p");
    empty.className = "equipment-empty";
    empty.textContent = "No equipment reported";
    container.appendChild(empty);
    return;
  }

  for (const entry of equipment) {
    const card = document.createElement("article");
    card.className = "equipment-card";

    const heading = document.createElement("h3");
    heading.textContent = entry.key;
    card.appendChild(heading);

    const details = document.createElement("pre");
    details.textContent = JSON.stringify(entry.state, null, 2);
    card.appendChild(details);
    const row = document.createElement("div");
    row.className = "controls";
    const resetBtn = document.createElement("button");
    resetBtn.textContent = "Reset";
    resetBtn.onclick = () => postCommand(`/trains/${state.selectedTrainId}/equipment/${entry.key}/reset`, {});
    row.appendChild(resetBtn);
    card.appendChild(row);
    container.appendChild(card);
  }
}

function renderStcs(container, entries) {
  const signature = `${state.selectedTrainId}:${entries.map((entry) => entry.key).join(",")}`;
  if (controlSignature.stcs !== signature) {
    controlSignature.stcs = signature;
    container.replaceChildren(...entries.map(buildStcsCard));
  }
  for (const card of container.children) {
    const entry = entries.find((item) => item.key === card.dataset.key);
    if (entry) updateStcsCard(card, entry);
  }
}

function buildSignalTable(states, onSignalSet, onBlockToggle) {
  const table = document.createElement("table");
  const showBlock = (states || []).some((signal) => signal.blockable);
  for (const [bit, signal] of (states || []).entries()) {
    const row = document.createElement("tr");
    if (signal.value) row.className = "on";
    const bitCell = document.createElement("td");
    bitCell.className = "bit";
    bitCell.textContent = String(bit);
    const nameCell = document.createElement("td");
    nameCell.textContent = signal.name;
    const valueCell = document.createElement("td");
    valueCell.className = "value";
    valueCell.textContent = signal.value ? "1" : "0";
    const setCell = document.createElement("td");
    setCell.className = "set";
    const flipButton = document.createElement("button");
    flipButton.type = "button";
    flipButton.textContent = "Flip";
    flipButton.setAttribute(
      "aria-label",
      `Flip ${signal.name} from ${signal.value ? "1" : "0"} to ${signal.value ? "0" : "1"}`
    );
    if (signal.blockable && !signal.blocked) {
      flipButton.disabled = true;
      flipButton.title = "Block the internal derivation before flipping this signal";
    }
    flipButton.dataset.value = String(Boolean(signal.value));
    flipButton.onclick = () => onSignalSet(signal.name, flipButton.dataset.value !== "true");
    setCell.appendChild(flipButton);
    row.append(bitCell, nameCell, valueCell, setCell);
    if (showBlock) {
      const blockCell = document.createElement("td");
      blockCell.className = "block";
      if (signal.blockable) {
        const toggle = document.createElement("input");
        toggle.type = "checkbox";
        toggle.checked = Boolean(signal.blocked);
        toggle.title = "block internal derivation";
        toggle.onchange = () => onBlockToggle(signal.name, toggle.checked);
        blockCell.appendChild(toggle);
      } else {
        blockCell.textContent = "—";
      }
      row.append(blockCell);
    }
    table.appendChild(row);
  }
  return table;
}

function syncSignalTable(host, states, onSignalSet, onBlockToggle) {
  const signals = states || [];
  const signature = signals.map((signal) => `${signal.name}:${signal.blockable ? 1 : 0}`).join("|");
  if (host.dataset.signature !== signature) {
    host.replaceChildren(buildSignalTable(signals, onSignalSet, onBlockToggle));
    host.dataset.signature = signature;
  }

  for (const [index, signal] of signals.entries()) {
    const row = host.querySelectorAll("tr")[index];
    row.classList.toggle("on", Boolean(signal.value));
    setLiveText(row.querySelector("td.value"), signal.value ? "1" : "0");

    const flipButton = row.querySelector("td.set button");
    flipButton.dataset.value = String(Boolean(signal.value));
    flipButton.setAttribute(
      "aria-label",
      `Flip ${signal.name} from ${signal.value ? "1" : "0"} to ${signal.value ? "0" : "1"}`
    );
    flipButton.disabled = Boolean(signal.blockable && !signal.blocked);
    flipButton.title = flipButton.disabled
      ? "Block the internal derivation before flipping this signal"
      : "";

    const blockToggle = row.querySelector("td.block input");
    if (blockToggle) blockToggle.checked = Boolean(signal.blocked);
  }
}

function buildStcsCard(entry) {
  const card = document.createElement("article");
  card.className = "equipment-card stcs-card";
  card.dataset.key = entry.key;

  const heading = document.createElement("h3");
  const cabMatch = /^obs_stcs_atp_(?:duo|solo)_(\d+)$/.exec(entry.key);
  const cabLabel = cabMatch ? `Cab ${cabMatch[1]}` : "Cab —";
  heading.textContent = entry.key;
  card.appendChild(heading);

  const raw = document.createElement("p");
  raw.className = "stcs-raw";
  card.appendChild(raw);

  const signalInputs = document.createElement("div");
  signalInputs.className = "stcs-inputs";
  const inField = document.createElement("div");
  inField.className = "stcs-input-field";
  const inInput = document.createElement("input");
  inInput.type = "text";
  inInput.inputMode = "numeric";
  inInput.placeholder = "0001000";
  inInput.setAttribute("aria-label", `${entry.key} ATP-to-train signal`);
  const inSend = document.createElement("button");
  inSend.textContent = "Send in";
  inSend.onclick = () =>
    setEquipment(entry.key, { command: inInput.value });
  inField.append(labeled("ATP → train bit string", inInput), inSend);

  const outField = document.createElement("div");
  outField.className = "stcs-input-field";
  const outInput = document.createElement("input");
  outInput.type = "text";
  outInput.inputMode = "numeric";
  outInput.placeholder = "00000000001";
  outInput.setAttribute("aria-label", `${entry.key} train-to-ATP signal`);
  const outSend = document.createElement("button");
  outSend.textContent = "Send out";
  outSend.onclick = () =>
    setEquipment(entry.key, { train_out_signal: outInput.value });
  outField.append(labeled("Train → ATP bit string", outInput), outSend);

  signalInputs.append(inField, outField);
  card.appendChild(signalInputs);

  const analogueHost = document.createElement("div");
  analogueHost.className = "stcs-analogue";
  analogueHost.dataset.count = "0";
  card.appendChild(analogueHost);

  const actions = document.createElement("div");
  actions.className = "controls stcs-actions";
  const reset = document.createElement("button");
  reset.textContent = "Reset";
  reset.onclick = () =>
    postCommand(`/trains/${state.selectedTrainId}/equipment/${entry.key}/reset`, {});
  actions.appendChild(reset);
  card.appendChild(actions);

  const columns = document.createElement("div");
  columns.className = "stcs-columns";
  const tables = [];
  for (const title of ["ATP → train (in)", "train → ATP (out)"]) {
    const column = document.createElement("div");
    const label = document.createElement("h4");
    label.textContent = title;
    column.appendChild(label);
    const tableHost = document.createElement("div");
    column.appendChild(tableHost);
    columns.appendChild(column);
    tables.push(tableHost);
  }
  card.appendChild(columns);
  card.widgets = { raw, tables, analogueHost, analogueInputs: [] };
  return card;
}

let analogueEditorSeq = 0;

function syncAnalogueEditor(widgets, key, values) {
  const host = widgets.analogueHost;
  const list = Array.isArray(values) ? values : [];
  if (!list.length) {
    if (host.dataset.count !== "0") {
      host.replaceChildren();
      host.dataset.count = "0";
      widgets.analogueInputs = [];
    }
    return;
  }
  if (host.dataset.count !== String(list.length)) {
    analogueEditorSeq += 1;
    const inputs = list.map((value, index) => {
      const input = document.createElement("input");
      input.type = "number";
      input.step = "any";
      input.value = String(value);
      input.setAttribute("aria-label", `${key} analogue channel ${index}`);
      return input;
    });
    const send = document.createElement("button");
    send.textContent = "Send analogue";
    send.onclick = () => {
      const updates = {};
      inputs.forEach((input, index) => {
        const text = input.value.trim();
        if (text === "") return;
        const parsed = Number(text);
        if (Number.isFinite(parsed)) updates[index] = parsed;
      });
      if (Object.keys(updates).length) {
        setEquipment(key, { analogue_out: updates });
      }
    };
    host.replaceChildren(
      labeled("Analogue out", document.createTextNode("")),
      ...inputs.map((input, index) => labeled(`ch ${index}`, input)),
      send
    );
    host.dataset.count = String(list.length);
    widgets.analogueInputs = inputs;
    return;
  }
  widgets.analogueInputs.forEach((input, index) => {
    if (document.activeElement !== input) input.value = String(list[index]);
  });
}

function updateStcsCard(card, entry) {
  const stcs = entry.state || {};
  const cabMatch = /^obs_stcs_atp_(?:duo|solo)_(\d+)$/.exec(entry.key);
  const cabLabel = cabMatch ? `Cab ${cabMatch[1]}` : "Cab —";
  const commandAt =
    typeof stcs.last_command_time === "number"
      ? ` (received ${formatWallClock(stcs.last_command_time)})`
      : "";
  setLiveText(
    card.widgets.raw,
    `${cabLabel} · last ATP command: ${stcs.last_command ?? "—"}${commandAt} · train-out signal: ${stcs.train_out_signal || "—"}`
  );
  syncAnalogueEditor(card.widgets, entry.key, stcs.analogue_out);

  const setBlocked = (name, blocked) =>
    setEquipment(entry.key, blocked ? { block: [name] } : { unblock: [name] });
  syncSignalTable(
    card.widgets.tables[0],
    stcs.train_in_states,
    (name, value) => setEquipment(entry.key, { train_in_signals: { [name]: value } })
  );
  syncSignalTable(
    card.widgets.tables[1],
    stcs.train_out_states,
    (name, value) => setEquipment(entry.key, { train_out_signals: { [name]: value } }),
    setBlocked
  );
}

// Sync a demand slider from the live snapshot, but never while it holds the
// user's unsaved intent (dirty). Otherwise each frame would snap it back to the
// train's last-applied demand between editing and clicking Apply, so Apply
// would read the reset value and send nothing.
function syncSlider(id, value) {
  if (state.dirty[id]) return;
  const el = $(id);
  el.value = String(value);
  setLiveText($(`${id}-val`), fmt(value, 2));
}

function renderMessage() {
  const el = $("message");
  el.className = "message";
  if (state.error) {
    el.classList.add("error");
    setLiveText(el, `Rejected: ${state.error}`);
  } else if (state.notice) {
    el.classList.add("ok");
    setLiveText(el, "ok");
  } else {
    setLiveText(el, "");
  }
}

function renderWsStatus() {
  const el = $("ws-status");
  el.className = `ws-status ${state.ws}`;
  setLiveText(
    el,
    state.ws === "live" ? "live" : state.ws === "connecting" ? "connecting…" : "disconnected"
  );
}

function render() {
  renderStatus();
  renderTrainState();
  renderLinksPanel(selectedTrain());
  renderMessage();
  renderWsStatus();
}

// -- WebSocket live stream ---------------------------------------------------

let ws = null;
let reconnectTimer = null;

function connectWs() {
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  try {
    ws = new WebSocket(`${proto}//${location.host}/ws`);
  } catch {
    scheduleReconnect();
    return;
  }
  state.ws = "connecting";
  renderWsStatus();

  ws.onopen = () => {
    state.ws = "live";
    renderWsStatus();
  };
  ws.onmessage = (ev) => {
    try {
      applySnapshot(JSON.parse(ev.data));
    } catch {
      /* ignore malformed frames */
    }
  };
  ws.onerror = () => {
    try {
      ws.close();
    } catch {
      /* ignore */
    }
  };
  ws.onclose = () => {
    state.ws = "disconnected";
    renderWsStatus();
    scheduleReconnect();
  };
}

function scheduleReconnect() {
  if (reconnectTimer) clearTimeout(reconnectTimer);
  reconnectTimer = setTimeout(connectWs, 1000);
}

// -- Views: three tabs --------------------------------------------------------
//
// Tab 1 hosts the simulation and train controls, tab 2 the read-only train
// state, tab 3 the live OBS session info. Panels share the snapshot render
// path; the OBS panel additionally polls GET /api/atp/status once a second
// while visible (web-api.md: rates are computed here by diffing counters).

const TAB_IDS = ["tab-control", "tab-state", "tab-obs"];

function selectTab(tabId, focus) {
  for (const id of TAB_IDS) {
    const on = id === tabId;
    const tab = $(id);
    tab.setAttribute("aria-selected", String(on));
    tab.tabIndex = on ? 0 : -1;
    $(`panel-${id.slice(4)}`).hidden = !on;
  }
  if (focus) $(tabId).focus();
  if (tabId === "tab-obs") startObsPolling();
  else stopObsPolling();
}

function initTabs() {
  const tabs = TAB_IDS.map((id) => $(id));
  tabs.forEach((tab, index) => {
    tab.onclick = () => selectTab(tab.id, false);
    tab.onkeydown = (ev) => {
      const step = { ArrowRight: 1, ArrowLeft: -1 }[ev.key];
      if (step) {
        ev.preventDefault();
        selectTab(TAB_IDS[(index + step + tabs.length) % tabs.length], true);
      } else if (ev.key === "Home") {
        ev.preventDefault();
        selectTab(TAB_IDS[0], true);
      } else if (ev.key === "End") {
        ev.preventDefault();
        selectTab(TAB_IDS[tabs.length - 1], true);
      }
    };
  });
  selectTab("tab-control", false);
}

// -- OBS session live info -----------------------------------------------------

function startObsPolling() {
  pollObsStatus();
  if (!state.obs.timer) state.obs.timer = setInterval(pollObsStatus, 1000);
}

function stopObsPolling() {
  if (state.obs.timer) {
    clearInterval(state.obs.timer);
    state.obs.timer = null;
  }
}

async function pollObsStatus() {
  const res = await fetchJson("/atp/status");
  renderObsStatus(res.ok ? res.data : null);
}

function sessionSig(session) {
  return `${session.host}:${session.port}:${Math.round(session.connected_at)}`;
}

function fmtRate(rate) {
  return rate == null ? "—" : `${rate.toFixed(1)} msg/s`;
}

function fmtUptime(connectedAt, now) {
  const secs = Math.max(0, Math.floor(now - connectedAt));
  const m = Math.floor(secs / 60);
  return `${m}:${String(secs % 60).padStart(2, "0")}`;
}

function prettyWire(text) {
  if (text == null) return "— none yet";
  try {
    return JSON.stringify(JSON.parse(text), null, 2);
  } catch {
    return text; // malformed or truncated raw line
  }
}

function obsChip(state) {
  const chip = document.createElement("span");
  chip.className = `ws-status ${state === "READY" ? "live" : "disconnected"}`;
  chip.textContent = state.toLowerCase();
  return chip;
}

function buildListenerRow(conn) {
  const row = document.createElement("div");
  row.className = "cut-row";
  const label = document.createElement("span");
  label.textContent = `${conn.host}:${conn.port}`;
  const chip = obsChip(conn.state);
  const peers = document.createElement("span");
  peers.className = "obs-peers";
  row.append(label, chip, peers);
  row.widgets = { chip, peers };
  return row;
}

function buildSessionCard(session) {
  const card = document.createElement("article");
  card.className = "equipment-card session-card";
  card.dataset.key = sessionSig(session);

  const heading = document.createElement("h3");
  heading.textContent = session.peer;
  card.appendChild(heading);

  const stateRow = document.createElement("div");
  stateRow.className = "obs-state-row";
  const chip = obsChip(session.state);
  const uptime = document.createElement("span");
  uptime.className = "stcs-raw";
  stateRow.append(chip, uptime);
  card.appendChild(stateRow);

  const stats = document.createElement("div");
  stats.className = "session-stats";
  const cells = {};
  for (const [name, label] of [
    ["rx", "Received"],
    ["tx", "Sent"],
    ["rxRate", "Receive rate"],
    ["txRate", "Send rate"],
    ["rxAt", "Last in"],
    ["txAt", "Last out"],
  ]) {
    const cell = document.createElement("div");
    const caption = document.createElement("span");
    caption.textContent = label;
    const value = document.createElement("b");
    value.textContent = "—";
    cell.append(caption, value);
    stats.appendChild(cell);
    cells[name] = value;
  }
  card.appendChild(stats);

  const blocks = {};
  for (const [name, label] of [
    ["in", "Latest received"],
    ["out", "Latest sent"],
  ]) {
    const caption = document.createElement("span");
    caption.className = "btm-mode-label";
    caption.textContent = label;
    const pre = document.createElement("pre");
    pre.className = "obs-json";
    card.append(caption, pre);
    blocks[name] = pre;
  }

  card.widgets = { chip, uptime, ...cells, inPre: blocks.in, outPre: blocks.out };
  return makeControlCardCollapsible(card);
}

function renderObsStatus(data) {
  const host = $("obs-listener-rows");
  if (!data) {
    if (host.dataset.signature !== "error") {
      host.dataset.signature = "error";
      const p = document.createElement("p");
      p.className = "equipment-empty";
      p.textContent = "OBS status unavailable (simulator unreachable)";
      host.replaceChildren(p);
    }
    return;
  }
  const conns = data.connections || [];
  const sig = conns.map((c) => `${c.host}:${c.port}:${c.state}`).join(",") || "none";
  if (host.dataset.signature !== sig) {
    host.dataset.signature = sig;
    if (!conns.length) {
      const p = document.createElement("p");
      p.className = "equipment-empty";
      p.textContent = "No OBS listeners configured";
      host.replaceChildren(p);
    } else {
      host.replaceChildren(...conns.map(buildListenerRow));
    }
  }
  for (const [index, conn] of conns.entries()) {
    const row = host.children[index];
    if (!row || !row.widgets) continue;
    row.widgets.chip.className = `ws-status ${conn.state === "READY" ? "live" : "disconnected"}`;
    row.widgets.chip.textContent = conn.state.toLowerCase();
    row.widgets.peers.textContent =
      `${conn.active_peers} peer${conn.active_peers === 1 ? "" : "s"}`;
  }

  const sessions = data.sessions || [];
  const live = new Set(sessions.map(sessionSig));
  for (const key of Object.keys(state.obs.samples)) {
    if (!live.has(key)) delete state.obs.samples[key];
  }
  $("obs-empty").hidden = sessions.length > 0;
  ensurePanels(
    $("obs-session-cards"),
    sessions.map(sessionSig).join(","),
    () => sessions.map(buildSessionCard)
  );
  const now = Date.now() / 1000;
  for (const card of $("obs-session-cards").children) {
    const session = sessions.find((s) => sessionSig(s) === card.dataset.key);
    if (!session || !card.widgets) continue;
    const w = card.widgets;
    w.chip.className = `ws-status ${session.state === "READY" ? "live" : "disconnected"}`;
    w.chip.textContent = session.state.toLowerCase();
    w.uptime.textContent = `up ${fmtUptime(session.connected_at, now)} · opened ${formatWallClock(session.connected_at)}`;
    w.rx.textContent = String(session.received_count);
    w.tx.textContent = String(session.sent_count);
    const prev = state.obs.samples[card.dataset.key];
    const dt = prev ? now - prev.t : 0;
    w.rxRate.textContent =
      prev && dt > 0 ? fmtRate((session.received_count - prev.rx) / dt) : "—";
    w.txRate.textContent =
      prev && dt > 0 ? fmtRate((session.sent_count - prev.tx) / dt) : "—";
    state.obs.samples[card.dataset.key] = {
      t: now,
      rx: session.received_count,
      tx: session.sent_count,
    };
    w.rxAt.textContent = session.last_inbound_at
      ? formatWallClock(session.last_inbound_at)
      : "—";
    w.txAt.textContent = session.last_outbound_at
      ? formatWallClock(session.last_outbound_at)
      : "—";
    const inText = prettyWire(session.last_inbound);
    const outText = prettyWire(session.last_outbound);
    if (w.inPre.textContent !== inText) w.inPre.textContent = inText;
    if (w.outPre.textContent !== outText) w.outPre.textContent = outText;
  }
}

// -- Controls ----------------------------------------------------------------

function timeModeBody() {
  const mode = $("mode").value;
  const mult = mode === "SCALED" ? parseFloat($("multiplier").value) : null;
  return { mode, time_multiplier: mult };
}

function bind() {
  initTabs();
  for (const card of document.querySelectorAll("#train-control-cards > .equipment-card")) {
    makeControlCardCollapsible(card);
  }

  $("btn-run").onclick = async () => {
    const ok = await postCommand("/simulation/time-mode", timeModeBody());
    if (ok) await postCommand("/simulation/start", {});
  };
  $("btn-pause").onclick = () => postCommand("/simulation/pause", {});
  $("btn-reset").onclick = async () => {
    const ok = await postCommand("/simulation/reset", {});
    if (ok) state.dirty = {};
  };
  $("btn-set-mode").onclick = () => postCommand("/simulation/time-mode", timeModeBody());
  $("btn-step").onclick = () =>
    postCommand("/simulation/step", { delta: parseFloat($("step-delta").value) });

  $("drive").oninput = (e) => {
    state.dirty.drive = true;
    $("drive-val").textContent = fmt(parseFloat(e.target.value), 2);
  };
  $("btn-apply-demand").onclick = async () => {
    const ok = await postCommand(`/trains/${state.selectedTrainId}/commands`, {
      drive_demand: parseFloat($("drive").value),
    });
    if (ok) delete state.dirty.drive;
  };
  $("btn-reset-demand").onclick = async () => {
    const ok = await postCommand(`/trains/${state.selectedTrainId}/commands`, {
      drive_demand: 0,
    });
    if (ok) {
      delete state.dirty.drive;
      $("drive").value = "0";
      setLiveText($("drive-val"), "0.00");
    }
  };
  $("btn-cut-link").onclick = () =>
    postCommand(`/trains/${state.selectedTrainId}/links/cut`, {
      source: $("cut-source").value,
      target: $("cut-target").value,
    });
  $("btn-restore-all-links").onclick = () =>
    postCommand(`/trains/${state.selectedTrainId}/links`, { cuts: [] }, "PUT");
}

async function sendBtmPayload(key, payload) {
  let data;
  try {
    data = hexToBase64(payload);
  } catch (error) {
    state.error = error.message;
    state.notice = null;
    renderMessage();
    return;
  }
  await setEquipment(key, { data });
}

async function sendBtmStructuredInput(key, value) {
  let telegram;
  try {
    telegram = JSON.parse(value);
    if (!telegram || Array.isArray(telegram) || typeof telegram !== "object") {
      throw new Error("Telegram must be a JSON object");
    }
  } catch (error) {
    state.error = `Invalid telegram JSON: ${error.message}`;
    state.notice = null;
    renderMessage();
    return;
  }
  await setEquipment(key, { telegram });
}

bind();
refresh();
connectWs();
