const state = {
  auth: null, sessionEpoch: 0, socket: null, results: [], connectionBusy: false, connectionError: "",
  streamRevision: 0, snapshotStreams: new WeakMap(),
  portsBusy: false, portsError: "", portEdited: false, recovery: { busy: false, error: "" },
  logBaseline: [], loginBusy: false, logoutPending: null,
  latest: null, snapshotClock: null,
  currentHold: null, currentPlotReceipts: null,
  settingsRequest: 0, packRequests: 0, configDraftKey: null, configEdited: new Set(), packChecks: {}, socConfirmedAt: null, operationPending: null,
  logKeys: [], logAnchor: null, logScrollTop: 0,
  heatmapHover: null,
  lastTempUpdatedAt: null, packTemperatureSample: null,
  tempFlashAt: new Map(),
  lastVcelUpdatedAt: null,
  voltageFlashAt: new Map(),
  activePage: "dashboard",
  dark: localStorage.getItem("le-bms-theme") !== "light",
  bnode: { enabled: false, epoch: 0, timer: null, inFlight: false, pendingRefresh: false,
    lastRefreshAt: 0, eventSignature: "", queue: Promise.resolve(), actionPending: null,
    actionBusy: false, refreshError: "", wsConnected: null, disconnecting: false },
  rtc: { busy: false, pending: null, message: "", error: "", lastErrorAt: null, connectionKey: null },
};

const tempScale = [
  { value: -50, color: [36, 111, 159] },
  { value: 0, color: [50, 156, 210] },
  { value: 18, color: [52, 199, 130] },
  { value: 35, color: [233, 185, 70] },
  { value: 50, color: [240, 91, 80] },
];

const units = {
  VPCK: "V",
  IPCK: "A",
  WPCK: "W",
  PSOC: "%",
  RCAP: "Ah",
  VCLV: "V",
  VCHV: "V",
  TCLT: "C",
  TCHT: "C",
  DCLA: "A",
  CCLA: "A",
};

const $ = (id) => document.getElementById(id);

function css(name) {
  return getComputedStyle(document.body).getPropertyValue(name).trim();
}

function formatValue(value, unit = "") {
  if (value === undefined || value === null || value === "") return "--";
  if (typeof value === "boolean") return value ? "SET" : "OK";
  if (typeof value === "number") {
    if (!Number.isFinite(value)) return "--";
    const digits = Math.abs(value) >= 100 ? 0 : 2;
    return `${value.toFixed(digits)}${unit ? ` ${unit}` : ""}`;
  }
  return `${value}${unit ? ` ${unit}` : ""}`;
}

function formatCellMv(value) {
  return Number.isInteger(value) && value > 0 ? (value / 1000).toFixed(3) : "--";
}

function formatTime(iso) {
  if (!iso) return "--";
  return new Date(iso).toLocaleTimeString();
}

// Backend timestamps share one clock. Advance it locally between snapshots without
// moving it backwards when a delayed response arrives or the same snapshot is redrawn.
function snapshotNow(snapshot = state.latest) {
  const integration = snapshot?.derived?.integration;
  if (!integration) return Date.now(); // Older snapshots have no integration clock.
  const observed = Date.parse(integration.observed_at);
  if (!Number.isFinite(observed)) return NaN;
  const tick = performance.now();
  const clock = state.snapshotClock;
  if (!clock || observed > clock.time + (tick - clock.tick)) {
    state.snapshotClock = {time: observed, tick};
    return observed;
  }
  return clock.time + (tick - clock.tick);
}

function receiptAge(snapshot, timestamp, now = snapshotNow(snapshot)) {
  const at = Date.parse(timestamp);
  const integration = snapshot?.derived?.integration;
  if (integration && !(at <= Date.parse(integration.observed_at))) return NaN;
  return now - at;
}

