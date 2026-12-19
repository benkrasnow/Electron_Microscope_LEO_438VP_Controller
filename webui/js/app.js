(() => {
// LEO 438VP operator page: control box over Web Serial, OBI imaging through the bridge (worker),
// WebGL display, and the developer tools.

const $ = (id) => document.getElementById(id);
// The page needs the bridge (it owns the control box and relays OBI): served by it, same host.
const served = location.protocol.startsWith("http");
const box = new BoxClient(served ? `${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/api` : "ws://localhost:8438/api");
const viewer = new Viewer($("canvas"));
// The worker is built from in-page code (obi-worker.js defines obiWorkerMain), so it also runs
// when the page is opened straight from disk, where file-based workers are blocked.
const worker = new Worker(URL.createObjectURL(new Blob([`(${obiWorkerMain.toString()})();`], { type: "text/javascript" })));
// Stall watchdog clock: restarted by every frame and by every change sent to the worker.
let frameClock = performance.now(), stallReported = 0;
{ const post = worker.postMessage.bind(worker); worker.postMessage = (m) => { frameClock = performance.now(); post(m); }; }
let st = null;                 // last status from the box
let lastFrame = null;          // {w,h,bits,data}: last full-field frame (live or photo)
// Focus window: OBI rescans only a block of the live frame (same pixels, own dwell), painted in place.
// x, y, w, h = the window as fractions of the full live frame (set by dragging its box).
const win = { on: false, x: 0.375, y: 0.375, w: 0.25, h: 0.25, geom: null, shown: null };
let live = false, capturing = false, resumeLive = false, captureTimer = 0;
let obiState = { bridge: false, obi: false, demo: false };

// ---------------------------------------------------------------- preferences (this browser)
const PREF_DEFAULTS = { res: "512x512", speed: "500", photo: "2048x1536", photoDwell: "4000", winDwell: "250", winView: "inset", histLo: 0, histHi: 1,
  dwellUnit: 125, bits: 8, hfw1: 110, focusStepMm: 0.5, fineFocusMm: 0.005, afSettle: 100, afBudget: 50, wobPct: 50, stigStep: 8, ctrX: 1, ctrY: 1, extCtrl: false, demo: false, scanExt: true, jog: "0.1" };
const prefs = Object.assign({}, PREF_DEFAULTS, (() => { try { return JSON.parse(localStorage.getItem("leo.prefs") || "{}"); } catch { return {}; } })());
const savePrefs = () => { try { localStorage.setItem("leo.prefs", JSON.stringify(prefs)); } catch {} };

// ---------------------------------------------------------------- small helpers
function toast(msg, info = false) {
  const t = $("toast");
  t.textContent = msg;
  t.className = "toast show" + (info ? " info" : "");
  clearTimeout(toast.t);
  toast.t = setTimeout(() => (t.className = "toast"), 4000);
}
async function send(cmd, quiet = false) {
  try { return await box.cmd(cmd); }
  catch (e) { if (!quiet) toast(e.message); throw e; }
}
const sendQ = (cmd) => send(cmd).catch(() => {});

// Coalesce fast-changing controls (sliders, wheel): latest value goes out at most every 60 ms.
const coalesce = {};
function sendLatest(key, cmd) {
  const c = coalesce[key] || (coalesce[key] = { busy: false, next: null });
  c.next = cmd;
  if (c.busy) return;
  const run = async () => {
    if (!c.next) { c.busy = false; return; }
    const x = c.next; c.next = null; c.busy = true;
    await box.cmd(x).catch((e) => toast(e.message));
    setTimeout(run, 60);
  };
  run();
}

// Inputs the operator is editing are not overwritten by telemetry for a moment.
const editing = new Map();
function touch(el) { editing.set(el, performance.now()); }
function setVal(el, v, digits) {
  if (!el || v === undefined || v === null) return;
  if (document.activeElement === el || performance.now() - (editing.get(el) || 0) < 2500) return;
  el.value = digits === undefined ? v : Number(v).toFixed(digits);
}
function stateClass(el, cls, text) { el.className = "state " + cls; el.textContent = text; }
function chip(el, cls) { el.classList.remove("ok", "warn", "bad"); if (cls) el.classList.add(cls); }
function fmtTorr(t) {
  if (t === null || t === undefined) return "–";
  const e = Math.floor(Math.log10(t)), m = t / 10 ** e;
  return `${m.toFixed(1)}e${e} Torr`;
}
function fmtLen(mm) {
  if (mm >= 1) return `${+mm.toPrecision(3)} mm`;
  if (mm >= 1e-3) return `${+(mm * 1e3).toPrecision(3)} µm`;
  return `${+(mm * 1e6).toPrecision(3)} nm`;
}
function fmtMag(m) { return m >= 1000 ? `${+(m / 1000).toPrecision(3)} kx` : `${Math.round(m)} x`; }
async function confirmDlg(title, text, okText = "Confirm") {
  $("dlgTitle").textContent = title; $("dlgText").textContent = text; $("dlgOk").textContent = okText;
  $("dlg").showModal();
  return new Promise((res) => $("dlg").addEventListener("close", () => res($("dlg").returnValue === "ok"), { once: true }));
}

// ---------------------------------------------------------------- control box connection
// The bridge owns the USB port. The button releases it (so another program, e.g. a firmware
// upload, can open it) or asks the bridge to connect again.
$("btnBox").onclick = async () => {
  if (!box.bridgeUp) { toast("The bridge is not running: start python webui/bridge.py"); return; }
  if (box.connected) {
    if (await confirmDlg("Release the control box?", "The bridge closes its USB port, for every page and script, so another program can use it. The microscope keeps running.", "Release")) box.release();
    return;
  }
  box.reconnect();
};
function boxChip() {
  const i = box.info();
  chip($("btnBox"), box.connected ? "ok" : i.bridge && i.box === "searching" ? "warn" : "bad");
  $("btnBox").title = !i.bridge ? "Bridge not running (python webui/bridge.py)" :
    box.connected ? `Control box via the bridge: ${i.msg}. Click to release the USB port.` :
    i.box === "off" ? "Released: click to connect again" : `Control box: ${i.box}${i.msg ? " - " + i.msg : ""}`;
}
box.addEventListener("bridge", () => { boxChip(); render(); });
box.addEventListener("link", (e) => {
  boxChip();
  if (e.detail.connected) onBoxConnected();
  else { st = null; render(); }
});
async function onBoxConnected() {
  try {
    const g = await box.cmd("get stg.joy_gain");
    $("slJoy").value = Math.log2(g.value);
    for (const [id, name] of [["inShX", "op.shift_x"], ["inShY", "op.shift_y"]]) $(id).value = (await box.cmd(`get ${name}`)).value;
  } catch {}
  if (!$("dev").hidden) loadSettings();
}
box.addEventListener("status", (e) => { st = e.detail; render(); if (!$("dev").hidden && devTab === "status") $("statusJson").textContent = JSON.stringify(st, null, 2); });
box.addEventListener("event", (e) => {
  const m = e.detail;
  if (m.lvl === "fault" || m.lvl === "warn") toast(`${m.src}: ${m.msg}`);   // all events: Developer → traffic
  if ($("trEvents").checked) trafficLine(`[${m.lvl}] ${m.src}: ${m.msg}`, m.lvl === "info" || m.lvl === "debug" ? "ev" : m.lvl);
});
box.addEventListener("trace", (e) => { const m = e.detail; trafficLine(`${m.l.padEnd(3)} ${m.d} ${m.s}`, m.l); });
box.addEventListener("sent", (e) => { if ($("trUsb").checked) trafficLine(`usb > ${e.detail.text}`, "usb"); });
box.addEventListener("reply", (e) => { if ($("trUsb").checked) trafficLine(`usb < ${JSON.stringify(e.detail.reply)}`, "rep"); });

// ---------------------------------------------------------------- status rendering
function render() {
  const on = !!st;
  for (const b of document.querySelectorAll(".sidebar button, .sidebar input, .sidebar select, .detbar input")) b.disabled = !on;
  // Boards found power-cycled after a restart of the control box wait for Initialize.
  const ini = st && st.init;
  const fresh = ini ? [["eht", "EHT"], ["stg", "stage/vacuum"], ["vp", "VP"], ["eo", "EO"]].filter(([k]) => ini[k] === "needs init").map(([, n]) => n) : [];
  $("btnInit").hidden = !(ini && ini.need);
  $("btnInit").title = fresh.length ? `Power-cycled, waiting for their start-up sequence: ${fresh.join(", ")}` : "";
  if (!st) {
    for (const id of ["chipVacTxt", "chipBeamTxt", "chipModeTxt"]) $(id).textContent = "–";
    for (const id of ["chipVac", "chipBeam"]) chip($(id), null);
    $("activity").textContent = !box.bridgeUp ? "Bridge not running: start python webui/bridge.py, then reload" :
      box.connected ? "" : box.boxState === "off" ? "Control box released: click Control box to connect" :
      `Control box ${box.boxState}${box.boxMsg ? ": " + box.boxMsg : ""}`;
    return;
  }
  const { vac, vp, eht, stg, eo, sys } = st;

  // App bar
  const vsys = vacSystemState(st);
  const vacTxt = vsys.text;
  $("chipVacTxt").textContent = vacTxt;
  chip($("chipVac"), vsys.cls === "ok" ? "ok" : vsys.cls === "bad" ? "bad" : "warn");
  const beamTxt = { on: `On · ${(+eht.kv).toFixed(1)} kV`, off: "Off", cooling: "Off · cooling", starting: "Starting", stopping: "Stopping", eht_off: "EHT off · fil. lit" }[eht.beam] || eht.beam;
  $("chipBeamTxt").textContent = beamTxt;
  chip($("chipBeam"), eht.beam === "on" ? "ok" : eht.beam === "off" ? null : "warn");
  const inVp = vp.link && vp.st >= 7 && vp.st <= 11;
  $("chipModeTxt").textContent = !vp.link ? "VP ?" : inVp ? `VP ${Math.round(vp.pa)} Pa` : "High vacuum";
  $("activity").textContent = $("activity").dataset.job || sys.act || eht.act || "";

  // Vacuum card
  stateClass($("vacState"), !vac.link ? "bad" : inVp ? "warn" : "", !vac.link ? "No link" : inVp ? "VP mode" : vac.st === "NSP" ? "At air" : "HV mode");
  $("vacSys").className = "vacsys " + vsys.cls + (vsys.busy ? " busy" : "");
  $("vacSysTxt").textContent = vsys.text;
  $("vacSysSub").textContent = vsys.sub;
  // Column: Penning (stage/vacuum controller). Chamber: Pirani on the VP controller, shown at all times.
  $("vacPress").textContent = !vac.link ? "–" : vac.torr !== null ? fmtTorr(vac.torr) : vac.st === "NSP" ? "Atmosphere" : "gauge off";
  $("vacPressSub").textContent = vac.link ? `Penning · raw ${vac.raw}` : "Penning · no link";
  $("vpPress").textContent = !vp.link ? "–" : fmtPa(vp.pa, vp.gauge);
  $("vpPressSub").textContent = vp.link ? `Pirani · ${vp.gauge} counts` : "Pirani · no link";
  $("btnPump").disabled = !(vac.link && vac.st === "NSP" && sys.op === "none");
  $("btnVent").disabled = !(vac.link && vac.st !== "NSP" && vac.st !== "WVT" && (sys.op === "none" || sys.op === "pump"));
  for (const b of $("segVp").children) {
    b.classList.toggle("on", (b.dataset.vp === "vp") === inVp);
    b.disabled = !vp.hs || !vac.ready || sys.op !== "none";
  }
  setVal($("inVpPa"), vp.tgt);

  // Beam card
  const bb = $("btnBeam");
  const busy = eht.beam === "starting" || eht.beam === "stopping";
  bb.textContent = eht.beam === "on" ? "Beam off" : eht.beam === "starting" ? "Starting…  (click to stop)" : eht.beam === "stopping" ? "Stopping…" : "Beam on";
  bb.className = "beam" + (eht.beam === "on" ? " off" : "") + (busy ? " busy" : "");
  bb.disabled = eht.beam === "stopping";
  $("beamProg").classList.toggle("on", busy || (sys.op !== "none" && sys.op !== "pump"));
  stateClass($("beamState"), eht.beam === "on" ? "ok" : !eht.link ? "bad" : eht.beam === "off" ? "" : "warn",
    !eht.link ? "No link" : eht.beam === "cooling" ? `Cooling ${Math.ceil(eht.cool)} s` : beamTxt);
  setVal($("inKv"), eht.kvset, 1);
  setVal($("inEmis"), eht.emis); setVal($("slEmis"), eht.emis);
  setVal($("inFil"), eht.filset); setVal($("slFil"), eht.filset);
  // Target in the boxes, what the supply is being sent now on the right ("actual"; the link has no read-back).
  const act = (v, unit, d = 0) => eht.link && v !== undefined ? `now ${(+v).toFixed(d)} ${unit}` : "–";
  $("actKv").textContent = act(eht.kvout ?? (eht.beam === "on" ? eht.kv : 0), "kV", 2);
  $("actEmis").textContent = act(eht.emisout, "µA");
  $("actFil").textContent = act(eht.fil, "mA");
  setVal($("inColl"), eht.coll); setVal($("slColl"), eht.coll);
  // Probe current (Optibeam is always on): logarithmic slider over the calibrated range.
  if (eo.pcmax > 0) { probeRange = [eo.pcmin, eo.pcmax]; $("inProbe").min = eo.pcmin; $("inProbe").max = eo.pcmax; }
  setVal($("inProbe"), eo.probe !== undefined ? +(+eo.probe).toPrecision(4) : undefined);
  setVal($("slProbe"), eo.probe !== undefined ? probeToSlider(eo.probe) : undefined);
  const obNames = ["normal", "depth", "auto"];
  for (const b of $("segObeam").children) b.classList.toggle("on", b.dataset.ob === obNames[eo.obmode]);
  for (const b of $("segAp").children) b.classList.toggle("on", +b.dataset.ap === +eo.ap);
  $("slProbe").disabled = $("inProbe").disabled = eo.obmode === 2;   // Auto resolution picks the current
  for (const b of $("kvPresets").children) b.classList.toggle("on", +b.dataset.kv === +eht.kvset);

  // Image card
  stateClass($("eoState"), eo.link ? "ok" : "warn", eo.link ? `${eo.mode} scan` : "EO link ?");
  setVal($("inMag"), Math.round(eo.mag)); setVal($("slMag"), magToSlider(eo.mag));
  setVal($("slFocus"), eo.wd); setVal($("inFocus"), eo.wd, 3);
  if (performance.now() - (editing.get($("xyStig")) || 0) > 2500) showStig(eo.stigx, eo.stigy);
  setVal($("slPmt"), eht.pm1); setVal($("inPmt"), eht.pm1);
  if (performance.now() - (editing.get($("btnWobble")) || 0) > 2500) showWobble(eo.wob > 0);
  if (eo.wob > 0) { setVal($("slWob"), eo.wob); $("oWob").textContent = `${Math.round(eo.wob)} %`; }
  if (eo.wobfast !== undefined) for (const b of $("segWobSpeed").children) b.classList.toggle("on", +b.dataset.fast === eo.wobfast);
  setVal($("inRot"), eo.rot); setVal($("inTilt"), eo.tilt);

  // Stage card
  for (let a = 0; a < 5; a++) $("ax" + a).textContent = stg.valid && stg.pos[a] !== null ? stg.pos[a].toFixed(a < 3 ? 3 : 2) : "–";
  stateClass($("stgState"), !vac.link ? "bad" : stg.homing ? "warn" : stg.homed ? (stg.lim ? "warn" : "ok") : "warn",
    !vac.link ? "No link" : stg.homing ? "Initialising" : !stg.homed ? "Not initialised" : stg.lim ? "On limit" : stg.mv ? "Moving" : "Ready");

  updateDatabar();
  if (obiState.demo) worker.postMessage({ type: "config", cfg: liveCfg() });
}

// One plain-language state for the whole vacuum system: stage/vacuum controller state,
// VP controller state and the running sequence combined.
function vacSystemState(s) {
  const { vac, vp, sys } = s;
  const vpName = vp.link ? `VP controller: ${vp.name} (${vp.st})` : "VP controller: no link";
  const R = (text, cls, sub = vpName, busy = false) => ({ text, cls, sub, busy });
  if (!vac.link) return R("No link", "bad", "Stage/vacuum controller not answering");
  if (!vac.cfg && s.init && s.init.stg === "needs init") return R("Needs Initialize", "warn", "Stage/vacuum controller was power-cycled: press Initialize boards");
  if (!vac.cfg) return R("Starting up", "warn", s.init && s.init.stg === "initializing" ? "Configuring the stage/vacuum controller" : "Checking the stage/vacuum controller", true);
  // A sequence that is still taking the beam off / cooling the filament comes first.
  const act = sys.act || "";
  if (sys.op === "vent" && vac.st !== "WVT" && vac.st !== "NSP") return R("Preparing to vent", "warn", act, true);
  if (sys.op === "vp_enter" && !(vp.st >= 7)) return R("Preparing for VP", "warn", act, true);
  if (sys.op === "vp_exit" && !(vp.st >= 10 || vp.st === 4)) return R("Preparing for HV", "warn", act, true);
  if (sys.op === "vp_target" && vp.st === 9) return R("Changing VP pressure", "warn", act, true);
  switch (vac.st) {
    case "WVT": return R("Venting", "warn", "Vent valve open", true);
    case "NSP": return R("Vented (idle)", "", "Chamber at air");
    case "WTUS": return R("Pumping", "warn", "Waiting for turbo speed", true);
    case "WP": return R("Pumping", "warn", "Waiting for the Penning gauge", true);
    case "SP": return R("Pumping", "warn", "Penning reading, not yet ready", true);
    case "SPE": return R("Gauge error", "bad", "Penning gauge error");
  }
  if (vac.st !== "SPVR") return R(vac.txt, "warn");
  if (!vp.link) return R("HV ready", "ok", vpName);
  switch (vp.st) {
    case 7: case 8: return R("Going to VP", "warn", `${vpName} · target ${vp.tgt} Pa`, true);
    case 9: return R("VP ready", "ok", `${vpName} · target ${vp.tgt} Pa`);
    case 10: case 11: case 4: return R("Going to HV", "warn", vpName, true);
    case 0: return R("HV ready", "warn", "VP controller in POWER_UP: handshaking");
    default: return R("HV ready", "ok", vpName);
  }
}

// Chamber pressure from the Pirani: ~0 Pa below its range (high vacuum), capped at the top of the table at air.
function fmtPa(pa, counts) {
  if (counts >= 1880) return "Atmosphere";
  if (pa < 1) return "< 1 Pa";
  return pa < 10 ? `${pa.toFixed(1)} Pa` : `${Math.round(pa)} Pa`;
}

function hfwMm() { return (st ? prefs.hfw1 / st.eo.mag : NaN); }
function updateDatabar() {
  const hfw = hfwMm();
  $("dbHfw").textContent = isFinite(hfw) ? fmtLen(hfw) : "–";
  $("dbMag").textContent = st ? fmtMag(st.eo.mag) : "–";
  $("dbKv").textContent = st ? `${(+st.eht.kvset).toFixed(1)} kV` : "–";
  $("dbWd").textContent = st ? `${st.eo.wd} mm` : "–";
  $("dbVac").textContent = st ? (st.vp.link && st.vp.st >= 7 && st.vp.st <= 11 ? `VP ${Math.round(st.vp.pa)} Pa` : st.vac.torr ? fmtTorr(st.vac.torr) : st.vac.txt) : "–";
  $("dbDwell").textContent = `${((win.on ? +prefs.winDwell : +prefs.speed) / 1000).toPrecision(2)} µs`;
  $("dbPix").textContent = win.on && win.geom ? `${win.geom.w}×${win.geom.h} window` : lastFrame ? `${lastFrame.w}×${lastFrame.h}` : prefs.res.replace("x", "×");
  $("dbDate").textContent = new Date().toLocaleDateString();
  drawScalebar();
}

function drawScalebar() {
  const sb = $("scalebar");
  const zoomedView = win.on && win.geom && win.shown === "zoomed";
  const hfw = hfwMm() * (zoomedView ? win.geom.rect.w : 1);
  if (!lastFrame || !isFinite(hfw)) { sb.style.display = "none"; return; }
  const r = viewer.imageRect();
  const target = hfw * 0.2, p = 10 ** Math.floor(Math.log10(target));
  const nice = [1, 2, 5].map(k => k * p).filter(v => v <= target).pop() || p;
  sb.style.display = "flex";
  sb.querySelector(".bar").style.width = `${(nice / hfw) * r.w}px`;
  sb.querySelector("span").textContent = fmtLen(nice);
  sb.style.left = `${r.x + 16}px`;
  sb.style.top = `${r.y + r.h - 40}px`;
}
addEventListener("resize", drawScalebar);
setInterval(() => { $("clock").textContent = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }); }, 1000);

