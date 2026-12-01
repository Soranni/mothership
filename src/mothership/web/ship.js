// The ship page: this machine as a mothership cut open from above, one docked ship per app, the
// watch (and the crew, when there is one) walking between them. Everything drawn comes from /state
// (every 4 s) and /events (every 2 s). Text from the server is written with textContent or esc(),
// never as HTML; ids are checked before they are used. A room is drawn only when Mothership has
// something true to show in it.
//
// The look: a lit deck plan inside a dark hull, furniture seen from above and a little from the
// front, so every room shows what it is for. Colour is kept for state (ok, behind, bad, off and the
// incident levels); the rest is steel, bone white and one pale signal blue. No SVG filters: light is
// drawn with gradients, so a tab that stays open all day costs nothing while nothing moves.
"use strict";
(() => {
const NS = "http://www.w3.org/2000/svg", svg = document.getElementById("svg");
const REDUCED = matchMedia("(prefers-reduced-motion: reduce)").matches;
const TOKEN = (document.querySelector('meta[name="form-token"]') || {}).content || "";
const SPINE = 500, TOP = 350, BOTTOM = 650;       // the long corridor, and the hull's two docking sides
const LEVEL_COLOR = {1: "var(--bad)", 2: "var(--s2)", 3: "var(--behind)", 4: "var(--dim)"};
const WEIGHT_TEXT = {high: "high", medium: "medium", low: "low"};
const STATE_TEXT = {open: "open", investigating: "being investigated", reported: "reported", quiet: "closed", closed: "fixed", noise: "ignored"};
const SHIP_TEXT = {ok: "running", behind: "behind upstream", bad: "down or unhealthy", off: "off"};      // the legend's words, everywhere
// A link to GitHub is built only from these: an owner, a repository name and a commit id, each checked here.
const OWNER = /^[A-Za-z0-9][A-Za-z0-9-]{0,38}$/, REPO = /^[A-Za-z0-9._-]{1,100}$/, SHA = /^[0-9a-f]{7,40}$/;
const SHIP_ID = /^[a-z0-9][a-z0-9_-]{0,31}$/;

// ---- small helpers: nothing from the server is trusted to have the right type ----
const str = (v, n) => v == null ? "" : String(v).slice(0, n || 200);
const num = v => typeof v === "number" && isFinite(v) ? v : null;
const arr = v => Array.isArray(v) ? v : [];
const obj = v => v && typeof v === "object" && !Array.isArray(v) ? v : {};
// A key from the server is looked up only if the table really has it: «__proto__» must never reach an object.
const own = (table, key) => typeof key === "string" && Object.hasOwn(table, key) ? table[key] : undefined;
const okNum = v => Number.isInteger(v) && v > 0 && v < 1e12;
const esc = s => String(s).replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const cap = s => s ? s[0].toUpperCase() + s.slice(1) : s;
const P = p => `${p.x.toFixed(1)} ${p.y.toFixed(1)}`;
const hhmm = t => num(t) ? new Date(t * 1000).toLocaleTimeString("en-GB", {hour: "2-digit", minute: "2-digit"}) : "–";
const hhmmss = t => num(t) ? new Date(t * 1000).toLocaleTimeString("en-GB", {hour: "2-digit", minute: "2-digit", second: "2-digit"}) : "–";
const when = t => { if (!num(t)) return "–"; const d = new Date(t * 1000), today = new Date();
  return d.toDateString() === today.toDateString() ? hhmm(t) : d.toLocaleDateString("en-GB", {day: "numeric", month: "short"}) + " " + hhmm(t); };
const pct = (part, whole) => num(part) != null && num(whole) && whole > 0 ? Math.max(0, Math.min(100, 100 * part / whole)) : null;
// ---- the owner's settings for this browser (localStorage). Each takes effect at once, and none of
// them changes what the crew does: they only say how this page draws it ----
const DEFAULTS = {round: true, speed: "normal", marks: true, crewWalk: true, labels: false, toasts: true, pins: true, calm: false};
const SPEEDS = {slow: 130, normal: 230, fast: 400};
function loadSettings() {
  const out = {...DEFAULTS};
  try {
    const kept = obj(JSON.parse(localStorage.getItem("mothership.settings") || "{}"));
    for (const k of Object.keys(DEFAULTS)) if (Object.hasOwn(kept, k) && typeof kept[k] === typeof DEFAULTS[k] && (k !== "speed" || Object.hasOwn(SPEEDS, kept[k]))) out[k] = kept[k];
  } catch (e) { /* no storage, or not ours: the defaults */ }
  return out;
}
let SET = loadSettings();
const still = () => REDUCED || SET.calm;
const usd = v => num(v) == null ? "–" : "$" + v.toFixed(2);
const gb = v => num(v) == null ? "–" : (v / 1e9).toFixed(v > 1e11 ? 0 : 1);

function el(tag, attrs, parent, text) {
  const e = document.createElementNS(NS, tag);
  for (const k in attrs) e.setAttribute(k, attrs[k]);
  if (text != null) e.textContent = text;
  (parent || svg).appendChild(e);
  return e;
}
function h(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }

// ---- drawing helpers ----
const INK = "#070b13", STEEL = "#6d7b95", STEEL_DARK = "#39455a", BONE = "#e9e6dc";
// A piece of furniture seen from above and a little from the front: its top, its front face, its shadow.
function box(g, x, y, w, hgt, depth, top, front, rx) {
  el("rect", {x: x + 1.5, y: y + hgt + depth - 1, width: w, height: 3.5, rx: 1.5, fill: "#000", opacity: .32}, g);
  if (depth) el("rect", {x, y: y + hgt - 2, width: w, height: depth + 2, rx: rx || 1.5, fill: front || STEEL_DARK, stroke: INK, "stroke-width": .8}, g);
  return el("rect", {x, y, width: w, height: hgt, rx: rx || 1.5, fill: top || STEEL, stroke: INK, "stroke-width": .8}, g);
}
// A state light: a core and a soft halo, coloured by its class (ok, behind, bad, off).
function lamp(g, x, y, r, state) {
  const l = el("g", {class: "lamp " + (state || "off")}, g);
  el("circle", {class: "halo", cx: x, cy: y, r: r * 2.4}, l); el("circle", {cx: x, cy: y, r, stroke: INK, "stroke-width": .5}, l);
  return l;
}
const setLamp = (l, state) => { if (l) l.setAttribute("class", "lamp " + state); };
// A small wall display with one live number on it.
function readout(g, x, y, w) {
  el("rect", {x: x - w / 2, y: y - 5.5, width: w, height: 11, rx: 1.5, fill: "#071310", stroke: "#2c5a4c", "stroke-width": .8}, g);
  return el("text", {class: "read", x, y: y + 3}, g, "");
}
const level3 = v => v == null ? "off" : v > 90 ? "bad" : v > 75 ? "behind" : "ok";     // a load: fine, high, full
const left3 = v => v == null ? "off" : v > 40 ? "ok" : v > 15 ? "behind" : "bad";       // a supply: plenty, low, nearly out

// ---- the ships' looks: a hull type and a livery colour per ship, picked from its name so it stays the same ----
const TYPES = ["shuttle", "freighter", "cruiser", "pod"], ACCENTS = ["#7cc7dd", "#d9a86a", "#b59ad8", "#d88fb8", "#9cc48a", "#d6c583", "#88cfc6", "#d99a84", "#a9b8e0"];
function look(id) {
  let n = 0; for (const ch of id) n = (n * 31 + ch.charCodeAt(0)) >>> 0;
  return {name: id, type: TYPES[n % TYPES.length], accent: ACCENTS[(n >>> 3) % ACCENTS.length]};
}
const BAYS_MAX = 8;                                   // compartments drawn on a docked ship; its card shows them all
const bayCount = s => Math.min(BAYS_MAX, Math.max(1, arr(obj(s).containers).length));

// ---- the crew: one figure per role, driven by the runs in the ledger. The Lookout comes with
// ./mothership claude; the Engineer and the Gunner with --fixes (mode "full"): until then their
// bunks are bare frames ----
const CREW = [
  {id: "lookout", name: "Lookout", color: "#4aa8ff", job: "Investigates an incident and reports what it found. It reads; it changes nothing.", home: "radar", i: 2},
  {id: "engineer", name: "Engineer", color: "#f08a3c", job: "Writes a fix and its test in a copy of the code. Mothership checks it; nothing is pushed yet.", home: "repair", i: 1},
  {id: "gunner", name: "Gunner", color: "#e0679a", job: "Reviews every fix before anything is pushed: does it fix the cause, can it be abused. The pull request opens only if it approves.", home: "bridge", i: 3},
];
const LATER = [];
const crewById = Object.fromEntries(CREW.map(c => [c.id, c])), laterById = Object.fromEntries(LATER.map(c => [c.id, c]));
// i is where a figure stands among others (2 is the middle); the Lookout is alone, so in the middle.
CREW.forEach(c => Object.assign(c, {at: {t: "room", id: "bunks"}, target: {t: "room", id: "bunks"}, queue: [], asleep: true,
  sayUntil: 0, parcel: false, errands: [], run: null, last: [], x: 0, y: 0}));
const BADGE = {lookout: "M-2 1 a2 2 0 1 0 4 0 a2 2 0 1 0 -4 0", engineer: "M-2.5 3 L2.5 -1 M1 -2 l2 2", gunner: "M-3 1 H3 M0 -2 V4",
  watch: "M-3.5 1 Q0 -3 3.5 1 Q0 5 -3.5 1 Z"};

// The watch: the program itself as a figure. No model and no tokens: every minute it reads each
// ship's logs, containers and web errors (the ledger's watch_at says when). It sits beside the pilot
// and walks the corridor past every docking door when a pass is done.
const WATCH = {id: "watch", name: "Watch", color: "#d9d4c4", i: 0, seat: {x: 1211, y: 532}, queue: [],
  wait: 0, lastAt: 0, stale: true, x: 0, y: 0, at: {t: "room", id: "bridge"}};

// ---- what the page knows ----
let S = null, built = false, eventsLoop = false, builtIds = "", selected = null, before = null, lastEvent = 0, eventsStarted = false;
let CASE = {id: 0, data: null, error: ""};      // the incident open in the panel: what /incident said of it
const logEvents = [], sent = {}, errandsDone = new Set();
// "Clear the log": this browser stops showing events up to this id. The ledger keeps them all.
let logFrom = 0, logFromAt = 0;      // the newest event id when it was cleared, and when that was (seconds)
try {
  const kept = Number(localStorage.getItem("mothership.logFrom")), at = Number(localStorage.getItem("mothership.logFromAt"));
  if (Number.isInteger(kept) && kept > 0 && kept < 1e12) {
    logFrom = kept;
    // Cleared before the time was kept: count it as cleared now, or the old incidents would never be put away.
    logFromAt = isFinite(at) && at > 0 && at < 1e11 ? at : Date.now() / 1000;
    if (logFromAt !== at) localStorage.setItem("mothership.logFromAt", String(logFromAt));
  }
} catch (e) { /* no storage */ }
function setLogFrom(id) {
  logFrom = id; logFromAt = id ? (num(S && S.at) || Date.now() / 1000) : 0;
  try {
    if (id) { localStorage.setItem("mothership.logFrom", String(id)); localStorage.setItem("mothership.logFromAt", String(logFromAt)); }
    else { localStorage.removeItem("mothership.logFrom"); localStorage.removeItem("mothership.logFromAt"); }
  } catch (e) { /* this visit only */ }
  if (id) toasts.textContent = "";
  renderAll();
}
// What the log buttons have done, said where they are pressed: with the log closed nothing else shows it.
function renderLogState() {
  const node = document.getElementById("logState"); if (!node) return;
  const shown = logEvents.filter(e => e.id > logFrom).length, hidden = logEvents.length - shown;
  node.textContent = logFrom > 0 ? `Cleared ${when(logFromAt)}. ${hidden} earlier line${hidden === 1 ? "" : "s"} put away, ${shown} new since.`
    : `Showing everything: ${shown} line${shown === 1 ? "" : "s"}.`;
  for (const b of document.querySelectorAll("#settings button[data-log]")) b.disabled = b.dataset.log === "all" && logFrom === 0;
}
let SHIPS = [], shipById = {}, podParent = {};
const shipEls = {}, podEls = {}, pipes = {}, roomEls = {}, crewEls = {};
let ROOMS = [], EQ = {}, parts = {};
const room = id => ROOMS.find(r => r.id === id);
const shipFor = id => own(shipById, id) ? id : own(podParent, id) || null;
const shipName = id => SHIP_ID.test(id) ? id : "?";
const installed = () => !!(S && S.crew_installed);
// A role is on board when the crew is connected and its mode has it, or it has run before.
const crewUp = c => installed() && (c.id === "lookout" || (S && S.mode === "full") || c.last.length > 0 || !!c.run);

// ---- the scene, drawn once from the first state ----
function build(list, crewOn, hostName) {
  svg.textContent = "";
  SHIPS = list.map(s => Object.assign({}, look(s.id), {id: s.id}));
  shipById = Object.fromEntries(SHIPS.map(s => [s.id, s]));
  podParent = {};
  for (const s of list) if (s.pod && SHIP_ID.test(str(s.pod.id, 32))) podParent[s.pod.id] = s.id;

  svg.innerHTML = `<defs>
  <radialGradient id="gSpace" cx="46%" cy="52%" r="75%"><stop offset="0" stop-color="#0f1830"/><stop offset=".55" stop-color="#080d1a"/><stop offset="1" stop-color="#04060c"/></radialGradient>
  <radialGradient id="gNebA"><stop offset="0" stop-color="#4b3f8f" stop-opacity=".2"/><stop offset="1" stop-color="#4b3f8f" stop-opacity="0"/></radialGradient>
  <radialGradient id="gNebB"><stop offset="0" stop-color="#1c6f7a" stop-opacity=".16"/><stop offset="1" stop-color="#1c6f7a" stop-opacity="0"/></radialGradient>
  <radialGradient id="gAura"><stop offset=".55" stop-color="#86d9f0" stop-opacity=".1"/><stop offset="1" stop-color="#86d9f0" stop-opacity="0"/></radialGradient>
  <radialGradient id="gBurn"><stop offset="0" stop-color="#bfeeff" stop-opacity=".5"/><stop offset="1" stop-color="#4aa8ff" stop-opacity="0"/></radialGradient>
  <linearGradient id="gShell" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#aab5c9"/><stop offset=".04" stop-color="#6f7c95"/><stop offset=".16" stop-color="#465168"/><stop offset=".5" stop-color="#2c3548"/><stop offset=".84" stop-color="#232b3c"/><stop offset="1" stop-color="#141a27"/></linearGradient>
  <linearGradient id="gHull" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#c3ccdb"/><stop offset=".35" stop-color="#8c98ae"/><stop offset=".75" stop-color="#5d6980"/><stop offset="1" stop-color="#3a4458"/></linearGradient>
  <linearGradient id="gDark" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#66738c"/><stop offset=".5" stop-color="#3c475c"/><stop offset="1" stop-color="#20283a"/></linearGradient>
  <linearGradient id="gSkin" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#3c475c"/><stop offset=".18" stop-color="#7b88a0"/><stop offset=".5" stop-color="#a3aec2"/><stop offset=".82" stop-color="#7b88a0"/><stop offset="1" stop-color="#3c475c"/></linearGradient>
  <linearGradient id="gWing" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#2a3345"/><stop offset=".5" stop-color="#566278"/><stop offset="1" stop-color="#2a3345"/></linearGradient>
  <linearGradient id="gGlass" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#d9f1fb"/><stop offset="1" stop-color="#3f7fae"/></linearGradient>
  <linearGradient id="gFlame" x1="1" y1="0" x2="0" y2="0"><stop offset="0" stop-color="#f1fbff"/><stop offset=".35" stop-color="#8fd8ff"/><stop offset="1" stop-color="#3f6fe0" stop-opacity="0"/></linearGradient>
  <radialGradient id="gCore"><stop offset="0" stop-color="#f4feff"/><stop offset=".5" stop-color="#86d9f0"/><stop offset="1" stop-color="#1c5c86"/></radialGradient>
  <radialGradient id="gReactor"><stop offset="0" stop-color="#86d9f0" stop-opacity=".7"/><stop offset="1" stop-color="#86d9f0" stop-opacity="0"/></radialGradient>
  <radialGradient id="gPlanet" cx="35%" cy="30%" r="85%"><stop offset="0" stop-color="#7f93b8"/><stop offset=".5" stop-color="#3a4a72"/><stop offset="1" stop-color="#0c1226"/></radialGradient>
  <radialGradient id="gHeat"><stop offset="0" stop-color="#ff5a52" stop-opacity=".55"/><stop offset=".6" stop-color="#ff7a45" stop-opacity=".2"/><stop offset="1" stop-color="#ff7a45" stop-opacity="0"/></radialGradient>
  <radialGradient id="gWarm"><stop offset="0" stop-color="#ffe2b0" stop-opacity=".75"/><stop offset="1" stop-color="#ffe2b0" stop-opacity="0"/></radialGradient>
  <linearGradient id="gWallFace" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#66738b"/><stop offset="1" stop-color="#3b475c"/></linearGradient>
  <linearGradient id="gBelt" gradientUnits="userSpaceOnUse" x1="0" y1="335" x2="0" y2="665"><stop offset="0" stop-color="#7a879f"/><stop offset=".12" stop-color="#3b465c"/><stop offset=".85" stop-color="#222a3c"/><stop offset="1" stop-color="#0d1220"/></linearGradient>
  <linearGradient id="gTube" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#0c111d"/><stop offset=".35" stop-color="#465369"/><stop offset=".5" stop-color="#7c899f"/><stop offset=".65" stop-color="#465369"/><stop offset="1" stop-color="#0c111d"/></linearGradient>
  <linearGradient id="gLight" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#fff" stop-opacity=".16"/><stop offset=".3" stop-color="#fff" stop-opacity="0"/><stop offset=".75" stop-color="#000" stop-opacity="0"/><stop offset="1" stop-color="#000" stop-opacity=".4"/></linearGradient>
  <radialGradient id="gShade" cx="30%" cy="28%" r="90%"><stop offset=".5" stop-color="#000" stop-opacity="0"/><stop offset="1" stop-color="#000" stop-opacity=".85"/></radialGradient>
  <pattern id="plating" width="52" height="26" patternUnits="userSpaceOnUse"><path d="M0 .5H52M.5 0V26M26.5 13V26" fill="none" stroke="#070b13" stroke-width=".9" opacity=".4"/><circle cx="4" cy="4" r=".8" fill="#e9e6dc" opacity=".3"/><circle cx="30" cy="17" r=".8" fill="#e9e6dc" opacity=".3"/></pattern>
  <pattern id="deck" width="14" height="14" patternUnits="userSpaceOnUse"><rect width="14" height="14" fill="#1b2434"/><path d="M14 0H0V14" fill="none" stroke="#263247" stroke-width="1"/></pattern>
  <pattern id="deckDark" width="14" height="14" patternUnits="userSpaceOnUse"><rect width="14" height="14" fill="#131a28"/><path d="M14 0H0V14" fill="none" stroke="#1b2536" stroke-width="1"/></pattern>
  <pattern id="hazard" width="8" height="8" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><rect width="8" height="8" fill="#1a2130"/><rect width="4" height="8" fill="#d9d4c4"/></pattern>
</defs>`;
  const defs = svg.querySelector("defs");

  // ---- the deck plan: rooms on both sides of one long corridor ----
  const side = (id, name, row, k, x1) => { const x0 = 413 + k * 140; return {id, name, row, x0, x1: x1 || x0 + 114}; };
  // Two rooms are the crew's (its reports, its budget): until a crew is connected their compartments stay sealed.
  ROOMS = [
    side("sensors", "Sensors", "top", 0), side("radar", "Radar", "top", 1), side("comms", "Comms", "top", 2),
    ...(crewOn ? [side("reports", "Reports", "top", 3), side("fuel", "Fuel", "top", 4)] : []),
    side("hold", "Hold", "bot", 0), side("repair", "Repair bay", "bot", 1), side("airlock", "Airlock", "bot", 2),
    side("recorder", "Flight recorder", "bot", 3), side("bunks", "Bunks", "bot", 4, 1112),
  ];
  const SEALED = crewOn ? [] : [side("", "", "top", 3), side("", "", "top", 4)];
  for (const r of ROOMS) {
    r.y0 = r.row === "top" ? 364 : 522; r.y1 = r.y0 + 114; r.cx = (r.x0 + r.x1) / 2; r.ax = r.cx;
    r.eq = {x: r.cx, y: r.row === "top" ? r.y0 + 50 : r.y1 - 46};
    r.stand = i => ({x: r.cx + (i - 2) * 17, y: r.row === "top" ? r.y1 - 17 : r.y0 + 31});
  }
  ROOMS.push({id: "engine", name: "Engine room", ax: 392, eq: {x: 338, y: 496}, stand: i => ({x: 338 + (i - 2) * 14, y: 568})});
  ROOMS.push({id: "bridge", name: "Bridge", ax: 1114, eq: {x: 1212, y: 500}, stand: i => ({x: 1146 + (i % 3) * 19, y: 558})});
  const BED = {y: 562, len: 58, gap: 42};
  const bedOf = i => ({x: 1000.5 + i * BED.gap, y: BED.y + 26});
  room("bunks").stand = i => bedOf(Math.max(0, CREW.findIndex(c => c.i === i)));    // each to their own bunk
  EQ = Object.fromEntries(ROOMS.map(r => [r.id, r.eq]));
  const HUE = {sensors: "#86d9f0", radar: "#45d99a", comms: "#86a8e8", reports: "#b59ad8", fuel: "#a8c4d8", hold: "#d6c583", repair: "#e0b48a",
    airlock: "#c8d4e4", recorder: "#88cfc6", bunks: "#6f62c4", engine: "#86d9f0", bridge: "#e9e6dc"};
  for (const r of ROOMS) {
    const grad = el("radialGradient", {id: "lg-" + r.id, cx: "50%", cy: "45%", r: "65%"}, defs);
    el("stop", {offset: 0, "stop-color": HUE[r.id], "stop-opacity": .26}, grad); el("stop", {offset: 1, "stop-color": HUE[r.id], "stop-opacity": 0}, grad);
  }

  // ---- docking ports: eleven berths for up to eleven ships, spread closer for more ----
  const n = SHIPS.length, nt = n <= 11 ? Math.min(n, 6) : Math.ceil(n * 6 / 11), nb = n - nt;
  const spread = (k, a, b, std) => Array.from({length: k}, (_, i) => k <= std ? a + i * 140 : a + i * (b - a) / (k - 1));
  const PORTS_TOP = spread(nt, 400, 1100, 6), PORTS_BOT = spread(nb, 400, 960, 5);
  const gap = Math.min(PORTS_TOP.length > 1 ? PORTS_TOP[1] - PORTS_TOP[0] : 140, PORTS_BOT.length > 1 ? PORTS_BOT[1] - PORTS_BOT[0] : 140);
  const scale = Math.min(1, gap / 140);
  SHIPS.forEach((s, i) => {
    s.top = i < nt; const k = s.top ? i : i - nt, up = s.top ? -1 : 1;
    s.ax = (s.top ? PORTS_TOP : PORTS_BOT)[k];
    s.port = {x: s.ax, y: s.top ? TOP : BOTTOM};
    s.tail = {x: s.ax, y: s.port.y + up * 44};
    s.x = s.ax; s.y = s.tail.y + up * 82 * scale; s.up = up; s.scale = scale;
  });

  // ---- space ----
  el("rect", {x: -1200, y: -700, width: 4000, height: 2400, fill: "url(#gSpace)"});
  el("ellipse", {cx: 360, cy: 190, rx: 420, ry: 240, fill: "url(#gNebA)"});
  el("ellipse", {cx: 1240, cy: 830, rx: 460, ry: 260, fill: "url(#gNebB)"});
  const sky = el("g", {"pointer-events": "none"});
  for (let i = 0; i < 300; i++) {
    const tw = i < 40 && !REDUCED;
    el("circle", Object.assign({class: tw ? "star tw" : "star", cx: (Math.random() * 3000 - 700).toFixed(0), cy: (Math.random() * 1900 - 450).toFixed(0), r: (Math.random() * 1.1 + .3).toFixed(1),
      fill: i % 7 ? "#dfe6f5" : "#ffe9c9", opacity: (Math.random() * .5 + .25).toFixed(2)}, tw ? {style: `animation-delay:${(Math.random() * 5).toFixed(1)}s`} : {}), sky);
  }
  el("circle", {cx: 176, cy: 842, r: 60, fill: "url(#gPlanet)"});
  el("circle", {cx: 176, cy: 842, r: 60, fill: "url(#gShade)"});
  el("ellipse", {cx: 176, cy: 842, rx: 102, ry: 13, fill: "none", stroke: "#b9c4d8", "stroke-width": 1.4, opacity: .45, transform: "rotate(-18 176 842)"});

  // ---- docking tubes (under the hulls), each with its hatch ----
  for (const s of SHIPS) {
    const d = `M${P(s.port)} L${P(s.tail)}`, mid = {x: s.ax, y: (s.port.y + s.tail.y) / 2};
    el("rect", {x: s.ax - 9, y: Math.min(s.port.y, s.tail.y) - 2, width: 18, height: Math.abs(s.tail.y - s.port.y) + 4, fill: "url(#gTube)", stroke: INK, "stroke-width": .8}); el("path", {d, class: "ribs"});
    const strip = el("path", {d, class: "strip off"}), trail = el("path", {d, class: "trail"});
    const hatch = el("g", {transform: `translate(${P(mid)})`});
    el("circle", {r: 11.5, fill: INK}, hatch);
    el("circle", {r: 9.5, fill: "#141c2b", stroke: "#aab5c9", "stroke-width": 2.4}, hatch);
    el("path", {d: "M-9.5 0 H9.5 M0 -4 V4", stroke: "#aab5c9", "stroke-width": 2.4, "stroke-linecap": "round"}, hatch);
    pipes[s.id] = {strip, trail};
  }

  const spinning = (node, c, dur) => REDUCED ? node : (el("animateTransform", {attributeName: "transform", type: "rotate", from: `0 ${P(c)}`, to: `360 ${P(c)}`, dur, repeatCount: "indefinite"}, node), node);

  // ---- the mothership's hull ----
  const HULL = "M262 408 L292 350 H1092 Q1262 360 1404 500 Q1262 640 1092 650 H292 L262 592 Z";
  const EDGE = {stroke: INK, "stroke-linejoin": "round", "stroke-linecap": "round"};
  const mirror = m => v => m > 0 ? v : 1000 - v;
  el("ellipse", {cx: 826, cy: 500, rx: 700, ry: 250, fill: "url(#gAura)", "pointer-events": "none"});
  for (const m of [1, -1]) {
    const Y = mirror(m);
    el("path", {d: `M374 ${Y(352)} L334 ${Y(302)} L264 ${Y(244)} L202 ${Y(244)} L236 ${Y(304)} L262 ${Y(352)} Z`, fill: "url(#gDark)", ...EDGE, "stroke-width": 1.4});
    el("path", {d: `M264 ${Y(244)} L202 ${Y(244)} L214 ${Y(266)} L290 ${Y(266)} Z`, fill: BONE, opacity: .85, ...EDGE, "stroke-width": 1});
    el("path", {d: `M350 ${Y(342)} L312 ${Y(296)} M300 ${Y(342)} L262 ${Y(280)} M240 ${Y(292)} L318 ${Y(292)}`, fill: "none", ...EDGE, "stroke-width": 1, opacity: .75});
    el("circle", {cx: 208, cy: Y(247), r: 2.6, fill: "#fff"});
    el("path", {d: `M1150 ${Y(360)} L1190 ${Y(304)} L1232 ${Y(304)} L1264 ${Y(394)} Z`, fill: "url(#gDark)", ...EDGE, "stroke-width": 1.4});
    el("path", {d: `M1190 ${Y(304)} L1232 ${Y(304)} L1238 ${Y(320)} L1179 ${Y(320)} Z`, fill: BONE, opacity: .85, ...EDGE, "stroke-width": 1});
  }
  el("path", {d: HULL, fill: "none", stroke: "#04060c", "stroke-width": 30, "stroke-linejoin": "round"});
  el("path", {d: HULL, fill: "none", stroke: "url(#gBelt)", "stroke-width": 27, "stroke-linejoin": "round"});
  el("ellipse", {cx: 196, cy: 500, rx: 120, ry: 130, fill: "url(#gBurn)", "pointer-events": "none"});
  el("path", {d: "M300 402 L244 424 V576 L300 598 Z", fill: "url(#gDark)", ...EDGE, "stroke-width": 1.4});
  for (const [y, s] of [[436, .8], [500, 1.1], [564, .8]]) {
    el("path", {class: "flame", d: `M236 ${y - 18 * s} L${236 - 118 * s} ${y} L236 ${y + 18 * s} Z`, opacity: .55});
    el("path", {class: "flame", d: `M236 ${y - 10 * s} L${236 - 78 * s} ${y} L236 ${y + 10 * s} Z`, style: "animation-delay:.06s"});
    el("path", {d: `M268 ${y - 21 * s} L228 ${y - 29 * s} L228 ${y + 29 * s} L268 ${y + 21 * s} Z`, fill: "url(#gHull)", ...EDGE, "stroke-width": 1.4});
    el("path", {d: `M256 ${y - 23 * s} V${y + 23 * s} M244 ${y - 26 * s} V${y + 26 * s}`, ...EDGE, "stroke-width": 1, opacity: .7});
    el("path", {class: "core", d: `M232 ${y - 24 * s} V${y + 24 * s}`, stroke: "#bfeeff", "stroke-width": 4, "stroke-linecap": "round"});
  }
  for (const y of [478, 522]) {
    el("rect", {x: 1340, y: y - 4, width: 92, height: 8, rx: 3, fill: "url(#gDark)", ...EDGE, "stroke-width": 1.1});
    el("rect", {x: 1426, y: y - 5, width: 12, height: 10, rx: 2, fill: "#27344f", ...EDGE, "stroke-width": 1});
  }
  el("path", {d: "M1404 500 H1474", stroke: "#aab5c9", "stroke-width": 2.5, "stroke-linecap": "round"});
  el("circle", {class: "led", cx: 1476, cy: 500, r: 3, fill: "#fff"});
  el("path", {d: HULL, fill: "url(#gShell)", ...EDGE, "stroke-width": 1.6});
  el("path", {d: HULL, fill: "url(#plating)", "pointer-events": "none"});
  el("path", {d: HULL, fill: "url(#gLight)", "pointer-events": "none"});
  el("path", {d: "M1316 428 Q1372 462 1404 500 Q1372 538 1316 572 Q1340 500 1316 428 Z", fill: BONE, opacity: .9, ...EDGE, "stroke-width": 1.2});
  el("rect", {x: 269, y: 412, width: 10, height: 176, rx: 3, fill: "url(#hazard)", ...EDGE, "stroke-width": 1});
  // armour plates between the docking ports, with lit windows; a collar at each port
  function plates(ports, edge, out, tailTo) {
    const xs = ports.length ? [[300, ports[0] - 18], ...ports.slice(0, -1).map((x, k) => [x + 18, ports[k + 1] - 18])] : [];
    if (tailTo || !ports.length) xs.push([ports.length ? ports[ports.length - 1] + 18 : 300, tailTo || 1090]);
    xs.forEach(([x0, x1], k) => {
      if (x1 - x0 < 20) return;
      el("path", {d: `M${x0} ${edge} L${x0 + 9} ${edge + out * 20} H${x1 - 9} L${x1} ${edge} Z`, fill: "url(#gHull)", ...EDGE, "stroke-width": 1.2});
      el("path", {d: `M${x0 + 13} ${edge + out * 16} H${x1 - 13}`, stroke: "#2a3345", "stroke-width": 2.5, "stroke-linecap": "round"});
      if (out > 0 && k === xs.length - 1 && x1 - x0 > 110) el("text", {x: (x0 + x1) / 2, y: edge + 12.5, "text-anchor": "middle", "font-size": 10.5, "font-weight": 700, "letter-spacing": ".22em", fill: INK, "pointer-events": "none"}, svg, hostName);
      else for (let x = x0 + 16; x < x1 - 14; x += 14) el("rect", {x, y: edge + out * 8 - 3, width: 8, height: 5, rx: 1.5, fill: Math.random() < .7 ? "#dcecf6" : "#27344f", stroke: INK, "stroke-width": .8});
    });
    for (const x of ports) {
      el("rect", {x: x - 20, y: edge + (out < 0 ? -10 : -1), width: 40, height: 11, rx: 3, fill: "#55627a", ...EDGE, "stroke-width": 1.1});
      for (const dx of [-25, 25]) el("circle", {cx: x + dx, cy: edge + out * 5, r: 1.8, fill: BONE});
    }
  }
  plates(PORTS_TOP, TOP, -1); plates(PORTS_BOT, BOTTOM, 1, 1086);
  el("path", {d: "M1150 372 L1180 388 M1150 628 L1180 612 M1210 380 L1232 400 M1210 620 L1232 600", fill: "none", ...EDGE, "stroke-width": 1, opacity: .7});
  el("circle", {cx: 1358, cy: 500, r: 11, fill: "url(#gGlass)", ...EDGE, "stroke-width": 1.1});
  el("circle", {class: "core", cx: 1358, cy: 500, r: 4.5, fill: "#fff"});
  // the cut: the hull opened, the deck inside it
  el("path", {d: "M386 361 V639 H1119 Q1239 627 1320 500 Q1239 373 1119 361 Z", fill: "#0d1320", stroke: "#8794ad", "stroke-width": 1.2, "stroke-linejoin": "round"});
  el("path", {d: "M388 364 V636 H1118 Q1236 624 1316 500 Q1236 376 1118 364 Z", fill: "#0a0f1a", ...EDGE, "stroke-width": 1.1});

  // corridors
  const CORR = "#141c2b";
  el("rect", {x: 388, y: SPINE - 15, width: 734, height: 30, fill: CORR});
  for (const x of PORTS_TOP) el("rect", {x: x - 13, y: TOP, width: 26, height: SPINE - TOP, fill: CORR});
  for (const x of PORTS_BOT) el("rect", {x: x - 13, y: SPINE, width: 26, height: BOTTOM - SPINE, fill: CORR});
  el("path", {d: `M392 ${SPINE - 14.5} H1118 M392 ${SPINE + 14.5} H1118`, stroke: "#3b475c", "stroke-width": 1});
  el("path", {class: "guide", d: `M392 ${SPINE} H1118`});
  for (const s of SHIPS) {
    el("path", {class: "guide", d: `M${s.ax} ${SPINE} V${s.port.y}`});
    el("rect", {x: s.ax - 13, y: s.port.y - (s.up < 0 ? 0 : 7), width: 26, height: 7, fill: "url(#hazard)", opacity: .7});
    el("path", {class: "door", d: `M${s.ax - 12} ${s.port.y - s.up * 1.5} h8 M${s.ax + 4} ${s.port.y - s.up * 1.5} h8`});
  }

  // ---- rooms: walls, a back wall seen from the front, the deck and its pool of light ----
  for (const r of ROOMS) {
    const g = roomEls[r.id] = el("g", {"data-kind": "room", "data-id": r.id, tabindex: 0, role: "button", "aria-label": r.name});
    el("title", {}, g, r.name);
    if (r.id === "bridge") {
      const d = "M1124 402 H1150 Q1262 420 1300 500 Q1262 580 1150 598 H1124 Z";
      el("path", {d, fill: INK, stroke: INK, "stroke-width": 8.4, "stroke-linejoin": "round"}, g); el("path", {class: "wall", d}, g);
      el("path", {d, fill: "url(#deck)"}, g); el("path", {d, fill: "url(#lg-bridge)"}, g);
      el("rect", {x: 1118, y: SPINE - 11, width: 8, height: 22, fill: CORR}, g); el("path", {class: "door", d: `M1122 ${SPINE - 11} v7 M1122 ${SPINE + 4} v7`}, g);
      r.label = [1168, 588];
      continue;
    }
    const x = r.row ? r.x0 : 294, y = r.row ? r.y0 : 402, w = r.row ? r.x1 - r.x0 : 88, hgt = r.row ? 114 : 196;
    el("rect", {x, y, width: w, height: hgt, rx: 3, fill: INK, stroke: INK, "stroke-width": 8.4}, g);
    el("rect", {class: "wall", x, y, width: w, height: hgt, rx: 3}, g);
    el("rect", {x, y, width: w, height: hgt, rx: 2, fill: r.id === "bunks" ? "url(#deckDark)" : "url(#deck)"}, g);
    el("rect", {x, y, width: w, height: hgt, rx: 2, fill: `url(#lg-${r.id})`}, g);
    el("rect", {x, y, width: w, height: 15, fill: "url(#gWallFace)"}, g);
    el("path", {d: `M${x} ${y + 15.4} H${x + w}`, stroke: "#93a0b8", "stroke-width": .8, opacity: .7}, g);
    el("rect", {x, y: y + 15.8, width: w, height: 5, fill: "#000", opacity: .3}, g);
    if (r.id === "engine") { el("rect", {x: 381, y: SPINE - 11, width: 8, height: 22, fill: CORR}, g); el("path", {class: "door", d: `M385 ${SPINE - 11} v7 M385 ${SPINE + 4} v7`}, g); }
    else if (r.row === "top") { el("rect", {x: r.cx - 11, y: r.y1 - 1, width: 22, height: 6, fill: CORR}, g); el("path", {class: "door", d: `M${r.cx - 11} ${r.y1 + 2.5} h7 M${r.cx + 4} ${r.y1 + 2.5} h7`}, g); }
    else { el("rect", {x: r.cx - 11, y: r.y0 - 5, width: 22, height: 21, fill: "#0b111c", stroke: "#93a0b8", "stroke-width": .8}, g); el("rect", {x: r.cx - 9, y: r.y0 - 5, width: 18, height: 5, fill: CORR}, g);
      el("path", {d: `M${r.cx - 9} ${r.y0 + 16} L${r.cx - 15} ${r.y0 + 34} H${r.cx + 15} L${r.cx + 9} ${r.y0 + 16} Z`, fill: BONE, opacity: .07}, g); }
    r.label = [x + w / 2, r.id === "bunks" ? y + 30 : y + hgt - 7];
  }
  // a sealed compartment: dark, its door barred. Not a room, and nothing in it to look at
  for (const r of SEALED) {
    const g = el("g", {class: "sealed"}), y = 364, w = 114, cx = r.x0 + w / 2;
    el("title", {}, g, "Sealed: fitted when a crew is connected");
    el("rect", {x: r.x0, y, width: w, height: 114, rx: 3, fill: INK, stroke: INK, "stroke-width": 8.4}, g);
    el("rect", {x: r.x0, y, width: w, height: 114, rx: 3, fill: "#2a3345", stroke: "#2a3345", "stroke-width": 6, "stroke-linejoin": "round"}, g);
    el("rect", {x: r.x0, y, width: w, height: 114, rx: 2, fill: "url(#deckDark)"}, g);
    el("rect", {x: r.x0, y, width: w, height: 114, rx: 2, fill: "#05080f", opacity: .55}, g);
    el("rect", {x: cx - 13, y: y + 111, width: 26, height: 6, fill: "url(#hazard)", opacity: .55}, g);
  }
  // A room's name, shown when it is pointed at, focused or selected (or always: a setting), drawn after its furniture.
  const nameTag = r => { const g = el("g", {class: "label"}, roomEls[r.id]), w = r.name.length * 5.7 + 12;
    el("rect", {x: r.label[0] - w / 2, y: r.label[1] - 7.5, width: w, height: 13, rx: 2, fill: "#05080f", opacity: .88, stroke: "#44546f", "stroke-width": .6}, g);
    el("text", {x: r.label[0], y: r.label[1] + 2.4}, g, r.name); };
  const R = id => roomEls[id];

  // -- the bridge: the pilot's chair and the watch's, the console under the canopy, the tray of what waits --
  { const g = R("bridge");
    el("path", {d: "M1160 404 Q1262 420 1300 500 Q1262 580 1160 596 Q1250 560 1262 500 Q1250 440 1160 404 Z", fill: "url(#gGlass)", opacity: .14, "pointer-events": "none"}, g);
    el("path", {d: "M1238 448 Q1266 500 1238 552", fill: "none", stroke: INK, "stroke-width": 16, "stroke-linecap": "round"}, g);
    el("path", {d: "M1238 448 Q1266 500 1238 552", fill: "none", stroke: STEEL_DARK, "stroke-width": 13.5, "stroke-linecap": "round"}, g);
    el("path", {d: "M1236 450 Q1262 500 1236 550", fill: "none", stroke: STEEL, "stroke-width": 7, "stroke-linecap": "round"}, g);
    for (let i = 0; i < 5; i++) el("rect", {x: 1239 + 8 * Math.sin(Math.PI * i / 4), y: 459 + i * 18, width: 5, height: 9, rx: 1, fill: i === 2 ? "#bfeee0" : "#86d9f0", opacity: .85, class: i % 2 ? "" : "core", style: `animation-delay:${i * .3}s`}, g);
    // the pilot (the owner), seen from behind in the big chair
    box(g, 1198, 462, 26, 22, 5, "#7a879f", "#465369", 6); el("rect", {x: 1193, y: 460, width: 9, height: 28, rx: 4.5, fill: "#aab5c9", stroke: INK, "stroke-width": .8}, g);
    el("circle", {cx: 1213, cy: 472, r: 7, fill: BONE, stroke: INK, "stroke-width": .8}, g); el("path", {d: "M1207 469 h12", stroke: "#c9a24a", "stroke-width": 2}, g);
    box(g, 1200, 526, 20, 16, 4, "#66738b", "#3b475c", 5); el("rect", {x: 1196, y: 524, width: 8, height: 22, rx: 4, fill: "#93a0b8", stroke: INK, "stroke-width": .8}, g);   // the watch's seat
    box(g, 1132, 416, 40, 26, 6, "#2a3345", "#1a2130"); el("rect", {x: 1135, y: 419, width: 34, height: 20, rx: 1, fill: "#0e141f", stroke: "#465369", "stroke-width": .8}, g);   // the tray
    parts.parcels = el("g", {}, g);
    parts.inbox = el("g", {opacity: 0}, g);
    el("circle", {cx: 1172, cy: 416, r: 8.5, fill: "var(--behind)", stroke: INK, class: "core"}, parts.inbox);
    parts.inboxN = el("text", {x: 1172, y: 419.6, "text-anchor": "middle", "font-size": 10.5, "font-weight": 700, fill: "#221703", "pointer-events": "none"}, parts.inbox, "0");
    el("ellipse", {cx: 1160, cy: 508, rx: 16, ry: 5, fill: "#000", opacity: .3}, g); el("ellipse", {cx: 1159, cy: 505, rx: 15, ry: 5.5, fill: STEEL_DARK, stroke: INK, "stroke-width": .8}, g);
    el("circle", {cx: 1159, cy: 488, r: 12, fill: "#86d9f0", opacity: .14}, g); el("circle", {cx: 1159, cy: 488, r: 12, fill: "none", stroke: "var(--accent)", "stroke-width": 1.2}, g);
    spinning(el("ellipse", {cx: 1159, cy: 488, rx: 12, ry: 5, fill: "none", stroke: "var(--accent)", "stroke-width": 1}, g), {x: 1159, y: 488}, "9s");
    el("path", {d: "M1152 504 L1148 490 M1166 504 L1170 490", stroke: "var(--accent)", "stroke-width": .6, opacity: .5}, g);
  }

  // -- the engine room: the reactor (its glow follows the load) and three gauges: load, memory, disk --
  { const g = R("engine"), c = EQ.engine;
    box(g, 302, 424, 72, 26, 6, "#2a3345", "#1a2130");
    parts.gauges = ["L", "M", "D"].map((letter, k) => { const x = 310 + k * 22;
      el("rect", {x, y: 427, width: 12, height: 20, rx: 1.5, fill: "#0a0f1a", stroke: "#465369", "stroke-width": .8}, g);
      el("text", {x: x + 16, y: 446, "font-size": 7, "font-weight": 700, fill: "#93a0b8", "text-anchor": "middle", "pointer-events": "none"}, g, letter);
      return el("rect", {class: "f-off", x: x + 1.5, y: 445.5, width: 9, height: 0, rx: 1}, g); });
    parts.tempRead = readout(g, 338, 409.5, 30);
    el("path", {d: "M304 540 H372 M304 548 H372", stroke: INK, "stroke-width": 6, "stroke-linecap": "round"}, g);
    el("path", {d: "M304 540 H372 M304 548 H372", stroke: "#55627a", "stroke-width": 4, "stroke-linecap": "round"}, g);
    el("path", {d: `M${c.x - 22} ${c.y + 20} V540 M${c.x + 22} ${c.y + 20} V540`, stroke: "#55627a", "stroke-width": 4}, g);
    el("ellipse", {cx: c.x, cy: c.y + 30, rx: 30, ry: 7, fill: "#000", opacity: .35}, g);
    parts.reactor = el("circle", {cx: c.x, cy: c.y, r: 46, fill: "url(#gReactor)", opacity: .3, "pointer-events": "none"}, g);
    el("circle", {cx: c.x, cy: c.y, r: 29, fill: "#1a2130", stroke: INK}, g);
    spinning(el("circle", {cx: c.x, cy: c.y, r: 24.5, fill: "none", stroke: "#93a0b8", "stroke-width": 5, "stroke-dasharray": "14 11.66"}, g), c, "8s");
    el("circle", {class: "core", cx: c.x, cy: c.y, r: 16, fill: "url(#gCore)"}, g);
  }

  // -- sensors: the array under its sweep (the colour of the last pass), a pylon for "the watch
  //    is running" and one for "every source was read", and the number of sources on the wall --
  { const g = R("sensors"), r = room("sensors"), X = r.x0, Y = r.y0, cx = r.cx;
    parts.scanRead = readout(g, X + 24, Y + 8, 30);
    parts.pylons = [X + 16, X + 98].map(px => { box(g, px - 7, Y + 52, 14, 9, 14, STEEL, STEEL_DARK); el("path", {d: `M${px} ${Y + 52} V${Y + 40}`, stroke: "#aab5c9", "stroke-width": 2}, g); return lamp(g, px, Y + 38, 3.6); });
    box(g, cx - 14, Y + 62, 28, 9, 7, STEEL, STEEL_DARK);
    el("path", {d: `M${cx - 9} ${Y + 62} L${cx - 5} ${Y + 52} H${cx + 5} L${cx + 9} ${Y + 62} Z`, fill: "url(#gDark)", stroke: INK, "stroke-width": .8}, g);
    parts.shield = el("g", {class: "s-off", fill: "none", "stroke-width": 2.2, "stroke-linecap": "round"}, g);
    for (const rr of [13, 21, 29]) el("path", {class: "core", d: `M${cx - rr} ${Y + 50} A${rr} ${rr} 0 0 1 ${cx + rr} ${Y + 50}`, opacity: 1.1 - rr / 40, style: `animation-delay:${rr / 40}s`}, parts.shield);
    parts.shieldCore = lamp(g, cx, Y + 49, 5);
  }

  // -- radar: the scope table, a blip per open incident in its level's colour --
  { const g = R("radar"), r = room("radar"), c = EQ.radar;
    parts.radarRead = readout(g, r.x0 + 92, r.y0 + 8, 26);
    el("ellipse", {cx: c.x + 2, cy: c.y + 31, rx: 30, ry: 6, fill: "#000", opacity: .35}, g);
    el("circle", {cx: c.x, cy: c.y + 4, r: 31, fill: STEEL_DARK, stroke: INK, "stroke-width": .8}, g);
    el("circle", {cx: c.x, cy: c.y, r: 31, fill: STEEL, stroke: INK, "stroke-width": .8}, g);
    el("circle", {cx: c.x, cy: c.y, r: 26.5, fill: "#061a15", stroke: "#2f8f6f", "stroke-width": 1.6}, g);
    el("circle", {cx: c.x, cy: c.y, r: 17, fill: "none", stroke: "#1f6b53", "stroke-width": .8}, g); el("circle", {cx: c.x, cy: c.y, r: 8, fill: "none", stroke: "#1f6b53", "stroke-width": .8}, g);
    el("path", {d: `M${c.x - 26} ${c.y} h52 M${c.x} ${c.y - 26} v52`, stroke: "#1f6b53", "stroke-width": .8}, g);
    spinning(el("path", {d: `M${P(c)} l0 -26 a26 26 0 0 1 18.4 7.6 z`, fill: "#45d99a", opacity: .32}, g), c, "5s");
    parts.blips = el("g", {}, g);
  }

  // -- comms: the dish and the radio desk, a light per notifier; it flashes when a message goes out --
  { const g = R("comms"), r = room("comms"), X = r.x0, Y = r.y0;
    box(g, X + 66, Y + 44, 40, 14, 12, "#2a3345", "#1a2130");
    el("rect", {x: X + 69, y: Y + 46.5, width: 34, height: 9, rx: 1, fill: "#081220", stroke: "#465369", "stroke-width": .8}, g);
    el("path", {class: "core", d: `M${X + 71} ${Y + 51} l3 0 l2 -3 l3 6 l3 -5 l2 4 l3 -6 l3 5 l2 -1 l9 0`, fill: "none", stroke: "var(--accent)", "stroke-width": 1}, g);
    parts.notifyLamps = [0, 1, 2, 3].map(k => lamp(g, X + 72 + k * 9, Y + 63, 1.8));
    parts.dish = el("g", {class: "dish", transform: `translate(${X + 36} ${Y + 52})`}, g);
    el("ellipse", {cx: 1, cy: 25, rx: 13, ry: 3.5, fill: "#000", opacity: .35}, parts.dish);
    el("path", {d: "M-8 24 L8 24 L3 8 L-3 8 Z", fill: "url(#gDark)", stroke: INK, "stroke-width": .8}, parts.dish);
    el("path", {d: "M-24 0 Q0 26 24 0 Q0 8 -24 0 Z", fill: "url(#gHull)", stroke: INK, "stroke-width": .8}, parts.dish);
    el("path", {d: "M0 7 L0 -9", stroke: BONE, "stroke-width": 1.8}, parts.dish); el("circle", {cx: 0, cy: -10, r: 2.6, fill: "var(--accent)", stroke: INK, "stroke-width": .5}, parts.dish);
    for (const rr of [8, 14, 20]) el("path", {class: "wave", d: `M${-rr * .7} ${-10 - rr * .7} A${rr} ${rr} 0 0 1 ${rr * .7} ${-10 - rr * .7}`}, parts.dish);
  }

  // -- reports: the table the Lookout's findings are laid out on, a star per report that waits --
  if (crewOn) { const g = R("reports"), c = EQ.reports;
    el("ellipse", {cx: c.x + 2, cy: c.y + 29, rx: 34, ry: 6, fill: "#000", opacity: .35}, g);
    el("ellipse", {cx: c.x, cy: c.y + 6, rx: 36, ry: 25, fill: STEEL_DARK, stroke: INK, "stroke-width": .8}, g);
    el("ellipse", {cx: c.x, cy: c.y, rx: 36, ry: 25, fill: STEEL, stroke: INK, "stroke-width": .8}, g);
    el("ellipse", {cx: c.x, cy: c.y, rx: 31.5, ry: 21, fill: "#0a1226", stroke: "#6a5aa8", "stroke-width": 1.2}, g);
    el("ellipse", {cx: c.x, cy: c.y, rx: 20, ry: 13, fill: "none", stroke: "#2c3a66", "stroke-width": .8}, g);
    el("path", {d: `M${c.x - 31} ${c.y} h62 M${c.x} ${c.y - 21} v42 M${c.x - 22} ${c.y - 14} L${c.x + 22} ${c.y + 14}`, stroke: "#2c3a66", "stroke-width": .8}, g);
    for (const [dx, dy] of [[-20, -6], [-6, 11], [12, -12], [24, 4], [4, -3], [-14, 9]]) el("circle", {cx: c.x + dx, cy: c.y + dy, r: .9, fill: "#cdd8f0", opacity: .7}, g);
    parts.stars = el("g", {}, g);
  }

  // -- fuel: two tanks, the budget left today and this week --
  if (crewOn) { const g = R("fuel"), r = room("fuel"), X = r.x0, Y = r.y0;
    parts.fuelRead = readout(g, X + 90, Y + 8, 30);
    el("path", {d: `M${X + 37} ${Y + 80} V${Y + 90} H${X + 79} V${Y + 80}`, fill: "none", stroke: INK, "stroke-width": 5.5}, g);
    el("path", {d: `M${X + 37} ${Y + 80} V${Y + 90} H${X + 79} V${Y + 80}`, fill: "none", stroke: "#55627a", "stroke-width": 3.5}, g);
    parts.tanks = [[X + 20, 34, "day"], [X + 66, 26, "week"]].map(([x, w, name]) => { const top = Y + 26, hgt = 54;
      el("ellipse", {cx: x + w / 2 + 2, cy: top + hgt + 3, rx: w / 2 + 2, ry: 4, fill: "#000", opacity: .35}, g);
      el("rect", {x, y: top, width: w, height: hgt, rx: w / 2.6, fill: "#0a0f1a", stroke: "#aab5c9", "stroke-width": 2}, g);
      const fill = el("rect", {class: "f-ok", x: x + 3.5, y: top + 3.5, width: w - 7, height: hgt - 7, rx: (w - 7) / 2.6, opacity: .9}, g);
      el("rect", {x: x + 5, y: top + 6, width: 3, height: hgt - 12, rx: 1.5, fill: "#fff", opacity: .25}, g);
      el("path", {d: `M${x} ${top + 15} h6 M${x} ${top + 27} h6 M${x} ${top + 39} h6`, stroke: "#aab5c9", "stroke-width": 1}, g);
      el("text", {x: x + w / 2, y: top - 4, "font-size": 7.5, "font-weight": 600, fill: "#aab5c9", "text-anchor": "middle", "pointer-events": "none"}, g, name);
      return {fill, top: top + 3.5, hgt: hgt - 7}; });
  }

  // -- the hold: what was put away this week. A vault for what was closed, one for what is ignored --
  { const g = R("hold"), r = room("hold"), X = r.x0, Y = r.y0;
    parts.holdRead = readout(g, X + 90, Y + 8, 30);
    const crate = (x, y, w, hgt, d) => { box(g, x, y, w, hgt, d, "#8a7347", "#5c4b2c");
      el("path", {d: `M${x + 2} ${y + 2} L${x + w - 2} ${y + hgt - 2} M${x + w - 2} ${y + 2} L${x + 2} ${y + hgt - 2}`, stroke: "#5c4b2c", "stroke-width": 1}, g);
      el("rect", {x: x + 1.5, y: y + 1.5, width: w - 3, height: hgt - 3, fill: "none", stroke: "#b89c63", "stroke-width": .8}, g); };
    crate(X + 6, Y + 58, 24, 18, 9); crate(X + 12, Y + 88, 20, 14, 7); crate(X + 34, Y + 92, 14, 10, 6);
    parts.vaults = [[X + 54, "M-7 0 L-4.5 2.5 L-.5 -3"], [X + 84, "M-7 -1 a4 4 0 1 0 8 0 a4 4 0 1 0 -8 0 M-5.8 1.8 L-.2 -3.8"]].map(([x, glyph], k) => {
      box(g, x, Y + 56, 24, 20, 20, "#66738b", "#3b475c");
      el("rect", {x: x + 3, y: Y + 78, width: 18, height: 14, rx: 1, fill: "#2a3345", stroke: INK, "stroke-width": .6}, g);
      el("circle", {cx: x + 12, cy: Y + 85, r: 3.4, fill: "none", stroke: "#93a0b8", "stroke-width": 1.2}, g); el("path", {d: `M${x + 12} ${Y + 82} v6 M${x + 9} ${Y + 85} h6`, stroke: "#93a0b8", "stroke-width": 1}, g);
      el("path", {d: glyph, transform: `translate(${x + (k ? 13 : 9)} ${Y + 66})`, fill: "none", stroke: BONE, "stroke-width": 1.2, "stroke-linecap": "round", "stroke-linejoin": "round", opacity: .8}, g);
      return lamp(g, x + 18, Y + 61, 2.8); });
  }

  // -- repair bay: the two robots at the bench; they work when the watch has started a crashed container again --
  { const g = R("repair"), r = room("repair"), X = r.x0, Y = r.y0;
    for (const [x, w] of [[X + 8, 30], [X + 76, 30]]) el("rect", {x, y: Y + 3, width: w, height: 10, rx: 1, fill: "#2a3345", stroke: INK, "stroke-width": .6}, g);
    el("path", {d: `M${X + 13} ${Y + 5} v6 m-2 -6 h4 M${X + 22} ${Y + 5} l0 6 M${X + 20} ${Y + 5} a2 2 0 0 0 4 0 M${X + 31} ${Y + 5} v6 m-2 0 h4`, stroke: "#aab5c9", "stroke-width": 1.2, fill: "none", "stroke-linecap": "round"}, g);
    el("circle", {cx: X + 85, cy: Y + 8, r: 3, fill: "none", stroke: "#aab5c9", "stroke-width": 1.4, "stroke-dasharray": "1.6 1.5"}, g);
    el("path", {d: `M${X + 93} ${Y + 5} l6 6 M${X + 99} ${Y + 5} l-6 6`, stroke: "#aab5c9", "stroke-width": 1.2, "stroke-linecap": "round"}, g);
    parts.bots = [36, 78].map((dx, k) => { const b = el("g", {class: "bot", style: `animation-delay:${k * .25}s`}, g), x = X + dx, y = Y + 66;
      el("rect", {x: x - 10, y: y - 9, width: 20, height: 18, rx: 5, fill: "url(#gHull)", stroke: INK, "stroke-width": .8}, b);
      el("rect", {x: x - 7, y: y - 5, width: 14, height: 7, rx: 3.5, fill: "#0a0f1a"}, b);
      el("circle", {cx: x - 3, cy: y - 1.5, r: 1.5, fill: "var(--accent)"}, b); el("circle", {cx: x + 3, cy: y - 1.5, r: 1.5, fill: "var(--accent)"}, b);
      el("path", {d: `M${x} ${y - 9} v-5 M${x - 10} ${y + 3} l-5 9 M${x + 10} ${y + 3} l5 9`, stroke: "#aab5c9", "stroke-width": 1.6, "stroke-linecap": "round"}, b);
      return {g: b, lamp: lamp(b, x, y - 16, 2.4)}; });
    box(g, X + 6, Y + 78, 102, 16, 9, "#7a6a55", "#4a3f33");
    el("rect", {x: X + 50, y: Y + 81, width: 16, height: 9, rx: 1, fill: "#aab5c9", stroke: INK, "stroke-width": .6}, g);
    el("path", {d: `M${X + 14} ${Y + 82} h14 M${X + 14} ${Y + 86} h9 M${X + 88} ${Y + 82} l10 6 M${X + 86} ${Y + 89} h13`, stroke: "#2a3345", "stroke-width": 1.6, "stroke-linecap": "round"}, g);
    parts.sparks = el("g", {}, g);
    el("path", {class: "spark", d: `M${X + 58} ${Y + 78} l-5 -6 M${X + 58} ${Y + 78} l1 -8 M${X + 58} ${Y + 78} l6 -5`, stroke: "#fff", "stroke-width": 1.2, "stroke-linecap": "round"}, parts.sparks);
  }

  // -- airlock: where alerts from other tools come in. The beacons flash when one arrives; the hatch
  //    turns and a crate stands by it for every alert that is still open --
  { const g = R("airlock"), r = room("airlock"), X = r.x0, Y = r.y0, c = {x: r.cx + 8, y: Y + 76};
    parts.lock = el("g", {class: "lock"}, g);
    for (const x of [X + 26, X + 88]) { el("rect", {x: x - 5, y: Y + 3, width: 10, height: 9, rx: 1, fill: "#2a3345", stroke: INK, "stroke-width": .6}, parts.lock); el("circle", {class: "beacon", cx: x, cy: Y + 7.5, r: 3, fill: BONE}, parts.lock); }
    el("circle", {cx: c.x, cy: c.y, r: 31, fill: "url(#hazard)", stroke: INK, "stroke-width": .8}, g);
    el("circle", {cx: c.x, cy: c.y, r: 25.5, fill: "url(#gDark)", stroke: INK, "stroke-width": 1}, g);
    el("circle", {cx: c.x, cy: c.y, r: 18, fill: "#141c2b", stroke: "#aab5c9", "stroke-width": 2}, g);
    parts.wheel = el("g", {}, g);
    el("path", {d: `M${c.x - 18} ${c.y} h36 M${c.x} ${c.y - 18} v36`, stroke: "#aab5c9", "stroke-width": 2.4}, parts.wheel);
    el("circle", {cx: c.x, cy: c.y, r: 5, fill: STEEL, stroke: INK, "stroke-width": .8}, parts.wheel);
    parts.wheelSpin = REDUCED ? null : el("animateTransform", {attributeName: "transform", type: "rotate", from: `0 ${P(c)}`, to: `360 ${P(c)}`, dur: "6s", repeatCount: "indefinite", begin: "indefinite"}, parts.wheel);
    parts.queue = el("g", {}, g); parts.queueAt = {x: X + 6, y: Y + 96};
  }

  // -- flight recorder: the tape that remembers everything, and the shelf of what it has kept --
  { const g = R("recorder"), r = room("recorder"), X = r.x0, Y = r.y0;
    parts.recRead = readout(g, X + 90, Y + 8, 30);
    for (let k = 0; k < 5; k++) el("rect", {x: X + 8 + k * 6.5, y: Y + 3.5, width: 5, height: 9, rx: .8, fill: ["#55627a", "#88cfc6", "#465369", "#aab5c9", "#55627a"][k], stroke: INK, "stroke-width": .5}, g);
    box(g, X + 12, Y + 52, 90, 36, 14, "#2a3345", "#1a2130", 3);
    const reels = [{x: X + 36, y: Y + 70}, {x: X + 78, y: Y + 70}];
    el("path", {d: `M${reels[0].x} ${reels[0].y + 13} L${X + 52} ${Y + 84} H${X + 62} L${reels[1].x} ${reels[1].y + 13}`, fill: "none", stroke: "#8a7347", "stroke-width": 1.6}, g);
    el("rect", {x: X + 51, y: Y + 80, width: 12, height: 6, rx: 1, fill: STEEL, stroke: INK, "stroke-width": .6}, g);
    reels.forEach((c, k) => { el("circle", {cx: c.x, cy: c.y, r: 13.5, fill: "#5c4b2c", stroke: INK, "stroke-width": .8}, g);
      const s = el("g", {}, g); el("circle", {cx: c.x, cy: c.y, r: k ? 7 : 10.5, fill: "#8a7347"}, s);
      el("path", {d: `M${c.x} ${c.y - 12} v24 M${c.x - 10.4} ${c.y - 6} l20.8 12 M${c.x - 10.4} ${c.y + 6} l20.8 -12`, stroke: "#c3ccdb", "stroke-width": 1.6}, s);
      el("circle", {cx: c.x, cy: c.y, r: 3, fill: BONE, stroke: INK, "stroke-width": .6}, s); spinning(s, c, k ? "7s" : "11s"); });
    for (let k = 0; k < 6; k++) el("rect", {class: k % 3 ? "" : "led", x: X + 20 + k * 13, y: Y + 93, width: 8, height: 3, rx: 1.5, fill: k % 3 ? "#55627a" : "#bfeee0", style: `animation-delay:${k * .2}s`}, g);
  }

  // -- bunks: a bed per crew member, its blanket in their colour, their badge on the footboard.
  //    Asleep: the sleeper under the blanket. Out on a job: the bed made, its reading light left on.
  //    Nobody yet (no crew connected, or a role that is not built): the bare frame --
  { const g = R("bunks"), r = room("bunks"), X = r.x0, Y = r.y0;
    el("path", {d: `M${X + 16} ${Y + 5} a4 4 0 1 0 4.5 5.5 a3.2 3.2 0 0 1 -4.5 -5.5 Z`, fill: "#cdd8f0", opacity: .85}, g);
    for (const x of [X + 34, X + 104]) { el("rect", {x: x - 4, y: Y + 5, width: 8, height: 5, rx: 2.5, fill: "#ffe2b0", opacity: .7}, g); el("ellipse", {cx: x, cy: Y + 22, rx: 16, ry: 10, fill: "url(#gWarm)", opacity: .22, "pointer-events": "none"}, g); }
    parts.bunkOf = {};
    [...CREW, ...LATER].forEach((c, i) => { const bx = bedOf(i).x, by = BED.y, L = BED.len, later = i >= CREW.length;
      const b = parts.bunkOf[c.id] = el("g", {class: later ? "bunk none" : "bunk in", "data-kind": later ? "later" : "crew", "data-id": c.id, tabindex: 0, role: "button", "aria-label": c.name + "'s bunk"}, g);
      box(b, bx - 11, by, 22, L, 9, "#55627a", "#39455a", 3).setAttribute("class", "frame");
      el("rect", {class: "sheet", x: bx - 9, y: by + 2, width: 18, height: L - 4, rx: 2.5, fill: "#c9cfda", stroke: INK, "stroke-width": .5}, b);
      el("rect", {class: "sheet", x: bx - 7, y: by + 4, width: 14, height: 10, rx: 3, fill: "#f4f2ea", stroke: "#93a0b8", "stroke-width": .5}, b);
      el("rect", {x: bx - 6, y: by + L + .5, width: 12, height: 7.5, rx: 1.5, fill: c.color, stroke: INK, "stroke-width": .5}, b);
      el("path", {d: BADGE[c.id], transform: `translate(${bx} ${by + L + 3.6}) scale(.72)`, fill: "none", stroke: "#fff", "stroke-width": 1.4, "stroke-linecap": "round", "stroke-linejoin": "round"}, b);
      // made, and empty
      const made = el("g", {class: "made"}, b);
      el("rect", {x: bx - 9, y: by + 22, width: 18, height: L - 24, rx: 2.5, fill: c.color, opacity: .5, stroke: INK, "stroke-width": .5}, made);
      el("rect", {x: bx - 9, y: by + 22, width: 18, height: 5, rx: 2, fill: "#f4f2ea", opacity: .8}, made);
      el("ellipse", {class: "bedlight", cx: bx, cy: by + 9, rx: 13, ry: 11, fill: "url(#gWarm)", "pointer-events": "none"}, b);
      // asleep
      const sl = el("g", {class: "sleeper", style: `animation-delay:${i * .5}s`}, b);
      el("rect", {x: bx - 9.5, y: by + 15, width: 19, height: L - 17, rx: 4, fill: c.color, stroke: INK, "stroke-width": .6}, sl);
      el("rect", {x: bx - 9.5, y: by + 15, width: 19, height: 5.5, rx: 2.5, fill: "#f4f2ea", stroke: INK, "stroke-width": .5}, sl);
      el("ellipse", {cx: bx, cy: by + 36, rx: 5.5, ry: 15, fill: "#fff", opacity: .16}, sl);
      el("circle", {cx: bx, cy: by + 10, r: 5.6, fill: "#f4f2ea", stroke: INK, "stroke-width": .7}, sl);
      el("path", {d: `M${bx - 5.4} ${by + 8.6} a5.6 5.6 0 0 1 10.8 0 Z`, fill: c.color, stroke: INK, "stroke-width": .5}, sl);
      el("path", {d: `M${bx - 3.4} ${by + 11} q1.2 1.2 2.4 0 M${bx + 1} ${by + 11} q1.2 1.2 2.4 0`, fill: "none", stroke: "#1a2130", "stroke-width": .9, "stroke-linecap": "round"}, sl);
      el("text", {class: "zzz", x: bx + 3, y: by + 2, style: `animation-delay:${(i * .7).toFixed(1)}s`}, b, "z");
      el("title", {}, b, later ? c.name + ": later" : c.name);
    });
  }

  ROOMS.forEach(nameTag);

  // ---- the docked ships, cut open: a bay per container on both sides of the aisle from the hatch to the cockpit ----
  const HULLS = {
    shuttle: g => { el("path", {d: "M-36 -30 L-70 -54 L-40 -54 L14 -30 Z M-36 30 L-70 54 L-40 54 L14 30 Z", fill: "url(#gWing)", stroke: INK, "stroke-width": 1}, g);
      return ["M-70 -31 L-20 -35 L30 -32 Q72 -24 90 0 Q72 24 30 32 L-20 35 L-70 31 Z", [[-74, -18, 12], [-74, 18, 12]]]; },
    freighter: g => { el("path", {d: "M-58 -50 H10 L18 -34 H-64 Z M-58 50 H10 L18 34 H-64 Z", fill: "url(#gWing)", stroke: INK, "stroke-width": 1}, g);
      return ["M-70 -35 H44 Q66 -33 74 -18 L80 0 L74 18 Q66 33 44 35 H-70 Z", [[-74, -22, 12], [-74, 22, 12]]]; },
    cruiser: g => { el("path", {d: "M-54 -30 L-80 -52 L-66 -52 L-30 -32 Z M-54 30 L-80 52 L-66 52 L-30 32 Z M20 -32 L32 -44 L44 -44 L40 -30 Z M20 32 L32 44 L44 44 L40 30 Z", fill: "url(#gWing)", stroke: INK, "stroke-width": 1}, g);
      return ["M-70 -30 L-34 -35 L38 -34 Q78 -26 92 0 Q78 26 38 34 L-34 35 L-70 30 Z", [[-74, -20, 9], [-74, 20, 9]]]; },
    pod: g => { el("path", {d: "M-30 -34 Q0 -56 34 -34 Z M-30 34 Q0 56 34 34 Z", fill: "url(#gWing)", stroke: INK, "stroke-width": 1}, g);
      return ["M-70 -24 Q-62 -36 -24 -36 H26 Q68 -34 82 0 Q68 34 26 36 H-24 Q-62 36 -70 24 Z", [[-74, -16, 10], [-74, 16, 10]]]; },
  };
  for (const s of SHIPS) {
    const src = list.find(x => x.id === s.id) || {};
    const g = el("g", {"data-kind": "ship", "data-id": s.id, tabindex: 0, role: "button", "aria-label": s.name});
    const at = `translate(${s.x} ${s.y}) rotate(${s.up * 90}) scale(${s.scale})`;
    const heat = el("ellipse", {class: "heat", cx: s.x, cy: s.y + s.up * 4, rx: 86 * s.scale, ry: 122 * s.scale, fill: "url(#gHeat)"}, g);
    const flames = el("g", {transform: at}, g), body = el("g", {transform: at}, g);     // nose away from the mothership
    el("rect", {x: -84, y: -10, width: 15, height: 20, rx: 2, fill: "#55627a", stroke: INK, "stroke-width": .8}, body);   // docking collar
    const [hull, engines] = HULLS[s.type](body);
    for (const [x, y, w] of engines) {
      el("path", {class: "flame", d: `M${x} ${y - w / 2} L${x - 22} ${y} L${x} ${y + w / 2} Z`, style: `animation-delay:${(Math.random() * .1).toFixed(2)}s`}, flames);
      el("rect", {x: x - 2, y: y - w / 2 - 1, width: 8, height: w + 2, rx: 1.5, fill: "url(#gDark)", stroke: INK, "stroke-width": .8}, body);
    }
    el("path", {class: "shell", d: hull, fill: "url(#gSkin)", stroke: INK, "stroke-width": 1.2, "stroke-linejoin": "round"}, body);
    el("path", {d: "M-64 -27 H32 Q52 -25 62 0 Q52 25 32 27 H-64 Z", fill: "#0c121d", stroke: "#93a0b8", "stroke-width": .8}, body);   // the deck inside
    el("rect", {x: -70, y: -5, width: 108, height: 10, fill: "#1b2434"}, body);                                               // the aisle
    el("path", {d: "M-66 0 H36", stroke: s.accent, "stroke-width": 1.2, "stroke-dasharray": "2 6", opacity: .8}, body);
    el("path", {d: "M-66 -31 H24 M-66 31 H24", stroke: s.accent, "stroke-width": 2.2, "stroke-linecap": "round"}, body);       // the livery
    el("path", {d: "M38 -19 Q56 -16 62 0 Q56 16 38 19 Z", fill: "url(#gGlass)", opacity: .85, stroke: INK, "stroke-width": .8}, body);
    el("rect", {x: 41, y: -5, width: 9, height: 10, rx: 3, fill: "#39455a", stroke: INK, "stroke-width": .6}, body);
    const nBay = bayCount(src), cols = Math.ceil(nBay / 2) || 1, cw = 96 / cols;
    const bays = Array.from({length: cols * 2}, (_, k) => { const c = k >> 1, low = k & 1, x = -62 + c * cw + 1, y = low ? 7 : -25;
      const bay = el("rect", {class: "bay none", x, y, width: cw - 2, height: 18, rx: 1.5}, body);
      return {bay, lamp: lamp(body, x + (cw - 2) / 2, y + 9, Math.min(4.2, cw / 5))}; });
    const beacon = lamp(body, 76, 0, 3.2);
    let pod = null;
    if (src.pod && SHIP_ID.test(str(src.pod.id, 32))) {   // the test copy, clamped to the side; clicked on its own
      const pg = el("g", {"data-kind": "pod", "data-id": src.pod.id, tabindex: 0, role: "button", "aria-label": "Test copy " + src.pod.id}, body);
      el("rect", {x: -22, y: 33, width: 8, height: 12, fill: "#55627a", stroke: INK, "stroke-width": .8}, pg);
      el("rect", {class: "shell", x: -46, y: 43, width: 56, height: 19, rx: 9.5, fill: "url(#gSkin)", stroke: INK, "stroke-width": 1.2}, pg);
      const bay = el("rect", {class: "bay none", x: -39, y: 47, width: 42, height: 11, rx: 5.5}, pg);
      const light = lamp(pg, -18, 52.5, 3.2);
      el("title", {}, pg, "Test copy: " + src.pod.id);
      pod = podEls[src.pod.id] = {g: pg, light, bay};
    }
    const ny = s.y + s.up * (90 * s.scale + 13) + 4.5;
    el("text", {class: "name", x: s.x, y: ny}, g, s.name);
    const marks = el("g", {transform: `translate(${s.x} ${s.up < 0 ? ny - 25 : ny + 8})`, "pointer-events": "none"}, g);
    el("title", {}, g, s.name);
    shipEls[s.id] = {g, heat, bays, beacon, flames, pod, marks};
  }

  // ---- the crew, drawn last so they are on top ----
  parts.scan = [0, 1].map(() => { const g = el("g", {class: "scan"});
    return {g, beam: el("path", {fill: "none", "stroke-width": 1.6, "stroke-dasharray": "3 6"}, g), ring: el("path", {fill: "none", "stroke-width": 2.4, "stroke-linecap": "round", "stroke-linejoin": "round"}, g)}; });
  for (const c of [...CREW, WATCH]) {
    const g = el("g", {"data-kind": c === WATCH ? "watch" : "crew", "data-id": c.id, tabindex: 0, role: "button", "aria-label": c.name});
    el("circle", {class: "ring", cx: 0, cy: -2, r: 19}, g);
    const shadow = el("ellipse", {cx: 0, cy: 13, rx: 8, ry: 2.6, fill: "#000", opacity: .4}, g);
    const fig = el("g", {}, g);
    el("rect", {class: "leg1", x: -5, y: 5, width: 4.2, height: 8, rx: 2, fill: "#27344f"}, fig);
    el("rect", {class: "leg2", x: .8, y: 5, width: 4.2, height: 8, rx: 2, fill: "#27344f"}, fig);
    el("rect", {x: -8.5, y: -6, width: 17, height: 10, rx: 3.5, fill: "#55688c"}, fig);
    el("rect", {x: -9.5, y: -4, width: 3.5, height: 9, rx: 1.7, fill: c.color}, fig);
    el("rect", {x: 6, y: -4, width: 3.5, height: 9, rx: 1.7, fill: c.color}, fig);
    el("rect", {x: -6, y: -5, width: 12, height: 12, rx: 4, fill: c.color, stroke: INK, "stroke-width": .8}, fig);
    el("path", {d: BADGE[c.id], fill: "none", stroke: c === WATCH ? "#1a2130" : "#fff", "stroke-width": 1.2, "stroke-linecap": "round", "stroke-linejoin": "round"}, fig);
    el("circle", {cx: 0, cy: -11.5, r: 7.2, fill: "#f4f2ea", stroke: INK, "stroke-width": .8}, fig);
    el("rect", {x: -5, y: -14.5, width: 10, height: 5.6, rx: 2.8, fill: "#15233d"}, fig);
    el("rect", {x: -3.6, y: -13.6, width: 3.4, height: 1.5, rx: .75, fill: "#9fd8ff"}, fig);
    if (c.id === "lookout") { el("path", {d: "M5 -17 L8 -23", stroke: "#f4f2ea", "stroke-width": 1.2}, fig); el("circle", {cx: 8, cy: -23.5, r: 1.5, fill: c.color}, fig); }
    if (c === WATCH) { el("rect", {x: 8, y: -2, width: 5, height: 7, rx: 1, fill: "#2a3345", stroke: INK, "stroke-width": .5}, fig); el("circle", {cx: 10.5, cy: 0, r: 1.3, fill: "#ffe2b0"}, fig); }   // its lantern
    const parcel = el("g", {class: "parcel", opacity: 0}, g);
    el("rect", {x: 9, y: -3, width: 8, height: 8, rx: 1.5, fill: "var(--behind)", stroke: "#5c4310", transform: "rotate(12 13 1)"}, parcel);
    const zzz = el("text", {class: "zzz", x: 7, y: -19}, g, "z");
    const who = el("text", {class: "who", x: 0, y: 22}, g, c.name);
    const bubble = el("g", {class: "bubble", opacity: 0}, g);
    el("rect", {x: -14, y: -42, width: 28, height: 15, rx: 7.5}, bubble); el("path", {d: "M-4 -28 L0 -22 L4 -28 Z"}, bubble);
    el("text", {y: -31.5}, bubble, "• • •");      // the words are in the message on the right
    crewEls[c.id] = {g, fig, shadow, parcel, zzz, who, bubble};
    Object.assign(c, c === WATCH ? c.seat : spot(c.at, c.i));
  }
  built = true;
}

function spot(at, i) {
  if (at.t === "ship" && shipById[at.id]) { const s = shipById[at.id]; return {x: s.x, y: s.y - s.up * 14 * s.scale + (i - 2) * 21 * s.scale}; }
  return room(at.t === "room" && room(at.id) ? at.id : "bunks").stand(i);
}
// Out of the door to the long corridor, along it, in through the door or out the docking tube.
function path(from, to, i) {
  const node = a => a.t === "ship" && shipById[a.id] ? shipById[a.id] : room(a.id) || room("bunks");
  const a = node(from), b = node(to), pts = [];
  if (from.t === "ship" && shipById[from.id]) pts.push(a.tail, a.port);
  pts.push({x: a.ax, y: SPINE}, {x: b.ax, y: SPINE});
  if (to.t === "ship" && shipById[to.id]) pts.push(b.port, b.tail);
  pts.push(spot(to, i));
  return pts;
}
const same = (a, b) => a.t === b.t && a.id === b.id;

// ---- movement: each figure follows its role's run; errands (a parcel to the bridge) go first ----
function send(c, to, done) {
  const ids = [c.at, to].filter(a => a.t === "ship" && pipes[a.id]).map(a => a.id);
  for (const id of ids) pipes[id].trail.classList.add("on");
  c.queue = path(c.at, to, c.i); c.at = to;
  c.arrived = () => { for (const id of ids) pipes[id].trail.classList.remove("on"); if (done) done(); };
  if (still() || !SET.crewWalk) arrive(c);
}
function arrive(c) {   // no walk: there at once
  if (!c.queue.length) return;
  const p = c.queue[c.queue.length - 1]; c.x = p.x; c.y = p.y; c.queue = [];
  const a = c.arrived; c.arrived = null; if (a) a();
}
function steer(c) {
  if (c.queue.length) return;
  if (c.errands.length) {
    c.errands.shift(); c.asleep = false; c.parcel = true;
    send(c, {t: "room", id: "bridge"}, () => { c.parcel = false; });
  } else if (!same(c.at, c.target)) {
    c.asleep = false;
    send(c, c.target);
  } else if (c.target.id === "bunks") c.asleep = true;
}
// The watch's round: out of the bridge, along the corridor to the far door and back to the seat,
// stopping at every docking door to look at the ship (or the two ships) behind it.
function startRound() {
  if (!built || still() || !SET.round || WATCH.queue.length || WATCH.wait > 0) return;
  const doors = new Map();
  for (const s of SHIPS) { const k = Math.round(s.ax); if (!doors.has(k)) doors.set(k, []); doors.get(k).push(s.id); }
  const stops = [...doors].sort((a, b) => b[0] - a[0]).map(([x, ids]) => ({x, y: SPINE, ships: ids}));
  if (!stops.length) return;
  const door = {x: room("bridge").ax + 36, y: SPINE};
  WATCH.queue = [door, ...stops, door, WATCH.seat];
}
function scan(ids) {
  const incidents = arr(S && S.incidents);
  parts.scan.forEach((m, k) => {
    const s = shipById[ids[k]];
    if (!s) { m.g.classList.remove("on"); return; }
    const pod = Object.keys(podParent).find(id => podParent[id] === s.id);
    const worst = incidents.filter(i => i.ship === s.id || i.ship === pod).reduce((low, i) => Math.min(low, okNum(i.level) ? i.level : 4), 5);
    const color = LEVEL_COLOR[worst] || "var(--ok)";
    m.beam.setAttribute("d", `M${s.ax} ${SPINE} L${P(s.tail)}`); m.beam.setAttribute("stroke", color);
    // four corner brackets around the ship and its name
    const w = 62 * s.scale, inner = s.y - s.up * 88 * s.scale, outer = s.y + s.up * (94 * s.scale + 24), x0 = s.x - w, x1 = s.x + w, y0 = Math.min(inner, outer), y1 = Math.max(inner, outer), q = 14;
    m.ring.setAttribute("d", `M${x0} ${y0 + q} V${y0} H${x0 + q} M${x1 - q} ${y0} H${x1} V${y0 + q} M${x1} ${y1 - q} V${y1} H${x1 - q} M${x0 + q} ${y1} H${x0} V${y1 - q}`);
    m.ring.setAttribute("stroke", color);
    m.g.classList.add("on");
  });
}
function watchFrame(dt) {
  const w = WATCH, e = crewEls.watch;
  if (!e) return;
  if (w.wait > 0) { w.wait -= dt; if (w.wait <= 0) scan([]); }
  else if (w.queue.length) {
    const p = w.queue[0], dx = p.x - w.x, dy = p.y - w.y, d = Math.hypot(dx, dy), step = SPEEDS[SET.speed] * dt;
    if (d <= step) { w.x = p.x; w.y = p.y; w.queue.shift(); if (p.ships) { scan(p.ships); w.wait = .6; } }
    else { w.x += dx / d * step; w.y += dy / d * step; }
  }
  const out = w.queue.length > 0 || w.wait > 0;
  e.g.setAttribute("transform", `translate(${w.x.toFixed(1)} ${w.y.toFixed(1)}) scale(${out ? 1.35 : 1.15})`);
  e.fig.setAttribute("class", w.queue.length && w.wait <= 0 ? "walk" : "");
  e.fig.setAttribute("opacity", w.stale ? .55 : 1); e.shadow.setAttribute("opacity", out ? .4 : 0);
  e.zzz.style.display = w.stale ? "" : "none";       // no pass for three minutes: the watch has stopped
  e.who.setAttribute("opacity", out ? 0 : 1); e.parcel.setAttribute("opacity", 0); e.bubble.setAttribute("opacity", 0);
}
let last = performance.now();
function frame(now) {
  const dt = Math.min(.05, (now - last) / 1000); last = now;
  if (built) for (const c of CREW) {
    steer(c);
    if (c.queue.length) {
      const p = c.queue[0], dx = p.x - c.x, dy = p.y - c.y, d = Math.hypot(dx, dy), step = 150 * dt;
      if (d <= step) { c.x = p.x; c.y = p.y; c.queue.shift(); if (!c.queue.length && c.arrived) { const a = c.arrived; c.arrived = null; a(); } }
      else { c.x += dx / d * step; c.y += dy / d * step; }
    }
    // Written only when it changes: a still ship costs no layout.
    const e = crewEls[c.id], walking = c.queue.length > 0, say = Date.now() < c.sayUntil && !c.asleep;
    const on = crewUp(c), key = `${c.x.toFixed(1)} ${c.y.toFixed(1)} ${c.asleep} ${walking} ${c.parcel} ${say} ${c.at.t} ${on}`;
    if (key === e.key) continue;
    e.key = key;
    e.g.setAttribute("transform", `translate(${c.x.toFixed(1)} ${c.y.toFixed(1)}) scale(1.35)`);
    e.g.style.display = c.asleep || !on ? "none" : "";   // asleep: the figure is the sleeper in its bunk
    e.fig.setAttribute("class", walking ? "walk" : "");
    e.zzz.style.display = "none";
    e.who.setAttribute("opacity", c.at.t === "ship" ? 0 : 1);
    e.parcel.setAttribute("opacity", c.parcel ? 1 : 0);
    e.bubble.setAttribute("opacity", say ? 1 : 0);
    const bunk = parts.bunkOf[c.id].classList;          // no crew connected, or not this role: a bare bunk
    bunk.toggle("none", !on); bunk.toggle("in", on && c.asleep); bunk.toggle("out", on && !c.asleep);
  }
  if (built) watchFrame(dt);
  requestAnimationFrame(frame);
}
requestAnimationFrame(frame);

// ---- messages on the right, and what waits for the owner pinned top right ----
const toasts = document.getElementById("toasts"), pins = document.getElementById("pins");
function message(from, color, text, kind, crewId) {
  const t = h("div", "toast " + (kind || ""));
  t.style.borderLeftColor = color;
  const b = h("b"), d = h("span", "dot"); d.style.background = color; b.append(d, document.createTextNode(from));
  t.append(b, document.createTextNode(text));
  if (own(crewById, crewId)) t.dataset.crew = crewId;
  toasts.appendChild(t);
  while (toasts.children.length > 5) toasts.firstChild.remove();
  setTimeout(() => t.remove(), 10000);
}
function flash(node) { if (!node || still()) return; node.classList.remove("on"); void node.getBoundingClientRect(); node.classList.add("on"); }

// ---- the three things the page may do to an incident: exactly what the command line can ----
async function post(fields) {
  const body = new URLSearchParams(Object.assign({}, fields, {token: TOKEN}));
  const r = await fetch("/act", {method: "POST", credentials: "same-origin", headers: {"Content-Type": "application/x-www-form-urlencoded"}, body});
  let answer = {};
  try { answer = await r.json(); } catch (e) { answer = {}; }
  if (!r.ok) throw new Error(str(answer.error, 120) || "HTTP " + r.status);
  return answer;
}
const ACT_TEXT = {close: "Close", fixed: "Close as fixed", ignore: "Ignore", reopen: "Open again", fix: "Fix it"};
const ACT_TITLE = {close: "It is dealt with. The same thing later opens it again.", fixed: "The cause is gone: if it comes back, it comes back as S2 or worse.",
  ignore: "It is noise: still counted, never raised again.", reopen: "Back among the open incidents.",
  fix: "The Engineer writes a fix in its sandbox; Mothership checks it, the Gunner reviews it, and only then is a pull request opened for you. Merging stays yours."};
const ACT_DONE = {fix: "goes to the Engineer: a pull request comes back, or a word why not", close: "is closed", fixed: "is closed as fixed: if it comes back, you are told loudly", ignore: "is noise from now on: counted, never raised", reopen: "is open again"};
const OPEN_STATES = ["open", "investigating", "reported"];
// One press: sent, checked again by the server against the ledger, and the picture read afresh.
async function press(action, incident, key) {
  if (sent[key] || !own(ACT_TEXT, action) || !okNum(incident)) return;
  sent[key] = "Sending …"; renderAll();
  try {
    await post({action, incident});
    message("You", "var(--ok)", `#${incident} ${ACT_DONE[action]}`, "ok");
    await load();
  } catch (e) { message("The ship", "var(--bad)", "Not done: " + e.message, "bad"); }
  delete sent[key]; renderAll();
}
const answersFor = i => OPEN_STATES.includes(i.state) ? [...(i.can_fix === true ? ["fix"] : []), "close", "fixed", "ignore"] : ["reopen"];
// A crew pull request: the link is built here from an owner, a repository and a number that each pass their check.
const prOk = p => { p = obj(p); return OWNER.test(str(p.owner, 40)) && REPO.test(str(p.repo, 101)) && p.repo !== "." && p.repo !== ".." && okNum(p.number); };
const prUrl = p => `https://github.com/${p.owner}/${p.repo}/pull/${p.number}`;
const prHtml = i => prOk(i.pr) ? `<span class="meta"><a href="${esc(prUrl(i.pr))}" target="_blank" rel="noopener noreferrer">pull request ${i.pr.number}</a>` +
  `<span>${esc(own(VERDICT_TEXT, str(i.pr.verdict, 10)) || "")}</span></span>` : "";
const VERDICT_TEXT = {approve: "the Gunner approved it", changes: "the Gunner asked for changes", unsure: "the Gunner could not tell"};
const buttonsHtml = (incident, answers, key) => sent[key] ? `<span class="hint">${esc(sent[key])}</span>` :
  answers.map(a => `<button type="button" data-act="${a}" data-key="${esc(key)}" data-incident="${esc(incident)}" title="${esc(ACT_TITLE[a])}">${ACT_TEXT[a]}</button>`).join("");
const NEED_TEXT = {report: "the Lookout's report", look: "look, then close", pr: "a pull request to merge"};
const PINS_MAX = 4;
function waitingPin(w) {
  const id = w.id, t = h("div", "pin"), key = "i" + id;
  t.dataset.incident = id; t.dataset.pin = key; t.tabIndex = 0;
  const head = h("div", "ph"); head.append(h("span", "lab", "Needs you: " + (own(NEED_TEXT, w.why) || NEED_TEXT.look)), h("span", "id", `S${levelOf(w) || "?"} #${id}`));
  t.append(head, h("b", "", shipName(str(w.ship, 32))), document.createTextNode(" " + str(w.title, 200)));
  const more = h("div", "more");
  if (str(w.cause, 400)) more.appendChild(h("div", "sub", "The Lookout: " + str(w.cause, 400)));
  if (w.why === "pr" && prOk(w.pr)) { const a = h("a", "", `Pull request ${w.pr.number}` + (own(VERDICT_TEXT, str(w.pr.verdict, 10)) ? ": " + VERDICT_TEXT[w.pr.verdict] : ""));
    a.href = prUrl(w.pr); a.target = "_blank"; a.rel = "noopener noreferrer"; more.appendChild(a); }
  const steps = arr(w.needs).map(s => str(s, 160)).filter(Boolean);
  if (steps.length) { const ol = h("ol"); for (const s of steps) ol.appendChild(h("li", "", s)); more.appendChild(ol); }
  const row = h("div", "acts");
  if (sent[key]) row.appendChild(h("span", "sent", sent[key]));
  else for (const a of ["close", "ignore"]) { const b = h("button", "", ACT_TEXT[a]); b.type = "button"; b.title = ACT_TITLE[a];
    b.dataset.act = a; b.dataset.key = key; b.dataset.incident = id; row.appendChild(b); }
  more.appendChild(row); t.appendChild(more);
  if (openPin === key || sent[key]) t.classList.add("open");
  return t;
}
let pinKey = "", openPin = "";
function renderPins() {
  const waiting = arr(S && S.waiting).filter(w => okNum(obj(w).id));
  const key = JSON.stringify([waiting.map(w => [w.id, w.why, w.level, w.title, w.cause, w.needs, w.pr]), sent]);
  if (key === pinKey) return;
  pinKey = key; pins.textContent = "";
  for (const w of waiting.slice(0, PINS_MAX)) pins.appendChild(waitingPin(w));
  const rest = waiting.length - PINS_MAX;
  if (rest > 0) {
    const t = h("div", "pin"); t.dataset.room = "bridge"; t.tabIndex = 0;
    const head = h("div", "ph"); head.append(h("span", "lab", "Needs you"), h("span", "id", "+" + rest));
    t.append(head, document.createTextNode(`${rest} more ${rest === 1 ? "waits" : "wait"} for you. Press to see ${rest === 1 ? "it" : "them"} on the bridge.`));
    pins.appendChild(t);
  }
}

// ---- events: messages, errands and the full log ----
function errand(c, incident) {
  if (errandsDone.has(incident)) return;
  errandsDone.add(incident); c.errands.push(incident);
}
function onEvent(e, live) {
  logEvents.unshift(e);
  if (logEvents.length > 500) logEvents.length = 500;
  if (!live || e.id <= logFrom) return;
  const c = own(crewById, e.role), t = cap(str(e.text, 200)), ship = SHIP_ID.test(e.ship) ? e.ship : "", on = ship ? ship + ": " : "";
  switch (e.kind) {
    case "tool": if (c) { c.sayUntil = Date.now() + 4000; message(c.name, c.color, t || "Working", "", c.id); } break;
    case "run-start": if (c) message(c.name, c.color, t || `Starting on ${shipName(ship)}`, "", c.id); break;
    case "run-end": case "verdict": if (c) message(c.name, c.color, t || "Done", "", c.id); break;
    case "alarm": flash(parts.dish); message("The watch", "var(--bad)", on + (t || "Alarm"), "bad"); break;
    case "incident": case "level": message("The watch", "var(--s2)", on + (t || "New incident"), "bad"); break;
    case "quiet": case "recovered": message("The watch", "var(--ok)", on + (okNum(e.incident) ? `#${e.incident} ` : "") + (str(e.text, 200) || "closed by itself"), "ok"); break;
    case "restart": message("The watch", "var(--behind)", on + (t || "Restart"), "you"); break;
    case "summary": flash(parts.dish); message("The watch", "var(--accent)", t || "Morning summary"); break;
    case "owner": message("You", "var(--ok)", t, "ok"); break;
    case "needs-owner": message("Needs you", "var(--behind)", t || "Something waits for you", "you"); if (c && okNum(e.incident)) errand(c, e.incident); break;
    default: if (t) message(c ? c.name : "The watch", c ? c.color : "var(--accent)", on + t, "", c && c.id);
  }
}
async function pollEvents() {
  let again = 2000;
  try {
    const r = await fetch(`/events?after=${lastEvent}`, {cache: "no-store", credentials: "same-origin"});
    if (r.ok) {
      const d = await r.json(), list = arr(d.events).filter(e => okNum(obj(e).id) && e.id > lastEvent);
      const live = eventsStarted;
      for (const [k, e] of list.entries()) {
        // Past every event, even one that fails to draw: one bad event must never stop the feed.
        lastEvent = Math.max(lastEvent, e.id);
        try { onEvent(e, live && k >= list.length - 6); } catch (err) { /* skipped */ }    // a burst shows its newest few
      }
      if (list.length >= 200) again = 300;
      else eventsStarted = true;
      if (live) renderLog();
      if (list.length) renderLogState();
    }
  } catch (e) { /* the next poll tries again */ }
  setTimeout(pollEvents, again);
}

// ---- the state: ships, rooms, crew ----
function shipState(s) { return ["ok", "behind", "bad", "off"].includes(s) ? s : "off"; }
const LEDGER_KEYS = ["crew_installed", "crew", "incidents", "waiting", "closed", "budget", "record", "last_message", "last_event", "stopped", "watch_at",
  "stale", "trouble", "notifiers", "alerts", "restarts", "usage"];
// Under a ship's name: a square per open incident in its level's colour, and how far behind its upstream it is.
function shipMarks(e, mine, behind) {
  const levels = mine.map(i => okNum(i.level) && i.level <= 4 ? i.level : 4).sort().slice(0, 6), text = behind ? `${behind} behind` : "";
  const key = levels.join("") + "|" + text;
  if (e.marksKey === key) return;
  e.marksKey = key; e.marks.textContent = "";
  const tw = text.length * 5.2, w = levels.length * 10 + (levels.length && text ? 5 : 0) + tw;
  let x = -w / 2;
  for (const l of levels) { el("rect", {x, y: 0, width: 7.5, height: 7.5, rx: 1.5, fill: LEVEL_COLOR[l], stroke: INK, "stroke-width": .8}, e.marks); x += 10; }
  if (text) el("text", {class: "tag", x: x + (levels.length ? 5 : 0) + tw / 2, y: 7.6}, e.marks, text);
}
function apply(s) {
  const list = arr(s.ships).filter(x => SHIP_ID.test(str(obj(x).id, 40)));
  // The ledger was locked or unreadable this time: keep what was last shown of it (the pins stay),
  // with the note saying so, rather than an empty ship for one poll.
  if (s.ledger_unreadable && S) for (const k of LEDGER_KEYS) s[k] = S[k];
  const ids = list.map(x => x.id + ":" + bayCount(x) + (x.pod && SHIP_ID.test(str(x.pod.id, 40)) ? "+" + x.pod.id : "")).join(",") + (s.crew_installed ? "|crew" : "");
  if (built && ids !== builtIds) { location.reload(); return; }   // a ship or a container was added or removed, or a crew connected: draw afresh
  S = s;
  if (!built) { build(list, !!s.crew_installed, (str(s.host, 20).replace(/[^A-Za-z0-9-]/g, "") || "mothership").toUpperCase()); builtIds = ids; }
  const incidents = arr(s.incidents).filter(i => okNum(obj(i).id));
  for (const x of list) {
    const st = shipState(x.state), e = shipEls[x.id], p = pipes[x.id];
    if (!e) continue;
    p.strip.setAttribute("class", "strip " + st);
    setLamp(e.beacon, st);
    const boxes = arr(x.containers);
    e.bays.forEach((b, i) => { const bs = i < boxes.length ? shipState(str(obj(boxes[i]).state, 10) || st) : "none";
      b.bay.setAttribute("class", "bay " + bs); setLamp(b.lamp, bs === "none" ? "off" : bs); b.lamp.style.display = bs === "none" ? "none" : ""; });
    e.g.setAttribute("class", (st === "off" ? "dark" : "") + (selected && selected.kind === "ship" && selected.id === x.id ? " sel" : ""));
    e.flames.style.display = st === "off" ? "none" : "";
    const pod = x.pod && SHIP_ID.test(str(x.pod.id, 32)) ? x.pod : null;
    if (pod && e.pod) { setLamp(e.pod.light, shipState(pod.state)); e.pod.bay.setAttribute("class", "bay " + shipState(pod.state)); }
    const mine = incidents.filter(i => i.ship === x.id || (pod && i.ship === pod.id));
    const heat = mine.reduce((m, i) => Math.max(m, ({1: 1, 2: .75, 3: .4, 4: .12})[i.level] || .2), 0);
    e.heat.style.opacity = heat.toFixed(2);
    shipMarks(e, mine, num(x.behind) && x.behind > 0 ? Math.min(999, Math.round(x.behind)) : 0);
  }
  const first = !CREW.some(c => c.seen);
  // A new pass in the ledger: the watch walks its round. On the first look only for a pass that has just ended.
  const walked = num(s.watch_at) || 0, age = (num(s.at) || 0) - walked;
  WATCH.stale = !!s.stale || !walked;
  if (walked > WATCH.lastAt) { if (WATCH.lastAt || age < 45) startRound(); WATCH.lastAt = walked; }
  for (const c of CREW) {
    const role = obj(own(obj(s.crew), c.id));
    c.run = role.run && typeof role.run === "object" ? role.run : null;
    c.last = arr(role.last);
    if (c.run) { const ship = shipFor(str(c.run.ship, 32)); c.target = ship ? {t: "ship", id: ship} : {t: "room", id: c.home}; }
    else c.target = {t: "room", id: "bunks"};
    if (first) { c.at = c.target; Object.assign(c, spot(c.at, c.i)); c.asleep = !c.run; }
    c.seen = true;
  }
  // A report newly waiting for the owner: the Lookout carries it to the bridge, then goes to bed.
  // A pull request the Gunner has reviewed: the Gunner carries it.
  const carried = w => obj(w).why === "report" || obj(w).why === "pr";
  if (!arr(s.waiting).some(carried)) errandsDone.clear();      // numbers may come round again (the demo's loop)
  for (const w of arr(s.waiting)) {
    if (!carried(w) || !okNum(w.id) || errandsDone.has(w.id)) continue;
    if (first) { errandsDone.add(w.id); continue; }
    errand(w.why === "pr" ? crewById.gunner : crewById.lookout, w.id);
  }
  if (logFrom > (num(s.last_event) || 0) && !s.ledger_unreadable && s.record) setLogFrom(0);
  if (!eventsLoop) { eventsLoop = true; lastEvent = Math.max(0, (num(s.last_event) || 0) - 200); pollEvents(); }
  if (selected && selected.kind === "incident") loadCase();
  renderAll();
}
async function load() {
  const r = await fetch("/state", {cache: "no-store", credentials: "same-origin"});
  if (r.status === 401) { location.reload(); return; }      // logged out (the token was made anew): the page says how to get in
  if (!r.ok) throw new Error("HTTP " + r.status);
  apply(obj(await r.json()));
  note.dataset.offline = "";
}
async function poll() {
  try { await load(); } catch (e) { note.dataset.offline = "No contact with Mothership"; renderNote(); }
  setTimeout(poll, 4000);
}
// One incident's case (its evidence lines, its counts, what was done), read when it is opened and with every state.
async function loadCase() {
  const id = CASE.id; if (!okNum(id)) return;
  try {
    const r = await fetch(`/incident?id=${id}`, {cache: "no-store", credentials: "same-origin"});
    let d = {}; try { d = obj(await r.json()); } catch (e) { d = {}; }
    if (CASE.id !== id) return;
    if (r.ok) { CASE.data = d; CASE.error = ""; } else CASE.error = str(d.error, 120) || "HTTP " + r.status;
  } catch (e) { if (CASE.id === id) CASE.error = "No contact with Mothership"; }
  renderAll();
}

// ---- the detail panel: what was clicked, large, docked on the right; and the full log behind its button ----
const card = document.getElementById("card"), cardBody = document.getElementById("cardBody");
const logg = document.getElementById("logg"), loggBody = document.getElementById("loggBody"), note = document.getElementById("note");
const dl = rowsIn => "<dl>" + rowsIn.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${v}</dd>`).join("") + "</dl>";
const dot = st => `<span class="dot ${shipState(st)}"></span>`;
// A status word as a small tag, and a number with its unit. Both take text that is already safe: a number, or esc()'d.
const tag = (text, cls) => `<span class="st${cls ? " " + cls : ""}">${text}</span>`;
const val = (n, unit) => `<span class="v">${n}</span>` + (unit ? `<span class="u">${unit}</span>` : "");
const of = (a, b, unit) => `<span class="v">${a}</span><span class="u">of</span> ` + val(b, unit);
const ago = t => { if (!num(t) || !S) return "–"; const s = Math.max(0, Math.round((num(S.at) || 0) - t));
  return s < 90 ? s + " s ago" : s < 5400 ? Math.floor(s / 60) + " min ago" : s < 129600 ? Math.floor(s / 3600) + " h ago" : Math.floor(s / 86400) + " days ago"; };
const NO_CREW = '<p class="quiet">The crew is not connected yet. <code>./mothership claude</code> connects your Claude and wakes the Lookout.</p>';
const levelOf = i => okNum(i.level) && i.level <= 4 ? i.level : 0;
const lvl = i => `<span class="lvl" style="background:${LEVEL_COLOR[levelOf(i)] || "var(--dim)"}">S${levelOf(i) || "?"}</span>`;
// One incident as a line: its number, its level, the title as it came (it opens the case), and under
// it the state, the count and when it was last seen. `more` goes under that, `side` at the end of the line.
function incidentLine(i, more, side, where) {
  return `<li><span class="id">#${i.id}</span>${lvl(i)}<div class="inf"><button type="button" class="lnk ttl" data-open="${i.id}" title="Open the case: its evidence and what was done">${esc(str(i.title, 200))}</button>` +
    `<span class="meta">${where ? `<b>${esc(shipName(str(i.ship, 32)))}</b>` : ""}${tag(esc(own(STATE_TEXT, i.state) || str(i.state, 20)), i.state === "reported" ? "behind" : "")}` +
    `<span>seen ${val((num(i.count) || 0) + "×")}</span><span>last ${val(when(i.last_seen))}</span></span>${more || ""}</div>${side || ""}</li>`;
}
const actsHtml = i => prHtml(i) + `<div class="acts">${buttonsHtml(i.id, answersFor(i), "i" + i.id)}</div>`;
// A list of incidents, the ones that matter first: S1 to S3 as they are, and a long tail of S4 (mostly
// noise) folded away under one line. Which folds are open is remembered while the page is.
const folds = {};
function incidentsHtml(inc, key, where) {
  const line = i => incidentLine(i, actsHtml(i), "", where);
  const tail = inc.filter(i => levelOf(i) === 4), main = tail.length > 3 ? inc.filter(i => levelOf(i) !== 4) : inc;
  return (main.length ? '<ul class="inc">' + main.map(line).join("") + "</ul>" : "") +
    (main !== inc ? `<details class="fold" data-fold="${esc(key)}"${folds[key] ? " open" : ""}><summary>${tail.length} at S4, only counted</summary><ul class="inc">${tail.map(line).join("")}</ul></details>` : "");
}
const HOW_TEXT = {owner: "closed by you", itself: "closed itself", fixed: "closed as fixed", ignored: "ignored"};
const closedList = () => arr(S && S.closed).filter(i => okNum(obj(i).id));
function closedHtml(list) {
  if (!list.length) return '<p class="sub">Nothing was put away in the last 7 days.</p>';
  return '<ul class="inc">' + list.map(i => incidentLine(i,
    `<span class="meta"><span>${esc(own(HOW_TEXT, i.how) || "closed")} ${val(when(i.closed_at))}</span></span>`,
    `<span class="side">${buttonsHtml(i.id, ["reopen"], "i" + i.id)}</span>`, true)).join("") + "</ul>";
}
// The commit a ship's checkout is on. The link is built here from an owner, a repository and a commit id that each pass their check.
function commitHtml(x) {
  const sha = str(x.version, 40), g = obj(x.github), owner = str(g.owner, 40), repo = str(g.name, 101), subject = str(x.subject, 120);
  if (!sha) return "–";
  const ok = OWNER.test(owner) && REPO.test(repo) && repo !== "." && repo !== ".." && SHA.test(sha);
  const link = (url, label) => `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${label}</a>`;
  // "#53" in the subject is the pull request that was merged: linked too, in the same repository.
  const words = !ok ? esc(subject) : subject.split(/(#[0-9]{1,7}(?![0-9]))/).map((part, k) => k % 2 ? link(`https://github.com/${owner}/${repo}/pull/${part.slice(1)}`, esc(part)) : esc(part)).join("");
  return (ok ? link(`https://github.com/${owner}/${repo}/commit/${sha}`, `<code>${esc(sha)}</code>`) : `<code>${esc(sha)}</code>`) + " " + words;
}
const openIncidents = () => arr(S && S.incidents).filter(i => okNum(obj(i).id));
const none = n => n || "nothing";
// One plain sentence on what the room is, then its numbers. Every room here shows something Mothership knows.
const SYSTEM = {
  bridge: () => { const w = arr(S && S.waiting).filter(x => okNum(obj(x).id));
    return ["What only you can end. An S1 or an S2 never closes itself: it waits here until you have looked.",
      dl([["To look at", none(w.filter(x => x.why === "look").length)], ...(installed() ? [["Reports to read", none(w.filter(x => x.why === "report").length)]] : []),
        ...(S && S.mode === "full" ? [["Pull requests to merge", none(w.filter(x => x.why === "pr").length)]] : [])]) +
      "<h3>Waiting for you</h3>" + (w.length ? incidentsHtml(w, "bridge", true) : '<p class="sub">Nothing waits for you.</p>')]; },
  radar: () => { const inc = openIncidents();
    return ["Every open incident, worst first. One per cause, however many lines it took.",
      dl([["Open", val(inc.length)], ...[1, 2, 3, 4].map(l => ["S" + l, val(inc.filter(i => (levelOf(i) || 4) === l).length)])]) +
      (inc.length ? "<h3>Incidents</h3>" + incidentsHtml(inc, "radar", true) : '<p class="sub">Nothing is open.</p>')]; },
  sensors: () => { const t = arr(S && S.trouble).map(x => str(x, 120)).filter(Boolean), ships = arr(S && S.ships).length + Object.keys(podParent).length;
    return ["The watch reads every ship's logs, containers and web errors once a minute. This is how that is going.",
      dl([["The watch", !num(S.watch_at) ? tag("no pass yet") : S.stale ? tag("stopped", "bad") : tag("running", "ok")],
        ["Last pass", num(S.watch_at) ? `${val(hhmmss(S.watch_at))}<span class="u">${ago(S.watch_at)}</span>` : "–"],
        ["Sources", `${val(num(S.sources) || 0)}<span class="u">on ${ships} ship${ships === 1 ? "" : "s"}</span>`],
        ["Could not read", t.length ? tag(String(t.length), "bad") : tag("nothing", "ok")]]) +
      (t.length ? "<h3>Could not read, the last pass</h3><ul>" + t.map(x => `<li>${esc(x)}</li>`).join("") + '</ul><p class="hint"><code>./mothership doctor</code> says how to fix each one.</p>' : "") +
      (S.stale ? '<p class="quiet">No pass in the last three minutes. <code>./mothership up</code> starts the watch.</p>' : "")]; },
  comms: () => { const n = arr(S && S.notifiers).map(obj), m = obj(S && S.last_message);
    const line = x => x.state === "bad" ? `${tag("failing", "bad")}since ${val(when(x.failed))}<span class="sub">${esc(str(x.why, 80))}</span>` :
      x.state === "ok" ? `${tag("ok", "ok")}last sent ${val(when(x.ok))}` : tag("nothing sent yet");
    return ["Where the S1 alarm and the morning summary go. Everything they say is also on this page.",
      (n.length ? dl(n.map(x => [str(x.name, 12), line(x)])) : '<p class="quiet">No notifier is set up: alarms are shown here and by <code>./mothership status</code> only. docs/GUIDE.md shows how to add one.</p>') +
      dl([["Last message", m.text ? `${esc(str(m.text, 200))} <span class="time">${when(m.at)}</span>` : "none yet"]]) +
      (n.some(x => x.state === "bad") ? '<p class="hint"><code>./mothership doctor --send</code> tries each one now.</p>' : "")]; },
  reports: () => { const r = openIncidents().filter(i => i.state === "reported");
    return ["What the Lookout found: the cause as it reads it, and how sure it is.",
      r.length ? '<ul class="inc">' + r.map(i => incidentLine(i, (str(i.cause, 400) ? `<p class="hint">${esc(str(i.cause, 400))}</p>` : "") +
        `<span class="meta">${str(i.class, 30) ? tag(esc(str(i.class, 30))) : ""}${str(i.confidence, 12) ? `<span>confidence ${val(esc(str(i.confidence, 12)))}</span>` : ""}</span>`, "", true)).join("") + "</ul>"
        : '<p class="sub">No report is waiting.</p>']; },
  fuel: () => { const b = S && S.budget ? obj(S.budget) : null;
    return ["How much the crew has left to spend.", b ? dl([["Left today", num(b.left_pct) == null ? "–" : val(b.left_pct, "%")],
      ["Spent today", of(usd(b.spent_day), usd(b.day_usd))], ["Spent this week", of(usd(b.spent_week), usd(b.week_usd))],
      ["Crew", S.stopped ? tag("stopped", "bad") : tag("may work", "ok")]]) : dl([["Left today", "–"]])]; },
  engine: () => { const v = obj(S && S.machine);
    return ["This machine.", dl([["Load", num(v.load) == null ? "–" : val(v.load.toFixed(2), num(v.cpus) ? `on ${v.cpus} core${v.cpus === 1 ? "" : "s"}` : "")],
      ["Memory", num(v.mem_total) ? of(gb(v.mem_used), gb(v.mem_total), "GB") : "–"], ["Disk", num(v.disk_total) ? of(gb(v.disk_used), gb(v.disk_total), "GB") : "–"],
      ...(num(v.temp) == null ? [] : [["Temperature", val(v.temp, "°C")]])])]; },
  hold: () => { const list = closedList(), n = how => list.filter(i => i.how === how).length;
    return ["What was put away in the last 7 days. Nothing is lost by closing: anything here can be opened again.",
      dl([["Closed by you", val(n("owner"))], ["Closed by themselves", val(n("itself"))], ["Closed as fixed", val(n("fixed"))], ["Ignored", val(n("ignored"))]]) +
      "<h3>Put away</h3>" + closedHtml(list)]; },
  repair: () => { const on = arr(S && S.restart_on).filter(x => SHIP_ID.test(x)), r = obj(S && S.restarts), l = obj(r.last);
    return ["The one thing Mothership does to a running system: start a crashed container again, three times a day at most.",
      dl([["On for", on.length ? on.map(esc).join(", ") : tag("no ship")], ["Restarts, 24 h", val(num(r.day) || 0)],
        ["Last", l.text ? `${esc(str(l.text, 200))} <span class="time">${when(l.at)}</span>` : "none"]]) +
      (on.length ? "" : '<p class="quiet">Off unless a ship says <code>restart = true</code> in the config.</p>')]; },
  airlock: () => { const a = obj(S && S.alerts);
    return ["Where alerts from your other tools come in: a cron job, an uptime check, a CI run. Each is treated like a log line.",
      dl([["Open now", val(num(a.open) || 0)], ["In all", val(num(a.total) || 0)], ["Last in", num(a.last) ? val(when(a.last)) : "none yet"]]) +
      (S.demo ? "" : '<p class="quiet"><code>./mothership page</code> shows the address and the secret a tool sends; <code>./mothership alert</code> does the same from a script on this machine.</p>')]; },
  recorder: () => { const r = S && S.record ? obj(S.record) : null;
    return ["The ledger: every incident, its evidence, and what was done about it. Events are kept for 30 days.",
      (r ? dl([["Incidents, ever", val(num(r.incidents) || 0)], ["Events kept", val(num(r.events) || 0)], ["Ignored kinds", val(num(r.noise) || 0)],
        ["Since", num(r.since) ? val(when(r.since)) : "–"]]) : '<p class="sub">No pass has run yet, so there is no ledger.</p>') +
      '<div class="acts"><button type="button" data-act="log">Open the full log</button></div>']; },
  bunks: () => ["The crew sleeps here until there is a job.", (installed() ? "" : NO_CREW) +
    dl([...CREW.map(c => [c.name, `<span class="dot${crewUp(c) ? "" : " off"}" style="background:${crewUp(c) ? c.color : ""}"></span>` +
      (!installed() ? "not connected" : !crewUp(c) ? "off (./mothership claude --fixes)" : c.asleep ? "asleep" : c.run ? "on a job" : "on the way")]),
      ...LATER.map(c => [c.name, `<span class="dot off"></span>later`])])],
};
function crewHtml(c) {
  const r = c.run ? obj(c.run) : null, status = !installed() ? "not connected" : !crewUp(c) ? "off" : c.asleep ? "asleep" : c.queue.length ? "walking" : r ? "working" : "on the way to the bunk";
  const inc = r && okNum(r.incident) ? openIncidents().find(i => i.id === r.incident) : null;
  const task = r ? (inc ? `<button type="button" class="lnk" data-open="${inc.id}">#${inc.id} ${esc(str(inc.title, 200))}</button>` : okNum(r.incident) ? `#${r.incident}` : "") + ` on ${esc(shipName(str(r.ship, 32)))}` : "none";
  const steps = r ? arr(r.steps) : [];
  return `<h2><span class="dot" style="background:${c.color}"></span>${esc(c.name)}</h2><p class="sub">${esc(c.job)}</p>` +
    (installed() ? (crewUp(c) ? "" : '<p class="quiet">Off: <code>./mothership claude --fixes</code> lets the crew write fixes as pull requests.</p>') : NO_CREW) +
    dl([["Now", tag(status, r ? "ok" : "")], ["Job", task], ["Started", r ? val(when(r.started)) : "–"],
      ["Turns", r ? val(num(r.turns) || 0) : "–"], ["Spent", r && num(r.cost_usd) ? val(usd(r.cost_usd)) : "–"]]) +
    (installed() ? "<h3>Step by step</h3>" + (steps.length ? '<ul class="ev two">' + steps.map(s => `<li><span class="time">${hhmmss(obj(s).at)}</span><span class="txt">${esc(str(obj(s).text, 200))}</span></li>`).join("") + "</ul>" : '<p class="sub">No run now.</p>') : "") +
    (c.last.length ? '<h3>Last runs</h3><ul class="ev two">' + c.last.map(x => { x = obj(x); return `<li><span class="time">${when(x.ended)}</span><div class="inf"><span class="ttl">${esc(shipName(str(x.ship, 32)))}${okNum(x.incident) ? ` <span class="id">#${x.incident}</span>` : ""}</span>` +
      `<span class="meta">${tag(esc(str(x.state, 20)))}<span>${val(num(x.turns) || 0)} turns</span>${val(usd(x.cost_usd))}</span></div></li>`; }).join("") + "</ul>" : "");
}
const laterHtml = c => `<h2><span class="dot off"></span>${esc(c.name)}</h2><p class="sub">${esc(c.job)}</p>` +
  '<p class="quiet">Not built yet. This bunk is kept for when fixes as pull requests are: step 4 of the roadmap.</p>';
// The inside of one ship, drawn large in its card: the docking hatch at the stern, the plate with the
// commit its checkout is on, a compartment per container, unit or log file with its name and state
// light, the cockpit, the test copy under the hull, a flag per open incident above it and whoever of
// the crew is aboard in the aisle.
function shipPlan(id, x, pod, inc, aboard) {
  const st = shipState(x.state), boxes = arr(x.containers).slice(0, 12).map(obj), behind = num(x.behind) && x.behind > 0 ? Math.round(x.behind) : 0;
  const T = (tx, ty, text, extra) => `<text x="${tx}" y="${ty}" ${extra || ""}>${esc(text)}</text>`;
  const light = (cx, cy, r, state) => `<g class="lamp ${state}"><circle class="halo" cx="${cx}" cy="${cy}" r="${r * 2.4}"/><circle cx="${cx}" cy="${cy}" r="${r}"/></g>`;
  // The names without what they all start with ("shop-api", "shop-db": "api", "db"), cut to the room there is; a file by its last part.
  const names = boxes.map(b => b.kind === "file" ? str(b.name, 64).split("/").pop() : str(b.name, 64)), first = names[0] || "";
  let pre = 0; while (pre < first.length && names.every(nm => nm[pre] === first[pre])) pre++;
  pre = names.length > 1 ? first.lastIndexOf("-", pre - 1) + 1 : first.startsWith(id + "-") ? id.length + 1 : 0;
  const short = (name, room) => { if (name.length > pre) name = name.slice(pre); const max = Math.max(3, Math.floor(room / 5.1));
    return name.length > max ? name.slice(0, max - 1) + "…" : name; };
  const rows = boxes.length > 3 ? 2 : 1, cols = Math.max(1, Math.ceil(boxes.length / rows)), cw = 188 / cols, ch = rows === 2 ? 30 : 68;
  const cells = boxes.map((b, k) => { const c = rows === 2 ? k >> 1 : k, low = rows === 2 && (k & 1), bx = 112 + c * cw, by = low ? 104 : 66, bs = shipState(str(b.state, 10) || st);
    return `<rect class="bay ${bs}" x="${bx.toFixed(1)}" y="${by}" width="${(cw - 4).toFixed(1)}" height="${ch}" rx="2"/>${light(bx + 8, by + 8, 3, bs)}` +
      T((bx + (cw - 4) / 2).toFixed(1), by + ch / 2 + (rows === 2 ? 7 : 4), short(names[k], cw - 10), 'text-anchor="middle" font-size="9.5" fill="#e9e6dc"'); }).join("");
  // a flag per incident that matters, and one for all the S4 together
  const loud = inc.filter(i => levelOf(i) !== 4).slice(0, 5), quiet = inc.filter(i => levelOf(i) === 4).length;
  const flag = (k, color, text) => { const fx = 112 + k * 48;
    return `<path d="M${fx + 3} 44 V60" stroke="#8f9bb0" stroke-width="1.2"/><rect x="${fx}" y="28" width="43" height="16" rx="2" fill="${color}"/>` +
      T(fx + 21.5, 39.5, text, 'text-anchor="middle" font-size="10" font-weight="700" fill="#0b0f17"'); };
  const flags = loud.map((i, k) => flag(k, LEVEL_COLOR[levelOf(i)] || "var(--dim)", `S${levelOf(i) || "?"} #${i.id}`)).join("") + (quiet ? flag(loud.length, "var(--dim)", `S4 ×${quiet}`) : "");
  const crew = aboard.map((c, k) => `<circle cx="${122 + k * 15}" cy="100" r="5" fill="${c.color}" stroke="#f4f2ea" stroke-width="1.4"><title>${esc(c.name)}</title></circle>`).join("");
  const podHtml = pod ? `<rect x="196" y="140" width="8" height="14" fill="#55627a"/><rect class="bay ${shipState(pod.state)}" x="140" y="154" width="120" height="24" rx="12"/>${light(154, 166, 3.4, shipState(pod.state))}` +
    T(206, 169.5, str(pod.id, 32), 'text-anchor="middle" font-size="10" fill="#e9e6dc"') : "";
  const plate = !x.repo ? T(75, 97, "no", 'text-anchor="middle" font-size="10.5" fill="#8f9bb0"') + T(75, 110, "checkout", 'text-anchor="middle" font-size="10.5" fill="#8f9bb0"') :
    T(75, 80, "runs", 'text-anchor="middle" font-size="9.5" fill="#8f9bb0"') +
    T(75, 97, str(x.version, 12) || "–", 'text-anchor="middle" font-size="11.5" font-family="ui-monospace,Menlo,Consolas,monospace" fill="#86d9f0"') +
    (behind ? T(75, 114, `${behind} behind`, 'text-anchor="middle" font-size="11" font-weight="600" fill="var(--behind)"') + T(75, 126, "upstream", 'text-anchor="middle" font-size="9.5" fill="var(--behind)"') :
      x.behind === 0 ? T(75, 118, "up to date", 'text-anchor="middle" font-size="11" font-weight="600" fill="var(--ok)"') : "");
  return `<svg class="plan" viewBox="0 0 420 ${pod ? 206 : 186}" role="img" aria-label="${esc(`Inside ${shipName(id)}: ${boxes.length} sources`)}">` +
    (inc.length ? flags : T(112, 42, "No open incidents", 'font-size="10.5" fill="#8f9bb0"')) +
    `<rect x="12" y="88" width="26" height="24" fill="#2a3345" stroke="#55627a"/>` +
    `<path d="M36 60 H300 Q352 62 388 100 Q352 138 300 140 H36 Z" fill="#161f30" stroke="#8794ad" stroke-width="1.5" stroke-linejoin="round"/>` +
    `<rect x="36" y="96" width="270" height="8" fill="#1f2a3d"/>` +
    `<path d="M36 85 V115" stroke="#e9e6dc" stroke-width="5" stroke-linecap="round"/><circle cx="36" cy="100" r="4.5" fill="#161f30" stroke="#e9e6dc" stroke-width="1.6"/>` +
    `<rect x="46" y="66" width="58" height="68" rx="2" fill="#0d1320" stroke="#3b4962"/>` + plate +
    cells + (boxes.length ? "" : T(206, 104, "alerts only", 'text-anchor="middle" font-size="10.5" fill="#8f9bb0"')) +
    `<path d="M308 74 Q350 78 372 100 Q350 122 308 126 Z" fill="#86d9f0" fill-opacity=".16" stroke="#86d9f0" stroke-opacity=".6"/>` + light(332, 100, 4.5, st) + crew + podHtml +
    T(14, 158, x.restart ? "Restart on" : "Restart off", `font-size="11" font-weight="600" fill="${x.restart ? "var(--ok)" : "#e9e6dc"}"`) +
    T(14, 171, x.restart ? "a crash is started again" : "nothing is started", 'font-size="9.5" fill="#8f9bb0"') +
    T(406, 158, "Weight", 'text-anchor="end" font-size="9.5" fill="#8f9bb0"') +
    T(406, 171, own(WEIGHT_TEXT, x.weight) || "medium", 'text-anchor="end" font-size="11" font-weight="600" fill="#e9e6dc"') + "</svg>";
}
const KIND_TEXT = {container: "container", unit: "unit", file: "log file"};
function shipHtml(id, isPod) {
  const list = arr(S && S.ships);
  const parent = isPod ? list.find(x => obj(x.pod).id === id) : null;
  const x = obj(isPod ? (parent && parent.pod) : list.find(s => s.id === id));
  const st = shipState(x.state);
  const pod = !isPod && x.pod ? obj(x.pod) : null;
  const inc = openIncidents().filter(i => i.ship === id || (pod && i.ship === pod.id));
  const crew = CREW.filter(c => installed() && !c.asleep && c.at.t === "ship" && c.at.id === (isPod ? podParent[id] : id)), aboard = crew.map(c => esc(c.name)).join(", ");
  const facts = dl([["State", esc(str(x.why, 120) || "–")],
    ...(x.repo ? [["Runs", commitHtml(x)], ["Behind upstream", num(x.behind) == null ? '<span class="hint">its checkout follows no upstream</span>' : val(x.behind, x.behind === 1 ? "commit" : "commits") + '<span class="hint"> as of its last fetch</span>']] : []),
    ["Weight", tag(own(WEIGHT_TEXT, x.weight) || "medium") + '<span class="hint">how loud its trouble is</span>'],
    ["Restart", x.restart ? tag("on", "ok") + '<span class="hint">a crashed container is started again</span>' : tag("off") + '<span class="hint">nothing is ever started</span>'],
    ...(str(x.web, 120) ? [["Web errors", `<span class="dom">${esc(str(x.web, 120))}</span>`]] : []),
    ...(isPod ? [["Copy of", `<button type="button" class="lnk" data-goto="${esc(str(x.copy_of, 32))}">${esc(shipName(str(x.copy_of, 32)))}</button><span class="hint"> the same trouble there is counted here, not raised</span>`]] :
      [["Test copy", pod ? dot(pod.state) + `<button type="button" class="lnk dom" data-goto="${esc(str(pod.id, 32))}">${esc(str(pod.id, 32))}</button>` : "none"]]),
    ["Aboard", aboard || "nobody"]]);
  const boxes = arr(x.containers).map(obj);
  const rows = boxes.length ? '<ul class="plain">' + boxes.map(b => `<li>${dot(b.state)}<span class="dom">${esc(str(b.name, 64))}</span><span class="hint">${esc(own(KIND_TEXT, b.kind) || "")}${str(b.status, 20) ? ", " + esc(str(b.status, 20)) : ""}${b.health ? ", " + esc(str(b.health, 20)) : ""}</span></li>`).join("") + "</ul>"
    : '<p class="sub">None: this ship takes alerts only.</p>';
  return `<div class="head"><h2>${dot(st)}${esc(shipName(id))}</h2>${tag(SHIP_TEXT[st], st)}</div>` +
    (isPod ? "" : shipPlan(id, x, pod, inc, crew)) +
    `<div class="cols"><div>${facts}</div><div><h3>Sources <span class="cnt">${boxes.length}</span></h3>${rows}</div></div>` +
    `<h3>Open incidents <span class="cnt">${inc.length}</span></h3>` + (inc.length ? incidentsHtml(inc, "ship-" + id, !!pod) : '<p class="sub">None open.</p>');
}
function watchHtml() {
  const status = !num(S.watch_at) ? "no pass yet" : WATCH.stale ? "stopped: no pass for 3 minutes" : WATCH.queue.length || WATCH.wait > 0 ? "walking the round" : "in the seat beside the pilot";
  return `<h2><span class="dot" style="background:${WATCH.color}"></span>${esc(WATCH.name)}</h2>` +
    `<p class="sub">A program: no model and no tokens. Every minute it reads each ship's logs, containers and web errors, and makes one incident per cause of what it finds.${installed() ? " When it finds something serious it wakes the Lookout." : ""}</p>` +
    dl([["Now", tag(status, WATCH.stale ? "" : "ok")], ["Last pass", val(hhmmss(num(S && S.watch_at)))], ["Ships on the round", val(SHIPS.length)],
      ["Open incidents", val(openIncidents().length)]]);
}
const WAKE_TEXT = {alarm: "the alarm went out", lookout: "for the Lookout", batch: "for the Lookout's hourly batch", none: "nothing"};
function incidentHtml() {
  const back = before ? '<div class="back"><button type="button" class="sm" data-act="back">← Back</button></div>' : "";
  if (!CASE.data) return back + `<h2>#${CASE.id}</h2><p class="sub">${esc(CASE.error || "Reading …")}</p>`;
  const d = CASE.data, i = obj(d.incident), hours = arr(d.hours).map(n => num(n) || 0).slice(0, 24), top = Math.max(1, ...hours);
  const ship = str(i.ship, 32), target = shipFor(ship);
  const spark = '<svg class="hours" viewBox="0 0 240 44" preserveAspectRatio="none" role="img" aria-label="Counts per hour, the last 24 hours">' +
    hours.map((n, k) => { const hgt = n ? Math.max(2, 40 * n / top) : 1; return `<rect x="${k * 10 + 1}" y="${(42 - hgt).toFixed(1)}" width="8" height="${hgt.toFixed(1)}" fill="${n ? LEVEL_COLOR[levelOf(i)] || "var(--dim)" : "var(--line)"}"/>`; }).join("") + "</svg>";
  const samples = arr(d.samples).map(obj), wakes = arr(d.wakes).map(obj), events = arr(d.events).map(obj);
  return back + `<div class="head"><h2>${lvl(i)} #${okNum(i.id) ? i.id : "?"}</h2>${tag(esc(own(STATE_TEXT, i.state) || str(i.state, 20)), OPEN_STATES.includes(i.state) ? "behind" : "")}</div>` +
    `<p class="what">${esc(str(i.title, 200))}</p>` + actsHtml(i) +
    dl([["Ship", target ? `<button type="button" class="lnk" data-goto="${esc(ship)}">${esc(shipName(ship))}</button>` : esc(shipName(ship))],
      ["From", esc(str(i.kind, 12) || "–")], ["Seen", val((num(i.count) || 0) + "×")],
      ["First", val(when(i.first_seen))], ["Last", `${val(when(i.last_seen))}<span class="u">${ago(i.last_seen)}</span>`],
      ...(str(i.cause, 400) ? [["The Lookout", esc(str(i.cause, 400)) + (str(i.confidence, 12) ? `<span class="sub">confidence: ${esc(str(i.confidence, 12))}${str(i.class, 30) ? ", " + esc(str(i.class, 30)) : ""}</span>` : "")]] : []),
      ...(arr(i.needs).length ? [["Needs", "<ol>" + arr(i.needs).map(s => `<li>${esc(str(s, 160))}</li>`).join("") + "</ol>"]] : [])]) +
    `<h3>Last 24 hours <span class="cnt">most in an hour: ${Math.max(0, ...hours)}</span></h3>${spark}` +
    `<h3>Evidence <span class="cnt">${samples.length}</span></h3>` + (samples.length ? '<p class="hint">Lines from the source as they were kept: secrets hidden, cut, at most ten.</p><ul class="lines">' +
      samples.map(s => `<li><span class="src"><span class="time">${when(s.at)}</span><span>${esc(str(s.source, 60))}</span></span><pre>${esc(str(s.line, 260))}</pre></li>`).join("") + "</ul>" : '<p class="sub">No lines were kept.</p>') +
    (wakes.length ? '<h3>What the watch decided</h3><ul class="ev two">' + wakes.map(w => `<li><span class="time">${when(w.at)}</span><span class="txt">S${okNum(w.level) ? w.level : "?"}: ${esc(own(WAKE_TEXT, w.action) || str(w.action, 12))} <span class="hint">(${esc(str(w.reason, 200))})</span></span></li>`).join("") + "</ul>" : "") +
    (events.length ? '<h3>Log</h3><ul class="ev two">' + events.map(e => `<li><span class="time">${when(e.at)}</span><span class="txt">${esc(str(e.text, 200))}</span></li>`).join("") + "</ul>" : "");
}
function cardHtml() {
  if (selected.kind === "incident") return incidentHtml();
  if (selected.kind === "watch") return watchHtml();
  if (selected.kind === "crew") return crewHtml(own(crewById, selected.id));
  if (selected.kind === "later") return laterHtml(own(laterById, selected.id));
  if (selected.kind === "ship") return shipHtml(selected.id, false);
  if (selected.kind === "pod") return shipHtml(selected.id, true);
  const [sub, body] = SYSTEM[selected.id]();
  return `<h2>${esc(room(selected.id).name)}</h2><p class="what">${esc(sub)}</p>${body}`;
}
const CARD_KIND = {ship: "Ship", pod: "Test copy", room: "Room", crew: "Crew", later: "Crew", watch: "The watch", incident: "Incident"};
function setHtml(node, html) { if (node.dataset.html !== html) { node.dataset.html = html; node.innerHTML = html; } }
const WATCH_KINDS = ["incident", "quiet", "recovered", "level", "alarm", "skipped", "restart", "summary"];
function renderLog() {
  if (logg.hidden) return;
  const all = openIncidents();
  const shown = logEvents.filter(e => e.id > logFrom), hidden = logFrom > 0;
  // Cleared means cleared: an incident that has not been seen since is old news too. The serious
  // ones (S1, S2) are never put away, and one that happens again comes back.
  const inc = all.filter(i => !hidden || num(i.level) <= 2 || num(i.last_seen) > logFromAt), put = all.length - inc.length;
  const loud = inc.filter(i => num(i.level) <= 3), quiet = inc.filter(i => !(num(i.level) <= 3));
  const bar = `<div class="logbar"><span class="say">${hidden ? `<b>Cleared ${esc(when(logFromAt))}.</b> Only what is new shows here.` : "Showing everything."}</span><span class="acts">` +
    `<button type="button" data-log="clear">${hidden ? "Clear again" : "Clear the log here"}</button>` +
    `${hidden ? '<button type="button" data-log="all">Show earlier lines</button>' : ""}</span></div>`;
  const events = shown.map(e => { const c = own(crewById, e.role), by = c ? `<span class="dot" style="background:${c.color}"></span>${esc(c.name)}` :
      e.kind === "owner" ? "You" : WATCH_KINDS.includes(e.kind) ? `<span class="dot" style="background:${WATCH.color}"></span>Watch` : "";
    return `<li><span class="time">${hhmmss(e.at)}</span><span class="by">${by}</span>` +
      `<span class="txt">${esc(str(e.text, 200) || str(e.kind, 20))}</span><span class="time">${SHIP_ID.test(e.ship) ? esc(e.ship) : ""}</span></li>`; }).join("");
  setHtml(loggBody, bar +
    (inc.length || put ? `<h3>Open incidents${hidden ? ": new since the clear, and all S1 and S2" : ""} <span class="cnt">${inc.length}</span></h3>` : "") +
    (loud.length ? '<ul class="inc">' + loud.map(i => incidentLine(i, "", "", true)).join("") + "</ul>" : "") +
    (quiet.length ? `<details class="fold" data-fold="log"${folds.log ? " open" : ""}><summary>${quiet.length} at S4, only counted</summary><ul class="inc">${quiet.map(i => incidentLine(i, "", "", true)).join("")}</ul></details>` : "") +
    (put ? `<p class="sub">${put} older incident${put === 1 ? " is" : "s are"} put away here. ${put === 1 ? "It is" : "They are"} still open: the Radar room lists ${put === 1 ? "it" : "them"}.</p>` : "") +
    `<h3>${hidden ? "Events since the clear" : "Events"}, newest first <span class="cnt">${shown.length}</span></h3>` +
    (events ? '<ul class="ev">' + events + "</ul>" : `<p class="sub">${hidden ? "Nothing new." : "Nothing yet."}</p>`));
}
function renderNote() {
  const text = note.dataset.offline || str(S && S.note, 120) || (S && S.demo ? "Demo: a made-up fleet" : "");
  note.hidden = !text; note.textContent = text;
}
// A row of counts in a HUD chip: a mark in the state's colour and its number, only for what is there.
function countChip(node, title, pairs, square) {
  const key = title + JSON.stringify(pairs);
  if (node.dataset.key === key) return;
  node.dataset.key = key; node.textContent = "";
  node.appendChild(h("b", "", title));
  for (const [color, n, name] of pairs) { if (!n) continue;
    const m = h("span", square ? "sq" : "dot"); m.style.background = color; m.title = name;
    node.append(m, h("span", "n", String(n))); }
}
// The rooms' equipment, set from the state: everything here is a number or a known state name.
function renderScene() {
  const b = S.budget ? obj(S.budget) : null, inc = openIncidents();
  // fuel (a crew's room): today's tank and the week's
  if (parts.tanks) {
    const day = b && num(b.left_pct) != null ? Math.max(0, Math.min(100, b.left_pct)) : null;
    const week = b ? pct((num(b.week_usd) || 0) - (num(b.spent_week) || 0), b.week_usd) : null;
    [day, week].forEach((left, k) => { const t = parts.tanks[k], hgt = t.hgt * (left == null ? 0 : left) / 100;
      t.fill.setAttribute("height", hgt.toFixed(1)); t.fill.setAttribute("y", (t.top + t.hgt - hgt).toFixed(1)); t.fill.setAttribute("class", "f-" + left3(left)); });
    parts.fuelRead.textContent = day == null ? "–" : Math.round(day) + "%";
    document.getElementById("fuelText").textContent = day == null ? "–" : Math.round(day) + " %";
    const bar = document.querySelector("#fuelBar i"); bar.style.width = (day == null ? 0 : day) + "%"; bar.style.background = `var(--${left3(day)})`;
  }
  document.getElementById("fuelChip").hidden = !parts.tanks;
  // the bridge: a parcel in the tray per thing that waits
  const waiting = arr(S.waiting).length;
  document.getElementById("needN").textContent = waiting; document.getElementById("needChip").classList.toggle("need", waiting > 0);
  parts.inbox.setAttribute("opacity", waiting ? 1 : 0); parts.inboxN.textContent = waiting;
  while (parts.parcels.childNodes.length > Math.min(waiting, 6)) parts.parcels.lastChild.remove();
  while (parts.parcels.childNodes.length < Math.min(waiting, 6)) { const k = parts.parcels.childNodes.length;
    el("rect", {x: 1138 + (k % 3) * 10, y: 421 + Math.floor(k / 3) * 9, width: 8, height: 7, rx: 1, fill: "var(--behind)", stroke: "#5c4310", "stroke-width": .8}, parts.parcels); }
  // reports (a crew's room): a star per report on the table
  if (parts.stars) {
    const reports = Math.min(10, inc.filter(i => i.state === "reported").length);
    while (parts.stars.childNodes.length > reports) parts.stars.lastChild.remove();
    while (parts.stars.childNodes.length < reports) { const k = parts.stars.childNodes.length;
      el("path", {d: "M0 -5 L1.3 -1.3 L5 0 L1.3 1.3 L0 5 L-1.3 1.3 L-5 0 L-1.3 -1.3 Z", transform: `translate(${EQ.reports.x - 18 + (k * 17) % 38} ${EQ.reports.y - 10 + (k * 11) % 21})`, fill: "var(--behind)", stroke: INK, "stroke-width": .5}, parts.stars); }
  }
  // the radar: a blip per open incident
  const blipKey = inc.slice(0, 12).map(i => i.id + ":" + levelOf(i)).join(",");
  if (parts.blipKey !== blipKey) { parts.blipKey = blipKey; parts.blips.textContent = "";
    inc.slice(0, 12).forEach(i => { const a = (i.id * 2.399) % (2 * Math.PI), r = 7 + (i.id * 5) % 16, l = levelOf(i);
      const g = el("g", {class: l === 1 ? "led" : ""}, parts.blips), x = EQ.radar.x + Math.cos(a) * r, y = EQ.radar.y + Math.sin(a) * r;
      el("circle", {cx: x, cy: y, r: 6, fill: LEVEL_COLOR[l] || "var(--dim)", opacity: .25}, g); el("circle", {cx: x, cy: y, r: l && l < 3 ? 3.2 : 2.5, fill: LEVEL_COLOR[l] || "var(--dim)"}, g); }); }
  parts.radarRead.textContent = inc.length;
  // the engine room: this machine's load, memory and disk
  const m = obj(S.machine), load = num(m.load), cpus = num(m.cpus) || 1;
  parts.reactor.setAttribute("opacity", (.2 + .7 * Math.min(1, (load || 0) / cpus)).toFixed(2));
  [load == null ? null : 100 * load / cpus, pct(m.mem_used, m.mem_total), pct(m.disk_used, m.disk_total)].forEach((v, k) => { const bar = parts.gauges[k], hgt = 17 * Math.max(0, Math.min(100, v || 0)) / 100;
    bar.setAttribute("height", hgt.toFixed(1)); bar.setAttribute("y", (445.5 - hgt).toFixed(1)); bar.setAttribute("class", "f-" + level3(v)); });
  parts.tempRead.textContent = num(m.temp) != null ? Math.round(m.temp) + "°C" : load != null ? load.toFixed(2) : "–";
  // the sensors: is the watch running, and did it read everything
  const ran = !!num(S.watch_at), fresh = ran && !S.stale, trouble = arr(S.trouble).length;
  setLamp(parts.pylons[0], !ran ? "off" : fresh ? "ok" : "bad"); setLamp(parts.pylons[1], !fresh ? "off" : trouble ? "bad" : "ok");
  const dome = !ran ? "off" : !fresh ? "bad" : trouble ? "behind" : "ok";
  parts.shield.setAttribute("class", "s-" + dome); setLamp(parts.shieldCore, dome);
  parts.scanRead.textContent = num(S.sources) == null ? "–" : S.sources;
  // comms: a light per notifier
  const notifiers = arr(S.notifiers).map(obj);
  parts.notifyLamps.forEach((l, k) => { const n = notifiers[k]; l.style.display = n ? "" : "none"; setLamp(l, n ? shipState(n.state) : "off"); });
  // the hold: what was closed, and what is ignored
  const put = closedList(), ignored = put.filter(i => i.how === "ignored").length;
  setLamp(parts.vaults[0], put.length - ignored ? "ok" : "off"); setLamp(parts.vaults[1], ignored ? "ok" : "off");
  parts.holdRead.textContent = put.length;
  // the repair bay: lit when a ship has restart = true, at work for two minutes after a restart
  const on = arr(S.restart_on).length > 0, lastStart = num(obj(obj(S.restarts).last).at), busy = !!lastStart && (num(S.at) || 0) - lastStart < 120;
  parts.bots.forEach(bot => { bot.g.classList.toggle("busy", busy); setLamp(bot.lamp, on ? "ok" : "off"); });
  parts.sparks.setAttribute("class", busy ? "busy" : "");
  // the airlock: the beacons flash when an alert has come in; the hatch turns while one is open
  const alerts = obj(S.alerts), open = num(alerts.open) || 0, lastIn = num(alerts.last) || 0;
  if (parts.alertSeen != null && lastIn > parts.alertSeen) flash(parts.lock);
  parts.alertSeen = lastIn;
  if (parts.lock.classList.contains("run") !== open > 0) { parts.lock.classList.toggle("run", open > 0);
    if (parts.wheelSpin) { if (open > 0 && !still()) parts.wheelSpin.beginElement(); else parts.wheelSpin.endElement(); } }
  const queued = Math.min(4, open);
  while (parts.queue.childNodes.length > queued) parts.queue.lastChild.remove();
  while (parts.queue.childNodes.length < queued) { const k = parts.queue.childNodes.length, g = el("g", {}, parts.queue);
    box(g, parts.queueAt.x + (k % 2) * 13, parts.queueAt.y - Math.floor(k / 2) * 15, 11, 8, 5, "#c9cfda", "#7a879f"); }
  // the flight recorder
  parts.recRead.textContent = S.record ? num(obj(S.record).incidents) || 0 : "–";
}
function renderAll() {
  if (!S || !built) return;
  renderNote(); renderPins(); renderUsage(); renderLogState();
  card.hidden = !selected;
  document.body.classList.toggle("detail", !!selected); document.body.classList.toggle("wide", !!selected && selected.kind === "ship");
  if (selected) { document.getElementById("cardKind").textContent = CARD_KIND[selected.kind]; setHtml(cardBody, cardHtml()); }
  renderLog(); renderScene();
  const ships = arr(S.ships), count = st => ships.filter(x => shipState(obj(x).state) === st).length;
  countChip(document.getElementById("fleetChip"), "Ships", ["ok", "behind", "bad", "off"].map(st => [`var(--${st})`, count(st), SHIP_TEXT[st]]));
  const inc = openIncidents(), incChip = document.getElementById("incChip");
  incChip.hidden = !inc.length;
  countChip(incChip, "Incidents", [1, 2, 3, 4].map(l => [LEVEL_COLOR[l], inc.filter(i => (levelOf(i) || 4) === l).length, "S" + l]), true);
  const mode = document.getElementById("modeText");
  mode.textContent = (["watch", "lookout", "full"].includes(S.mode) ? S.mode : "–") + (S.stopped ? ", stopped" : ""); mode.className = "st" + (S.stopped ? " bad" : "");
}
const tick = () => { document.getElementById("clockTime").textContent = new Date().toLocaleTimeString("en-GB"); };

// ---- choosing what the panel shows ----
function show(sel) {
  for (const e of document.querySelectorAll("#svg .sel")) e.classList.remove("sel");
  selected = sel;
  if (!sel || sel.kind !== "incident") CASE = {id: 0, data: null, error: ""};
  if (sel && sel.kind !== "incident") for (const e of svg.querySelectorAll(`[data-kind="${sel.kind}"][data-id="${sel.id}"]`)) e.classList.add("sel");
  renderAll(); cardBody.scrollTop = 0;
}
function pick(t) {
  const g = t && t.closest ? t.closest("[data-kind]") : null;
  before = null;
  if (g) {
    const kind = g.dataset.kind, id = g.dataset.id;
    const known = own({crew: crewById, later: laterById, watch: {watch: WATCH}, ship: shipEls, pod: podEls, room: roomEls}, kind);
    if (known && Object.hasOwn(known, id) && (kind !== "room" || Object.hasOwn(SYSTEM, id))) return show({kind, id});
  }
  show(null);
}
// A ship or a test copy by its name, from a line in a panel.
function goTo(id) {
  before = null;
  if (Object.hasOwn(shipEls, id)) show({kind: "ship", id}); else if (Object.hasOwn(podEls, id)) show({kind: "pod", id});
}
function openIncident(id) {
  if (!okNum(id)) return;
  if (selected && selected.kind !== "incident") before = selected;
  logg.hidden = true;
  CASE = {id, data: null, error: ""};
  show({kind: "incident", id});
  CASE.id = id; loadCase();
}
svg.addEventListener("click", e => pick(e.target));
svg.addEventListener("keydown", e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(e.target); } });
toasts.addEventListener("click", e => { const t = e.target.closest("[data-crew]"), ce = t && own(crewEls, t.dataset.crew); if (ce) pick(ce.g); });
pins.addEventListener("click", e => {
  if (e.target.closest("a,button")) return;
  const t = e.target.closest(".pin"); if (!t) return;
  openPin = t.dataset.pin || "";
  for (const p of pins.children) p.classList.toggle("open", p === t);
  if (t.dataset.room && roomEls[t.dataset.room]) pick(roomEls[t.dataset.room]);
  else openIncident(Number(t.dataset.incident));
});
// Which folds are open, in the panel, the log and the usage table: kept so a redraw does not shut them.
document.addEventListener("toggle", e => { const key = e.target.dataset && e.target.dataset.fold; if (key) folds[key] = e.target.open; }, true);
// Every button made from the state, wherever it is drawn: what it does is looked up here, never taken from the page's text.
document.addEventListener("click", e => {
  const b = e.target.closest && e.target.closest("button[data-act],button[data-open],button[data-goto]"); if (!b) return;
  e.stopPropagation();
  if (b.dataset.open) return openIncident(Number(b.dataset.open));
  if (b.dataset.goto) return goTo(b.dataset.goto);
  const a = b.dataset.act;
  if (a === "back") { const to = before; before = null; show(to); }
  else if (a === "log") { logg.hidden = false; renderLog(); }
  else if (Object.hasOwn(ACT_TEXT, a)) press(a, Number(b.dataset.incident), b.dataset.key || "");
});
// ---- the settings panel ----
const settings = document.getElementById("settings"), setBtn = document.getElementById("setBtn");
const USAGE_TEXT = {day: "Last 24 hours", week: "Last 7 days", month: "Last 30 days", all: "All time"};
function renderUsage() {
  document.getElementById("usageBox").hidden = !installed();      // the watch costs nothing: no crew, no usage to show
  if (settings.hidden || !installed()) return;
  const list = arr(S && S.usage).map(obj).filter(u => Object.hasOwn(USAGE_TEXT, u.key));
  // A period is a row that opens: who of the crew the runs were, each with its own count and sum.
  const who = u => CREW.filter(c => num(obj(obj(u.roles)[c.id]).runs)).map(c => { const r = obj(u.roles)[c.id];
    return `<div class="ur"><span><span class="dot" style="background:${c.color}"></span>${esc(c.name)}</span><span>${num(r.runs)}</span><span>${usd(num(r.usd) || 0)}</span></div>`; }).join("");
  const cells = u => `<span>${USAGE_TEXT[u.key]}</span><span>${num(u.runs) || 0}</span><span>${usd(num(u.usd) || 0)}</span>`;
  setHtml(document.getElementById("usage"), !list.length ? '<p class="sub">No numbers yet.</p>' :
    '<div class="ut"><div class="uh"><span>Period</span><span>Runs</span><span>Spent</span></div>' +
    list.map(u => who(u) ? `<details data-fold="use-${u.key}"${folds["use-" + u.key] ? " open" : ""}><summary title="Show it per crew member">${cells(u)}</summary>${who(u)}</details>` : `<div class="ur">${cells(u)}</div>`).join("") + "</div>" +
    '<p class="hint">What the runs were counted at, not a bill. The watch costs nothing.</p>');
}
function applySettings(save) {
  const b = document.body.classList;
  b.toggle("calm", SET.calm); b.toggle("no-toasts", !SET.toasts); b.toggle("no-pins", !SET.pins); b.toggle("no-marks", !SET.marks); b.toggle("labels", SET.labels);
  if (SET.calm) svg.pauseAnimations(); else svg.unpauseAnimations();
  if (built) {
    if (still() || !SET.crewWalk) CREW.forEach(arrive);
    if (still() || !SET.round) { WATCH.queue = []; WATCH.wait = 0; Object.assign(WATCH, WATCH.seat); scan([]); }
  }
  for (const input of settings.querySelectorAll("[data-set]")) {
    const k = input.dataset.set;
    if (input.type === "checkbox") input.checked = SET[k];
    else for (const r of input.querySelectorAll("input")) { r.checked = r.value === SET[k]; r.disabled = !SET.round; }   // the pace: one of three
  }
  if (save) try { localStorage.setItem("mothership.settings", JSON.stringify(SET)); } catch (e) { /* kept for this visit only */ }
}
settings.addEventListener("change", e => {
  const ctl = e.target.closest("[data-set]"), k = ctl ? ctl.dataset.set : "";
  if (!Object.hasOwn(DEFAULTS, k)) return;
  if (typeof DEFAULTS[k] === "boolean") SET[k] = !!e.target.checked;
  else if (Object.hasOwn(SPEEDS, e.target.value)) SET[k] = e.target.value;
  applySettings(true);
  if ((k === "round" || k === "speed") && SET.round) startRound();   // show it now, not at the next minute
});
document.getElementById("setReset").addEventListener("click", () => { SET = {...DEFAULTS}; applySettings(true); });
// "Clear the log here" and its undo, in the settings panel and in the full log.
document.addEventListener("click", e => {
  const b = e.target.closest && e.target.closest("button[data-log]"); if (!b) return;
  if (b.dataset.log === "clear") setLogFrom(logEvents.reduce((m, x) => Math.max(m, x.id), Math.max(logFrom, num(S && S.last_event) || 0, 1)));
  else if (b.dataset.log === "all") setLogFrom(0);
});
const showSettings = on => { settings.hidden = !on; setBtn.setAttribute("aria-expanded", String(on)); renderUsage(); };
setBtn.addEventListener("click", () => showSettings(settings.hidden));
document.getElementById("setClose").addEventListener("click", () => showSettings(false));
applySettings(false);
document.getElementById("cardClose").addEventListener("click", () => pick(null));
document.getElementById("loggBtn").addEventListener("click", () => { logg.hidden = false; renderLog(); });
document.getElementById("loggClose").addEventListener("click", () => { logg.hidden = true; });
logg.addEventListener("click", e => { if (e.target === logg) logg.hidden = true; });
addEventListener("keydown", e => { if (e.key === "Escape") { logg.hidden = true; showSettings(false); pick(null); } });
setInterval(tick, 1000); tick();
poll();
})();