function ageText(iso) {
  if (!iso) return "--";
  const age = receiptAge(state.latest, iso);
  if (!(age >= 0)) return "--";
  const seconds = Math.floor(age / 1000);
  if (seconds < 1) return "live";
  if (seconds < 60) return `${seconds}s old`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m old`;
  return `${Math.floor(minutes / 60)}h old`;
}

function ageClass(iso) {
  if (!iso) return "stale";
  const seconds = receiptAge(state.latest, iso) / 1000;
  if (!(seconds >= 0)) return "stale";
  if (seconds < 2) return "fresh";
  if (seconds < 10) return "warm";
  return "stale";
}

function renderAgeChip(id, updatedAt) {
  const el = $(id);
  if (!el) return;
  el.textContent = ageText(updatedAt);
  el.className = `age-chip ${ageClass(updatedAt)}`;
}

async function api(path, options = {}, onOperation) {
  const epoch = state.sessionEpoch;
  const streamRevision = state.streamRevision;
  const response = await fetch(path, {
    ...options,
    body: options.method === "POST" ? options.body || "{}" : options.body,
    headers: { "Content-Type": "application/json", "X-CSRF-Token": state.auth?.csrf || "", ...options.headers },
  });
  if (epoch !== state.sessionEpoch) throw new Error("Session changed; request discarded.");
  if (!response.ok) {
    const body = await response.json().catch(() => ({ detail: response.statusText }));
    if (epoch !== state.sessionEpoch) throw new Error("Session changed; request discarded.");
    if (response.status === 401 && path !== "/api/login") clearAccount("Session expired. Log in again.");
    throw new Error(body.detail || response.statusText);
  }
  const data = await response.json();
  if (epoch !== state.sessionEpoch) throw new Error("Session changed; request discarded.");
  if (data?.connection) state.snapshotStreams.set(data, streamRevision);
  if (options.method === "POST" && data.operation) {
    let operation = data.operation;
    showOperation(operation);
    onOperation?.(operation);
    while (operation.status === "pending") {
      await new Promise(resolve => setTimeout(resolve, 200));
      if (epoch !== state.sessionEpoch) throw new Error("Session changed; waiting stopped.");
      operation = (await api(`/api/operations/${operation.id}`)).operation;
      if (epoch !== state.sessionEpoch) throw new Error("Session changed; waiting stopped.");
      showOperation(operation);
      onOperation?.(operation);
    }
    if (operation.status !== "confirmed") throw new Error(`${operation.status}: ${actionDescription(operation)}`);
    return { operation };
  }
  return data;
}

const readNames = {
  CA10: "capacity", PC10: "cell configuration", CAPA: "capacity", PSOC: "SoC", RCAP: "remaining capacity", PRMS: "protection limits",
  OPER: "operating permission", PCFG: "cell configuration", SDIR: "shunt direction",
  SOUR: "source status", C2DG: "CAN diagnostics", C2FL: "last CAN2 transmit failure", CDBG: "shunt diagnostics",
  RTCT: "controller time", RTCS: "clock status", BCAP: "capture status",
  BORD: "cell order", BDBG: "node diagnostics",
};

function actionDescription(operation) {
  if (operation.status !== "confirmed") return (operation.detail || operation.status || "Outcome unknown").replace(/;\s*/g, ". ");
  const [key, value] = operation.command.slice(4).split("=");
  if (operation.command.startsWith("GET+")) {
    const name = readNames[key] || limitFields[key.toLowerCase()]?.[0].toLowerCase() || "parameter " + key;
    return "Got " + name;
  }
  if (!operation.command.startsWith("SET+")) return "Command confirmed";
  switch (key) {
    case "PSOC": return "Set SoC";
    case "CAPA": return "Set capacity";
    case "HPRM":
    case "PRMS": return "Saved protection limits";
    case "PC10": case "PCFG": return "Saved cell configuration";
    case "SDIR": return "Set shunt direction";
    case "OPER": return value === "1" ? "Enabled operation" : "Disabled operation";
    case "RTCT": return "Set controller time";
    case "BCAP": return value === "1" ? "Started capture" : "Stopped capture";
    case "BCLR": return "Cleared cell order in RAM";
    default: return "Command confirmed";
  }
}

const actionClock = new Intl.DateTimeFormat(undefined, {hour: "2-digit", minute: "2-digit", second: "2-digit"});
const actionDate = new Intl.DateTimeFormat(undefined, {day: "2-digit", month: "short"});

function shortTimestamp(ms) {
  return Number.isFinite(ms) ? actionClock.format(ms) + ", " + actionDate.format(ms) : "";
}

function lastAction(operation, description) {
  const stamp = shortTimestamp(Number.isFinite(operation.created_at) ? operation.created_at * 1000 : NaN);
  return "Last action: " + description + (stamp ? " at " + stamp : "");
}

function operationUpdate(operation) {
  const subject = operation.command.split("=")[0];
  return lastAction(operation, subject + " · " + operation.status);
}

function showOperation(operation) {
  state.results = state.results.filter(item => item.id !== operation.id);
  state.results.unshift(operation);
  state.results = state.results.slice(0, 10);
  $("actionResults").replaceChildren();
  for (const item of state.results) {
    const row = document.createElement("li");
    row.textContent = `${item.command} · ${item.status} · ${actionDescription(item)}`;
    $("actionResults").appendChild(row);
  }
}

function operatorRole() {
  return ["operator", "admin", "superuser"].includes(state.auth?.role);
}

function canChangeCutoffs(snapshot = state.latest) {
  return state.auth?.authenticated && state.auth.role === "superuser" &&
    snapshot?.command_control?.capabilities?.includes("txn_hprm") && !!controllerFeatures(snapshot).protection;
}

function controllerFeatures(snapshot = state.latest) {
  return { capture: true, rtc: true, temperature_source: "b_nodes", current_source: "cumulative_nodes", ...(snapshot?.profile?.features || {}) };
}

function sourceStatus(snapshot, now = snapshotNow(snapshot)) {
  const at = snapshot.updated_at?.SOUR;
  const age = receiptAge(snapshot, at, now);
  return snapshot.connection?.connected === true && !snapshot.connection.disconnecting && snapshot.connection.verified === true && snapshot.command_control?.verified !== false && typeof at === "string" && age >= 0 && age <= 6000 &&
    (!snapshot.connection.last_connected_at || at >= snapshot.connection.last_connected_at) &&
    snapshot.telemetry?.SOUR && typeof snapshot.telemetry.SOUR === "object" ? snapshot.telemetry.SOUR : null;
}

function masterStatus(snapshot) {
  const operation = snapshot?.derived?.operation;
  const live = snapshot?.connection?.connected === true && snapshot.connection.verified === true &&
    !snapshot.connection.disconnecting && snapshot.command_control?.verified !== false;
  if (!live || !(snapshotNow(snapshot) < Date.parse(operation?.valid_until))) return "Unavailable";
  if (controllerFeatures(snapshot).can2_auto_recover) {
    if (operation.recovery_pending === true) return operation.permission === 0 ? "RECOVERING" : "Unavailable";
    if (operation.recovery_pending !== false) return "Unavailable";
  }
  return operation.permission === 1 ? "ENABLED" : operation.permission === 0 ? "DISABLED" : "Unavailable";
}

function recoveryBlocksSettings(snapshot, master = masterStatus(snapshot)) {
  return controllerFeatures(snapshot).can2_auto_recover && (master === "RECOVERING" || master === "Unavailable");
}

const masterHoldLabels = {
  boot: "Controller restart", manual: "Manual disable", configuration: "Configuration change",
  settings_fault: "Settings fault", geometry: "Pack geometry", voltage: "Voltage data",
  current: "Current data", temperature: "Temperature data", can1: "CAN1 fault",
  can2: "CAN2 transmit fault", can2_arbitration: "CAN2 arbitration", encoding: "CAN encoding fault",
};

function masterHoldLabel(snapshot, status) {
  if ((status !== "DISABLED" && status !== "RECOVERING") || !snapshot.command_control?.capabilities?.includes("operate_hold_reason")) return "";
  const cause = sourceStatus(snapshot)?.ohold;
  return Object.hasOwn(masterHoldLabels, cause) ? masterHoldLabels[cause] : "";
}

function renderProfile(snapshot) {
  const features = controllerFeatures(snapshot);
  const raw = features.current_source === "legacy_raw_host";
  const source = sourceStatus(snapshot);
  const fault = source?.settings_fault ?? snapshot.derived?.integration?.settings_fault;
  $("deviceModel").textContent = snapshot.connection?.verified === true ? snapshot.profile?.name || "Unavailable" : "Unavailable";
  $("currentTitle").textContent = "Shunt currents";
  $("currentStreamLabel").hidden = raw;
  const telemetry = snapshot.telemetry || {};
  const integration = snapshot.derived?.integration;
  const estimate = integration?.soc;
  const now = snapshotNow(snapshot);
  const available = snapshot.connection?.verified === true && integration?.connected_verified === true &&
    displayReceipt(snapshot, "PSOC", now, 6000) && Date.parse(integration.observed_at) <= now &&
    now < Date.parse(estimate?.valid_until) && Number.isFinite(estimate?.value_percent) &&
    estimate.value_percent >= 0 && estimate.value_percent <= 100;
  const percent = available ? estimate.value_percent : null;
  const trusted = available && estimate.trusted && estimate.quality === (raw ? "runtime_estimate" : "trusted_cumulative");
  let label = !available ? "Unavailable" : !trusted ? "Untrusted" : raw ? "Runtime estimate" : "Trusted";
  let color = !available ? "var(--muted)" : trusted && !raw ? "var(--good)" : "var(--warn)";
  if (features.source_status && (!source || source.settings_fault !== false)) {
    label = fault === true ? "Untrusted · settings fault" : "Unknown settings health";
    color = "var(--warn)";
  }
  $("svalChip").textContent = label;
  $("svalChip").style.color = color;
  $("PSOC_RING").textContent = formatValue(percent, "%");
  $("socRing").style.setProperty("--soc-fill", `${percent ?? 0}%`);
  const status = masterStatus(snapshot);
  const hold = masterHoldLabel(snapshot, status);
  const masterOff = hold ? "Master enable is off · " + hold : "Master enable is off";
  const limitStatus = fault === true ? "Settings fault" :
    !source ? "Controller status unavailable" : source.settings_fault !== false ? "Settings status unavailable" :
    features.operation ? (status === "RECOVERING" ? "Waiting for stable CAN communication" :
      status === "DISABLED" ? masterOff : status === "ENABLED" ? "" : "Master status unavailable") :
    !source.commissioned ? "Charge and discharge inhibited" : "";
  $("sourceStatus").hidden = !features.source_status || !limitStatus;
  $("sourceStatus").textContent = limitStatus;
  const operation = snapshot.derived?.operation;
  const live = snapshot.connection?.verified === true && snapshot.connection.connected && !snapshot.connection.disconnecting;
  const current = until => live && snapshotNow(snapshot) < Date.parse(until);
  for (const key of ["CCLA", "DCLA"]) {
    const at = Date.parse(snapshot.updated_at?.[key]);
    const elapsed = receiptAge(snapshot, snapshot.updated_at?.[key]);
    const value = telemetry[key];
    const recent = live && elapsed >= 0 && elapsed < 6000
      && (!snapshot.connection.last_connected_at || at >= Date.parse(snapshot.connection.last_connected_at));
    $(key).textContent = (!recent || !Number.isFinite(value) || value < 0)
      ? "Unavailable" : formatValue(value, units[key]);
  }
  $("operationSettings").hidden = !features.operation;
  renderMasterEnable(snapshot);
  $("canDiagnostics").hidden = !features.can2_diagnostics;
  const diag = current(operation?.can2_valid_until) ? operation.can2 : null;
  $("canRegisters").textContent = diag ? Object.entries(diag).map(([key, value]) => `${key}=${value}`).join(" · ") : "Unavailable";
  $("canTransmit").textContent = features.can2_diagnostics
    ? !diag ? "Unavailable" : !diag.init ? "Controller offline" : diag.batch ? "Batch transmitted" : "Batch unsuccessful"
    : !source ? "Unavailable" : source.can2 ? "Accepted by driver" : "Unavailable";
  $("shuntAddress").textContent = Number.isInteger(source?.shunt) ? `Shunt ${source.shunt + 1} (address ${source.shunt})` : "Unavailable";
  $("sourceDetails").hidden = snapshot.connection?.verified !== true;
  const shuntDebugAvailable = !snapshot.profile?.commands || snapshot.profile.commands.includes("GET+CDBG");
  $("shuntDiagnosticPanel").hidden = $("shuntDiagnostics").hidden = $("readShuntDiagnostics").hidden = !shuntDebugAvailable;
  $("firmwareVersion").textContent = snapshot.connection?.firmware || "Unavailable";
  $("deviceIdentity").textContent = snapshot.connection?.controller_uid || "Unavailable";
  $("currentSource").textContent = raw ? "Legacy shunt" : "Cumulative shunt";
  for (const row of document.querySelectorAll(".reported-source")) row.hidden = !features.source_status;
  for (const element of document.querySelectorAll('.node-summary, .bnode-panel, .order-panel')) element.hidden = !features.capture;
  for (const element of document.querySelectorAll('.rtc-panel')) element.hidden = !features.rtc;
  for (const element of document.querySelectorAll('.heatmap-panel, .measured-temperature')) element.hidden = features.temperature_source === "external";
  renderPackTemperature(snapshot, features);
  const configuredTemperature = features.victron_temperature_default_c;
  $("externalTemperature").hidden = features.temperature_source !== "external" || !Number.isFinite(configuredTemperature);
  $("victronTemperatureDefault").textContent = Number.isFinite(configuredTemperature) ? `${configuredTemperature} °C · Configured` : "";
  $("recoveryNote").textContent = "Review the current settings before allowing writes.";
}

function renderMasterEnable(snapshot) {
  const live = snapshot?.connection?.connected === true && snapshot.connection.verified === true &&
    !snapshot.connection.disconnecting && snapshot.command_control?.verified !== false;
  const operation = snapshot?.derived?.operation;
  const now = snapshotNow(snapshot);
  const master = masterStatus(snapshot);
  const recovering = master === "RECOVERING";
  const button = $("operationToggle");
  const enable = master === "DISABLED";
  const authorized = state.auth?.authenticated && operatorRole() &&
    live && state.bnode.enabled && controllerFeatures(snapshot).operation === true &&
    snapshot.command_control?.capabilities?.includes("txn_oper");
  const cancelRecovery = recovering && state.operationPending !== "Disabling…";
  const pendingLabel = cancelRecovery ? null : state.operationPending;
  const known = !pendingLabel && master !== "Unavailable";
  const status = $("operationPermission"), hint = $("operationHint");
  status.textContent = pendingLabel || master;
  const reason = $("operationHold");
  const source = snapshot && sourceStatus(snapshot);
  const blocker = master === "DISABLED" && snapshot.command_control?.capabilities?.includes("operate_readiness") &&
    source?.oready === false && ({geometry:"Pack configuration", settings_fault:"Settings fault", voltage:"Voltage data",
      current:"Current data", temperature:"Temperature data", can2:"CAN2 transmit", zero_batch:"Awaiting zero limits"})[source.oreason];
  reason.textContent = known ? (blocker ? "Enable blocked · " + blocker : masterHoldLabel(snapshot, master)) : "";
  reason.hidden = !reason.textContent;
  status.style.color = !known ? "var(--muted)" : recovering ? "var(--warn)" : enable ? "var(--bad)" : "var(--good)";
  hint.textContent = !known ? "" : recovering ? "Disable Operation cancels recovery." : enable ? "Edit settings below" : "To alter settings first disable here";
  hint.style.color = !known ? "var(--muted)" : enable ? "var(--good)" : "var(--bad)";
  button.textContent = pendingLabel || (enable ? "Enable Operation" : "Disable Operation");
  button.dataset.commandValue = enable ? "1" : "0";
  button.disabled = !authorized || (state.packRequests > 0 && !cancelRecovery) || (enable &&
    (snapshot.command_control.writes_paused || !(now < Date.parse(operation.enable_until))));
}

function submitMasterEnable() {
  const button = $("operationToggle");
  const displayed = button.dataset.commandValue;
  renderMasterEnable(state.latest);
  if (button.disabled || button.dataset.commandValue !== displayed) return;
  return sendPackCommand("SET+OPER=" + displayed, "GET+OPER");
}

function applyPermissions() {
  if (!state.auth) return;
  const operator = state.auth.authenticated && operatorRole();
  const connected = state.latest?.connection?.connected === true && state.bnode.enabled && state.latest?.command_control?.verified !== false;
  const features = controllerFeatures();
  const paused = state.latest?.command_control?.writes_paused === true;
  const settingsBlocked = paused || recoveryBlocksSettings(state.latest);
  const supportsWrite = key => state.latest?.command_control?.capabilities === undefined || state.latest.command_control.capabilities.includes(`txn_${key.toLowerCase()}`);
  const canAnchor = supportsWrite("PSOC");
  $("socForm").hidden = !canAnchor;
  for (const key of ["CAPA", "PSOC"]) for (const element of document.querySelectorAll(key === "CAPA" ? "#capacityForm input, #capacityForm button" : "#socForm input, #socForm button")) element.disabled = !operator || !connected || settingsBlocked || !supportsWrite(key) || (key === "CAPA" && state.packRequests > 0);
  for (const element of document.querySelectorAll("[data-command], #commandForm input, #commandForm button, #refreshCapture")) element.disabled = !operator || !connected || element.dataset?.command && state.latest?.profile?.commands && !state.latest.profile.commands.includes(element.dataset.command);
  for (const element of document.querySelectorAll("#connect, #manualPort, #portSelect")) element.disabled = !operator || state.connectionBusy || state.latest?.connection?.disconnecting === true;
  $("disconnect").disabled = !operator || state.connectionBusy;
  $("readRtc").disabled = !operator || !connected || !features.rtc || state.rtc.busy;
  $("setRtc").disabled = !operator || !connected || !features.rtc || settingsBlocked || state.rtc.busy || !supportsWrite("RTCT");
  const capture = state.latest?.derived?.b_node?.capture || {};
  const statusAge = receiptAge(state.latest, capture.status_at || state.latest?.updated_at?.BCAP);
  const statusAt = state.latest?.updated_at?.BCAP;
  const currentConnection = typeof statusAt === "string" && (!state.latest?.connection?.last_connected_at || statusAt >= state.latest.connection.last_connected_at);
  const freshIdle = currentConnection && capture.active === false && capture.live_count === 16 && statusAge >= 0 && statusAge <= 6000 && (!capture.error_at || new Date(capture.status_at).getTime() >= new Date(capture.error_at).getTime());
  for (const element of document.querySelectorAll('[data-action]')) {
    const write = ["start_capture", "stop_capture", "clear_order"].includes(element.dataset.action);
    element.disabled = !operator || !connected || !features.capture || state.bnode.actionBusy || write && settingsBlocked || element.dataset.action === "start_capture" && !freshIdle;
  }
  $("refreshCapture").disabled = !operator || !connected || !features.capture;
  for (const element of document.querySelectorAll('#geometryForm input, #geometryForm button')) element.disabled = !operator || !connected || settingsBlocked || state.packRequests || !features.pack_config;
  for (const element of document.querySelectorAll('#directionForm select, #directionForm button')) element.disabled = !operator || !connected || settingsBlocked || state.packRequests || !features.direction;
  $("applyGeometry").disabled = !operator || !connected || settingsBlocked || state.packRequests || !features.pack_config || !geometryValid();
  $("applyDirection").disabled = !operator || !connected || settingsBlocked || state.packRequests || !features.direction || !["0","1"].includes($("shuntDirection").value);
  renderMasterEnable(state.latest);
  $("refreshPorts").disabled = state.portsBusy;
  $("reconcile").disabled = !operator || !connected || state.recovery.busy;
  $("acknowledge").disabled = !operator || !connected || state.recovery.busy;
  const recovering = operator && paused;
  $("settingsWriteStatus").textContent = recovering ? "Writes paused. Review controller state in Debug." : "";
  for (const id of ["reconcile", "acknowledge", "recoveryNote"]) $(id).hidden = !recovering;
}

function clearAccount(message = "") {
  state.sessionEpoch += 1;
  state.auth = null;
  stopBNodePolling();
  const socket = state.socket;
  state.socket = null;
  if (socket) socket.close();
  state.latest = null;
  state.snapshotClock = null;
  state.packTemperatureSample = null;
  $("STAT").textContent = "Unavailable";
  $("STAT").dataset.state = "unavailable";
  $("socRing").dataset.flow = "unavailable";
  $("socRing").removeAttribute("data-trusted");
  $("socRing").removeAttribute("style");
  $("cellVoltageOverflow").textContent = "";
  $("cellVoltageOverflow").hidden = true;
  $("voltageChart").setAttribute("aria-label", "Cell voltages");
  state.currentHold = null;
  state.currentPlotReceipts = null;
  for (const id of [...geometryFields.map(([, input]) => input), "shuntDirection", "capacityInput"]) $(id).removeAttribute("data-unsent");
  for (const id of [...geometryFields.map(([key]) => "geometry-" + key), "capacityValue", "shuntDirectionStatus", "socValue"]) {
    const box = $(id);
    box.textContent = "";
    box.removeAttribute("data-stale");
    box.removeAttribute("data-match");
    box.removeAttribute("data-unsent");
  }
  state.packChecks = {}; state.socConfirmedAt = null;
  clearProtection();
  state.operationPending = null;
  state.packRequests = 0; state.configDraftKey = null; state.configEdited.clear();
  for (const id of ["cellCapacityInput", "parallelInput", "capacityInput", "shuntDirection", "socInput"]) $(id).value = "";
  state.logKeys = [];
  state.logAnchor = null;
  state.logScrollTop = 0;
  state.logBaseline = [];
  state.portEdited = false;
  $("manualPort").value = "";
  $("portSelect").value = "";
  state.portsBusy = false; state.portsError = "";
  state.recovery = { busy: false, error: "" };
  state.results = [];
  state.lastTempUpdatedAt = state.lastVcelUpdatedAt = null;
  state.heatmapHover = null;
  state.bnode.refreshError = "";
  state.rtc.busy = false;
  state.rtc.connectionKey = state.rtc.lastErrorAt = null;
  state.rtc.pending = null;
  state.rtc.message = state.rtc.error = "";
  state.connectionError = "";
  state.connectionBusy = false;
  state.tempFlashAt.clear(); state.voltageFlashAt.clear();
  $("dashboardApp").hidden = true;
  $("loginPanel").hidden = false;
  $("loginPassword").value = "";
  $("actionResults").replaceChildren();
  $("rawLog").replaceChildren();
  for (const id of ["currentChart", "limitChart"]) {
    $(id).replaceChildren();
    $(id).removeAttribute("aria-label");
    delete $(id).dataset.signature;
  }
  $("currentStream").value = "cumulative";
  $("bOrder").replaceChildren();
  $("heatTooltip").hidden = true;
  $("loginError").textContent = message;
  for (const id of ["settingsResult", "settingsWriteStatus", "currentControlError", "commandError", "captureMessage", "captureError", "writeStatus", "portStatus"]) $(id).textContent = "";
  $("commandInput").value = "";
  // Clear rendered private data, including canvas pixels, before another account logs in.
  for (const element of document.querySelectorAll('#dashboardApp strong, #dashboardApp em, #dashboardApp pre, #accountStatus, #currentDebug, #liveNodes')) element.textContent = "";
  for (const canvas of document.querySelectorAll('#dashboardApp canvas')) canvas.getContext('2d').clearRect(0, 0, canvas.width, canvas.height);
}

async function startAccount(account) {
  const epoch = ++state.sessionEpoch;
  state.auth = account;
  $("loginPanel").hidden = true;
  $("dashboardApp").hidden = false;
  $("accountStatus").textContent = `User: ${account.username}`;
  applyPermissions();
  // Bindings already exist: network failures must leave logout and retry usable.
  try {
    render(await api("/api/state"));
  } catch (error) {
    if (epoch !== state.sessionEpoch) return;
    state.connectionError = `State refresh failed: ${error.message}`;
    $("portStatus").textContent = state.connectionError;
  }
  if (epoch !== state.sessionEpoch) return;
  await refreshPorts();
  if (epoch === state.sessionEpoch) connectWebSocket();
}

function alignPortSelection() {
  const port = state.latest?.connection?.port;
  if (state.portEdited || !port || !state.latest?.connection?.connected) return;
  const select = $("portSelect");
  if (!Array.from(select.children).some(option => option.value === port)) {
    const option = document.createElement("option");
    option.value = port;
    option.textContent = [port, state.latest?.selected_usb?.serial_number].filter(Boolean).join(" · ");
    select.appendChild(option);
  }
  select.value = port;
}

async function refreshPorts() {
  if (state.portsBusy) return;
  const epoch = state.sessionEpoch;
  state.portsBusy = true;
  state.portsError = "";
  $("refreshPorts").disabled = true;
  try {
    const data = await api("/api/ports");
    if (epoch !== state.sessionEpoch) return;
    const instruments = (data.bench_usb?.devices || []).filter(device => device.status !== "unconfigured");
    $("benchUsb").hidden = !instruments.length;
    $("benchUsb").textContent = instruments.map(device => `${device.name} · ${device.status}`).join(" / ");
    const select = $("portSelect");
    const previous = select.value;
    select.innerHTML = "";
    const placeholder = document.createElement("option");
    placeholder.value = "";
    placeholder.textContent = data.ports.length ? "Select a serial port" : "No serial ports found";
    select.appendChild(placeholder);
    for (const port of data.ports) {
      const option = document.createElement("option");
      option.value = port.device;
      const candidate = port.vid === 0x303a && port.pid === 0x1001 && !!port.serial_number;
      const usbId = Number.isInteger(port.vid) && Number.isInteger(port.pid)
        ? [port.vid, port.pid].map(n => n.toString(16).toUpperCase().padStart(4, "0")).join(":") : null;
      const id = port.serial_number || usbId || (port.hwid && port.hwid !== "n/a" ? port.hwid : null);
      option.textContent = [port.device, id].filter(Boolean).join(" · ");
      if (port.vid !== undefined) option.disabled = !candidate;
      select.appendChild(option);
    }
    select.value = data.ports.some(port => port.device === previous) ? previous : "";
    alignPortSelection();
  } catch (error) {
    if (epoch === state.sessionEpoch) state.portsError = `Port scan failed: ${error.message}`;
  } finally {
    if (epoch === state.sessionEpoch) {
      state.portsBusy = false;
      if (state.latest) render(state.latest);
      else $("portStatus").textContent = [state.connectionError, state.portsError].filter(Boolean).join(" · ");
      $("refreshPorts").disabled = false;
      applyPermissions();
    }
  }
}

function render(snapshot) {
  const streamRevision = state.snapshotStreams.get(snapshot);
  if (streamRevision !== undefined && streamRevision < state.streamRevision) return;
  if (snapshot.raw_log?.length > SERIAL_LOG_LIMIT) snapshot.raw_log = snapshot.raw_log.slice(-SERIAL_LOG_LIMIT);
  state.latest = snapshot;
  snapshotNow(snapshot);
  renderProfile(snapshot);
  renderPackSettings(snapshot);
  renderProtection(snapshot);
  alignPortSelection();
  const telemetry = snapshot.telemetry || {};
  const connection = snapshot.connection || {};
  const derived = snapshot.derived || {};
  state.bnode.disconnecting = connection.disconnecting === true || state.connectionBusy && state.bnode.disconnecting;

  const badge = $("connectionBadge");
  const connected = connection.connected === true && connection.verified === true && !connection.disconnecting;
  badge.textContent = connected ? (connection.port ? "Connected: " + connection.port : "Connected") : "Not Connected";
  badge.className = "badge " + (connected ? "connected" : "offline");
  $("portStatus").textContent = connection.error
    ? `Port ${connection.port || "--"}: ${connection.error}`
    : connection.disconnecting ? "Disconnecting · waiting for serial I/O" : connection.connected ?
      `${connection.verified ? "Verified" : "Unverified"} · Port ${connection.port || "--"} at ${connection.baudrate || 115200} baud` : "Disconnected";
  if (snapshot.selected_usb) $("portStatus").textContent += ` · Selected USB ${snapshot.selected_usb.serial_number} · ${connection.verification || "unverified"}`;
  $("captureCapability").textContent = snapshot.command_control?.capabilities !== undefined ? "Clear removes the active map. Read the order to check the result." : "";
  for (const error of [state.connectionError, state.portsError]) if (error) $("portStatus").textContent += ` · ${error}`;
  $("lastLine").textContent = `Last line: ${formatTime(connection.last_line_at)}`;
  $("bootChip").textContent = formatBoot(telemetry.BOOT);
  // Current Central emits placeholder temperature extrema without a validity contract.
  for (const key of ["TCLT", "TCHT"]) $(key).textContent = "Unavailable";
  for (const key of ["TCLN", "TCHN"]) $(key).textContent = "--";
  syncBNodePolling(snapshot);
  renderBNode(derived.b_node || {}, snapshot);
  renderRtc(snapshot);
  renderCurrent(snapshot);
  $("currentDebug").textContent = telemetry.CDBG ? JSON.stringify(telemetry.CDBG, null, 2) : "No diagnostic data";
  renderCharts(snapshot);
  renderLog(snapshot.raw_log || []);
  $("writeStatus").textContent = state.recovery.error || (connection.connected && snapshot.command_control?.verified === false ? "Unverified controller · Read-only access" : state.auth?.role === "viewer" ? "Read-only access" : !connection.connected ? "Disconnected" : snapshot.command_control?.writes_paused ? "Writes paused. Review settings to resume." : "");
  applyPermissions();
}

function redrawPageCharts() {
  const snapshot = state.latest;
  if (!snapshot) return;
  if (state.activePage === "settings") renderProtection(snapshot);
  if (state.activePage === "dashboard" || state.activePage === "temperature") {
    renderCharts(snapshot);
    if (state.activePage === "dashboard") renderCurrent(snapshot);
  }
}

function setupPageNavigation() {
  window.addEventListener("resize", redrawPageCharts);
  const buttons = Array.from(document.querySelectorAll("[data-page-target]"));
  let entryAnimation;
  for (const [index, button] of buttons.entries()) {
    button.addEventListener("click", () => {
      const page = button.dataset.pageTarget;
      if (page === state.activePage) return;
      const previous = buttons.findIndex(tab => tab.dataset.pageTarget === state.activePage);
      const offset = index > previous ? 16 : -16;
      entryAnimation?.cancel();
      state.activePage = page;
      for (const navButton of buttons) {
        const selected = navButton.dataset.pageTarget === page;
        navButton.classList.toggle("active", selected);
        if (selected) navButton.setAttribute("aria-current", "page");
        else navButton.removeAttribute("aria-current");
      }
      for (const pageEl of document.querySelectorAll(".page")) {
        pageEl.classList.toggle("active", pageEl.id === `page-${page}`);
      }
      entryAnimation = $("page-" + page).animate([
        {opacity: .6, transform: `translateX(${offset}px)`},
        {opacity: 1, transform: "none"},
      ], {duration: 160, easing: "ease-out"});
      if (page === "debug" && state.latest) renderLog(state.latest.raw_log || [], true);
      redrawPageCharts();
    });
  }
}

function formatBoot(value) {
  if (!value) return "--";
  if (typeof value === "object") {
    return value.count === undefined ? "--" : `#${value.count}`;
  }
  return String(value);
}

function normalizeTemperatureSeries(values) {
  if (!Array.isArray(values) || ![256, 384].includes(values.length)) return [];
  // Backend values are already degrees C. Never infer units from a reading.
  return values.map((value) => Number.isFinite(value) ? value : null);
}

function renderPackTemperature(snapshot, features) {
  const connection = snapshot.connection;
  const verified = connection?.connected === true && connection.verified === true && !connection.disconnecting &&
    snapshot.command_control?.verified !== false;
  const configured = verified && features.temperature_source === "external" && Number.isFinite(features.victron_temperature_default_c);
  let text = "Unavailable";
  if (verified && features.temperature_source === "b_nodes" && features.protection === "v2") {
    const average = measuredPackTemperature(snapshot);
    if (average !== null) text = average.toFixed(1) + " °C";
  } else {
    state.packTemperatureSample = null;
    if (configured) text = features.victron_temperature_default_c + " °C";
  }
  $("packTemperature").textContent = text;
}

function measuredPackTemperature(snapshot) {
  const at = snapshot.updated_at || {}, values = snapshot.telemetry || {};
  const now = snapshotNow(snapshot);
  const current = (key, limit) => displayReceipt(snapshot, key, now, limit);
  // Central sends ICLK, optional thermal summaries, TLCK, then the slower TEMP
  // packet. TEMP alone can contain retained channels from disconnected nodes.
  const identity = JSON.stringify([snapshot.connection.controller_uid, snapshot.connection.last_connected_at,
    snapshot.command_control?.generation, snapshot.profile?.name]);
  if (!current("TEMP", 15000) || !current("TCLN", 3000) || !current("ICLK", 3000) ||
      !Number.isInteger(values.TCLN) || values.TCLN < 0 || values.TCLN >= 384 ||
      (at.TLCK >= at.ICLK && at.TCLN < at.ICLK)) {
    state.packTemperatureSample = null;
    return null;
  }
  const sample = state.packTemperatureSample;
  if (sample?.at === at.TEMP && sample.identity === identity) return sample.average;
  // Only the conditional summary in the same emission certifies a new array.
  if (!(at.ICLK <= at.TCLN && at.TCLN <= at.TLCK && at.TLCK <= at.TEMP)) return null;
  const temps = normalizeTemperatureSeries(values.TEMP);
  const stride = temps.length / 16;
  let total = 0, count = 0;
  for (let i = 0; i < temps.length; i++) {
    const celsius = temps[i];
    if (i % stride < 16 && Number.isFinite(celsius) && celsius >= -40 && celsius <= 125) {
      total += celsius;
      count++;
    }
  }
  const average = count ? total / count : null;
  state.packTemperatureSample = {identity, at:at.TEMP, average};
  return average;
}