// ---------------------------------------------------------------- operator controls
$("btnInit").onclick = () => {
  const ini = st && st.init;
  const names = ini ? [["eht", "EHT set"], ["stg", "stage/vacuum controller"], ["vp", "VP controller"], ["eo", "EO board"]].filter(([k]) => ini[k] === "needs init").map(([, n]) => n) : [];
  if (confirm(`Send the start-up sequence to: ${names.join(", ") || "the power-cycled boards"}?`)) sendQ("init");
};
$("btnPump").onclick = () => sendQ("pump");
$("btnVent").onclick = async () => {
  if (await confirmDlg("Vent the chamber?", "The beam goes off and the filament cools first, the stage lowers Z, then the chamber vents.", "Vent")) sendQ("vent");
};
for (const b of $("segVp").children) b.onclick = async () => {
  const wantVp = b.dataset.vp === "vp";
  const inVp = st && st.vp.st >= 7 && st.vp.st <= 11;
  if (wantVp === inVp) return;
  if (wantVp) {
    const pa = +$("inVpPa").value || st.vp.tgt;
    if (await confirmDlg("Enter variable pressure?", `Target ${pa} Pa. The beam goes off and the filament cools first.`, "Enter VP")) sendQ(`vp enter ${pa}`);
  } else if (await confirmDlg("Return to high vacuum?", "The beam goes off and the filament cools first.", "High vacuum")) sendQ("vp exit");
};
$("inVpPa").onchange = (e) => { touch(e.target); sendQ(`vp target ${e.target.value}`); };
$("btnBeam").onclick = () => {
  if (!st) return;
  const b = st.eht.beam;
  sendQ(b === "on" || b === "starting" || b === "eht_off" ? "beam off" : "beam on");
};
const numCmd = { inKv: "kv", inEmis: "emis", inFil: "fil", inColl: "coll", inRot: "rot", inTilt: "tilt" };
for (const [id, cmd] of Object.entries(numCmd)) $(id).onchange = (e) => { touch(e.target); sendQ(`${cmd} ${e.target.value}`); };
for (const b of document.querySelectorAll(".num .step")) b.onclick = () => {
  const inp = $(b.dataset.for);
  const v = b.dataset.mul ? +inp.value * +b.dataset.mul : +inp.value + +b.dataset.step * (+inp.step || 1);
  inp.value = +Math.min(+inp.max, Math.max(+inp.min, v)).toFixed(3);
  inp.dispatchEvent(new Event("change"));
};
for (const b of $("kvPresets").children) b.onclick = () => { $("inKv").value = b.dataset.kv; touch($("inKv")); sendQ(`kv ${b.dataset.kv}`); };
const shift = () => { touch($("inShX")); touch($("inShY")); sendQ(`shift ${$("inShX").value || 0} ${$("inShY").value || 0}`); };
$("inShX").onchange = shift; $("inShY").onchange = shift;