const cellVoltageChart = {
  count: 16, min: 2.9, max: 3.7, tickCount: 8, unit: "V", decimals: 3,
  transform: mv => Number.isInteger(mv) ? mv / 1000 : null,
  xLabel: "Cell Number", yLabel: "Voltage", flashAt: state.voltageFlashAt,
};

function liveVoltageCells(snapshot) {
  const now = snapshotNow(snapshot);
  if (snapshot.connection?.verified !== true || !displayReceipt(snapshot, "VCEL", now)) return [];
  if (Object.hasOwn(snapshot.telemetry || {}, "VFRESH") && !displayReceipt(snapshot, "VFRESH", now)) return [];
  return snapshot.derived?.cells || [];
}

function renderVoltageChart(snapshot) {
  const cells = liveVoltageCells(snapshot);
  const updatedAt = snapshot.updated_at || {};
  const cellValues = cells.map((cell) => cell.stale ? null : cell.millivolts);
  markVoltageFreshness(updatedAt.VCEL, cellValues);
  renderAgeChip("voltageAge", updatedAt.VCEL);
  if (!cells.some(cell => !cell.stale && Number.isInteger(cell.millivolts) && cell.millivolts >= 500 && cell.millivolts <= 5000)) $("voltageAge").textContent = "No valid cells";

  const readings = Array.from({length: cellVoltageChart.count}, (_, i) => {
    const value = cellVoltageChart.transform(cellValues[i]);
    return `C${i+1}: ${value === null ? "Unavailable" : value.toFixed(3) + " V"}`;
  });
  const outside = readings.filter((_, i) => {
    const v = cellVoltageChart.transform(cellValues[i]);
    return v !== null && (v < cellVoltageChart.min || v > cellVoltageChart.max);
  });
  $("voltageChart").setAttribute("aria-label", "Cell voltages. " + readings.join(". "));
  $("cellVoltageOverflow").hidden = !outside.length;
  $("cellVoltageOverflow").textContent = outside.length ? "Outside scale · " + outside.join(" · ") : "";
  drawBarChart($("voltageChart"), cellValues, cellVoltageChart);

  renderCellExtremes(cells);
}

function renderCharts(snapshot) {
  renderVoltageChart(snapshot);
  const temps = normalizeTemperatureSeries(snapshot.telemetry?.TEMP || []);
  renderAgeChip("tempAge", snapshot.updated_at?.TEMP);
  markHeatmapFreshness(snapshot.updated_at?.TEMP, temps);
  drawHeatmap($("tempHeatmap"), temps, state.heatmapHover);
}

function renderCellExtremes(cells) {
  const valid = cells.filter(cell => cell.stale === false && Number.isInteger(cell.index) && cell.index >= 1 && cell.index <= 16 &&
    Number.isInteger(cell.millivolts) && cell.millivolts >= 500 && cell.millivolts <= 5000);
  const min = valid.reduce((best, cell) => !best || cell.millivolts < best.millivolts ? cell : best, null);
  const max = valid.reduce((best, cell) => !best || cell.millivolts > best.millivolts ? cell : best, null);
  for (const [cell, voltageId, numberId] of [[min, "VCLV", "VCLN"], [max, "VCHV", "VCHN"]]) {
    $(voltageId).textContent = cell ? (cell.millivolts / 1000).toFixed(3) + " V" : "Unavailable";
    $(numberId).textContent = cell ? "C" + cell.index : "--";
  }
  $("cellExtremes").textContent = min ? `Min C${min.index} ${min.millivolts} mV | Max C${max.index} ${max.millivolts} mV` : "No valid cell voltages";
}

function markVoltageFreshness(updatedAt, values) {
  if (!updatedAt || updatedAt === state.lastVcelUpdatedAt) return;
  state.lastVcelUpdatedAt = updatedAt;
  const now = performance.now();
  for (let index = 0; index < values.length; index += 1) {
    if (Number.isInteger(values[index]) && values[index] > 0) {
      state.voltageFlashAt.set(index, now);
    }
  }
  schedulePulseRedraw();
}

function markHeatmapFreshness(updatedAt, temps) {
  if (!updatedAt || updatedAt === state.lastTempUpdatedAt) return;
  state.lastTempUpdatedAt = updatedAt;
  const now = performance.now();
  const model = heatmapModel($("tempHeatmap"), temps);
  for (let stack = 0; stack < model.cols; stack += 1) {
    for (let sensor = 0; sensor < model.rows; sensor += 1) {
      const sourceIndex = heatmapTempIndex(stack, sensor, model.sourceStride);
      if (typeof temps[sourceIndex] === "number") {
        state.tempFlashAt.set(sourceIndex, now);
      }
    }
  }
  schedulePulseRedraw();
}

function schedulePulseRedraw() {
  if (state.pulseFrame) return;
  const tick = () => {
    state.pulseFrame = null;
    if (!state.latest) return;
    const telemetry = state.latest.telemetry || {};
    drawHeatmap($("tempHeatmap"), normalizeTemperatureSeries(telemetry.TEMP || []), state.heatmapHover);
    drawBarChart($("voltageChart"), liveVoltageCells(state.latest).map(cell => cell.stale ? null : cell.millivolts), cellVoltageChart);
    if (hasActivePulse()) {
      state.pulseFrame = requestAnimationFrame(tick);
    }
  };
  state.pulseFrame = requestAnimationFrame(tick);
}

function hasActivePulse() {
  const now = performance.now();
  for (const at of state.tempFlashAt.values()) {
    if (now - at < 700) return true;
  }
  for (const at of state.voltageFlashAt.values()) {
    if (now - at < 700) return true;
  }
  return false;
}

function drawBarChart(canvas, values, options) {
  resizeCanvasToDisplaySize(canvas);
  const ctx = canvas.getContext("2d");
  const fontFamily = css("--ui-font");
  const width = canvas.width;
  const height = canvas.height;
  const pad = { left: 62, right: 14, top: 26, bottom: 50 };
  const plotW = width - pad.left - pad.right;
  const plotH = height - pad.top - pad.bottom;
  const min = options.min;
  const max = options.max;
  const showEvery = Math.max(1, Math.ceil(options.count * 24 / plotW));
  const valueLabelEvery = Math.max(1, Math.ceil(options.count * 41 / plotW));

  ctx.clearRect(0, 0, width, height);
  ctx.fillStyle = css("--panel");
  ctx.fillRect(0, 0, width, height);

  ctx.strokeStyle = css("--chart-grid");
  ctx.fillStyle = css("--muted");
  ctx.lineWidth = 1;
  ctx.font = `13px ${fontFamily}`;
  ctx.textAlign = "right";
  ctx.textBaseline = "middle";

  for (let i = 0; i <= options.tickCount; i += 1) {
    const value = min + ((max - min) * i) / options.tickCount;
    const y = pad.top + plotH - ((value - min) / (max - min)) * plotH;
    ctx.beginPath();
    ctx.moveTo(pad.left, y);
    ctx.lineTo(width - pad.right, y);
    ctx.stroke();
    ctx.fillText(value.toFixed(Math.abs(max - min) > 20 ? 0 : 1), pad.left - 8, y);
  }


  const barGap = Math.max(4, plotW / options.count * 0.38);
  const barW = Math.max(10, plotW / options.count - barGap);
  ctx.textAlign = "center";
  ctx.textBaseline = "top";

  for (let i = 0; i < options.count; i += 1) {
    const value = options.transform(values[i]);
    const x = pad.left + i * (plotW / options.count) + (plotW / options.count - barW) / 2;
    const labelY = pad.top + plotH + 12;
    if (i % showEvery === 0) {
      ctx.fillStyle = css("--muted");
      ctx.fillText(String(i + (options.firstIndex ?? 1)), x + barW / 2, labelY);
    }

    if (!Number.isFinite(value)) continue;
    const clamped = Math.max(min, Math.min(max, value));
    const y = pad.top + plotH - ((clamped - min) / (max - min)) * plotH;
    const baseY = pad.top + plotH;
    const held = options.held?.[i] === true;
    ctx.fillStyle = css(held ? "--muted" : "--chart-fill");
    ctx.fillRect(x, Math.min(y, baseY), barW, Math.max(2, Math.abs(baseY - y)));
    const pulse = pulseStrength(options.flashAt?.get(i));
    if (pulse > 0) {
      ctx.fillStyle = `rgba(255, 255, 255, ${0.42 * pulse})`;
      ctx.fillRect(x - 2, Math.min(y, baseY) - 2, barW + 4, Math.max(5, Math.abs(baseY - y) + 4));
    }
    ctx.fillStyle = css(held ? "--muted" : "--chart-blue");
    ctx.font = `12px ${fontFamily}`;
    if (value < min || value > max) {
      const tip = value < min ? baseY + 4 : y - 4;
      const stem = value < min ? tip - 7 : tip + 7;
      ctx.fillStyle = css("--bad");
      ctx.beginPath();
      ctx.moveTo(x + barW/2, tip);
      ctx.lineTo(x + barW/2 - 4, stem);
      ctx.lineTo(x + barW/2 + 4, stem);
      ctx.closePath();
      ctx.fill();
    }
    if (i % valueLabelEvery === 0) ctx.fillText(value.toFixed(options.decimals), x + barW / 2, Math.min(y, baseY) - 18);
    if (held) ctx.fillText("held", x + barW / 2, Math.min(y, baseY) - 32);
  }

  ctx.save();
  ctx.translate(6, pad.top + plotH / 2);
  ctx.rotate(-Math.PI / 2);
  ctx.fillStyle = css("--muted");
  ctx.textAlign = "center";
  ctx.fillText(`${options.yLabel} (${options.unit})`, 0, 0);
  ctx.restore();

  ctx.fillStyle = css("--muted");
  ctx.textAlign = "center";
  ctx.fillText(options.xLabel, pad.left + plotW / 2, height - 18);
}

function heatmapModel(canvas, temps) {
  const cols = 16;
  const rows = 16;
  const pad = { left: 48, right: 12, top: 20, bottom: 34 };
  const sourceStride = temps.length === cols * 24 ? 24 : temps.length === cols * rows ? rows : null;
  const plotW = canvas.width - pad.left - pad.right;
  const plotH = canvas.height - pad.top - pad.bottom;
  return {
    cols,
    rows,
    pad,
    sourceStride,
    plotW,
    plotH,
    cellW: plotW / cols,
    cellH: plotH / rows,
  };
}

function drawHeatmap(canvas, temps, hover = null) {
  resizeCanvasToDisplaySize(canvas);
  const ctx = canvas.getContext("2d");
  const fontFamily = css("--ui-font");
  const width = canvas.width;
  const height = canvas.height;
  const { cols, rows, pad, sourceStride, plotW, plotH, cellW, cellH } = heatmapModel(canvas, temps);

  ctx.clearRect(0, 0, width, height);
  ctx.fillStyle = css("--panel");
  ctx.fillRect(0, 0, width, height);

  for (let stack = 0; stack < cols; stack += 1) {
    for (let sensor = 0; sensor < rows; sensor += 1) {
      const sourceIndex = heatmapTempIndex(stack, rows - sensor - 1, sourceStride);
      const value = typeof temps[sourceIndex] === "number" ? temps[sourceIndex] : null;
      const reading = tempReadingState(value);
      ctx.fillStyle = reading.color;
      ctx.fillRect(pad.left + stack * cellW, pad.top + sensor * cellH, cellW + 0.5, cellH + 0.5);
      const pulse = pulseStrength(state.tempFlashAt.get(sourceIndex));
      if (pulse > 0) {
        ctx.fillStyle = `rgba(255, 255, 255, ${0.32 * pulse})`;
        ctx.fillRect(pad.left + stack * cellW, pad.top + sensor * cellH, cellW + 0.5, cellH + 0.5);
      }
      ctx.strokeStyle = state.dark ? "rgba(255,255,255,0.045)" : "rgba(19,32,45,0.08)";
      ctx.lineWidth = 1;
      ctx.strokeRect(pad.left + stack * cellW, pad.top + sensor * cellH, cellW, cellH);

      if (cellW > 44 && cellH > 21) {
        ctx.fillStyle = reading.textColor;
        ctx.font = `700 11px ${fontFamily}`;
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(reading.label, pad.left + stack * cellW + cellW / 2, pad.top + sensor * cellH + cellH / 2);
      }
    }
  }

  ctx.strokeStyle = css("--chart-grid");
  ctx.fillStyle = css("--muted");
  ctx.font = `12px ${fontFamily}`;
  ctx.textAlign = "right";
  ctx.textBaseline = "middle";
  for (let row = 0; row < rows; row += 1) {
    const sensor = rows - row;
    const y = pad.top + row * cellH + cellH / 2;
    ctx.fillText(String(sensor), pad.left - 8, y);
  }
  ctx.textAlign = "center";
  ctx.textBaseline = "top";
  for (let col = 0; col < cols; col += 1) {
    ctx.fillText(String(col + 1), pad.left + col * cellW + cellW / 2, pad.top + plotH + 10);
  }

  ctx.save();
  ctx.translate(6, pad.top + plotH / 2);
  ctx.rotate(-Math.PI / 2);
  ctx.textAlign = "center";
  ctx.fillText("Sensor", 0, 0);
  ctx.restore();
  ctx.fillText("Cell Stack", pad.left + plotW / 2, height - 16);

  if (hover) {
    drawHeatmapHover(ctx, hover, { pad, cellW, cellH, plotW, rows }, temps, fontFamily);
  }
}

function resizeCanvasToDisplaySize(canvas) {
  const rect = canvas.getBoundingClientRect();
  const width = Math.max(1, Math.round(rect.width));
  const height = Math.max(1, Math.round(rect.height));
  if (canvas.width !== width || canvas.height !== height) {
    canvas.width = width;
    canvas.height = height;
  }
}

function heatmapTempIndex(stack, sensor, sourceStride) {
  return sourceStride === null ? -1 : stack * sourceStride + sensor;
}

function heatmapPointFromEvent(canvas, event, temps) {
  const rect = canvas.getBoundingClientRect();
  const scaleX = canvas.width / rect.width;
  const scaleY = canvas.height / rect.height;
  const x = (event.clientX - rect.left) * scaleX;
  const y = (event.clientY - rect.top) * scaleY;
  const model = heatmapModel(canvas, temps);

  if (
    x < model.pad.left ||
    x >= model.pad.left + model.plotW ||
    y < model.pad.top ||
    y >= model.pad.top + model.plotH
  ) {
    return null;
  }

  const stack = Math.floor((x - model.pad.left) / model.cellW);
  const row = Math.floor((y - model.pad.top) / model.cellH);
  const sensor = model.rows - row - 1;
  const sourceIndex = heatmapTempIndex(stack, sensor, model.sourceStride);
  const value = typeof temps[sourceIndex] === "number" ? temps[sourceIndex] : null;

  return {
    stack,
    sensor,
    row,
    sourceIndex,
    value,
    x: model.pad.left + stack * model.cellW,
    y: model.pad.top + row * model.cellH,
    cellW: model.cellW,
    cellH: model.cellH,
    sourceStride: model.sourceStride,
  };
}

function drawHeatmapHover(ctx, hover, model, temps, fontFamily) {
  const x = hover.x;
  const y = hover.y;
  ctx.save();
  ctx.lineWidth = 3;
  ctx.strokeStyle = "#ffffff";
  ctx.strokeRect(x + 1.5, y + 1.5, hover.cellW - 3, hover.cellH - 3);
  ctx.restore();

  const insetW = 192;
  const insetH = 92;
  const insetX = x + hover.cellW + insetW + 18 > model.pad.left + model.plotW
    ? x - insetW - 18
    : x + hover.cellW + 18;
  const insetY = Math.max(model.pad.top + 10, Math.min(y - 38, model.pad.top + model.rows * model.cellH - insetH - 10));

  ctx.save();
  ctx.fillStyle = state.dark ? "rgba(15, 20, 27, 0.96)" : "rgba(255, 255, 255, 0.96)";
  ctx.strokeStyle = css("--accent");
  ctx.lineWidth = 1.5;
  ctx.fillRect(insetX, insetY, insetW, insetH);
  ctx.strokeRect(insetX, insetY, insetW, insetH);

  const reading = tempReadingState(hover.value);
  ctx.fillStyle = reading.color;
  ctx.fillRect(insetX + 14, insetY + 16, 62, 62);
  ctx.strokeStyle = "rgba(255,255,255,0.45)";
  ctx.strokeRect(insetX + 14, insetY + 16, 62, 62);

  ctx.fillStyle = reading.textColor;
  ctx.font = `700 14px ${fontFamily}`;
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.fillText(reading.label, insetX + 45, insetY + 47);

  ctx.textAlign = "left";
  ctx.textBaseline = "alphabetic";
  ctx.fillStyle = css("--text");
  ctx.font = `700 14px ${fontFamily}`;
  ctx.fillText(`Stack ${hover.stack + 1}`, insetX + 90, insetY + 32);
  ctx.fillStyle = css("--muted");
  ctx.font = `12px ${fontFamily}`;
  ctx.fillText(`Sensor ${hover.sensor + 1}`, insetX + 90, insetY + 54);
  ctx.restore();
}

function pulseStrength(startedAt) {
  if (!startedAt) return 0;
  const age = performance.now() - startedAt;
  if (age >= 700) return 0;
  return 1 - age / 700;
}

function tempReadingState(value) {
  if (value === null || value === undefined || Number.isNaN(value)) {
    return { label: "--", color: state.dark ? "#111820" : "#e7edf3", textColor: css("--muted") };
  }
  if (value === 0) {
    return { label: "0", color: state.dark ? "#1a2430" : "#dfe8ef", textColor: css("--muted") };
  }
  const color = tempScaleColor(value);
  return { label: value.toFixed(1), color, textColor: luminance(color) > 0.48 ? "#061015" : "#edf7ff" };
}

function tempColor(value) {
  const reading = tempReadingState(value);
  return typeof reading === "string" ? reading : reading.color;
}

function tempScaleColor(value) {
  const clamped = Math.max(tempScale[0].value, Math.min(tempScale[tempScale.length - 1].value, value));
  for (let i = 0; i < tempScale.length - 1; i += 1) {
    const low = tempScale[i];
    const high = tempScale[i + 1];
    if (clamped >= low.value && clamped <= high.value) {
      const t = (clamped - low.value) / (high.value - low.value);
      return rgbToCss([
        lerp(low.color[0], high.color[0], t),
        lerp(low.color[1], high.color[1], t),
        lerp(low.color[2], high.color[2], t),
      ]);
    }
  }
  return rgbToCss(tempScale[tempScale.length - 1].color);
}

function lerp(start, end, t) {
  return Math.round(start + (end - start) * t);
}

function rgbToCss(rgb) {
  return `rgb(${rgb[0]}, ${rgb[1]}, ${rgb[2]})`;
}