function sliderTo(id, out, fn) {
  $(id).oninput = (e) => { touch(e.target); $(out).textContent = e.target.value; fn(e.target.value); };
}
// Focus: the control is the working distance (the box sets the objective for it, as LEO-32 did).
function setFocusWd(wd, fromEl) {
  wd = Math.min(100, Math.max(2, +wd));            // 438VP: up to 100 mm (LEO-32 accepted 100 on 2026-11-15)
  for (const el of [$("slFocus"), $("inFocus")]) { touch(el); if (el !== fromEl) el.value = el === $("inFocus") ? wd.toFixed(3) : wd; }
  if (st) { st.eo.wd = +wd.toFixed(3); updateDatabar(); }
  sendLatest("wd", `wd ${wd.toFixed(3)}`);
}
$("slFocus").oninput = (e) => setFocusWd(e.target.value, e.target);
$("inFocus").onchange = (e) => setFocusWd(e.target.value, e.target);

// Fine adjustment: a spring-return jog strip. Dragging the handle changes the value in proportion to the drag;
// holding still holds the value. On release the handle springs back to the centre without changing the value,
// so the next drag continues from there and the control never runs out of travel like a slider.
// start() -> value when grabbed; apply(v0, dx) sets the value for a drag of dx pixels.
function makeJog(id, start, apply) {
  const jog = $(id), track = jog.querySelector(".jogtrack"), handle = jog.querySelector(".joghandle");
  let x0 = 0, v0 = 0;
  const place = (dx) => {
    const half = track.getBoundingClientRect().width / 2 - 16;
    handle.style.left = `calc(50% - 16px + ${Math.max(-half, Math.min(half, dx))}px)`;
  };
  track.addEventListener("pointerdown", (e) => {
    try { track.setPointerCapture(e.pointerId); } catch { /* synthetic pointer */ }
    jog.classList.add("active");
    const r = handle.getBoundingClientRect();
    x0 = e.clientX < r.left || e.clientX > r.right ? r.left + r.width / 2 : e.clientX;   // grab = no jump
    v0 = start();
    place(e.clientX - x0);
  });
  track.addEventListener("pointermove", (e) => {
    if (!jog.classList.contains("active")) return;
    const dx = e.clientX - x0;
    place(dx);
    apply(v0, dx);
  });
  const release = () => { jog.classList.remove("active"); place(0); };
  track.addEventListener("pointerup", release);
  track.addEventListener("pointercancel", release);
}
// Fine focus: prefs.fineFocusMm of WD per pixel at 100x and below, finer above (÷ mag/100); the gain is fixed
// when the handle is grabbed.
let fineFocusPerPx = 0;
makeJog("jogFocus", () => {
  fineFocusPerPx = Math.max(1e-6, +prefs.fineFocusMm * Math.min(1, 100 / Math.max(st ? st.eo.mag : 100, 1)));
  return st ? +st.eo.wd : +$("inFocus").value || 20;
}, (wd0, dx) => setFocusWd(wd0 + dx * fineFocusPerPx));

// Magnification: logarithmic slider over 10x..500000x, number box, fine jog (0.4 % per pixel).
const MAG = [10, 500000];
const magToSlider = (m) => Math.round(1000 * Math.log(m / MAG[0]) / Math.log(MAG[1] / MAG[0]));
const sliderToMag = (v) => MAG[0] * (MAG[1] / MAG[0]) ** (v / 1000);
function setMag(m, fromEl) {
  m = Math.round(Math.min(MAG[1], Math.max(MAG[0], +m)));
  for (const el of [$("slMag"), $("inMag")]) { touch(el); if (el !== fromEl) el.value = el === $("slMag") ? magToSlider(m) : m; }
  if (st) { st.eo.mag = m; updateDatabar(); }
  sendLatest("mag", `mag ${m}`);
}
$("slMag").oninput = (e) => setMag(sliderToMag(+e.target.value), e.target);
$("inMag").onchange = (e) => setMag(e.target.value, e.target);
makeJog("jogMag", () => (st ? +st.eo.mag : +$("inMag").value || 100), (m0, dx) => setMag(m0 * Math.exp(dx * 0.004)));
// Stigmator XY pad: drag anywhere and the dot follows the drag (relative, so grabbing never makes it jump);
// X right, Y up, full pad = full range (0..4095); "Fine" scales the movement down 10x.
const stig = { x: 2048, y: 2048, fine: false };
function showStig(x, y) {
  stig.x = x; stig.y = y;
  $("xyDot").style.left = `${(x / 4095) * 100}%`;
  $("xyDot").style.top = `${(1 - y / 4095) * 100}%`;
  $("oStig").textContent = `X ${x} · Y ${y}`;
}
showStig(2048, 2048);
(() => {
  const pad = $("xyStig");
  let p0 = null;
  pad.addEventListener("pointerdown", (e) => {
    try { pad.setPointerCapture(e.pointerId); } catch { /* synthetic pointer */ }
    p0 = { cx: e.clientX, cy: e.clientY, x: stig.x, y: stig.y };
    touch(pad);
  });
  pad.addEventListener("pointermove", (e) => {
    if (!p0) return;
    const g = 4095 / pad.getBoundingClientRect().width * (stig.fine ? 0.1 : 1);
    const x = Math.round(Math.min(4095, Math.max(0, p0.x + (e.clientX - p0.cx) * g)));
    const y = Math.round(Math.min(4095, Math.max(0, p0.y - (e.clientY - p0.cy) * g)));
    touch(pad);
    if (x === stig.x && y === stig.y) return;
    showStig(x, y);
    if (st) { st.eo.stigx = x; st.eo.stigy = y; }
    sendLatest("stig", `stig ${x} ${y}`);
  });
  const end = () => { p0 = null; };
  pad.addEventListener("pointerup", end);
  pad.addEventListener("pointercancel", end);
  $("btnStigFine").onclick = () => {
    stig.fine = !stig.fine;
    $("btnStigFine").classList.toggle("on", stig.fine); pad.classList.toggle("fine", stig.fine);
  };
})();
// Collector voltage: slider and number box, like the PMT voltage.
$("slColl").oninput = (e) => { touch(e.target); touch($("inColl")); $("inColl").value = e.target.value; sendLatest("coll", `coll ${e.target.value}`); };
$("inColl").addEventListener("change", (e) => { touch($("slColl")); $("slColl").value = e.target.value; });
// Emission and filament targets: slider and number box (the box ramps the filament itself).
for (const [sl, inp, cmd] of [["slEmis", "inEmis", "emis"], ["slFil", "inFil", "fil"]]) {
  $(sl).oninput = (e) => { touch(e.target); touch($(inp)); $(inp).value = e.target.value; sendLatest(cmd, `${cmd} ${e.target.value}`); };
  $(inp).addEventListener("change", (e) => { touch($(sl)); $(sl).value = e.target.value; });
}

// Probe current in pA; the slider is logarithmic over the range the box accepts (eo.pcmin..eo.pcmax).
let probeRange = [50, 1000];
const probeToSlider = (pa) => Math.round(1000 * Math.log(pa / probeRange[0]) / Math.log(probeRange[1] / probeRange[0]));
const sliderToProbe = (v) => probeRange[0] * (probeRange[1] / probeRange[0]) ** (v / 1000);
const fmtProbe = (pa) => +pa.toPrecision(pa < 100 ? 2 : 3);
$("slProbe").oninput = (e) => {
  touch(e.target); touch($("inProbe"));
  const pa = fmtProbe(sliderToProbe(+e.target.value));
  $("inProbe").value = pa;
  sendLatest("probe", `probe ${pa}`);
};
$("inProbe").onchange = (e) => {
  touch(e.target); touch($("slProbe"));
  const pa = Math.min(probeRange[1], Math.max(probeRange[0], +e.target.value));
  e.target.value = pa;
  $("slProbe").value = probeToSlider(pa);
  sendQ(`probe ${pa}`);
};