function luminance(color) {
  const values = color.match(/\d+/g)?.slice(0, 3).map(Number) || [0, 0, 0];
  return (0.2126 * values[0] + 0.7152 * values[1] + 0.0722 * values[2]) / 255;
}

function setupHeatmapInteraction() {
  const canvas = $("tempHeatmap");
  const tooltip = $("heatTooltip");

  canvas.addEventListener("mousemove", (event) => {
    const temps = normalizeTemperatureSeries(state.latest?.telemetry?.TEMP || []);
    const hover = heatmapPointFromEvent(canvas, event, temps);
    state.heatmapHover = hover;
    drawHeatmap(canvas, temps, hover);

    if (!hover) {
      tooltip.hidden = true;
      return;
    }
    tooltip.hidden = true;
  });

  canvas.addEventListener("mouseleave", () => {
    state.heatmapHover = null;
    tooltip.hidden = true;
    drawHeatmap(canvas, normalizeTemperatureSeries(state.latest?.telemetry?.TEMP || []));
  });
}

function tempStatus(value) {
  if (value === null) return "Missing";
  if (value === 0) return "Zero";
  if (value <= -49) return "Floor";
  if (value < 0) return "Cold";
  if (value < 35) return "Nominal";
  if (value < 45) return "Warm";
  return "Hot";
}

function renderBNode(bnode, snapshot = state.latest || {}) {
  const capture = bnode.capture || {};
  const debug = bnode.debug || {};
  const order = bnode.order || [];

  const connected = state.bnode.enabled && controllerFeatures(snapshot).capture;
  const currentConnection = (key) => {
    const at = snapshot.updated_at?.[key];
    return connected && typeof at === "string" &&
      (!snapshot.connection?.last_connected_at || at >= snapshot.connection.last_connected_at);
  };
  const needsStatus = capture.error_at && (!capture.status_at || new Date(capture.error_at).getTime() > new Date(capture.status_at).getTime());
  const statusKnown = currentConnection("BCAP") && typeof capture.active === "boolean" && !needsStatus;
  $("captureStatus").textContent = !connected ? "Disconnected" : !statusKnown ? "Awaiting status" : capture.active ? "Capturing" : "Stopped";
  $("captureStatus").className = `pill ${statusKnown && capture.active ? "good" : ""}`;
  $("capturedCount").textContent = capture.captured_count ?? "--";
  $("liveCount").textContent = capture.live_count ?? (debug.live ? debug.live.length : "--");
  $("tempFrames").textContent = debug.temp ?? "--";
  $("voltFrames").textContent = debug.volt ?? "--";
  $("liveNodes").textContent = Array.isArray(debug.live) && debug.live.length ? debug.live.join(", ") : "--";
  $("captureError").textContent = [(currentConnection("BCAP") && capture.error), state.bnode.refreshError].filter(Boolean).join(" · ");
  $("captureUpdate").textContent = currentConnection("BCAP") ? `Controller status: ${ageText(snapshot.updated_at.BCAP)}` : "Waiting for controller status.";
  if (!connected) $("captureMessage").textContent = "";
  const liveAt = capture.status_at || snapshot.updated_at?.BCAP;
  const liveAge = receiptAge(snapshot, liveAt);
  const allLive = statusKnown && liveAge >= 0 && liveAge <= 6000 && capture.live_count === 16;
  for (const button of document.querySelectorAll("[data-action]")) {
    button.disabled = !connected || state.bnode.actionBusy ||
      button.dataset.action === "start_capture" && (!allLive || capture.active === true);
  }
  $("refreshCapture").disabled = !connected;

  const container = $("bOrder");
  container.innerHTML = "";
  for (let index = 0; index < 16; index += 1) {
    const value = order[index];
    const div = document.createElement("div");
    div.className = "order-slot";
    div.innerHTML = `<span>Slot ${index + 1}</span><strong>${value === null || value === undefined ? "-" : value}</strong>`;
    container.appendChild(div);
  }
  applyPermissions();
}

const SERIAL_LOG_LIMIT = 100;
function logKey(row) {
  // Sequence distinguishes identical wire messages with the same receipt timestamp.
  if (Number.isSafeInteger(row.seq)) return row.at + "/" + row.seq;
  return JSON.stringify([row.at, row.direction, row.level, row.line]);
}

function tailOverlap(previous, incoming) {
  for (let count = Math.min(previous.length, incoming.length); count > 0; count--) {
    const offset = previous.length - count;
    if (incoming[0] === previous[offset] && incoming.slice(0, count).every((key, i) => key === previous[offset + i])) return count;
  }
  return 0;
}

// While paused the DOM keeps its bounded snapshot. Anchor a visible row so
// wrapped lines above it can change height when the pane is resized.
function rememberLogPosition() {
  const box = $("rawLog");
  if (state.activePage !== "debug" || !box.clientHeight || box.scrollTop === state.logScrollTop) return;
  state.logScrollTop = box.scrollTop;
  state.logAnchor = null;
  if (box.scrollHeight - box.clientHeight - box.scrollTop <= 2) return;
  for (const row of box.children) {
    if (row.offsetTop + row.offsetHeight > box.scrollTop) {
      state.logAnchor = {row, offset: box.scrollTop - row.offsetTop};
      break;
    }
  }
}

function restoreLogPosition() {
  const box = $("rawLog");
  if (state.activePage !== "debug" || !box.clientHeight) return;
  const anchor = state.logAnchor;
  if (!anchor) {
    box.scrollTop = box.scrollHeight;
  } else {
    box.scrollTop = anchor.row.offsetTop + Math.min(anchor.offset, anchor.row.offsetHeight - 1);
  }
  state.logScrollTop = box.scrollTop;
}

function jumpToLatest() {
  state.logAnchor = null;
  renderLog(state.latest?.raw_log || [], true);
}

function renderLog(log, reopening = false) {
  if (state.activePage !== "debug") return;
  if (!reopening && !state.logAnchor) rememberLogPosition();
  if (state.logAnchor) {
    if (reopening) restoreLogPosition();
    return;
  }
  const latest = log.slice(-SERIAL_LOG_LIMIT);
  const keys = latest.map(logKey);
  const cleared = tailOverlap(state.logBaseline, keys);
  const visible = keys.slice(cleared);
  const kept = tailOverlap(state.logKeys, visible);
  if (kept === visible.length && kept === state.logKeys.length) {
    if (reopening) restoreLogPosition();
    return;
  }
  const container = $("rawLog");
  for (let i = kept; i < state.logKeys.length; i++) container.removeChild(container.firstElementChild);
  for (const row of latest.slice(cleared + kept)) {
    const div = document.createElement("div");
    const direction = row.direction || "rx";
    const level = row.level === "error" ? "error" : direction;
    div.className = "log-row";
    div.innerHTML = `<span>${formatTime(row.at)}</span><span class="${level}">${direction.toUpperCase()}</span><span>${escapeHtml(row.line)}</span>`;
    container.appendChild(div);
  }
  state.logKeys = visible;
  restoreLogPosition();
}

function escapeHtml(text) {
  return String(text).replace(/[&<>"']/g, (char) => {
    return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#039;" }[char];
  });
}

function clearLogView() {
  state.logBaseline = (state.latest?.raw_log || []).slice(-SERIAL_LOG_LIMIT).map(logKey);
  jumpToLatest();
}

function selectedPort() {
  return $("manualPort").value.trim() || $("portSelect").value;
}

function connectWebSocket() {
  if (!state.auth?.authenticated) return;
  const epoch = state.sessionEpoch;
  const protocol = window.location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${protocol}://${window.location.host}/ws`);
  state.socket = ws;
  ws.onopen = () => { if (epoch !== state.sessionEpoch || ws !== state.socket) return; state.bnode.wsConnected = true; if (state.latest) syncBNodePolling(state.latest); };
  ws.onmessage = (event) => {
    if (epoch !== state.sessionEpoch || ws !== state.socket) return;
    receiveSnapshot(JSON.parse(event.data));
  };
  ws.onclose = async (event) => {
    if (epoch !== state.sessionEpoch || ws !== state.socket) return;
    state.bnode.wsConnected = false;
    stopBNodePolling();
    if (state.latest) renderBNode(state.latest.derived?.b_node || {}, state.latest);
    if (state.latest) renderRtc(state.latest);
    clearAccount(event.code === 4401 || event.code === 4403 ? "Session expired or access changed. Log in again." : "Live connection lost. Log in again to resume.");
  };
}

function receiveSnapshot(snapshot) {
  state.streamRevision += 1;
  render(snapshot);
}

function applyTheme() {
  document.body.classList.toggle("light", !state.dark);
  $("appThemeColor").content = state.dark ? "#0d1117" : "#f5f7fa";
  $("themeToggle").checked = state.dark;
  localStorage.setItem("le-bms-theme", state.dark ? "dark" : "light");
  if (state.latest) render(state.latest);
}

function refreshAgeChips() {
  const updatedAt = state.latest?.updated_at || {};
  if (state.latest) renderVoltageChart(state.latest);
  renderAgeChip("tempAge", updatedAt.TEMP);
  if (state.latest) { renderProfile(state.latest); renderCurrent(state.latest); renderPackSettings(state.latest); renderProtection(state.latest); }
  if (state.latest) renderBNode(state.latest.derived?.b_node || {}, state.latest);
  if (state.latest) renderRtc(state.latest);
  applyPermissions();
}

function utcTime(epoch) {
  return Number.isInteger(epoch) && epoch > 0 && epoch <= 4102444799 ?
    new Date(epoch * 1000).toISOString().replace(".000Z", " UTC").replace("T", " ") : "Unavailable";
}

function rtcStatusView(snapshot, now = snapshotNow(snapshot)) {
  const recent = (key) => {
    const at = snapshot.updated_at?.[key];
    const age = receiptAge(snapshot, at, now);
    return state.bnode.enabled && snapshot.connection?.connected === true && typeof at === "string" &&
      (!snapshot.connection.last_connected_at || new Date(at).getTime() >= new Date(snapshot.connection.last_connected_at).getTime()) &&
      Number.isFinite(age) && age >= 0 && age <= 6000;
  };
  const status = snapshot.telemetry?.RTCS;
  const fieldsValid = status && typeof status === "object" &&
    ["present", "valid", "lost"].every(key => typeof status[key] === "boolean") &&
    ["saved", "age", "maxage"].every(key => Number.isSafeInteger(status[key])) &&
    status.saved >= 0 && status.saved <= 4294967295 && status.age >= -1 && status.maxage > 0 &&
    ["reason", "restore"].every(key => typeof status[key] === "string" && /^[A-Za-z0-9_-]{1,64}$/.test(status[key]));
  const error = snapshot.derived?.rtc?.error;
  const available = recent("RTCT") && recent("RTCS") && fieldsValid && !error && Number.isInteger(snapshot.telemetry.RTCT);
  const clockValid = available && status.present && status.valid && !status.lost &&
    snapshot.telemetry.RTCT >= 1577836800 && snapshot.telemetry.RTCT <= 4102444799;
  return { available, clockValid, status, epoch: snapshot.telemetry?.RTCT };
}

function renderRtc(snapshot) {
  const control = state.rtc;
  const connectionKey = snapshot.connection?.last_connected_at || snapshot.connection?.port || "";
  if (connectionKey !== control.connectionKey) {
    control.connectionKey = connectionKey;
    control.pending = null;
    control.error = "";
    control.lastErrorAt = null;
    control.message = "";
  }
  if (!state.bnode.enabled) {
    control.pending = null;
    control.message = "";
  }
  const controllerError = snapshot.derived?.rtc;
  if (state.bnode.enabled && controllerError?.error && controllerError.error_at !== control.lastErrorAt &&
      (!snapshot.connection?.last_connected_at || new Date(controllerError.error_at).getTime() >= new Date(snapshot.connection.last_connected_at).getTime())) {
    control.error = controllerError.error;
    control.lastErrorAt = controllerError.error_at;
    control.pending = null;
    control.message = "RTC request was not confirmed. Review the controller error.";
  }
  const view = rtcStatusView(snapshot);
  $("rtcTime").textContent = view.clockValid ? utcTime(view.epoch) : "Unavailable";
  $("rtcStatus").textContent = !view.available ? "Unavailable" : !view.status.present ? "Missing RTC" :
    view.status.lost ? "Lost clock / invalid" : !view.clockValid ? `Invalid clock (${view.status.reason})` : `Valid (${view.status.reason})`;
  $("rtcSaved").textContent = view.available ? utcTime(view.status.saved) : "Unavailable";
  $("rtcSavedAge").textContent = view.available && view.status.age >= 0 ? `${view.status.age} s` : "Unavailable";
  $("rtcMaxAge").textContent = view.available ? `${view.status.maxage} s (${(view.status.maxage / 3600).toFixed(1)} hours)` : "Unavailable";
  $("rtcRestore").textContent = view.available ? view.status.restore.replaceAll("_", " ") : "Unavailable";
  $("rtcReceipt").textContent = view.available ? `RTC telemetry received ${ageText(snapshot.updated_at.RTCS)}.` : "RTC telemetry unavailable: disconnected, stale, or malformed.";
  const fault = view.available && !view.clockValid ? `RTC unavailable: ${view.status.reason}.` : "";
  $("rtcMessage").textContent = control.message;
  $("rtcError").textContent = [control.error, fault].filter(Boolean).join(" · ");
  $("readRtc").disabled = !state.bnode.enabled || control.busy;
  $("setRtc").disabled = !state.bnode.enabled || control.busy;
  applyPermissions();
}

async function requestRtc(kind) {
  const control = state.rtc;
  const sessionEpoch = state.sessionEpoch;
  if (!state.bnode.enabled || control.busy) return;
  const epoch = Math.floor(Date.now() / 1000);
  if (kind === "set" && (epoch < 1577836800 || epoch > 4102444799)) {
    control.error = "Computer clock is outside the supported UTC range (2020–2099).";
    renderRtc(state.latest || {});
    return;
  }
  control.busy = true;
  control.error = "";
  const connectionEpoch = state.bnode.epoch;
  control.pending = { kind, epoch, at: Date.now(), previous: { ...(state.latest?.updated_at || {}) } };
  control.message = kind === "set" ? "RTC setting requested; waiting for broker outcome." : "Reading RTC status; waiting for controller response.";
  if (state.latest) renderRtc(state.latest);
  try {
    const commands = kind === "set" ? [`SET+RTCT=${epoch}`, "GET+RTCS"] : ["GET+RTCT", "GET+RTCS"];
    for (const command of commands) {
      const result = await enqueueBNodeRequest("/api/command", { command }, connectionEpoch);
      if (sessionEpoch !== state.sessionEpoch || connectionEpoch !== state.bnode.epoch) return;
      if (result === null) break;
      if (result?.operation) {
        control.pending = null;
        control.message = lastAction(result.operation, actionDescription(result.operation));
      }
    }
    if (state.latest?.command_control) control.pending = null;
  } catch (error) {
    if (sessionEpoch === state.sessionEpoch && connectionEpoch === state.bnode.epoch) {
      control.error = error.message;
      control.pending = null;
      control.message = "RTC outcome was not confirmed. Review the action result and read current state.";
    }
  } finally {
    if (sessionEpoch === state.sessionEpoch && connectionEpoch === state.bnode.epoch) {
      control.busy = false;
      if (state.latest) renderRtc(state.latest);
    }
  }
}

function stopBNodePolling() {
  const capture = state.bnode;
  capture.enabled = false;
  capture.epoch += 1;
  clearTimeout(capture.timer);
  capture.timer = null;
  capture.pendingRefresh = false;
  capture.actionPending = null;
  capture.actionBusy = capture.inFlight = false;
  capture.queue = Promise.resolve();
  state.rtc.busy = false;
}

function syncBNodePolling(snapshot) {
  const capture = state.bnode;
  const connected = snapshot.connection?.connected === true && capture.wsConnected !== false && !capture.disconnecting;
  const bcap = snapshot.derived?.b_node?.capture || {};
  const signature = `${bcap.event_at || ""}/${bcap.error_at || ""}/${snapshot.updated_at?.BCLR || ""}`;
  if (!connected) {
    if (capture.enabled) stopBNodePolling();
    return;
  }
  if (!capture.enabled) {
    capture.enabled = true;
    capture.epoch += 1;
    capture.eventSignature = signature;
    if (!snapshot.command_control?.server_polling) requestBNodeRefresh();
  } else if (signature !== capture.eventSignature) {
    capture.eventSignature = signature;
    if (!snapshot.command_control?.server_polling) requestBNodeRefresh();
  }
}

function commandBody(command) {
  return /^\s*SET\+/i.test(command) ? {command, controller_context: state.latest?.command_control?.controller_context} : {command};
}

function enqueueBNodeRequest(path, body, epoch = state.bnode.epoch) {
  const sessionEpoch = state.sessionEpoch;
  if (body.command) body = commandBody(body.command);
  else if (["start_capture", "stop_capture", "clear_order"].includes(body.action))
    body = {...body, controller_context: state.latest?.command_control?.controller_context};
  const run = state.bnode.queue.catch(() => {}).then(() => {
    if (sessionEpoch !== state.sessionEpoch || !state.bnode.enabled || epoch !== state.bnode.epoch) return null;
    return api(path, { method: "POST", body: JSON.stringify(body) });
  });
  state.bnode.queue = run.catch(() => {});
  return run;
}

function requestBNodeRefresh(delay = 0) {
  const capture = state.bnode;
  if (!capture.enabled || !controllerFeatures().capture || state.latest?.command_control?.verified === false) return;
  if (state.auth && !operatorRole()) return;
  if (capture.inFlight) { capture.pendingRefresh = true; return; }
  clearTimeout(capture.timer);
  capture.timer = setTimeout(refreshBNodeStatus, Math.max(delay, 1000 - (Date.now() - capture.lastRefreshAt)));
}

async function refreshBNodeStatus() {
  const capture = state.bnode;
  capture.timer = null;
  if (!capture.enabled || capture.inFlight) return;
  const epoch = capture.epoch;
  capture.inFlight = true;
  capture.pendingRefresh = false;
  capture.lastRefreshAt = Date.now();
  try {
    for (const command of ["GET+BCAP", "GET+BDBG", "GET+BORD"]) {
      const result = await enqueueBNodeRequest("/api/command", { command }, epoch);
      if (result === null) break;
    }
    if (epoch === capture.epoch) capture.refreshError = "";
  } catch (error) {
    if (epoch === capture.epoch) capture.refreshError = `Status refresh failed: ${error.message}`;
  } finally {
    if (epoch !== capture.epoch) return;
    capture.inFlight = false;
    if (capture.enabled && !state.latest?.command_control?.server_polling) requestBNodeRefresh(capture.pendingRefresh ? 0 : 3000);
    if (state.latest && epoch === capture.epoch) renderBNode(state.latest.derived?.b_node || {}, state.latest);
  }
}

async function sendBNodeAction(action) {
  const capture = state.bnode;
  if (!capture.enabled || capture.actionBusy) return;
  capture.actionBusy = true;
  const epoch = capture.epoch;
  if (["start_capture", "stop_capture", "clear_order"].includes(action)) {
    capture.actionPending = { action, at: new Date().toISOString(),
      previousEventAt: state.latest?.derived?.b_node?.capture?.event_at,
      previousClearAt: state.latest?.updated_at?.BCLR };
    $("captureMessage").textContent = "Waiting for broker outcome.";
  }
  if (state.latest) renderBNode(state.latest.derived?.b_node || {}, state.latest);
  try {
    const result = await enqueueBNodeRequest("/api/b-node", { action }, epoch);
    if (epoch !== capture.epoch) return;
    if (result?.operation) {
      capture.actionPending = null;
      $("captureMessage").textContent = lastAction(result.operation, actionDescription(result.operation));
    }
    if (!state.latest?.command_control?.server_polling) requestBNodeRefresh();
  } catch (error) {
    if (epoch === capture.epoch) {
      capture.actionPending = null;
      capture.refreshError = error.message;
      $("captureMessage").textContent = "Outcome was not confirmed. Review the action result and refresh controller status.";
    }
  } finally {
    if (epoch !== capture.epoch) return;
    capture.actionBusy = false;
    if (state.latest) renderBNode(state.latest.derived?.b_node || {}, state.latest);
  }
}

// Browser display grace only. Device validity flags and backend deadlines remain authoritative.
function displayReceipt(snapshot, key, now, maxAge = 3000) {
  const at = Date.parse(snapshot.updated_at?.[key]);
  const age = receiptAge(snapshot, snapshot.updated_at?.[key], now);
  const started = snapshot.connection?.last_connected_at;
  return snapshot.connection?.connected === true && !snapshot.connection.disconnecting &&
    !state.bnode.disconnecting && snapshot.command_control?.verified !== false &&
    age >= 0 && age <= maxAge && (!started || at >= Date.parse(started));
}

function currentReadings(snapshot, now = snapshotNow(snapshot)) {
  const recent = key => displayReceipt(snapshot, key, now);
  const flag = (key, index) => !Object.hasOwn(snapshot.telemetry || {}, key) || snapshot.telemetry[key]?.[index] === true;
  const shunts = Array.isArray(snapshot.derived?.shunts) ? snapshot.derived.shunts : [];
  const source = sourceStatus(snapshot, now);
  const settingsOk = snapshot.telemetry?.ICLK !== true && (source ? source.settings_fault === false : !controllerFeatures(snapshot).source_status && snapshot.derived?.integration?.settings_fault !== true);
  if (controllerFeatures(snapshot).current_source === "legacy_raw_host") {
    return Array.from({ length: 8 }, (_, index) => ({address:index,
      raw: settingsOk && source?.cfresh === true && source.shunt === index && recent("CFRESH") && recent("ISHN") && flag("CFRESH",index) && shunts[index]?.raw_fresh === true && Number.isFinite(shunts[index]?.raw_amps) ? shunts[index].raw_amps : null}));
  }
  const cumulativeRecent = settingsOk && recent("CFRESH") && recent("ISHN");
  const instantRecent = settingsOk && recent("IFRESH") && recent("IINS");
  return Array.from({ length: 8 }, (_, index) => {
    const shunt = shunts[index] || {};
    return {
      address: index,
      cumulative: cumulativeRecent && (source?.shunt !== index || source.cfresh === true) && flag("CFRESH",index) && shunt.cumulative_fresh === true && Number.isFinite(shunt.cumulative_amps) ? shunt.cumulative_amps : null,
      instant: instantRecent && flag("IFRESH",index) && shunt.instant_fresh === true && Number.isFinite(shunt.instant_amps) ? shunt.instant_amps : null,
    };
  });
}

function heldCurrentAge(at) {
  const age = receiptAge(state.latest, at);
  if (!Number.isFinite(age) || age < 0) return "age unknown";
  return age < 1000 ? "<1s old" : ageText(at);
}

function displayedCurrent(snapshot, now = snapshotNow(snapshot)) {
  const live = currentReadings(snapshot, now);
  const connection = snapshot.connection || {};
  if (connection.connected !== true || connection.disconnecting === true || state.bnode.disconnecting || connection.verified === false || snapshot.command_control?.verified === false) {
    state.currentHold = null;
    return live.map(reading => ({ ...reading, raw: null, cumulative: null, instant: null }));
  }
  const key = JSON.stringify([state.sessionEpoch, connection.port, connection.last_connected_at,
    snapshot.command_control?.generation, snapshot.command_control?.verified, snapshot.command_control?.measurement_revision, snapshot.profile?.name, controllerFeatures(snapshot).current_source]);
  if (state.currentHold?.key !== key) state.currentHold = { key, channels: Array.from({ length: 8 }, () => ({})) };
  return live.map(reading => {
    const display = { ...reading };
    const saved = state.currentHold.channels[reading.address];
    const streams = controllerFeatures(snapshot).current_source === "legacy_raw_host" ? [["raw", "ISHN"]] : [["cumulative", "ISHN"], ["instant", "IINS"]];
    for (const [stream, field] of streams) {
      const value = reading[stream];
      if (value !== null) saved[stream] = { value, at: snapshot.updated_at[field] };
      display[`${stream}Held`] = value === null && !!saved[stream];
      display[`${stream}At`] = saved[stream]?.at;
      if (display[`${stream}Held`]) display[stream] = saved[stream].value;
    }
    return display;
  });
}

function svgPart(parent, name, attributes, label) {
  const element = document.createElementNS("http://www.w3.org/2000/svg", name);
  for (const [key, value] of Object.entries(attributes)) element.setAttribute(key, value);
  if (label !== undefined) element.textContent = label;
  parent.appendChild(element);
  return element;
}

function renderShuntPlot(readings, stream) {
  const svg = $("currentChart");
  const rows = readings.map(row => {
    const value = row[stream];
    const held = row[stream + "Held"];
    const status = !Number.isFinite(value) ? "Unavailable" :
      value.toFixed(3) + " A · " + (held ? "held · " + heldCurrentAge(row[stream + "At"]) : "live");
    return {value, held, status, at:row[stream + "At"]};
  });
  const width = svg.clientWidth || 480;
  const key = JSON.stringify([state.currentHold?.key, stream]);
  const extent = controllerFeatures().soc_ramp ? 400 : 300;
  const previous = state.currentPlotReceipts;
  const stamps = rows.map(r => r.at);
  const receipt = state.latest?.updated_at?.[stream === "instant" ? "IINS" : "ISHN"];
  const signature = JSON.stringify([width, key, receipt, extent, rows]);
  if (svg.dataset.signature === signature) return;
  svg.dataset.signature = signature;
  svg.replaceChildren();
  state.currentPlotReceipts = {key, receipt};
  const newSample = previous?.key === key && receipt && (!previous.receipt || receipt > previous.receipt);
  const name = stream === "raw" ? "Shunt current" : stream === "instant" ? "Instantaneous current" : "Cumulative current";
  svg.setAttribute("aria-label", name + ". " + rows.map((r, i) => "Shunt " + (i + 1) + ", " + r.status).join(". ") + ".");
  svg.setAttribute("viewBox", `0 0 ${width} 260`);
  const zero = 119, half = 84, left = 38, right = width - 8;
  const text = (value,x,y,anchor="middle") => svgPart(svg,"text",{x,y,"text-anchor":anchor,"font-size":12},value);
  text("Current (A)",4,16,"start");
  for (const tick of [-1, -.5, 0, .5, 1]) {
    const y = zero - tick * half;
    svgPart(svg, "line", {x1:left, x2:right, y1:y, y2:y, class:"grid-line"});
    text(String(Number((tick*extent).toFixed(3))),left-5,y+4,"end");
  }
  rows.forEach(({value, held}, i) => {
    const x = left + (right-left)*(i+.5)/rows.length;
    text(String(i+1), x, 236);
    if (!Number.isFinite(value)) {
      text("n/a",x,zero+4);
      return;
    }
    const y = zero - Math.max(-extent, Math.min(extent, value)) / extent * half;
    const bar = svgPart(svg, "rect", {x:x-8, y:Math.min(zero,y), width:16, height:Math.abs(y-zero),
      class:held ? "held-mark" : "live-mark"});
    const tip = svgPart(svg, "line", {x1:x-8, x2:x+8, y1:y, y2:y, class:held ? "held-tip" : "live-tip"});
    if (Math.abs(value) > extent) {
      const offset = value > 0 ? 5 : -5;
      svgPart(svg, "path", {d:`M${x-4},${y+offset} L${x},${y} L${x+4},${y+offset}`, fill:"none",
        class:held ? "held-tip" : "live-tip"});
    }
    const label = text(String(Number(value.toFixed(3))),x,value < 0 ? y+16 : y-7);
    if (!held && stamps[i] === receipt && newSample && !globalThis.matchMedia?.("(prefers-reduced-motion: reduce)").matches) {
      const pulse = {duration: 550, easing: "ease-out"};
      bar.animate?.([{fill:"var(--chart-blue)"}, {fill:"var(--chart-fill)"}], pulse);
      tip.animate?.([{stroke:"var(--text)"}, {stroke:"var(--chart-fill)"}], pulse);
    }
    const slot = (right-left)/rows.length;
    if (label.textContent.length * 7 > slot-2) {
      label.setAttribute("textLength", slot-2);
      label.setAttribute("lengthAdjust", "spacingAndGlyphs");
    }
    if (held) text("held",x,value < 0 ? y-7 : y+16);
  });
  text("Shunt", (left+right)/2, 254);

}

function renderCurrent(snapshot) {
  const now = snapshotNow(snapshot);
  const readings = displayedCurrent(snapshot, now);
  const features = controllerFeatures(snapshot);
  const raw = features.current_source === "legacy_raw_host";
  const primary = raw ? "raw" : "cumulative";
  const stream = !raw && $("currentStream").value === "instant" ? "instant" : primary;
  const source = sourceStatus(snapshot, now);
  const selected = source ? readings[source.shunt] : null;
  const live = row => row && Number.isFinite(row[primary]) && !row[primary + "Held"];
  const telemetry = snapshot.telemetry || {};
  const recent = (key, ms) => displayReceipt(snapshot, key, now, ms);
  const packLive = snapshot.connection?.verified === true && snapshot.derived?.integration?.connected_verified === true &&
    recent("IPCK") && Number.isFinite(telemetry.IPCK) && Math.abs(telemetry.IPCK) <= 21474836.48 && recent("ICLK", 6000) && telemetry.ICLK === false &&
    (features.source_status ? source?.cfresh === true && live(selected) : readings.some(live));
  // STAT and IPCK arrive on separate lines. Only show a direction when both agree.
  const expected = telemetry.IPCK > 0 ? "Charging" : telemetry.IPCK < 0 ? "Discharging" : "Idle";
  const status = packLive && recent("STAT") && telemetry.STAT === expected ? expected : "Unavailable";
  $("socRing").dataset.flow = status.toLowerCase();
  const badge = $("STAT");
  if (badge.textContent !== status) {
    badge.textContent = status;
    badge.dataset.state = status.toLowerCase();
  }
  $("IPCK").textContent = packLive ? formatValue(telemetry.IPCK, "A") : "Unavailable";
  const cells = snapshot.derived?.cells;
  const voltageLive = snapshot.connection?.verified === true && recent("VPCK") && recent("VCEL") && recent("VFRESH") &&
    Number.isFinite(telemetry.VPCK) && (!features.source_status || source?.vfresh === true) &&
    cells?.length === (snapshot.profile?.cell_count || 16) && cells.every(cell => cell.stale === false && Number.isInteger(cell.millivolts)) &&
    Math.round(telemetry.VPCK * 100) === Math.round(cells.reduce((sum, cell) => sum + cell.millivolts, 0) / 10);
  $("VPCK").textContent = voltageLive ? formatValue(telemetry.VPCK, "V") : "Unavailable";
  const watts = voltageLive && packLive ? Math.trunc(Math.round(telemetry.VPCK * 100) * Math.round(telemetry.IPCK * 100) / 10000) : null;
  $("WPCK").textContent = watts !== null ? formatValue(watts, "W") : "Unavailable";
  for (const key of ["VLCK", "ICLK", "TLCK"]) {
    const health = key === "VLCK" ? voltageLive : key === "ICLK" ? packLive :
      recent("TCLN") && snapshot.updated_at.TCLN >= snapshot.updated_at.ICLK;
    const known = (telemetry[key] === true || health) && snapshot.connection?.verified === true && recent(key, 6000) && typeof telemetry[key] === "boolean" &&
      (key !== "TLCK" || features.temperature_source !== "external");
    $(key).textContent = known ? formatValue(telemetry[key]) : "Unavailable";
    $(key).style.color = !known ? "var(--muted)" : telemetry[key] ? "var(--bad)" : "var(--good)";
  }
  const held = readings.filter(row => row[stream + "Held"]);
  if (held.length) {
    const oldest = held.map(row => row[stream + "At"]).sort()[0];
    $("currentAge").textContent = "Held · " + heldCurrentAge(oldest);
    $("currentAge").className = "age-chip stale";
  } else if (readings.some(row => Number.isFinite(row[stream]))) {
    renderAgeChip("currentAge", snapshot.updated_at?.[stream === "instant" ? "IINS" : "ISHN"]);
    $("currentAge").className = "age-chip fresh";
  } else {
    $("currentAge").textContent = "Unavailable";
    $("currentAge").className = "age-chip stale";
  }
  renderShuntPlot(readings, stream);
}

const limitFields = {
  clcv: ["Low hard cutoff", "V"], slcv: ["Low cell threshold", "V"],
  shcv: ["High cell threshold", "V"], chcv: ["High hard cutoff", "V"],
  cnam: ["Normal charge current", "A"], csam: ["Taper charge current", "A"],
  dnam: ["Normal discharge current", "A"], dsam: ["Taper discharge current", "A"],
  dstl: ["Lower discharge temperature", "°C"], dsth: ["Upper discharge temperature", "°C"],
  cstl: ["Lower charge temperature", "°C"], csth: ["Upper charge temperature", "°C"],
  ramp: ["Taper mode", ""], dsoc: ["Discharge taper starts", "%"], csoc: ["Charge taper starts", "%"],
};

const rampKeys = ["ramp", "dsoc", "csoc"];

function protectionKeys(profile, hard = false, extended = false) {
  return Object.keys(limitFields).filter(key => (extended || !rampKeys.includes(key)) && (hard || !hardCutoffs.includes(key)) && (profile === "v2" || limitFields[key][1] !== "°C"));
}

const hardCutoffs = ["clcv", "chcv"];

function displayLimit(key, value) {
  if (key === "dsoc" || key === "csoc") return (value/100).toFixed(2);
  return (hardCutoffs.includes(key) || limitFields[key][1] === "V") ? (value / 1000).toFixed(3) : String(value);
}

function syncProtectionDialog(open) {
  const dialog = $("protectionReview");
  if (open) {
    dialog.hidden = false;
    if (!dialog.open) {
      dialog.showModal();
      $("closeProtection").focus();
    }
  } else {
    if (dialog.open) {
      dialog.close();
      const target = $("reviewProtection").disabled ? $("readProtection") : $("reviewProtection");
      target.focus();
    }
    dialog.hidden = true;
  }
}

function dismissProtectionReview() {
  state.protection.review = null;
  $("saveProtection").disabled = true;
  syncProtectionDialog(false);
}

function clearProtection() {
  state.protection = {identity: null, edited: new Set(), review: null, busy: false, message: "", editVersion: 0, unresolved: new Set()};
  for (const key of Object.keys(limitFields)) {
    const input = $("limit" + key.toUpperCase());
    input.value = "";
    input.disabled = true;
    input.removeAttribute("aria-invalid");
    input.removeAttribute("data-unsent");
    const note = $("device" + key.toUpperCase());
    note.textContent = "";
    note.removeAttribute("data-stale");
    note.removeAttribute("data-match");
    note.removeAttribute("data-unsent");
  }
  $("protectionReceipt").textContent = $("protectionResult").textContent = "";
  for (const id of ["chargeZone","dischargeZone","normalZone","cutoffValues","limitChartStatus"]) $(id).textContent = "";
  $("curveZones").hidden = true;
  $("protectionPanel").hidden = true;
  $("protectionChanges").replaceChildren();
  syncProtectionDialog(false);
  $("protectionBlock").textContent = "";
  $("protectionStatus").textContent = "";
}

function protectionDraft(actual) {
  const keys = protectionKeys(actual.profile, canChangeCutoffs(), actual.ramp != null);
  const values = {clcv:actual.clcv, chcv:actual.chcv};
  for (const key of keys) {
    const text = $("limit" + key.toUpperCase()).value;
    const volts = limitFields[key][1] === "V";
    if (key === "csoc" || key === "dsoc") {
      if (!/^\d+(\.\d{1,2})?$/.test(text)) return {invalid:[key], error:"Enter SoC to at most two decimal places."};
      values[key] = Math.round(Number(text)*100);
      continue;
    }
    if (!(volts ? /^\d+(\.\d{1,3})?$/ : /^-?\d+$/).test(text))
      return {invalid: [key], error: volts ? "Enter cell voltages to at most three decimal places." : "Enter whole amperes and degrees."};
    values[key] = volts ? Math.round(Number(text) * 1000) : Number(text);
  }
  const v = values;
  if (actual.ramp != null && (![0,1].includes(v.ramp) || !(0 < v.dsoc && v.dsoc < v.csoc && v.csoc < 10000)))
    return {invalid:["dsoc","csoc"], error:"Discharge SoC must be below charge SoC, both strictly between 0 and 100%."};
  if (!(2500 <= v.clcv && v.clcv < v.slcv && v.slcv < v.shcv && v.shcv < v.chcv && v.chcv <= 3650))
    return {invalid: ["clcv","slcv","shcv","chcv"], error: "Use increasing cell thresholds within 2.500–3.650 V."};
  if (Math.ceil(v.clcv * 16 / 100) > Math.floor(v.chcv * 16 / 100))
    return {invalid:["clcv","chcv"], error:"Widen the cutoff range to include a pack voltage in 0.1 V steps."};
  for (const [normal, taper, max] of [["cnam","csam","cmax"], ["dnam","dsam","dmax"]]) {
    if (!(0 <= v[taper] && v[taper] < v[normal] && v[normal] <= actual[max]))
      return {invalid: [normal, taper], error: "Each taper limit must be below its normal limit and within the controller’s current range."};
  }
  if (actual.profile === "v2") {
    for (const [lo, hi, min, max] of [["dstl","dsth","dctl","dcth"], ["cstl","csth","cctl","ccth"]]) {
      if (!(actual[min] < v[lo] && v[lo] < v[hi] && v[hi] < actual[max]))
        return {invalid: [lo, hi], error: "Temperature thresholds must increase between the fixed cutoffs."};
    }
  }
  const changes = keys.filter(key => values[key] !== actual[key]);
  const hard = changes.some(key => hardCutoffs.includes(key)) || (actual.fault === 1 && canChangeCutoffs());
  return {changes, values, command: hard ? "SET+HPRM=" : "SET+PRMS=",
    payload: [actual.profile, actual.rev, ...protectionKeys(actual.profile, hard, actual.ramp != null).map(key => values[key])].join(":")};
}