for (const b of $("segObeam").children) b.onclick = () => sendQ(`obeam ${b.dataset.ob}`);
for (const b of $("segAp").children) b.onclick = () => sendQ(`aperture ${b.dataset.ap}`);

// PMT voltage ("brightness" in LEO-32): PM HV channel 1 on the EHT set (.1 command), via the box's "bright".
$("slPmt").oninput = (e) => { touch(e.target); touch($("inPmt")); $("inPmt").value = e.target.value; sendLatest("bright", `bright ${e.target.value}`); };
$("inPmt").onchange = (e) => { touch(e.target); touch($("slPmt")); $("slPmt").value = e.target.value; sendQ(`bright ${e.target.value}`); };
// Focus wobble: the button toggles it; amount and speed are shown only while it is on.
function showWobble(on) { $("btnWobble").classList.toggle("on", on); $("wobPanel").hidden = !on; }
const wobSpeed = () => { const b = [...$("segWobSpeed").children].find((x) => x.classList.contains("on")); return !b || +b.dataset.fast ? "fast" : "slow"; };
const sendWobble = () => sendLatest("wobble", `wobble ${+$("slWob").value || prefs.wobPct} ${wobSpeed()}`);
setVal($("slWob"), prefs.wobPct); $("oWob").textContent = `${prefs.wobPct} %`;
$("btnWobble").onclick = () => {
  const on = !$("btnWobble").classList.contains("on");
  touch($("btnWobble")); showWobble(on);
  if (on) sendWobble(); else sendLatest("wobble", "wobble 0");
};
$("slWob").oninput = (e) => {
  touch(e.target); $("oWob").textContent = `${e.target.value} %`;
  prefs.wobPct = +e.target.value; savePrefs(); sendWobble();
};
for (const b of $("segWobSpeed").children) b.onclick = () => {
  for (const x of $("segWobSpeed").children) x.classList.toggle("on", x === b);
  sendWobble();
};
$("btnStigReset").onclick = () => { touch($("xyStig")); showStig(2048, 2048); sendQ("stig 2048 2048"); };

// Stage
$("selJog").value = prefs.jog;
$("selJog").onchange = (e) => { prefs.jog = e.target.value; savePrefs(); };
for (const b of document.querySelectorAll("[data-jog]")) b.onclick = () => {
  const [dx, dy] = b.dataset.jog.split(",").map(Number), s = +$("selJog").value;
  sendQ(`stage move ${dx * s} ${dy * s}`);
};
$("btnStageStop").onclick = () => sendQ("stage stop");
$("btnHome").onclick = async () => { if (await confirmDlg("Initialise the stage?", "Each axis drives to its home switch (Z first), then to the start position.", "Initialise")) sendQ("stage home"); };
$("btnGoto").onclick = () => {
  const v = ["gX", "gY", "gZ", "gT", "gR"].map(id => $(id).value.trim() === "" ? "-" : $(id).value);
  sendQ(`stage goto ${v.join(" ")}`);
};
$("slJoy").oninput = (e) => sendLatest("joy", `set stg.joy_gain ${(2 ** +e.target.value).toFixed(3)}`);

// ---------------------------------------------------------------- imaging
const parseRes = (s) => s.split("x").map(Number);
// Window geometry: a block of the live frame's own pixels (same pitch, same DAC step), so in
// place it simply updates that part of the live image. ix, iy, w, h in live-frame pixels.
function winGeom() {
  const [w, h] = parseRes(prefs.res);
  const S = Math.min(65535, Math.floor((16384 / Math.max(w, h)) * 256));
  const xs0 = (16384 - (w * S) / 256) / 2, ys0 = (16384 - (h * S) / 256) / 2;
  win.w = Math.max(8 / w, Math.min(1, win.w)); win.h = Math.max(8 / h, Math.min(1, win.h));
  const ww = Math.max(8, Math.min(w, Math.round(win.w * w))), wh = Math.max(8, Math.min(h, Math.round(win.h * h)));
  const ix = Math.max(0, Math.min(w - ww, Math.round(win.x * w))), iy = Math.max(0, Math.min(h - wh, Math.round(win.y * h)));
  return { w: ww, h: wh, full: { w, h, ix, iy },
           region: { xs: Math.round(xs0 + (ix * S) / 256), ys: Math.round(ys0 + (iy * S) / 256), step: S },
           rect: { x: ix / w, y: iy / h, w: ww / w, h: wh / h } };
}
function liveCfg() {
  const [w, h] = parseRes(prefs.res);
  if (win.on) {
    const g = win.geom = winGeom();
    return { w: g.w, h: g.h, bits: +prefs.bits, dwellNs: +prefs.winDwell, dwellUnitNs: +prefs.dwellUnit, extCtrl: prefs.extCtrl,
             region: g.region, rect: g.rect, full: g.full, win: true, mag: st ? st.eo.mag : 100, focus: st ? st.eo.focus : 2234 };
  }
  return { w, h, bits: +prefs.bits, dwellNs: +prefs.speed, dwellUnitNs: +prefs.dwellUnit, extCtrl: prefs.extCtrl,
           mag: st ? st.eo.mag : 100, focus: st ? st.eo.focus : 2234 };
}
// Dwell lists: every power-of-two number of OBI dwell units (125 ns each by default) up to the
// longest dwell OBI takes (65535 units). Values in ns; a stored value snaps to the nearest entry.
function fmtDwell(ns) { return ns < 1e6 ? `${+(ns / 1000).toPrecision(4)} µs` : `${+(ns / 1e6).toPrecision(4)} ms`; }
function fillDwell(sel, key) {
  const u = +prefs.dwellUnit || 125, counts = [];
  for (let c = 1; c <= 32768; c *= 2) counts.push(c);
  counts.push(65535);
  sel.innerHTML = counts.map((c) => `<option value="${c * u}">${fmtDwell(c * u)}</option>`).join("");
  const want = +prefs[key], best = counts.map((c) => c * u).reduce((a, b) => (Math.abs(b - want) < Math.abs(a - want) ? b : a));
  sel.value = String(best);
  if (String(best) !== String(prefs[key])) { prefs[key] = String(best); savePrefs(); }
}
function fillDwellLists() { fillDwell($("selSpeed"), "speed"); fillDwell($("selWinDwell"), "winDwell"); fillDwell($("selPhotoDwell"), "photoDwell"); }
fillDwellLists();
$("selRes").value = prefs.res; $("selPhoto").value = prefs.photo;
for (const [id, key] of [["selRes", "res"], ["selSpeed", "speed"], ["selPhoto", "photo"], ["selPhotoDwell", "photoDwell"]])
  $(id).onchange = (e) => { prefs[key] = e.target.value; savePrefs(); worker.postMessage({ type: "config", cfg: liveCfg() }); updateDatabar(); updatePhotoEst(); winInfo(); placeWinBox(); };
if (![...$("selPhoto").options].some((o) => o.value === prefs.photo)) $("selPhoto").value = prefs.photo = PREF_DEFAULTS.photo;

// Photo time estimate: pixels × dwell, with the dwell as the OBI will run it (a whole number
// of dwell units, at most 65535 of them).
function photoDwellNs() {
  const u = +prefs.dwellUnit || 125;
  return Math.max(1, Math.min(65535, Math.round(+prefs.photoDwell / u))) * u;
}
function photoSeconds() { const [w, h] = parseRes(prefs.photo); return (w * h * photoDwellNs()) / 1e9; }
function fmtDur(s) {
  if (s < 1) return `${Math.round(s * 1000)} ms`;
  if (s < 60) return `${s.toFixed(s < 10 ? 1 : 0)} s`;
  const m = Math.floor(s / 60), r = Math.round(s % 60);
  if (m < 60) return `${m} min ${String(r).padStart(2, "0")} s`;
  return `${Math.floor(m / 60)} h ${String(m % 60).padStart(2, "0")} min`;
}
function updatePhotoEst() {
  const [w, h] = parseRes(prefs.photo);
  const mb = (w * h * 2) / 1e6;
  $("photoEst").innerHTML = `≈ <b>${fmtDur(photoSeconds())}</b> per frame · ${(w * h / 1e6).toFixed(1)} Mpx · ${mb >= 10 ? Math.round(mb) : mb.toFixed(1)} MB 16-bit`;
}
updatePhotoEst();