// Positive integer division matches Central's millivolt/whole-amp voltage policy.
function voltageLimitsAt(mv, p) {
  return {
    charge: mv <= p.shcv ? p.cnam : mv >= p.chcv ? 0 :
      Math.trunc(p.csam * (p.chcv - mv) / (p.chcv - p.shcv)),
    discharge: mv <= p.clcv ? 0 : mv >= p.slcv ? p.dnam :
      Math.trunc(p.dsam * (mv - p.clcv) / (p.slcv - p.clcv)),
  };
}

const limitHandles = {
  cnam: {label: "Normal charge current", normal: true, other: "csam", max: "cmax"},
  dnam: {label: "Normal discharge current", normal: true, other: "dsam", max: "dmax"},
  csam: {label: "Charge taper", voltage: "shcv", other: "cnam"},
  dsam: {label: "Discharge taper", voltage: "slcv", other: "dnam"},
};

const limitAxes = {minMv:2900, maxMv:3700, maxAmps:300, left:38, right:12, top:44, bottom:40};

function socLimitsAt(bp, p) {
  return {
    discharge: Math.floor(p.dnam * Math.min(bp, p.dsoc) / p.dsoc),
    charge: Math.floor(p.cnam * Math.min(10000-bp, 10000-p.csoc) / (10000-p.csoc)),
  };
}

function handleSpec(key, p) {
  if (p.ramp === 1) {
    const charge = key === "cnam";
    return {...limitHandles[key], voltage:charge ? "csoc" : "dsoc"};
  }
  return limitHandles[key];
}

function graphDraft() {
  const snapshot = state.latest, actual = snapshot?.telemetry?.PRMS, editor = state.protection;
  if (!actual || !editor || editor.busy || editor.review || recoveryBlocksSettings(snapshot) || !state.auth?.authenticated ||
      !operatorRole() || !snapshot.connection?.verified ||
      !snapshot.connection.connected || snapshot.connection.disconnecting ||
      controllerFeatures(snapshot).protection !== actual.profile || !protectionReceipt(snapshot, "PRMS").current) return null;
  const values = protectionDraft(actual).values;
  return values ? {...actual, ...values} : null;
}

function editProtectionFields(keys) {
  const editor = state.protection;
  editor.editVersion++;
  editor.review = null;
  editor.message = "";
  for (const key of keys) {
    editor.edited.add(key);
    editor.unresolved.delete(key);
    editor.confirmedDraft?.delete(key);
  }
  renderProtection(state.latest);
}

function adjustLimitHandle(key, p, amps, mv) {
  const handle = handleSpec(key, p);
  const clamp = (n, lo, hi) => Math.max(lo, Math.min(hi, Math.round(n)));
  const values = {[key]: handle.normal ? clamp(amps, p[handle.other]+1, p[handle.max]) : clamp(amps, 0, p[handle.other]-1)};
  if (p.ramp === 1 && key === "cnam") values.csoc = clamp(mv, p.dsoc+1, 9999);
  if (p.ramp === 1 && key === "dnam") values.dsoc = clamp(mv, 1, p.csoc-1);
  if (key === "csam") values.shcv = clamp(mv, p.slcv+1, p.chcv-1);
  if (key === "dsam") values.slcv = clamp(mv, p.clcv+1, p.shcv-1);
  const changed = Object.keys(values).filter(k => values[k] !== p[k]);
  if (!changed.length) return;
  for (const k of changed) $("limit" + k.toUpperCase()).value = displayLimit(k, values[k]);
  editProtectionFields(changed);
}

function bindLimitGraph() {
  const svg = $("limitChart");
  let drag = null;
  const geometry = () => {
    const matrix = svg.getScreenCTM();
    if (!matrix) return null;
    const {width, height} = svg.viewBox.baseVal;
    return {inverse:matrix.inverse(), width, height, minMv:Number(svg.dataset.minMv ?? limitAxes.minMv), maxMv:Number(svg.dataset.maxMv || limitAxes.maxMv), maxAmps:Number(svg.dataset.maxAmps || limitAxes.maxAmps)};
  };
  const point = (event, area) => {
    const pos = new DOMPoint(event.clientX, event.clientY).matrixTransform(area.inverse);
    const {left,right,top,bottom} = limitAxes;
    const {maxMv,maxAmps} = area;
    const minMv = area.minMv;
    return {
      mv: minMv + (pos.x-left)*(maxMv-minMv)/(area.width-left-right),
      amps: (area.height-bottom-pos.y)*maxAmps/(area.height-top-bottom),
    };
  };
  const stop = () => {
    const id = drag?.id;
    drag = null;
    if (id != null && svg.hasPointerCapture(id)) svg.releasePointerCapture(id);
  };
  svg.addEventListener("pointerdown", event => {
    const target = event.target.closest("[data-limit-handle]");
    const key = target?.dataset.limitHandle;
    const p = graphDraft();
    if (drag || !p || !key || event.button !== 0 || !event.isPrimary) return;
    const area = geometry();
    if (!area) return;
    const offset = point(event, area);
    event.preventDefault();
    target.focus();
    const voltage = handleSpec(key,p).voltage;
    // Unsent readbacks can wrap and resize the chart. Keep the gesture's scale
    // fixed so that reflow cannot change its amperes/millivolts mid-drag.
    drag = {id:event.pointerId, key, area, mode:p.ramp, editor:state.protection, baseline:protectionBaseline(state.latest.telemetry.PRMS),
      amps:p[key]-offset.amps, mv:voltage ? p[voltage]-offset.mv : 0};
    svg.setPointerCapture(event.pointerId);
  });
  const move = event => {
    if (!drag || drag.id !== event.pointerId) return;
    const p = graphDraft();
    if (!p || p.ramp !== drag.mode || state.protection !== drag.editor || protectionBaseline(state.latest.telemetry.PRMS) !== drag.baseline) { stop(); return; }
    const pos = point(event, drag.area);
    if (pos && Number.isFinite(pos.amps) && Number.isFinite(pos.mv))
      adjustLimitHandle(drag.key, p, pos.amps+drag.amps, pos.mv+drag.mv);
  };
  svg.addEventListener("pointermove", move);
  svg.addEventListener("pointerup", event => { if (drag?.id === event.pointerId) { move(event); stop(); } });
  for (const name of ["pointercancel", "lostpointercapture"]) svg.addEventListener(name, event => {
    if (drag?.id === event.pointerId) stop();
  });
  svg.addEventListener("keydown", event => {
    const key = event.target.closest("[data-limit-handle]")?.dataset.limitHandle;
    const p = graphDraft();
    if (!key || !p || drag) return;
    const step = event.shiftKey ? 10 : 1, voltage = handleSpec(key,p).voltage;
    let amps = p[key], mv = p[voltage];
    if (event.key === "ArrowUp") amps += step;
    else if (event.key === "ArrowDown") amps -= step;
    else if (voltage && event.key === "ArrowRight") mv += step;
    else if (voltage && event.key === "ArrowLeft") mv -= step;
    else return;
    event.preventDefault();
    adjustLimitHandle(key, p, amps, mv);
  });
}

function renderLimitPreview(params, invalidDraft = false, editable = false, applied = params) {
  const svg = $("limitChart");
  svg.toggleAttribute("hidden", !params);
  const width = svg.clientWidth || 450, height = svg.clientHeight || 220;
  const signature = JSON.stringify([width, height, params, applied?.clcv, applied?.chcv, invalidDraft, editable]);
  if (svg.dataset.signature === signature) return;
  svg.dataset.signature = signature;
  const focusKey = document.activeElement?.dataset?.limitHandle;
  svg.setAttribute("role", editable && params ? "group" : "img");
  svg.replaceChildren();
  $("curveZones").hidden = !params;
  $("limitChartStatus").textContent = invalidDraft ? "Enter valid limits to preview." : "";
  if (!params) { svg.removeAttribute("aria-label"); $("previewTitle").textContent = "Current limits"; return; }
  const p = params, soc = p.ramp === 1;
  $("previewTitle").textContent = soc ? "SoC-only current limits" : "Voltage-only current limits";
  const range = (low, high) => (low/1000).toFixed(3) + "–" + (high/1000).toFixed(3) + " V";
  $("dischargeZone").textContent = soc ? `0–${p.dsoc/100}%` : range(p.clcv, p.slcv);
  $("normalZone").textContent = soc ? `${p.dsoc/100}–${p.csoc/100}%` : range(p.slcv, p.shcv);
  $("chargeZone").textContent = soc ? `${p.csoc/100}–100%` : range(p.shcv, p.chcv);
  const cutoffText = value => `Low ${(value.clcv/1000).toFixed(3)} V · High ${(value.chcv/1000).toFixed(3)} V`;
  const draftCutoffs = p.clcv !== applied.clcv || p.chcv !== applied.chcv;
  $("cutoffValues").textContent = draftCutoffs ? "Applied: " + cutoffText(applied) + " · Draft: " + cutoffText(p) : cutoffText(applied);
  const {left, top} = limitAxes;
  const max = p.dmax === 400 ? 400 : limitAxes.maxAmps, maxMv = soc ? 10000 : limitAxes.maxMv;
  const minMv = soc ? 0 : Math.min(limitAxes.minMv, Math.floor(Math.min(applied.clcv, p.clcv)/100)*100);
  Object.assign(svg.dataset, {minMv:String(minMv), maxMv:String(maxMv), maxAmps:String(max)});
  svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
  const right = width - limitAxes.right, bottom = height - limitAxes.bottom;
  const x = mv => left + (mv - minMv) / (maxMv - minMv) * (right-left);
  const y = amps => bottom - Math.max(0, Math.min(max, amps)) / max * (bottom-top);
  const label = (value, x, y, anchor = "middle") => svgPart(svg, "text", {x, y, "text-anchor":anchor, "font-size":12}, value);
  const line = (x1, y1, x2, y2, cls) => svgPart(svg, "line", {x1,y1,x2,y2,class:cls});
  svg.setAttribute("aria-label", soc ? `SoC limits, normal discharge at ${p.dsoc/100}% and charge at ${p.csoc/100}%.` : `Voltage-only draft limits. Discharge tapers below ${p.slcv/1000} V from ${p.dsam} A to zero at ${p.clcv/1000} V. Charge tapers above ${p.shcv/1000} V from ${p.csam} A to zero at ${p.chcv/1000} V. Normal limits: ${p.cnam} A charge, ${p.dnam} A discharge.`);
  const legendX = [left, left + (right - left)/2];
  for (const [i, name] of ["Charge", "Discharge"].entries()) {
    const start = legendX[i];
    line(start, 10, start+16, 10, "limit-line " + name.toLowerCase() + "-line");
    label(name, start+21, 14, "start");
  }
  label("Current (A)", 4, 33, "start");
  const defs = svgPart(svg, "defs", {});
  const tile = id => svgPart(defs, "pattern", {id, patternUnits:"userSpaceOnUse", width:6, height:6});
  svgPart(tile("dischargeHatch"), "path", {d:"M-1,1 L1,-1 M0,6 L6,0 M5,7 L7,5", fill:"none", class:"discharge-hatch"});
  svgPart(tile("chargeDots"), "circle", {cx:3, cy:3, r:1.2, class:"charge-dot"});
  for (const [low, high, paint] of [
    [soc ? 0 : p.clcv, soc ? p.dsoc : p.slcv, {fill:"url(#dischargeHatch) var(--limit-zone-fallback)"}],
    [soc ? p.dsoc : p.slcv, soc ? p.csoc : p.shcv, {class:"normal-zone"}],
    [soc ? p.csoc : p.shcv, soc ? 10000 : p.chcv, {fill:"url(#chargeDots) var(--limit-zone-fallback)"}],
  ]) {
    const from = Math.max(low, minMv), to = Math.min(high, maxMv);
    if (from < to) svgPart(svg, "rect", {x:x(from), y:top, width:x(to)-x(from), height:bottom-top, ...paint});
  }
  for (let at = 0; at <= max; at += 100) {
    line(left, y(at), right, y(at), "grid-line");
    label(String(at), left-6, y(at)+4, "end");
  }
  const limitsAt = soc ? socLimitsAt : voltageLimitsAt;
  for (const key of ["charge", "discharge"]) {
    let prev = limitsAt(minMv, p)[key];
    let path = `M${left},${y(prev)}`;
    for (let mv = minMv+1; mv <= maxMv; mv++) {
      const amps = limitsAt(mv, p)[key];
      if (amps !== prev) { path += `H${x(mv).toFixed(2)}V${y(amps).toFixed(2)}`; prev = amps; }
    }
    svgPart(svg, "path", {d:path+"H"+right, class:"limit-line "+key+"-line"});
  }
  for (const key of soc ? [] : hardCutoffs) {
    if (p[key] !== applied[key]) line(x(p[key]), top, x(p[key]), bottom, "hard-cutoff-line draft-cutoff");
  }
  for (const cutoff of soc ? [] : [applied.clcv, applied.chcv]) {
    if (cutoff >= minMv && cutoff <= maxMv) line(x(cutoff), top, x(cutoff), bottom, "hard-cutoff-line");
  }
  for (let mv = minMv; mv <= maxMv; mv += soc ? 2000 : 100) {
    line(x(mv), bottom, x(mv), bottom+5, "grid-line");
    if (soc || minMv >= 2900 || width >= 360 || mv === minMv || (mv-minMv >= 200 && (maxMv-mv)%200 === 0))
      label(soc ? String(mv/100) : (mv/1000).toFixed(1), x(mv), bottom+17);
  }
  label(soc ? "State of charge (%)" : "Cell voltage (V)", (left+right)/2, height-4);
  if (!editable) return;
  for (const key of soc ? ["cnam","dnam"] : Object.keys(limitHandles)) {
    const handle = handleSpec(key,p);
    const mv = handle.voltage ? p[handle.voltage] : key === "cnam" ? (minMv+p.clcv)/2 : (p.chcv+maxMv)/2;
    const charge = key.startsWith("c");
    const description = handle.label + " · " + p[key] + " A" + (handle.voltage ? " at " + (soc ? (mv/100).toFixed(2) + "%" : (mv/1000).toFixed(3) + " V") : "");
    const control = svgPart(svg, "g", {"data-limit-handle":key, tabindex:0, role:"slider",
      class:"limit-handle " + (charge ? "charge-handle" : "discharge-handle"),
      transform:`translate(${x(mv)} ${y(p[key])})`, "aria-label":handle.label, "aria-valuetext":description,
      "aria-valuenow":p[key], "aria-valuemin":handle.normal ? p[handle.other]+1 : 0,
      "aria-valuemax":handle.normal ? p[handle.max] : p[handle.other]-1,
      "aria-orientation":"vertical", "aria-describedby":"limitHandleKeys"});
    svgPart(control, "title", {}, description);
    svgPart(control, "circle", {r:12,class:"handle-target"});
    svgPart(control, "circle", {r:5,class:"handle-dot"});
    if (focusKey === key) control.focus({preventScroll:true});
  }
}

function protectionBaseline(actual) {
  return actual ? [actual.profile, actual.rev, actual.fault, ...protectionKeys(actual.profile, true, actual.ramp != null).map(key => actual[key])].join(":") : null;
}

function protectionReceipt(snapshot, key, maxAge = 60000) {
  const at = Date.parse(snapshot.updated_at?.[key]);
  const start = Date.parse(snapshot.connection?.last_connected_at);
  const age = receiptAge(snapshot, snapshot.updated_at?.[key]);
  if (!snapshot.connection?.connected || !snapshot.connection.verified || snapshot.command_control?.verified === false || snapshot.connection.disconnecting || !(age >= 0) || at < start) return {label: "Unavailable", current: false};
  const current = age < maxAge;
  return {at, label: current ? "Current" : "Stale", current};
}