// ---------------------------------------------------------------- focus window
function winInfo() {
  const g = winGeom(), u = +prefs.dwellUnit || 125;
  const t = (g.w * g.h * Math.max(1, Math.round(+prefs.winDwell / u)) * u) / 1e6;
  $("winInfo").textContent = `${g.w}×${g.h} px of ${g.full.w}×${g.full.h} · ≈ ${t < 10 ? t.toFixed(1) : Math.round(t)} ms/frame`;
  $("winInfo").title = "Pixels in the window (at the live resolution) and scan time per window frame";
}
function placeWinBox() {
  const box = $("winBox");
  if (!win.on || !win.geom || win.shown === "zoomed" || !lastFrame) { box.style.display = "none"; return; }
  const r = viewer.imageRect(), q = win.geom.rect;
  Object.assign(box.style, { display: "block", left: `${r.x + q.x * r.w}px`, top: `${r.y + q.y * r.h}px`, width: `${q.w * r.w}px`, height: `${q.h * r.h}px` });
}
function setWin(on) {
  win.on = on;
  $("btnWin").classList.toggle("on", on);
  $("btnWin").textContent = on ? "◫ Window on" : "◫ Focus window";
  if (!on) {
    win.geom = null; win.shown = null;
    if (lastFrame) viewer.setFrame(lastFrame.w, lastFrame.h, lastFrame.bits, lastFrame.data);
  }
  worker.postMessage({ type: "config", cfg: liveCfg() });
  if (on && !live) startLive(); else worker.postMessage({ type: "restart" });
  placeWinBox(); updateDatabar(); winInfo();
}
function winChanged() {
  worker.postMessage({ type: "config", cfg: liveCfg() });
  placeWinBox(); updateDatabar(); winInfo();
}
$("btnWin").onclick = () => setWin(!win.on);
for (const [id, key] of [["selWinDwell", "winDwell"], ["selWinView", "winView"]]) {
  if (![...$(id).options].some((o) => o.value === prefs[key])) prefs[key] = PREF_DEFAULTS[key];
  $(id).value = prefs[key];
  $(id).onchange = (e) => {
    prefs[key] = e.target.value; savePrefs();
    if (key === "winView" && win.on) {
      win.shown = null;
      if (prefs.winView === "inset" && lastFrame) viewer.setFrame(lastFrame.w, lastFrame.h, lastFrame.bits, lastFrame.data);
    }
    winChanged();
    if (win.on && key === "winDwell") worker.postMessage({ type: "restart" });
  };
}
// Drag the window box to move it, or a corner to resize it (inset view). The opposite corner stays put.
$("winBox").addEventListener("pointerdown", (e) => {
  if (e.button !== 0) return;
  e.preventDefault(); e.stopPropagation();
  const box = $("winBox"), r = viewer.imageRect(), x0 = e.clientX, y0 = e.clientY;
  const s0 = { x: win.x, y: win.y, w: win.w, h: win.h };
  const c = e.target.dataset.c || "";                 // "nw" "ne" "sw" "se" or "" = move
  box.setPointerCapture(e.pointerId);
  const move = (ev) => {
    const dx = (ev.clientX - x0) / r.w, dy = (ev.clientY - y0) / r.h;
    if (!c) { win.x = s0.x + dx; win.y = s0.y + dy; }
    else {
      let x1 = s0.x, y1 = s0.y, x2 = s0.x + s0.w, y2 = s0.y + s0.h;
      if (c.includes("w")) x1 = Math.min(x2 - 0.02, Math.max(0, x1 + dx)); else x2 = Math.max(x1 + 0.02, Math.min(1, x2 + dx));
      if (c.includes("n")) y1 = Math.min(y2 - 0.02, Math.max(0, y1 + dy)); else y2 = Math.max(y1 + 0.02, Math.min(1, y2 + dy));
      Object.assign(win, { x: x1, y: y1, w: x2 - x1, h: y2 - y1 });
    }
    winChanged();
  };
  const up = () => {
    box.removeEventListener("pointermove", move); box.removeEventListener("pointerup", up); box.removeEventListener("pointercancel", up);
    if (c) worker.postMessage({ type: "restart" });   // new size: drop the frames queued at the old one
  };
  box.addEventListener("pointermove", move); box.addEventListener("pointerup", up); box.addEventListener("pointercancel", up);
});
// Shift+click on the image centres the window there.
$("viewport").addEventListener("click", (e) => {
  if (!win.on || !e.shiftKey || !lastFrame || win.shown === "zoomed") return;
  const r = viewer.imageRect(), b = $("canvas").getBoundingClientRect();
  win.x = (e.clientX - b.left - r.x) / r.w - win.w / 2; win.y = (e.clientY - b.top - r.y) / r.h - win.h / 2; winChanged();
});
addEventListener("keydown", (e) => {
  if (e.key === "Escape" && win.on && !/INPUT|SELECT|TEXTAREA/.test(document.activeElement?.tagName || "")) setWin(false);
});
new ResizeObserver(() => placeWinBox()).observe($("viewport"));
winInfo();

// OBI wedge watchdog: scanning live with OBI connected, but no frame for several frame times
// (at least 8 s) means the gateware is probably wedged (connected, no data). The bridge records
// it and restarts OBI with the bitstream reloaded; the worker reconnects by itself afterwards.
setInterval(() => {
  if (!live || capturing || !obiState.obi || obiState.demo) return;
  const c = liveCfg(), frameS = (c.w * c.h * c.dwellNs) / 1e9;
  const waited = (performance.now() - frameClock) / 1000, limit = Math.max(8, 3 * frameS + 5);
  if (waited < limit || performance.now() - stallReported < 65000) return;
  stallReported = performance.now();
  toast(`No image from OBI for ${waited.toFixed(0)} s although it is connected: asking the bridge to restart it`, true);
  fetch("/api/obi/stalled", { method: "POST", body: JSON.stringify({ waited_s: waited, frame_s: frameS,
    cfg: `${c.w}x${c.h} ${fmtDwell(c.dwellNs)}${c.win ? " window" : ""}` }) })
    .then((r) => r.json()).then((r) => { if (!r.ok) toast(`OBI restart not done: ${r.err}`); })
    .catch((e) => toast(`OBI restart request failed: ${e.message}`));
}, 1000);

async function startLive() {
  if (prefs.scanExt && st && st.eo.mode !== "external") await send("scan ext").catch(() => {});
  live = true;
  worker.postMessage({ type: "start", cfg: liveCfg() });
  updateScanButtons();
}
function stopLive() { live = false; worker.postMessage({ type: "stop" }); updateScanButtons(); }
function updateScanButtons() {
  $("btnLive").classList.toggle("on", live); $("btnFreeze").classList.toggle("on", !live);
  $("emptyMsg").innerHTML = obiState.demo ? "Demo image source: press <b>Live</b>." :
    !obiState.bridge ? "Start <code>python webui/bridge.py</code> (it relays the OBI data to this page)." :
    !obiState.obi ? "Bridge running; waiting for the OBI applet (TCP 2224)." : "Press <b>Live</b> to start scanning.";
}
$("btnLive").onclick = startLive;
$("btnFreeze").onclick = stopLive;
$("btnCapture").onclick = () => {
  if (capturing) return;
  const [w, h] = parseRes(prefs.photo);
  capturing = true; resumeLive = live;
  if (live) stopLive();
  $("btnCapture").textContent = "◉ Capturing…";
  // Countdown on the button from the estimate (the frame arrives when the scan ends).
  const total = photoSeconds(), t0 = performance.now();
  clearInterval(captureTimer);
  if (total >= 2) captureTimer = setInterval(() => {
    if (!capturing) { clearInterval(captureTimer); return; }
    const left = total - (performance.now() - t0) / 1000;
    $("btnCapture").textContent = left > 0 ? `◉ Capturing… ${left < 60 ? Math.ceil(left) + " s" : fmtDur(left)} left` : "◉ Capturing… finishing";
  }, 500);
  worker.postMessage({ type: "single", cfg: { w, h, bits: 16, dwellNs: +prefs.photoDwell, dwellUnitNs: +prefs.dwellUnit, mag: st ? st.eo.mag : 100, focus: st ? st.eo.focus : 2234 } });
};

// ---------------------------------------------------------------- histogram and black / white levels
// Raw detector values over the full 16-bit range (8-bit frames are placed at value * 256).
// The two lines are the black and white levels, as fractions of full scale; they set the
// display window and are applied to saved images.
const hist = { lo: +prefs.histLo, hi: +prefs.histHi, bins: new Float32Array(256), drag: null };
const HIST_MIN_GAP = 1 / 256;

function computeHist(f) {
  const a = f.bits === 16 ? new Uint16Array(f.data) : new Uint8Array(f.data);
  const shift = f.bits === 16 ? 8 : 0, b = new Uint32Array(256);
  const stride = Math.max(1, Math.floor(a.length / 262144));
  for (let i = 0; i < a.length; i += stride) b[a[i] >> shift]++;
  let max = 1;
  for (let i = 0; i < 256; i++) if (b[i] > max) max = b[i];
  for (let i = 0; i < 256; i++) hist.bins[i] = Math.sqrt(b[i] / max);   // sqrt keeps small peaks visible
}

function drawHist() {
  const c = $("hist"), dpr = devicePixelRatio || 1;
  const W = Math.round(c.clientWidth * dpr), H = Math.round(c.clientHeight * dpr);
  if (!W || !H) return;
  if (c.width !== W || c.height !== H) { c.width = W; c.height = H; }
  const g = c.getContext("2d");
  g.clearRect(0, 0, W, H);
  const x0 = hist.lo * W, x1 = hist.hi * W;
  g.fillStyle = "rgba(56, 189, 248, 0.13)";
  g.fillRect(x0, 0, x1 - x0, H);
  g.fillStyle = "#8592a3";
  const bw = W / 256;
  for (let i = 0; i < 256; i++) {
    const h = hist.bins[i] * (H - 4);
    if (h > 0) g.fillRect(i * bw, H - h, Math.max(1, bw - 0.5 * dpr), h);
  }
  g.fillStyle = "#38bdf8";
  for (const x of [x0, x1]) g.fillRect(Math.round(x - dpr), 0, 2 * dpr, H);
  g.beginPath();                                       // grab handles at the top of each line
  for (const x of [x0, x1]) { g.moveTo(x - 5 * dpr, 0); g.lineTo(x + 5 * dpr, 0); g.lineTo(x, 7 * dpr); }
  g.fill();
}

function applyLevels(save) {
  viewer.setWindow(hist.lo, hist.hi);
  drawHist();
  if (save) { prefs.histLo = hist.lo; prefs.histHi = hist.hi; savePrefs(); }
}

{
  const c = $("hist");
  const frac = (e) => { const r = c.getBoundingClientRect(); return Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)); };
  const near = (e) => {
    const r = c.getBoundingClientRect(), px = e.clientX - r.left;
    const d0 = Math.abs(px - hist.lo * r.width), d1 = Math.abs(px - hist.hi * r.width);
    if (Math.min(d0, d1) <= 7) return d0 <= d1 ? "lo" : "hi";
    const f = frac(e);
    return f > hist.lo && f < hist.hi ? "both" : null;
  };
  c.addEventListener("pointermove", (e) => {
    if (!hist.drag) { const n = near(e); c.style.cursor = n === "both" ? "grab" : n ? "ew-resize" : "default"; return; }
    const f = frac(e);
    if (hist.drag.what === "lo") hist.lo = Math.min(f, hist.hi - HIST_MIN_GAP);
    else if (hist.drag.what === "hi") hist.hi = Math.max(f, hist.lo + HIST_MIN_GAP);
    else {
      const w = hist.drag.hi - hist.drag.lo;
      const lo = Math.min(1 - w, Math.max(0, hist.drag.lo + f - hist.drag.f));
      hist.lo = lo; hist.hi = lo + w;
    }
    applyLevels(false);
  });
  c.addEventListener("pointerdown", (e) => {
    const what = near(e);
    if (!what) return;
    hist.drag = { what, f: frac(e), lo: hist.lo, hi: hist.hi };
    c.setPointerCapture(e.pointerId);
    if (what === "both") c.style.cursor = "grabbing";
  });
  const end = () => { if (hist.drag) { hist.drag = null; applyLevels(true); } };
  c.addEventListener("pointerup", end);
  c.addEventListener("pointercancel", end);
  new ResizeObserver(drawHist).observe(c);
}
applyLevels(false);

// Black / white levels applied to the pixel data of a saved image (same mapping as the display).
function levelled(data, bits) {
  const max = bits === 16 ? 65535 : 255;
  const src = bits === 16 ? new Uint16Array(data) : new Uint8Array(data);
  const out = bits === 16 ? new Uint16Array(src.length) : new Uint8Array(src.length);
  const lo = hist.lo * max, k = max / Math.max((hist.hi - hist.lo) * max, 1e-9);
  for (let i = 0; i < src.length; i++) { const v = (src[i] - lo) * k; out[i] = v <= 0 ? 0 : v >= max ? max : v + 0.5; }
  return out.buffer;
}