function renderProtection(snapshot) {
  const features = controllerFeatures(snapshot);
  const legacy = features.legacy_parameter_reads || [];
  const schema = features.protection || (legacy.length ? (features.temperature_source === "b_nodes" ? "v2" : "v1") : null);
  const verified = snapshot.connection?.verified === true && snapshot.connection.connected && !snapshot.connection.disconnecting;
  const identity = JSON.stringify([state.sessionEpoch, snapshot.connection?.last_connected_at,
    snapshot.command_control?.generation, snapshot.command_control?.controller_context, snapshot.connection?.controller_uid, snapshot.profile?.name, schema, !!features.protection, !!features.soc_ramp, !!canChangeCutoffs(snapshot), verified]);
  if (state.protection?.identity !== identity) {
    clearProtection();
    state.protection.identity = identity;
  }
  $("protectionPanel").hidden = !schema || !verified;
  if (!schema) return;
  const editor = state.protection;
  const atomic = !!features.protection;
  const actual = !verified ? null : atomic ? (snapshot.telemetry?.PRMS?.profile === schema ? snapshot.telemetry.PRMS : null)
    : Object.fromEntries(legacy.filter(key => Number.isInteger(snapshot.telemetry?.[key])).map(key => [key.toLowerCase(), snapshot.telemetry[key]]));
  for (const fieldset of document.querySelectorAll(".temperature-settings")) {
    fieldset.disabled = fieldset.hidden = schema !== "v2";
  }
  const operator = state.auth?.authenticated && operatorRole();
  const master = masterStatus(snapshot);
  const recoveryBlock = recoveryBlocksSettings(snapshot, master);
  const canEdit = atomic && operator && !!actual && !editor.busy && !recoveryBlock;
  if (recoveryBlock && editor.reviewingBaseline) editor.reviewSuperseded = true;
  if (!operator || recoveryBlock) editor.review = null;
  for (const key of Object.keys(limitFields)) {
    const input = $("limit" + key.toUpperCase());
    if (hardCutoffs.includes(key)) input.readOnly = !canChangeCutoffs(snapshot);
    input.disabled = !input.readOnly && (!canEdit || !protectionKeys(schema, true, actual?.ramp != null).includes(key));
    if (!editor.edited.has(key)) input.value = Number.isInteger(actual?.[key]) ? displayLimit(key, actual[key]) : "";
  }
  const extended = features.soc_ramp && actual?.ramp != null;
  const socMode = extended && $("limitRAMP").value === "1";
  for (const side of ["Low", "High"]) $("caption"+side+"Voltage").textContent = side + (socMode ? " recovery / fallback (V)" : " taper threshold (V)");
  $("rampSettings").hidden = $("rampSettings").disabled = !extended;
  const draft = atomic && actual ? protectionDraft(actual) : {};
  const showThresholds = socMode || (extended && draft.invalid?.some(key => ["dsoc","csoc"].includes(key)));
  for (const key of ["CSOC","DSOC"]) {
    $("group"+key).hidden = !showThresholds;
    $("limit"+key).disabled = !showThresholds || !canEdit;
    $("caption"+key[0]+"SAM").textContent = socMode ? "Voltage fallback taper (A)" : "Taper limit (A)";
  }
  const trustCurrent = protectionReceipt(snapshot, "SVAL", 6000).current;
  $("rampFallback").textContent = actual?.ramp === 1 && protectionReceipt(snapshot, "PRMS", 6000).current && trustCurrent && snapshot.telemetry.SVAL === false
    ? "Voltage fallback active · SoC untrusted"
    : socMode || actual?.ramp === 1 ? "Untrusted SoC uses voltage taper." : "";
  const receipt = protectionReceipt(snapshot, "PRMS");
  if (editor.confirmedRevision != null && (!actual || actual.rev < editor.confirmedRevision)) {
    receipt.current = false;
    receipt.label = "Awaiting current readback";
  }
  if (editor.reviewingBaseline && actual && protectionBaseline(actual) !== editor.reviewingBaseline) editor.reviewSuperseded = true;
  const lastRead = atomic ? actual && receipt : legacy.map(key => protectionReceipt(snapshot, key))
    .filter(read => Number.isFinite(read.at)).sort((a, b) => b.at - a.at)[0];
  $("protectionReceipt").textContent = "Last Synced: " + (lastRead?.at ? shortTimestamp(lastRead.at) + (lastRead.current ? "" : " · " + lastRead.label) : "Unavailable");
  for (const key of [...hardCutoffs, ...protectionKeys(schema, false, extended)]) {
    const id = key.toUpperCase();
    const input = $("limit" + id), note = $("device" + id);
    const value = actual?.[key];
    const read = atomic ? receipt : protectionReceipt(snapshot, id);
    const cutoff = hardCutoffs.includes(key);
    if (cutoff && (input.readOnly || !editor.edited.has(key))) {
      input.value = read.at && Number.isInteger(value) ? displayLimit(key, value) : "";
    }
    const invalid = editor.edited.has(key) && draft.invalid?.includes(key);
    const entered = input.value === "" ? NaN : Number(input.value);
    const different = editor.edited.has(key) && (!Number.isInteger(value) || entered !== Number(displayLimit(key, value)));
    const unresolved = editor.unresolved.has(key);
    const confirmedDraft = editor.confirmedDraft?.has(key);
    const unsent = !!(different || invalid || unresolved || confirmedDraft);
    input.toggleAttribute("data-unsent", unsent);
    input.setAttribute("aria-invalid", invalid ? "true" : "false");
    const stale = !unresolved && !confirmedDraft && Number.isInteger(value) && read.label === "Stale";
    note.toggleAttribute("data-stale", stale);
    note.toggleAttribute("data-unsent", unsent && !stale);
    note.toggleAttribute("data-match", read.current && Number.isInteger(value) &&
      entered === Number(displayLimit(key, value)) && !unsent && !editor.busy &&
      !actual?.fault && snapshot.telemetry?.SOUR?.settings_fault !== true && snapshot.derived?.integration?.settings_fault !== true && !snapshot.command_control?.writes_paused);
    const device = Number.isInteger(value) ? (key === "ramp" ? (value ? "State of charge" : "Cell voltage") : displayLimit(key, value)) + " " + (cutoff ? "V" : limitFields[key][1]) : "Unavailable";
    const label = invalid ? "Invalid edit" : unresolved ? "Unverified edit" : confirmedDraft ? "Review current value" : different ? "Unsent" : "";
    note.textContent = [label, "Currently: " + (read.at ? device : "Unavailable"), !read.current && read.at ? read.label : ""].filter(Boolean).join(" · ");
  }
  let preview = draft.values ? {...actual, ...draft.values} : null;
  if (!atomic && actual && ["clcv","slcv","shcv","chcv","cnam","csam","dnam","dsam"].every(k => Number.isInteger(actual[k])) &&
      actual.clcv >= 500 && actual.chcv <= 5000 && actual.clcv < actual.slcv && actual.slcv < actual.shcv && actual.shcv < actual.chcv &&
      0 <= actual.csam && actual.csam < actual.cnam && actual.cnam <= 300 && 0 <= actual.dsam && actual.dsam < actual.dnam && actual.dnam <= 300)
    preview = actual;
  renderLimitPreview(preview, !preview && editor.edited.size > 0, canEdit && receipt.current && !editor.review, actual);
  if (!editor.busy && editor.review && (draft.payload !== editor.review.payload || protectionBaseline(actual) !== editor.review.baseline)) {
    editor.review = null;
    editor.message = "Settings changed. Review your edits again.";
  }
  const paused = snapshot.command_control?.writes_paused === true;
  const operation = snapshot.derived?.operation;
  const enabled = operation?.permission === 1 && snapshotNow(snapshot) < Date.parse(operation.valid_until);
  const fresh = snapshotNow(snapshot) < Date.parse(snapshot.derived?.protection_save_until);
  const block = recoveryBlock ? (master === "RECOVERING" ? "Disable operation before reviewing settings." : "Wait for current operation status.") :
    paused ? "Writes paused. Review controller state in Debug." :
    !snapshot.command_control?.controller_context ? "Reconnect and review device settings." :
    !receipt.current || !actual ? "Read current device settings before setting limits." :
    actual.rev >= 0xffffffff ? "Settings revision exhausted." :
    enabled ? "Disable operation before setting limits." :
    !fresh && features.operation && !(operation?.permission === 0 && snapshotNow(snapshot) < Date.parse(operation.valid_until))
      ? "Wait for the device to confirm operation is disabled." :
    !fresh && !features.operation && snapshot.telemetry?.SOUR?.commissioned ? "Inhibit charge and discharge before setting limits." :
    !fresh ? "Wait for fresh zero charge and discharge limits." : "";
  $("readProtection").disabled = !operator || !verified || editor.busy;
  $("reviewProtection").hidden = $("discardProtection").hidden = !atomic;
  const needsSuperuser = actual?.fault === 1 && snapshot.command_control?.capabilities?.includes("txn_hprm") && !canChangeCutoffs(snapshot);
  const repair = atomic && !needsSuperuser && actual?.fault === 1 && !!draft.changes;
  $("reviewProtection").disabled = !canEdit || needsSuperuser || (!draft.changes?.length && !repair);
  $("discardProtection").disabled = !operator || editor.busy || !editor.edited.size;
  $("modalProgress").textContent = editor.review && editor.busy ? "Setting limits…" : "";
  $("protectionBlock").textContent = editor.review ? (enabled ? "Disable operation before setting limits." : block) : "";
  syncProtectionDialog(!!editor.review);
  $("saveProtection").disabled = !canEdit || needsSuperuser || !editor.review || !!block;
  const status = recoveryBlock && editor.edited.size ? block : !atomic ? "Read-only controller settings." : !actual ? "Waiting for controller settings." :
    needsSuperuser ? "Settings storage fault. Superuser review required." : actual.fault ? "Device reports a settings storage fault." : "";
  const hint = editor.busy ? "" : draft.error && editor.edited.size ? draft.error : "";
  $("protectionStatus").textContent = [status, editor.message, hint].filter(Boolean).join(" ");
}

async function protectionAction(action) {
  const editor = state.protection;
  if (!editor || editor.busy) return;
  const button = action === "read" ? "readProtection" : action === "review" ? "reviewProtection" : "saveProtection";
  renderProtection(state.latest);
  if (editor !== state.protection || $(button).disabled || (action === "save" && !$("protectionReview").open)) return;
  const reviewed = editor.review;
  const version = editor.editVersion;
  const previous = state.latest.telemetry?.PRMS;
  const expectedRevision = previous?.rev + 1;
  const baseline = protectionBaseline(previous);
  const onStart = action === "review" && previous ? protectionDraft(previous).payload : null;
  editor.busy = true;
  editor.reviewingBaseline = action === "review" ? baseline : null;
  editor.reviewSuperseded = false;
  editor.message = "";
  $("protectionResult").textContent = action === "save" ? "Setting limits…" : "Reading device settings…";
  let op, verifiedSet = false;
  renderProtection(state.latest);
  try {
    const command = action === "save" ? reviewed.command + reviewed.payload : "GET+PRMS";
    const features = controllerFeatures();
    const commands = !features.protection && action === "read" ? features.legacy_parameter_reads.map(key => "GET+" + key) : [command];
    for (const request of commands) {
      if (state.protection !== editor) return;
      const body = {command: request};
      if (action === "save") body.controller_context = reviewed.context;
      const result = await api("/api/command", {method: "POST", body: JSON.stringify(body)}, operation => {
        if (state.protection !== editor) return;
        op = operation;
        if (operation.status !== "confirmed") $("protectionResult").textContent = operationUpdate(operation);
      });
      if (state.protection !== editor) return;
      op = result.operation;
      if (op?.status !== "confirmed" || op.command !== request) throw new Error("No matching command confirmation received.");
    }
    if (action === "save") {
      const saved = op.verified_settings;
      verifiedSet = saved?.profile === previous.profile && saved.rev === expectedRevision && saved.fault === 0 && (saved.ramp != null) === (previous.ramp != null) &&
        protectionKeys(saved.profile, true, saved.ramp != null).every(key => saved[key] === reviewed.values[key]);
      if (!verifiedSet) throw new Error("Protection write unverified. Read device settings and review.");
      editor.confirmedRevision = saved.rev;
      $("protectionResult").textContent = lastAction(op, "Set protection limits confirmed · revision " + saved.rev);
    }
    const snapshot = await api("/api/state");
    if (state.protection !== editor) return;
    render(snapshot);
    if (state.protection !== editor) return;
    if (!state.auth?.authenticated || !operatorRole())
      throw new Error("Operator access required.");
    const actual = state.latest.telemetry?.PRMS;
    const current = protectionReceipt(state.latest, "PRMS").current;
    if (action === "save") {
      editor.review = null;
      if (version !== editor.editVersion || !current || protectionBaseline(actual) !== protectionBaseline(op.verified_settings))
        throw new Error(current && actual ? "Device settings or draft changed. Review again." : "Current device readback unavailable. Read device settings.");
      editor.edited.clear();
      editor.unresolved.clear();
      editor.confirmedDraft = null;
    } else if (action === "read") {
      $("protectionResult").textContent = lastAction(op, "Read device settings");
    } else {
      if (!actual || !current) throw new Error("Current device readback unavailable. Read device settings.");
      const draft = protectionDraft(actual);
      if (version !== editor.editVersion || editor.reviewSuperseded || baseline !== protectionBaseline(actual) || onStart !== draft.payload)
        throw new Error("Device settings or draft changed. Review again.");
      if (!draft.changes || (!draft.changes.length && actual.fault !== 1)) throw new Error(draft.error || "No changes to set.");
      editor.review = {command: draft.command, payload: draft.payload, values: draft.values, baseline, context: state.latest.command_control?.controller_context};
      $("protectionResult").textContent = lastAction(op, "Reviewed protection limits");
      $("protectionChanges").replaceChildren();
      if (actual.fault === 1) {
        const item = document.createElement("li");
        item.textContent = draft.command === "SET+HPRM=" ? `Confirm both hard cutoffs to repair storage: ${displayLimit("clcv", draft.values.clcv)} V and ${displayLimit("chcv", draft.values.chcv)} V.` :
          "Save these settings to clear the protection storage fault.";
        $("protectionChanges").appendChild(item);
      }
      for (const key of draft.changes) {
        const item = document.createElement("li");
        const format = value => key === "ramp" ? (value ? "State of charge" : "Cell voltage") : displayLimit(key, value);
        item.textContent = `${limitFields[key][0]} · ${format(actual[key])} → ${format(draft.values[key])} ${limitFields[key][1]}`;
        $("protectionChanges").appendChild(item);
      }
    }
  } catch (error) {
    if (state.protection === editor) {
      editor.review = null;
      if (action === "save") {
        if (verifiedSet) {
          editor.confirmedDraft = new Set(editor.edited);
          editor.unresolved.clear();
        } else {
          editor.confirmedDraft = null;
          for (const key of editor.edited) editor.unresolved.add(key);
        }
      }
      if (!verifiedSet) $("protectionResult").textContent = op ? lastAction(op,
        op.status === "confirmed" ? (action === "save" ? "Protection write unverified" : "Read device settings") :
        op.command.split("=")[0] + " · " + (op.status === "pending" ? "outcome unknown" : op.status)) : "";
      editor.message = error.message;
      if (verifiedSet && !editor.message.startsWith("Device settings") && !editor.message.startsWith("Current device"))
        editor.message = "Current device readback unavailable. " + editor.message;
    }
  } finally {
    if (state.protection === editor) { editor.reviewingBaseline = null; editor.busy = false; renderProtection(state.latest); }
  }
}

function renderPackSettings(snapshot) {
  const features = controllerFeatures(snapshot);
  $("packConfiguration").hidden = !features.pack_config;
  $("directionSettings").hidden = !features.direction;
  $("geometryForm").hidden = !features.pack_config;
  $("directionForm").hidden = !features.direction;
  const connection = snapshot.connection || {};
  const draftKey = JSON.stringify([state.sessionEpoch, connection.connected, connection.port, connection.controller_uid,
    connection.last_connected_at, snapshot.command_control?.generation, snapshot.command_control?.controller_context, snapshot.profile?.name]);
  if (state.configDraftKey !== draftKey) {
    state.configDraftKey = draftKey;
    state.packRequests = 0;
    state.operationPending = null;
    $("settingsResult").textContent = $("currentControlError").textContent = "";
    state.configEdited.clear();
    state.packChecks = {}; state.socConfirmedAt = null;
    for (const id of ["cellCapacityInput", "parallelInput", "capacityInput", "shuntDirection", "socInput"]) $(id).value = "";
  }
  $("cellCapacityInput").step = features.precise_capacity ? ".1" : "1";
  $("readGeometry").dataset.command = features.precise_capacity ? "GET+PC10" : "GET+PCFG";
  $("readLegacyCapacity").dataset.command = features.precise_capacity ? "GET+CA10" : "GET+CAPA";
  const config = protectionReceipt(snapshot, "PCFG").at ? snapshot.telemetry?.PCFG : null;
  $("capacityInput").max = String(maxPackAh(snapshot));
  $("capacityForm").hidden = features.pack_config === true && config?.known === true;
  $("readGeometry").hidden = !features.pack_config;
  $("readLegacyCapacity").hidden = !!features.pack_config;
  for (const [key, id] of geometryFields) {
    if (!state.configEdited.has(id)) $(id).value = config?.known && Number.isFinite(config[key]) ? String(config[key]) : key === "series" ? "16" : "";
  }
  renderPackPreview(snapshot);
}

function maxPackAh(snapshot = state.latest) {
  const connection = snapshot?.connection;
  return connection?.connected && connection.verified && !connection.disconnecting &&
    snapshot.command_control?.verified === true && snapshot.command_control.capabilities?.some(cap => ["pack_capacity_10000","txn_pc10"].includes(cap)) ? 10000 : 2000;
}

function geometryValid() {
  const cell = Number($("cellCapacityInput").value), parallel = Number($("parallelInput").value);
  return Number.isInteger(cell * (controllerFeatures().precise_capacity ? 10 : 1)) && cell >= 1 && cell <= 2000 && Number.isInteger(parallel) && parallel >= 1 && parallel <= 24 && cell * parallel <= maxPackAh();
}

const geometryFields = [["cell", "cellCapacityInput"], ["series", "seriesInput"], ["parallel", "parallelInput"]];

function renderPackPreview(snapshot = state.latest) {
  const valid = geometryValid();
  const read = protectionReceipt(snapshot, "PCFG");
  const config = snapshot.telemetry?.PCFG;
  const healthy = !snapshot.command_control?.writes_paused && snapshot.telemetry?.SOUR?.settings_fault !== true && snapshot.derived?.integration?.settings_fault !== true;
  let geometryDirty = false;
  for (const [key, id] of geometryFields) {
    const note = $("geometry-" + key), input = $(id);
    const known = config?.known === true && Number.isFinite(config[key]) && Number.isFinite(read.at);
    const edited = state.configEdited.has(id);
    const equal = known && input.value !== "" && Number(input.value) === config[key];
    const dirty = edited && (!equal || !valid);
    geometryDirty ||= dirty;
    const status = state.packChecks.PCFG || (dirty ? "Unsent" : "");
    const stale = !state.packChecks.PCFG && known && read.label === "Stale";
    input.toggleAttribute("data-unsent", dirty || (edited && !!state.packChecks.PCFG));
    note.toggleAttribute("data-stale", stale);
    note.toggleAttribute("data-unsent", !!status && !stale);
    note.toggleAttribute("data-match", equal && valid && read.current && !status && !state.packRequests && healthy);
    note.textContent = [status, "Currently: " + (known ? config[key] + (key === "cell" ? " Ah" : "") : "Unavailable"),
      known && !read.current ? read.label : ""].filter(Boolean).join(" · ");
  }
  $("geometryError").textContent = geometryDirty && !valid ? `Use 1–2000 Ah per cell and 1–24 parallel, up to ${maxPackAh(snapshot)} Ah total.` : "";

  const capaRead = protectionReceipt(snapshot, "CAPA");
  const capa = snapshot.telemetry?.CAPA;
  const validAh = ah => Number.isFinite(ah) && Number.isInteger(ah*(controllerFeatures(snapshot).precise_capacity ? 10 : 1)) && ah >= 1 && ah <= maxPackAh(snapshot);
  const fromConfig = controllerFeatures(snapshot).pack_config && read.at && validAh(config?.pack) &&
    (!capaRead.at || !validAh(capa) || read.at > capaRead.at);
  const ah = fromConfig ? config.pack : capa;
  const capacity = validAh(ah) ? ah + " Ah" : null;
  const directDirty = !$("capacityForm").hidden && state.configEdited.has("capacityInput") &&
    ($("capacityInput").value === "" || Number($("capacityInput").value) !== ah);
  $("capacityInput").toggleAttribute("data-unsent", directDirty || !!state.packChecks.CAPA);
  renderCurrentBox("capacityValue", capacity, fromConfig ? read : capaRead, geometryDirty || directDirty,
    state.packChecks.PCFG || state.packChecks.CAPA, healthy);

  const dirRead = protectionReceipt(snapshot, "SDIR");
  const dir = dirRead.at ? snapshot.telemetry?.SDIR : null;
  const direction = dir === 0 ? "Normal" : dir === 1 ? "Reversed" : null;
  const select = $("shuntDirection");
  const edited = state.configEdited.has("shuntDirection");
  if (!edited) select.value = direction ? String(dir) : "";
  const dirty = edited && (!direction || select.value !== String(dir));
  select.toggleAttribute("data-unsent", dirty || !!state.packChecks.SDIR);
  renderCurrentBox("shuntDirectionStatus", direction, dirRead, dirty, state.packChecks.SDIR, healthy);
  renderSocReadback(snapshot, healthy);
  applyPermissions();
}