// In place: copy the window's pixels into the live image (lastFrame) at their position and
// update just that part of the displayed texture.
function paintWindow(m) {
  const g = m.meta.full;
  if (!lastFrame || lastFrame.w !== g.w || lastFrame.h !== g.h || lastFrame.bits !== m.bits) {
    lastFrame = { w: g.w, h: g.h, bits: m.bits, data: new ArrayBuffer(g.w * g.h * (m.bits / 8)) };   // black until scanned
    win.shown = null;
  }
  const T = m.bits === 16 ? Uint16Array : Uint8Array, dst = new T(lastFrame.data), src = new T(m.data);
  for (let y = 0; y < m.h; y++) dst.set(src.subarray(y * m.w, (y + 1) * m.w), (g.iy + y) * g.w + g.ix);
  if (win.shown !== "inset" || viewer.w !== g.w || viewer.h !== g.h) viewer.setFrame(g.w, g.h, m.bits, lastFrame.data);
  else viewer.subImage(g.ix, g.iy, m.w, m.h, m.bits, m.data);
}

let fpsCount = 0;
worker.onmessage = async (ev) => {
  const m = ev.data;
  if (m.type === "frame") {
    frameClock = performance.now();
    const f = { w: m.w, h: m.h, bits: m.bits, data: m.data };
    if (m.meta && m.meta.win) {
      if (!win.on) return;                                 // stale frame from before leaving the window
      if (prefs.winView === "zoomed") { viewer.setFrame(m.w, m.h, m.bits, m.data); win.shown = "zoomed"; }
      else { paintWindow(m); win.shown = "inset"; }
      placeWinBox();
    } else {
      lastFrame = f;
      if (!win.on || win.shown !== "zoomed") viewer.setFrame(m.w, m.h, m.bits, m.data);
    }
    computeHist(f);
    drawHist();
    $("empty").style.display = "none";
    fpsCount++;
    $("obiLast").textContent = `${m.w}×${m.h}${m.meta && m.meta.win ? " window" : ""}, ${m.bits} bit, ${m.ms.toFixed(0)} ms`;
    updateDatabar();
    if (m.single) await saveCapture(m);
  } else if (m.type === "single-failed") {
    capturing = false; $("btnCapture").textContent = "◉ Capture"; toast("Capture failed: OBI connection lost");
  } else if (m.type === "status") {
    frameClock = performance.now();
    obiState = { bridge: m.bridge, obi: m.obi, demo: !!m.demo || prefs.demo };
    chip($("lnkObi"), obiState.demo ? "warn" : m.obi ? "ok" : m.bridge ? "warn" : "bad");
    $("lnkObi").lastChild.textContent = obiState.demo ? "OBI (demo)" : "OBI";
    $("obiBridge").textContent = obiState.demo ? "demo source" : m.bridge ? "connected" : "not running";
    $("obiApplet").textContent = obiState.demo ? "–" : m.obi ? `connected ${m.msg || ""}` : (m.msg || "not connected");
    updateScanButtons();
  } else if (m.type === "stats") {
    $("obiFps").textContent = m.fps.toFixed(1); $("obiRate").textContent = `${m.mbps.toFixed(1)} MB/s`; $("obiResync").textContent = m.resyncs;
    $("dbFps").textContent = live ? `${m.fps.toFixed(1)} fps` : "frozen";
  } else if (m.type === "log") {
    trafficLine(`obi ${m.msg}`, m.lvl === "warn" ? "warn" : "ev");
  }
};

async function saveCapture(m) {
  capturing = false;
  $("btnCapture").textContent = "◉ Capture";
  const t = new Date();
  const meta = {
    instrument: "LEO 438VP", date: t.toISOString(), width: m.w, height: m.h, bits: m.bits,
    dwell_ns: m.meta.dwellNs, hfw_mm: hfwMm(), pixel_nm: (hfwMm() / m.w) * 1e6,
    kv: st?.eht.kvset, emission_ua: st?.eht.emis, mag: st?.eo.mag, wd_mm: st?.eo.wd, rotation_deg: st?.eo.rot,
    focus: st?.eo.focus, stig: [st?.eo.stigx, st?.eo.stigy], pmt_voltage: st?.eht.pm1,
    vacuum: st?.vac.st, pressure_torr: st?.vac.torr, vp_pa: st && st.vp.st >= 7 && st.vp.st <= 11 ? st.vp.pa : null,
    stage_mm_deg: st?.stg.pos, collector_v: st?.eht.coll, probe_current_pa: st?.eo.probe, demo: !!m.demo,
    black_level_16bit: Math.round(hist.lo * 65535), white_level_16bit: Math.round(hist.hi * 65535),
  };
  const desc = Object.entries(meta).map(([k, v]) => `${k}=${Array.isArray(v) ? v.join(",") : v}`).join("\n");
  const blob = encodeTiff(m.w, m.h, m.bits, levelled(m.data, m.bits), desc);
  const name = `LEO_${t.toISOString().slice(0, 19).replace(/[:T]/g, "-")}_${fmtMag(st ? st.eo.mag : 0).replace(" ", "")}.tif`;
  try {
    if (window.showSaveFilePicker) {
      const h = await showSaveFilePicker({ suggestedName: name, types: [{ description: "TIFF image", accept: { "image/tiff": [".tif"] } }] });
      const w = await h.createWritable(); await w.write(blob); await w.close();
    } else {
      const a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = name; a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 5000);
    }
    toast(`Saved ${name}`, true);
  } catch (e) { if (e.name !== "AbortError") toast(e.message); }
  if (resumeLive) startLive();
}

// Mouse on the image: wheel = focus, Ctrl = magnification, Alt / Shift = stigmator X / Y; double-click = centre.
$("viewport").addEventListener("wheel", (e) => {
  if (!st) return;
  e.preventDefault();
  const n = e.deltaY < 0 ? 1 : -1;
  if (e.ctrlKey) {
    setMag(st.eo.mag * (n > 0 ? 1.15 : 1 / 1.15));
  } else if (e.altKey || e.shiftKey) {
    const k = e.altKey ? "stigx" : "stigy";
    st.eo[k] = Math.max(0, Math.min(4095, st.eo[k] + n * +prefs.stigStep));
    showStig(st.eo.stigx, st.eo.stigy); touch($("xyStig"));
    sendLatest("stig", `stig ${st.eo.stigx} ${st.eo.stigy}`);
  } else {
    // Focus = WD; the step shrinks with magnification (depth of field). Wheel up = shorter WD.
    const step = Math.max(0.001, +prefs.focusStepMm * 100 / Math.max(st.eo.mag, 1));
    setFocusWd(st.eo.wd - n * step);
  }
}, { passive: false });
$("viewport").addEventListener("dblclick", (e) => {
  if (!st || !lastFrame) return;
  const r = viewer.imageRect(), b = $("canvas").getBoundingClientRect();
  let fx = (e.clientX - b.left - r.x) / r.w - 0.5, fy = (e.clientY - b.top - r.y) / r.h - 0.5;
  if (Math.abs(fx) > 0.5 || Math.abs(fy) > 0.5) return;
  if (win.on && win.geom && win.shown === "zoomed") {       // zoomed window: map back to the full field
    const q = win.geom.rect;
    fx = q.x + (fx + 0.5) * q.w - 0.5; fy = q.y + (fy + 0.5) * q.h - 0.5;
  }
  const hfw = hfwMm(), dx = fx * hfw * +prefs.ctrX, dy = fy * hfw * (lastFrame.h / lastFrame.w) * +prefs.ctrY;
  const ch = $("crosshair");
  ch.style.display = "block"; ch.style.left = `${e.clientX - b.left - 11}px`; ch.style.top = `${e.clientY - b.top - 11}px`;
  setTimeout(() => (ch.style.display = "none"), 800);
  sendQ(`stage move ${dx.toFixed(4)} ${(-dy).toFixed(4)}`);
});

// ---------------------------------------------------------------- developer section
let devTab = "settings";
$("btnDevJump").onclick = () => { $("dev").hidden = false; $("dev").scrollIntoView({ behavior: "smooth" }); if (devTab === "settings" && !settings.length) loadSettings(); };
$("btnDevClose").onclick = () => { $("dev").hidden = true; scrollTo({ top: 0, behavior: "smooth" }); };
function selectTab(t) {
  devTab = t;
  for (const b of $("devTabs").children) b.classList.toggle("on", b.dataset.tab === t);
  for (const d of document.querySelectorAll(".dev .tab")) d.hidden = d.dataset.tab !== t;
  if (t === "settings" && !settings.length) loadSettings();
  if (t === "status") $("statusJson").textContent = st ? JSON.stringify(st, null, 2) : "Not connected";
}
for (const b of $("devTabs").children) b.onclick = () => selectTab(b.dataset.tab);

// ---------------------------------------------------------------- jobs (run by the bridge)
const JOB_EXAMPLE = {
  name: "test_series",
  vars: { dx: 0.010 },
  steps: [
    { log: "three 512x512 frames, 1 us" },
    { repeat: 3, var: "i", steps: [
      { capture: { size: "512x512", dwell_us: 1, name: "frame_{n:04d}" } },
      { wait: 1 },
    ] },
  ],
};
const FLY_EXAMPLE = {
  name: "x_flythrough",
  vars: { x0: 50.0, step_mm: 0.010 },
  steps: [
    { wait_for: "beam_on", timeout: 10 },
    { repeat: 100, var: "i", steps: [
      { cmd: "stage goto {x0 + i*step_mm:.4f} - - - -" },
      { wait_for: "stage_idle", timeout: 60 },
      { wait: 2 },
      { capture: { size: "2048x2048", dwell_us: 32 } },
    ] },
  ],
};
$("jobText").value = localStorage.getItem("leo.job") || JSON.stringify(JOB_EXAMPLE, null, 2);
$("jobText").addEventListener("input", () => localStorage.setItem("leo.job", $("jobText").value));
let exampleFly = false;
$("btnJobExample").onclick = () => {
  exampleFly = !exampleFly;
  $("jobText").value = JSON.stringify(exampleFly ? FLY_EXAMPLE : JOB_EXAMPLE, null, 2);
  localStorage.setItem("leo.job", $("jobText").value);
};
async function jobPost(path, body) {
  const r = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: body || "" });
  return r.json();
}
function jobSpecText() {
  try { JSON.parse($("jobText").value); } catch (e) { toast(`Job is not valid JSON: ${e.message}`); return null; }
  return $("jobText").value;
}
function showCheck(r) {
  $("jobCheck").textContent = r.ok === false ? `✗ ${r.err}` :
    `✓ ${r.captures} captures, ${r.commands} commands, about ${r.est}, ${r.gb} GB. Commands used: ${r.commands_used.join(", ") || "none"}.`;
}
$("btnJobCheck").onclick = async () => { const t = jobSpecText(); if (t) showCheck(await jobPost("/api/job/check", t).catch((e) => ({ ok: false, err: e.message }))); };
$("btnJobRun").onclick = async () => {
  const t = jobSpecText(); if (!t) return;
  const c = await jobPost("/api/job/check", t).catch((e) => ({ ok: false, err: e.message }));
  showCheck(c);
  if (c.ok === false) return;
  if (!(await confirmDlg(`Run job "${c.name}"?`, `${c.captures} captures, about ${c.est}, ${c.gb} GB. It runs in the bridge until it ends or you abort it; the live view pauses meanwhile.`, "Run"))) return;
  const r = await jobPost("/api/job/start", t).catch((e) => ({ ok: false, err: e.message }));
  if (r.ok === false) toast(r.err);
};
$("btnJobPause").onclick = async () => {
  const r = await jobPost(job && job.state === "paused" ? "/api/job/resume" : "/api/job/pause"); if (r.ok === false) toast(r.err);
};
$("btnJobAbort").onclick = async () => {
  if (!(await confirmDlg("Abort the job?", "The current capture stops at once; the frames so far stay saved.", "Abort"))) return;
  const r = await jobPost("/api/job/abort"); if (r.ok === false) toast(r.err);
};
let job = null, jobPreviewN = -1;
function showJob(j) {
  job = j;
  const active = j.state === "running" || j.state === "paused";
  $("jobName").textContent = j.name || "–";
  $("jobState").textContent = j.state === "none" ? "no job yet" : j.state + (j.error ? `: ${j.error}` : "");
  $("jobFrames").textContent = j.total ? `${j.captures} / ${j.total}` : "–";
  $("jobTime").textContent = j.elapsed_s !== undefined ? `${fmtDur(j.elapsed_s)} elapsed${j.left_s != null ? `, ${fmtDur(j.left_s)} left` : ""}` : "–";
  $("jobStep").textContent = active ? j.step || "–" : "–";
  $("jobOut").textContent = j.out || "–";
  $("jobBar").style.width = j.total ? `${(100 * j.captures) / j.total}%` : "0";
  $("btnJobPause").textContent = j.state === "paused" ? "Resume" : "Pause";
  $("btnJobPause").disabled = $("btnJobAbort").disabled = !active;
  $("btnJobRun").disabled = active;
  $("jobLog").textContent = (j.log || []).join("\n");
  if (j.captures > 0 && j.captures !== jobPreviewN) {
    jobPreviewN = j.captures;
    $("jobPreview").src = `/api/job/preview.png?n=${j.captures}`; $("jobPreview").hidden = false;
  }
  $("activity").dataset.job = active ? `Job ${j.name}: ${j.captures}/${j.total}${j.left_s != null ? `, ${fmtDur(j.left_s)} left` : ""}${j.state === "paused" ? " (paused)" : ""}` : "";
  if (active || $("activity").dataset.jobWas) $("activity").textContent = $("activity").dataset.job;
  $("activity").dataset.jobWas = active ? "1" : "";
}
box.addEventListener("other", (e) => { if (e.detail.t === "job") showJob(e.detail); });
fetch("/api/job").then((r) => r.json()).then(showJob).catch(() => {});

// ---------------------------------------------------------------- autofocus / auto-stig
// Run by the bridge (focus_engine.py): it takes OBI like a job, scans the focus window (or a
// window in the centre) fast, moves WD / stigmators and streams {"t":"af"} lines with its
// frames and focus curve, shown here over the image. The live view resumes when it ends.
let af = null, afHideT = 0;
function fieldDac() {        // the displayed field, in fractions of the DAC range (as liveCfg scans it)
  const [w, h] = parseRes(prefs.res);
  const S = Math.min(65535, Math.floor((16384 / Math.max(w, h)) * 256));
  const fw = (w * S) / 256 / 16384, fh = (h * S) / 256 / 16384;
  return { x0: (1 - fw) / 2, y0: (1 - fh) / 2, fw, fh };
}
function afRegion() {
  if (win.on) {
    const g = win.geom || winGeom(), r = g.region;
    return [r.xs / 16384, r.ys / 16384, (r.xs + (g.w * r.step) / 256) / 16384, (r.ys + (g.h * r.step) / 256) / 16384];
  }
  const f = fieldDac(), s = 0.25 * Math.min(f.fw, f.fh);
  return [0.5 - s / 2, 0.5 - s / 2, 0.5 + s / 2, 0.5 + s / 2];
}
const afActive = () => af && (af.state === "new" || af.state === "running");
async function startAF(kind) {
  if (afActive()) { fetch("/api/focus/abort", { method: "POST" }).catch(() => {}); return; }
  const spec = { kind, mode: $("selAfMode").value, region: afRegion(), dwell_unit_ns: +prefs.dwellUnit, hfw1_mm: +prefs.hfw1,
                 settle_ms: +prefs.afSettle, budget_ms: +prefs.afBudget };
  try {
    const r = await fetch("/api/focus/start", { method: "POST", body: JSON.stringify(spec) }).then((x) => x.json());
    if (r.ok !== true || r.t !== "af") {
      toast(r.err === "unknown API path" ? "autofocus: this bridge is older than the page; press Restart in the bridge window"
                                         : `autofocus: ${r.err || "refused"}`);
      return;
    }
    showAF(r);
  } catch (e) { toast(`autofocus: ${e.message}`); }
}
$("btnAF").onclick = () => startAF("focus");
$("btnAS").onclick = () => startAF("stig");
$("afStop").onclick = () => fetch("/api/focus/abort", { method: "POST" }).catch(() => {});
$("afClose").onclick = () => { $("afPanel").hidden = true; };
function placeAfImg() {
  const img = $("afImg");
  if (!af || !afActive() || !img.src) { img.style.display = "none"; return; }
  const v = $("viewport").getBoundingClientRect(), [x0, y0, x1, y1] = af.region, f = fieldDac();
  let r = lastFrame && !(win.on && win.shown === "zoomed") ? viewer.imageRect() : null;
  let L, T, W, H;
  if (r) {
    L = r.x + ((x0 - f.x0) / f.fw) * r.w; T = r.y + ((y0 - f.y0) / f.fh) * r.h;
    W = ((x1 - x0) / f.fw) * r.w; H = ((y1 - y0) / f.fh) * r.h;
    const k = Math.max(1, 200 / Math.min(W, H));      // a small window is shown at least 200 px
    if (k > 1) { L -= (W * (k - 1)) / 2; T -= (H * (k - 1)) / 2; W *= k; H *= k; }
  } else {
    const a = (x1 - x0) / (y1 - y0), m = Math.min(v.width, v.height) * 0.8;
    W = a >= 1 ? m : m * a; H = a >= 1 ? m / a : m; L = (v.width - W) / 2; T = (v.height - H) / 2;
  }
  Object.assign(img.style, { display: "block", left: `${L}px`, top: `${T}px`, width: `${W}px`, height: `${H}px` });
}
function drawAfCurve(a) {
  const c = $("afCurve"), g = c.getContext("2d"), dpr = window.devicePixelRatio || 1;
  const W = c.clientWidth || 300, H = c.clientHeight || 120;
  if (c.width !== Math.round(W * dpr)) { c.width = Math.round(W * dpr); c.height = Math.round(H * dpr); }
  g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, W, H);
  const sets = (a.sweeps || []).map((s) => s.points);
  if (a.curve && a.curve.length && !(sets.length && sets[sets.length - 1] === a.curve)) sets.push(a.curve);
  // draw the latest sweep large; earlier ones only where they overlap its WD range
  const cur = sets.length ? sets[sets.length - 1] : [];
  if (!cur.length) return;
  const xs = cur.map((p) => p[0]), x0 = Math.min(...xs), x1 = Math.max(...xs) || x0 + 1e-6;
  const ymax = Math.max(1e-9, ...cur.map((p) => p[1]));
  const px = (x) => 8 + ((x - x0) / Math.max(x1 - x0, 1e-9)) * (W - 16), py = (y) => H - 14 - (y / ymax) * (H - 24);
  sets.forEach((pts, i) => {
    const last = i === sets.length - 1;
    g.strokeStyle = last ? "#4ade80" : "rgba(148,163,184,.35)"; g.fillStyle = g.strokeStyle; g.lineWidth = last ? 1.5 : 1;
    g.beginPath();
    pts.filter((p) => p[0] >= x0 && p[0] <= x1).forEach((p, k) => { k ? g.lineTo(px(p[0]), py(p[1])) : g.moveTo(px(p[0]), py(p[1])); });
    g.stroke();
    if (last) pts.forEach((p) => { g.beginPath(); g.arc(px(p[0]), py(p[1]), 2.2, 0, 7); g.fill(); });
  });
  if (a.wd != null && a.wd >= x0 && a.wd <= x1) { g.strokeStyle = "rgba(250,204,21,.8)"; g.beginPath(); g.moveTo(px(a.wd), 4); g.lineTo(px(a.wd), H - 12); g.stroke(); }
  g.fillStyle = "#94a3b8"; g.font = "10px system-ui"; g.textAlign = "left";
  g.fillText(`${x0.toFixed(4)}`, 4, H - 2); g.textAlign = "right"; g.fillText(`${x1.toFixed(4)} mm`, W - 4, H - 2);
}
function showAF(a) {
  if (!a || a.t !== "af") return;
  af = a;
  const run = afActive(), isStig = a.kind === "stig";
  $("btnAF").textContent = run && !isStig ? "■ Stop" : "Autofocus";
  $("btnAS").textContent = run && isStig ? "■ Stop" : "Auto stig";
  $("btnAF").classList.toggle("on", run && !isStig); $("btnAS").classList.toggle("on", run && isStig);
  $("btnAF").disabled = run && isStig; $("btnAS").disabled = run && !isStig;
  if (a.state === "none") return;
  $("afPanel").hidden = false;
  $("afTitle").textContent = isStig ? "Auto stig" : `Autofocus (${a.mode === "full" ? "full search" : "touch-up"})`;
  const sc = a.scan || {};
  $("afState").textContent = run ? `${sc.w}×${sc.h} · ${fmtDwell(sc.dwell_ns || 0)} · ${a.fps ? a.fps + " fps" : "…"}` : a.state;
  $("afPhase").textContent = run ? a.phase || "starting" : a.state === "done" ? "done" : a.state === "aborted" ? "stopped: WD and stigmators restored" : `failed: ${a.error || "unknown error (see the bridge log)"}`;
  const r = a.result || {}, lines = [];
  if (a.wd != null) lines.push(`WD ${(+a.wd).toFixed(4)} mm · stig ${a.stig[0]} ${a.stig[1]} · ${a.frames} frames · ${a.elapsed_s} s`);
  if (r.wd_mm != null && !isStig) lines.push(`focus moved ${r.moved_um} µm, sharpness ×${r.gain} (DOF ~${r.dof_um} µm)`);
  if (r.stig) lines.push(`stigmators ${r.start_stig.join(" ")} → ${r.stig.join(" ")} (${r.method}); astigmatism ${r.astig_start} → ${r.astig_end}; sharpness ×${r.gain}`);
  $("afRes").textContent = lines.join("\n");
  $("afStop").hidden = !run || a.in_job;          // inside a job: the job's Abort stops it
  if (a.png_b64) $("afImg").src = `data:image/png;base64,${a.png_b64}`;
  drawAfCurve(a);
  placeAfImg();
  if (!run && (a.log || []).length) { const m = a.log[a.log.length - 1]; if (a.state === "failed") toast(m); }
  clearTimeout(afHideT);
  if (!run) afHideT = setTimeout(() => { $("afImg").style.display = "none"; }, 300);
  $("activity").textContent = run ? `${isStig ? "Auto stig" : "Autofocus"}: ${a.phase || "starting"}` : $("activity").dataset.job || "";
}
box.addEventListener("other", (e) => { if (e.detail.t === "af") showAF(e.detail); });
fetch("/api/focus").then((r) => r.json()).then((a) => { if (a.state === "running" || a.state === "new") showAF(a); }).catch(() => {});
window.addEventListener("resize", placeAfImg);