function renderSocReadback(snapshot, healthy) {
  const read = protectionReceipt(snapshot, "PSOC", 6000);
  const value = snapshot.telemetry?.PSOC;
  const percent = Number.isFinite(value) && value >= 0 && value <= 100 ? value.toFixed(2) + "%" : null;
  const integration = snapshot.derived?.integration;
  const estimate = integration?.soc;
  const validity = protectionReceipt(snapshot, "SVAL", 6000);
  const features = controllerFeatures(snapshot);
  const source = features.source_status ? protectionReceipt(snapshot, "SOUR", 6000) : null;
  const now = snapshotNow(snapshot), deadline = Date.parse(estimate?.valid_until);
  const stale = validity.label === "Stale" || source?.label === "Stale" || now >= deadline;
  if (stale && read.current) { read.current = false; read.label = "Stale"; }
  const trusted = integration?.connected_verified === true && estimate?.trusted === true &&
    estimate.quality === (features.current_source === "legacy_raw_host" ? "runtime_estimate" : "trusted_cumulative") &&
    estimate.value_percent === value && now < deadline && validity.current && snapshot.telemetry.SVAL === true &&
    (!source || (source.current && snapshot.telemetry.SOUR?.settings_fault === false));

  // The anchor ACK confirms the write. A subsequent measurement may already have moved.
  const waiting = state.socConfirmedAt !== null && !(read.at > state.socConfirmedAt);
  const check = state.packChecks.PSOC || state.packChecks.PCFG || state.packChecks.CAPA || state.packChecks.SDIR;
  const qualification = waiting ? "Awaiting readback" : !trusted ? "Untrusted" : "";
  const qualified = healthy && trusted && !waiting;
  $("socRing").toggleAttribute("data-trusted", percent !== null && read.current && qualified && !check);
  renderCurrentBox("socValue", percent, read, false, check, qualified, qualification);
}

function renderCurrentBox(id, value, read, dirty, check, healthy, qualification = "") {
  const box = $(id);
  const known = value !== null && Number.isFinite(read.at);
  const stale = known && !read.current;
  box.textContent = ["Currently: " + (known ? value : "Unavailable"), stale ? read.label : "", check || (dirty ? "Unsent" : known && !stale ? qualification : "")].filter(Boolean).join(" · ");
  box.toggleAttribute("data-match", known && read.current && healthy && !dirty && !check);
  box.toggleAttribute("data-stale", stale);
  box.toggleAttribute("data-unsent", !stale && (!!check || dirty));
}

async function sendPackCommand(command, readback) {
  const cancelRecovery = command === "SET+OPER=0" && masterStatus(state.latest) === "RECOVERING" &&
    state.operationPending !== "Disabling…";
  if (state.packRequests && !cancelRecovery) return;
  const epoch = state.sessionEpoch;
  const controller = state.configDraftKey;
  const sequence = ++state.settingsRequest;
  const wireKey = readback.slice(4);
  const key = wireKey === "PC10" ? "PCFG" : wireKey === "CA10" ? "CAPA" : wireKey;
  const check = ["SDIR", "PCFG", "CAPA"].includes(key);
  const previousCheck = state.packChecks[key];
  const pendingLabel = command === "SET+OPER=1" ? "Enabling…" : command === "SET+OPER=0" ? "Disabling…" : null;
  if (pendingLabel) state.operationPending = pendingLabel;
  state.packRequests++;
  if (check) { state.packChecks[key] = "Checking readback"; renderPackPreview(); }
  $("currentControlError").textContent = $("settingsResult").textContent = "";
  applyPermissions();
  let operation;
  const report = op => {
    operation = op;
    if (sequence === state.settingsRequest && epoch === state.sessionEpoch && controller === state.configDraftKey && op.status !== "confirmed")
      $("settingsResult").textContent = operationUpdate(op);
  };
  try {
    const result = await api("/api/command", {method:"POST", body:JSON.stringify(commandBody(command))}, report);
    if (epoch !== state.sessionEpoch || controller !== state.configDraftKey) return;
    if (!result.operation) throw new Error("No confirmation received.");
    if (!check && sequence === state.settingsRequest) $("settingsResult").textContent = lastAction(result.operation, actionDescription(result.operation));
    const read = await api("/api/command", {method:"POST", body:JSON.stringify({command:readback})});
    if (epoch !== state.sessionEpoch || controller !== state.configDraftKey) return;
    const snapshot = await api("/api/state");
    if (epoch === state.sessionEpoch) {
      render(snapshot);
      if (check && controller === state.configDraftKey) {
        const value = state.latest?.telemetry?.[key];
        const scale = wireKey === "PC10" || wireKey === "CA10" ? 10 : 1;
        const reported = key === "PCFG" ? (value?.known ? `${Math.round(value.cell*scale)}:${value.series}:${value.parallel}` : null) : value;
        const writeKey = wireKey === "CA10" ? "CAPA" : wireKey;
        const expectedReply = key === "PCFG" && value?.known
          ? `OK+${wireKey}=cell=${Math.round(value.cell*scale)},series=${value.series},parallel=${value.parallel},pack=${Math.round(value.pack*scale)},known=1`
          : `OK+${wireKey}=${Math.round(value*scale)}`;
        if (result.operation.command !== command || result.operation.status !== "confirmed" ||
            read.operation?.command !== readback || read.operation?.status !== "confirmed" ||
            read.operation.reply !== expectedReply ||
            !protectionReceipt(state.latest, key).current || command !== `SET+${writeKey}=${reported}`) {
          throw new Error("Controller readback did not confirm the requested " + readNames[key] + ".");
        }
        delete state.packChecks[key];
      }
      if (sequence === state.settingsRequest && controller === state.configDraftKey) $("settingsResult").textContent = lastAction(result.operation, actionDescription(result.operation));
    }
  } catch (error) {
    if (check && epoch === state.sessionEpoch && controller === state.configDraftKey) {
      if (operation?.command === command && operation.status === "rejected" && !previousCheck) delete state.packChecks[key];
      else state.packChecks[key] = "Unverified edit";
    }
    if (sequence === state.settingsRequest && epoch === state.sessionEpoch && controller === state.configDraftKey) {
      if (operation?.status === "pending") $("settingsResult").textContent = lastAction(operation, "Outcome unknown");
      $("currentControlError").textContent = error.message;
    }
  } finally {
    if (epoch === state.sessionEpoch && controller === state.configDraftKey) {
      if (pendingLabel === state.operationPending) state.operationPending = null;
      state.packRequests--;
      if (state.latest) renderPackSettings(state.latest);
      applyPermissions();
    }
  }
}

async function sendCurrentCommand(command, fromSettings = true) {
  const epoch = state.sessionEpoch;
  const controller = state.configDraftKey;
  const anchor = command.startsWith("SET+PSOC=");
  if (anchor && state.packChecks.PSOC === "Setting SoC…") return;
  const previousCheck = state.packChecks.PSOC;
  if (anchor) {
    state.packChecks.PSOC = "Setting SoC…";
    if (state.latest) renderPackPreview();
  }
  const sequence = fromSettings ? ++state.settingsRequest : null;
  const errorField = $(fromSettings ? "currentControlError" : "commandError");
  errorField.textContent = "";
  if (fromSettings) $("settingsResult").textContent = "";
  let operation;
  const report = op => {
    operation = op;
    if (fromSettings && sequence === state.settingsRequest && epoch === state.sessionEpoch && controller === state.configDraftKey && op.status !== "confirmed")
      $("settingsResult").textContent = operationUpdate(op);
  };
  try {
    const result = await api("/api/command", { method: "POST", body: JSON.stringify(commandBody(command)) }, report);
    if (epoch !== state.sessionEpoch || controller !== state.configDraftKey) return;
    if (!result.operation) throw new Error("No confirmation received.");
    if (anchor) {
      if (result.operation.command !== command || result.operation.status !== "confirmed") throw new Error("SoC anchor outcome unknown.");
      state.socConfirmedAt = Number.isFinite(result.operation.completed_at) ? result.operation.completed_at * 1000 : snapshotNow();
      delete state.packChecks.PSOC;
      if (state.latest) renderPackPreview();
    }
    const wireKey = command.slice(4);
    const key = wireKey === "PC10" ? "PCFG" : wireKey === "CA10" ? "CAPA" : wireKey;
    const reviewRead = key === "PCFG" || (state.packChecks[key] && ["GET+CAPA", "GET+CA10", "GET+SDIR", "GET+PSOC"].includes(command));
    if (reviewRead && result.operation.command === command && result.operation.status === "confirmed") {
      const snapshot = await api("/api/state");
      if (epoch !== state.sessionEpoch || controller !== state.configDraftKey) return;
      render(snapshot);
      if (controller !== state.configDraftKey) return;
      if (protectionReceipt(state.latest, key, key === "PSOC" ? 6000 : 60000).current && !state.latest.command_control?.writes_paused &&
          (key !== "PSOC" || state.packChecks.PSOC === "Unverified edit") &&
          (key !== "PCFG" || state.latest.telemetry?.PCFG?.known) && !state.packRequests) {
        delete state.packChecks[key];
        renderPackPreview();
      }
    }
    if (fromSettings && sequence === state.settingsRequest) $("settingsResult").textContent = lastAction(result.operation, actionDescription(result.operation));
  } catch (error) {
    if (anchor && epoch === state.sessionEpoch && controller === state.configDraftKey) {
      if (operation?.command === command && operation.status === "rejected") {
        state.packChecks.PSOC = previousCheck;
      } else state.packChecks.PSOC = "Unverified edit";
      if (state.latest) renderPackPreview();
    }
    if ((!fromSettings || sequence === state.settingsRequest) && epoch === state.sessionEpoch && controller === state.configDraftKey) {
      if (fromSettings && operation?.status === "pending") $("settingsResult").textContent = lastAction(operation, "Outcome unknown");
      errorField.textContent = error.message;
    }
  }
}

async function changeSerialConnection(action, port = "") {
  if (state.connectionBusy) return;
  const epoch = state.sessionEpoch;
  state.connectionBusy = true;
  state.connectionError = "";
  if (action === "disconnect") {
    state.bnode.disconnecting = true;
    stopBNodePolling();
  } else {
    state.bnode.disconnecting = false;
  }
  applyPermissions();
  let accepted = false;
  try {
    await api(`/api/${action}`, { method: "POST", body: JSON.stringify({connection_context: state.latest?.command_control?.connection_context, ...(action === "connect" ? {port} : {})}) });
    accepted = true;
    // A fast close can publish its final WS state before HTTP 202 arrives.
    // Re-read state instead of installing that intermediate acknowledgement.
    const snapshot = await api("/api/state");
    if (epoch === state.sessionEpoch) render(snapshot);
  } catch (error) {
    if (epoch !== state.sessionEpoch) return;
    state.connectionError = `${action === "disconnect" ? "Disconnect" : "Connect"} ${accepted ? "requested; state refresh failed" : "failed"}: ${error.message}`;
    // Recheck actual backend state; never assume failed HTTP means the native
    // connection closed, nor leave the browser's local disconnect flag stuck.
    try {
      const snapshot = await api("/api/state");
      if (epoch === state.sessionEpoch) render(snapshot);
    } catch (_) { /* Keep last known backend state and the visible request error. */ }
  } finally {
    if (epoch === state.sessionEpoch) {
      state.connectionBusy = false;
      state.bnode.disconnecting = state.latest?.connection?.disconnecting === true;
      if (state.latest) render(state.latest);
      applyPermissions();
    }
  }
}

async function boot() {
  applyTheme();
  $("loginForm").addEventListener("submit", async event => {
    event.preventDefault();
    if (state.loginBusy) return;
    state.loginBusy = true;
    try {
      if (state.logoutPending) await state.logoutPending.catch(() => {});
      state.auth = await api("/api/auth");
      const account = await api("/api/login", { method: "POST", body: JSON.stringify({ name: $("loginName").value, password: $("loginPassword").value }) });
      $("loginPassword").value = "";
      await startAccount(account);
    } catch (error) { $("loginError").textContent = error.message; }
    finally { state.loginBusy = false; }
  });
  $("logout").addEventListener("click", async () => {
    if (state.logoutPending) return;
    const epoch = state.sessionEpoch;
    state.logoutPending = api("/api/logout", {method: "POST"});
    try { await state.logoutPending; } catch (_) { /* Local data still clears on logout failure. */ } finally {
      if (epoch === state.sessionEpoch) clearAccount();
      state.logoutPending = null;
    }
  });
  for (const action of ["reconcile", "acknowledge"]) $(action).addEventListener("click", async () => {
    if (state.recovery.busy) return;
    const epoch = state.sessionEpoch;
    state.recovery.busy = true; state.recovery.error = "";
    applyPermissions();
    try {
      const result = await api(`/api/${action}`, {method: "POST", body: JSON.stringify({controller_context: state.latest?.command_control?.controller_context})});
      if (epoch !== state.sessionEpoch) return;
      for (const operation of result.operations || []) showOperation(operation);
      if (action === "reconcile") {
        for (const initial of result.operations) {
          let op = initial;
          while (op.status === "pending") {
            await new Promise(resolve => setTimeout(resolve, 200));
            if (epoch !== state.sessionEpoch) return;
            op = (await api(`/api/operations/${op.id}`)).operation;
            if (epoch !== state.sessionEpoch) return;
            showOperation(op);
          }
          if (op.status !== "confirmed") throw new Error(`${op.command}: ${op.status}: ${actionDescription(op)}`);
        }
      }
      const snapshot = await api("/api/state");
      if (epoch === state.sessionEpoch) render(snapshot);
    } catch (error) { if (epoch === state.sessionEpoch) state.recovery.error = error.message; }
    finally {
      if (epoch === state.sessionEpoch) {
        state.recovery.busy = false;
        if (state.latest) render(state.latest);
        else $("writeStatus").textContent = state.recovery.error;
        applyPermissions();
      }
    }
  });
  setInterval(refreshAgeChips, 1000);

  setupPageNavigation();
  $("currentStream").addEventListener("change", () => { if (state.latest) renderCurrent(state.latest); });
  $("themeToggle").addEventListener("change", () => {
    state.dark = $("themeToggle").checked;
    applyTheme();
  });
  setupHeatmapInteraction();
  bindLimitGraph();
  $("operationToggle").addEventListener("click", submitMasterEnable);
  $("readProtection").addEventListener("click", () => protectionAction("read"));
  $("protectionForm").addEventListener("submit", event => { event.preventDefault(); protectionAction("review"); });
  $("saveProtection").addEventListener("click", () => protectionAction("save"));
  $("closeProtection").addEventListener("click", dismissProtectionReview);
  $("protectionReview").addEventListener("cancel", event => {
    event.preventDefault();
    dismissProtectionReview();
  });
  $("discardProtection").addEventListener("click", () => {
    const editor = state.protection;
    editor.edited.clear(); editor.unresolved.clear(); editor.confirmedDraft = null; editor.editVersion++; editor.review = null; editor.message = "";
    renderProtection(state.latest);
  });
  for (const key of Object.keys(limitFields)) $("limit" + key.toUpperCase()).addEventListener("input", () => {
    editProtectionFields([key]);
  });
  $("geometryForm").addEventListener("submit", event => {
    event.preventDefault();
    if ($("applyGeometry").disabled || !geometryValid()) return;
    const precise = controllerFeatures().precise_capacity;
    const key = precise ? "PC10" : "PCFG";
    const cell = Math.round(Number($("cellCapacityInput").value)*(precise ? 10 : 1));
    sendPackCommand(`SET+${key}=${cell}:16:${Number($("parallelInput").value)}`, "GET+" + key);
  });
  $("directionForm").addEventListener("submit", event => {
    event.preventDefault();
    sendPackCommand(`SET+SDIR=${$("shuntDirection").value}`, "GET+SDIR");
  });
  for (const id of ["cellCapacityInput", "parallelInput"]) $(id).addEventListener("input", () => { state.configEdited.add(id); renderPackPreview(); });
  $("shuntDirection").addEventListener("change", () => { state.configEdited.add("shuntDirection"); renderPackPreview(); });
  $("capacityInput").addEventListener("input", () => { state.configEdited.add("capacityInput"); renderPackPreview(); });
  $("capacityForm").addEventListener("submit", (event) => {
    event.preventDefault();
    sendPackCommand(`SET+CAPA=${$("capacityInput").value}`, controllerFeatures().precise_capacity ? "GET+CA10" : "GET+CAPA");
  });
  $("socForm").addEventListener("submit", (event) => {
    event.preventDefault();
    sendCurrentCommand(`SET+PSOC=${Math.round(Number($("socInput").value) * 100)}`);
  });
  for (const button of document.querySelectorAll("[data-command]")) {
    button.addEventListener("click", () => sendCurrentCommand(button.dataset.command, !!button.closest("#page-settings")));
  }
  $("refreshPorts").addEventListener("click", refreshPorts);
  $("connect").addEventListener("click", async () => {
    const port = selectedPort();
    if (!port) return;
    await changeSerialConnection("connect", port);
  });
  $("disconnect").addEventListener("click", async () => {
    await changeSerialConnection("disconnect");
  });
  const logBox = $("rawLog");
  logBox.addEventListener("scroll", () => {
    const paused = !!state.logAnchor;
    rememberLogPosition();
    if (paused && !state.logAnchor) jumpToLatest();
  }, {passive:true});
  new ResizeObserver(restoreLogPosition).observe(logBox);
  $("jumpToLatest").addEventListener("click", jumpToLatest);
  $("clearLog").addEventListener("click", clearLogView);
  $("portSelect").addEventListener("change", () => { state.portEdited = true; $("manualPort").value = ""; });
  $("manualPort").addEventListener("input", () => { state.portEdited = true; });
  $("commandForm").addEventListener("submit", async (event) => {
    event.preventDefault();
    const epoch = state.sessionEpoch;
    const command = $("commandInput").value;
    $("commandError").textContent = "";
    try {
      if (command.startsWith("SET+PSOC=")) {
        await sendCurrentCommand(command, false);
        if ($("commandError").textContent) return;
      } else await api("/api/command", {
        method: "POST",
        body: JSON.stringify(commandBody(command)),
      });
      if (epoch === state.sessionEpoch && $("commandInput").value === command) $("commandInput").value = "";
    } catch (error) {
      if (epoch === state.sessionEpoch) $("commandError").textContent = error.message;
    }
  });
  for (const button of document.querySelectorAll("[data-action]")) {
    button.addEventListener("click", () => sendBNodeAction(button.dataset.action));
  }
  $("refreshCapture").addEventListener("click", () => requestBNodeRefresh());
  $("readRtc").addEventListener("click", () => requestRtc("read"));
  $("setRtc").addEventListener("click", () => requestRtc("set"));
  try {
    state.auth = await api("/api/auth");
    if (state.auth.authenticated) await startAccount(state.auth);
    else $("loginError").textContent = state.auth.setup_required ? "Create the first Admin with the local server.manage CLI." : "";
  } catch (error) { $("loginError").textContent = `Startup failed: ${error.message}. Try logging in again.`; }
}

boot().catch((error) => {
  $("commandError").textContent = error.message;
});