// Settings table
let settings = [];
async function loadSettings() {
  if (!box.connected) { $("setCount").textContent = "Connect the control box to load its settings."; return; }
  $("setCount").textContent = "Loading…";
  try {
    const r = await box.cmd("list");
    settings = r.items || [];
    const groups = [...new Set(settings.map(s => s.name.split(".")[0]))];
    $("setGroup").innerHTML = `<option value="">All groups</option>` + groups.map(g => `<option>${g}</option>`).join("");
    drawSettings();
  } catch (e) { $("setCount").textContent = "Could not load: " + e.message; }
}
function fmtNum(v) { return typeof v === "number" ? +v.toPrecision(7) : v; }
function drawSettings() {
  const f = $("setFilter").value.trim().toLowerCase(), g = $("setGroup").value, ch = $("setChanged").checked;
  const rows = settings.filter(s => (!g || s.name.startsWith(g + ".")) && (!f || s.name.toLowerCase().includes(f) || s.desc.toLowerCase().includes(f)) && (!ch || s.value !== s.def));
  const tb = $("setTable").tBodies[0];
  tb.innerHTML = "";
  let lastG = null;
  for (const s of rows) {
    const grp = s.name.split(".")[0];
    if (grp !== lastG) { lastG = grp; const tr = tb.insertRow(); tr.className = "group"; const td = tr.insertCell(); td.colSpan = 7; td.textContent = grp; }
    const tr = tb.insertRow();
    tr.className = s.value !== s.def ? "changed" : "";
    const ro = s.flags & 2;
    tr.innerHTML = `<td></td><td><input type="number" step="any"></td><td class="def"></td><td class="rng"></td><td class="def"></td><td class="desc"></td><td><button class="ghost">Default</button></td>`;
    tr.cells[0].textContent = s.name;
    const inp = tr.cells[1].firstChild;
    inp.value = fmtNum(s.value); inp.disabled = !!ro;
    tr.cells[2].textContent = fmtNum(s.def);
    tr.cells[3].textContent = `${fmtNum(s.min)} … ${fmtNum(s.max)}`;
    tr.cells[4].textContent = s.unit;
    tr.cells[5].textContent = s.desc + (s.flags & 1 ? " (operating value)" : "") + (ro ? " (read only)" : "");
    const btn = tr.cells[6].firstChild; btn.disabled = !!ro;
    const apply = async (cmd) => {
      try {
        await box.cmd(cmd);
        const g2 = await box.cmd(`get ${s.name}`);
        s.value = g2.value; inp.value = fmtNum(g2.value);
        tr.className = (s.value !== s.def ? "changed " : "") + "okflash";
        setTimeout(() => tr.classList.remove("okflash"), 800);
      } catch (e) { tr.classList.add("err"); toast(`${s.name}: ${e.message}`); inp.value = fmtNum(s.value); setTimeout(() => tr.classList.remove("err"), 1500); }
    };
    inp.onchange = () => apply(`set ${s.name} ${inp.value}`);
    btn.onclick = () => apply(`default ${s.name}`);
  }
  $("setCount").textContent = `${rows.length} of ${settings.length} shown.`;
}
$("setFilter").oninput = drawSettings; $("setGroup").onchange = drawSettings; $("setChanged").onchange = drawSettings;
$("btnSetReload").onclick = loadSettings;
$("btnSetSave").onclick = async () => { try { await box.cmd("save"); toast("Settings saved to flash", true); } catch (e) { toast(e.message); } };

// Traffic and console
const MAX_LINES = 3000;
function addLine(el, text, cls) {
  if (el === $("traffic") && $("trPause").checked) return;
  const f = $("trFilter").value.toLowerCase();
  if (el === $("traffic") && f && !text.toLowerCase().includes(f)) return;
  const stick = el.scrollTop + el.clientHeight >= el.scrollHeight - 20;
  const d = document.createElement("div");
  d.className = cls || "";
  d.innerHTML = `<span class="t">${new Date().toLocaleTimeString([], { hour12: false })}.${String(Date.now() % 1000).padStart(3, "0")}</span> `;
  d.append(text);
  el.append(d);
  while (el.childElementCount > MAX_LINES) el.firstChild.remove();
  if (stick) el.scrollTop = el.scrollHeight;
}
const trafficLine = (t, c) => addLine($("traffic"), t, c);
async function applyTrace() {
  const on = [...document.querySelectorAll("[data-trace]")].filter(c => c.checked).map(c => c.dataset.trace);
  try { await box.cmd("trace off"); for (const l of on) await box.cmd(`trace ${l}`); } catch (e) { toast(e.message); }
}
for (const c of document.querySelectorAll("[data-trace]")) c.onchange = applyTrace;
$("btnTrClear").onclick = () => ($("traffic").innerHTML = "");
$("btnTrSave").onclick = () => {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([$("traffic").innerText], { type: "text/plain" }));
  a.download = `leo_traffic_${new Date().toISOString().slice(0, 19).replace(/[:T]/g, "-")}.txt`;
  a.click();
};
$("btnRawSend").onclick = async () => {
  const t = $("rawText").value.trim();
  if (!t) return;
  try { await box.cmd(`raw ${$("rawLink").value} ${t}`); } catch (e) { toast(e.message); }
};
$("rawText").onkeydown = (e) => { if (e.key === "Enter") $("btnRawSend").onclick(); };
const conHist = [];
let conPos = 0;
async function conSend() {
  const t = $("conIn").value.trim();
  if (!t) return;
  conHist.push(t); conPos = conHist.length; $("conIn").value = "";
  addLine($("console"), "> " + t, "usb");
  try { const r = await box.cmd(t, 15000); addLine($("console"), JSON.stringify(r.items ? { ...r, items: `${r.items.length} settings` } : r), "rep"); }
  catch (e) { addLine($("console"), "! " + e.message, "fault"); }
}
$("btnConSend").onclick = conSend;
$("conIn").onkeydown = (e) => {
  if (e.key === "Enter") conSend();
  if (e.key === "ArrowUp" && conPos > 0) $("conIn").value = conHist[--conPos];
  if (e.key === "ArrowDown") $("conIn").value = conPos < conHist.length - 1 ? conHist[++conPos] : (conPos = conHist.length, "");
};

// OBI parameters
const bindPref = (id, key, num = true, ev = "change") => {
  const el = $(id);
  if (el.type === "checkbox") el.checked = !!prefs[key]; else el.value = prefs[key];
  el.addEventListener(ev, () => {
    prefs[key] = el.type === "checkbox" ? el.checked : num ? +el.value : el.value;
    savePrefs();
    if (key === "dwellUnit") { fillDwellLists(); updatePhotoEst(); }
    worker.postMessage({ type: "config", cfg: liveCfg() }); updatePhotoEst(); winInfo();
    updateDatabar();
  });
};
bindPref("pDwellUnit", "dwellUnit"); bindPref("pBits", "bits"); bindPref("pHfw1", "hfw1"); bindPref("pFocusStep", "focusStepMm"); bindPref("pFineFocus", "fineFocusMm");
bindPref("pAfSettle", "afSettle"); bindPref("pAfBudget", "afBudget");
bindPref("pStigStep", "stigStep"); bindPref("pCtrX", "ctrX"); bindPref("pCtrY", "ctrY"); bindPref("pExtCtrl", "extCtrl");
bindPref("pScanExt", "scanExt"); bindPref("pDemo", "demo");
$("pDemo").addEventListener("change", () => worker.postMessage({ type: "demo", on: prefs.demo }));
$("pExtCtrl").addEventListener("change", () => worker.postMessage({ type: "ext", on: prefs.extCtrl }));
$("btnObiReconnect").onclick = () => worker.postMessage({ type: "connect", url: obiUrl });
$("btnObiAbort").onclick = () => { stopLive(); worker.postMessage({ type: "abort" }); };

// ---------------------------------------------------------------- start
window.leo = { box, viewer, worker, prefs };   // for the browser console
// Served by the bridge: same host. Opened from disk: the bridge on its default port.
const obiUrl = served ? `${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/obi` : "ws://localhost:8438/obi";
worker.postMessage({ type: "connect", url: obiUrl });
if (prefs.demo) worker.postMessage({ type: "demo", on: true });
updateScanButtons();
render();
boxChip();
// Opened from disk (file://) the page cannot reach the bridge: go to the bridge's own address
// if it is running (a no-cors request resolves for any answer, also a 403), else say how.
if (!served) {
  fetch("http://localhost:8438/api/box", { mode: "no-cors" })
    .then(() => location.replace("http://localhost:8438/"))
    .catch(() => toast("The bridge is not running. Start it (desktop shortcut LEO 438VP, or python webui/bridge.py), then open http://localhost:8438"));
}
})();
