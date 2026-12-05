/* KD Energy Control — Nederlandstalige dashboard-logica (vanilla JS, geen CDN). */
"use strict";

const API = "api";
const TZ = "Europe/Amsterdam";
const state = {
  health: null,
  role: "viewer",
  authRequired: false,
  status: null,
  config: null,
  meta: null,
  prices: null,
  plan: null,
  forecast: null,
  costs: null,
  costMode: "month",
  costAnchor: new Date(),
  costMetric: "total_eur",
  costDetailDay: "",
  sessions: [],
  tab: "overzicht",
  settingsSection: "algemeen",
  alertDismissed: false,
  pollTimer: null,
  lastRefresh: 0,
  pending: false,
  setupCompleted: false,
  wizardEditing: false,
  wizardStep: "source",
  wizardSource: "epexprijzen",
  wizardProvider: "energyzero",
  wizardInterval: "15m",
  wizardSourceChosen: false,
  discovery: { devices: [], tokens: {}, messages: {}, scannedAt: null },
  diagnosticsAuto: false,
  vehicleStep: 1,
  vehicleDraft: null,
  vehicleEditingId: "",
  vehicleEntities: [],
  evDirectReturnMode: "smart",
  ereStep: "connect",
  ereEditing: false,
  compensationStep: "model",
  compensationEditing: false,
  setup: {
    categories: [], plugins: [], models: [], step: "category",
    category: "", categoryLocked: false, plugin: null, model: "", transport: "", values: {}, preview: null,
    pumps: [], devices: [], discovered: null, editingAdapterId: "", assetNames: {},
  },
};

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
const nf0 = new Intl.NumberFormat("nl-NL", { maximumFractionDigits: 0 });
const nf1 = new Intl.NumberFormat("nl-NL", { minimumFractionDigits: 1, maximumFractionDigits: 1 });
const nf2 = new Intl.NumberFormat("nl-NL", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const nf3 = new Intl.NumberFormat("nl-NL", { minimumFractionDigits: 3, maximumFractionDigits: 3 });
const euro = (value, digits = 2) =>
  new Intl.NumberFormat("nl-NL", { style: "currency", currency: "EUR", minimumFractionDigits: digits, maximumFractionDigits: digits }).format(Number(value || 0));
const timeFmt = new Intl.DateTimeFormat("nl-NL", { hour: "2-digit", minute: "2-digit", timeZone: TZ });
const dayFmt = new Intl.DateTimeFormat("nl-NL", { weekday: "long", day: "numeric", month: "long", timeZone: TZ });
const shortDayFmt = new Intl.DateTimeFormat("nl-NL", { day: "2-digit", month: "2-digit", timeZone: TZ });
const dateTimeFmt = new Intl.DateTimeFormat("nl-NL", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit", timeZone: TZ });
const dateFmt = new Intl.DateTimeFormat("nl-NL", { day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit", timeZone: TZ });

function clamp(value, min, max) { return Math.max(min, Math.min(max, value)); }
function pct(value, max) { return max > 0 ? clamp((Number(value || 0) / max) * 100, 0, 100) : 0; }
function num(value, digits = 0) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return "—";
  if (digits === 0) return nf0.format(Number(value));
  if (digits === 1) return nf1.format(Number(value));
  if (digits === 3) return nf3.format(Number(value));
  return nf2.format(Number(value));
}
function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function dt(value) { return value ? new Date(value) : null; }
function timeLabel(value) { const d = dt(value); return d ? timeFmt.format(d) : "—"; }
function dateTimeLabel(value) { const d = dt(value); return d ? dateTimeFmt.format(d) : "—"; }
function isoLocalInput(date) {
  const pad = (n) => String(n).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

function toast(message, kind = "ok", timeout = 3600) {
  const stack = $("#toastStack");
  const node = document.createElement("div");
  node.className = `toast ${kind}`;
  node.textContent = message;
  stack.appendChild(node);
  setTimeout(() => { node.style.opacity = "0"; node.style.transform = "translateY(8px)"; setTimeout(() => node.remove(), 220); }, timeout);
}

async function api(path, options = {}) {
  const init = { credentials: "same-origin", ...options, headers: { ...(options.headers || {}) } };
  if (options.body && typeof options.body !== "string") {
    init.body = JSON.stringify(options.body);
    init.headers["Content-Type"] = "application/json";
  }
  const response = await fetch(`${API}/${path.replace(/^\/+/, "")}`, init);
  if (response.status === 401) {
    showLogin();
    throw new Error("Authenticatie vereist");
  }
  const text = await response.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = text; }
  if (!response.ok) {
    const detail = data && (data.detail || data.message) ? (Array.isArray(data.detail) ? data.detail.map((d) => d.msg || JSON.stringify(d)).join("; ") : data.detail) : response.statusText;
    throw new Error(detail || `HTTP ${response.status}`);
  }
  return data;
}

/* ------------------------------------------------------------------ */
/* Thema, navigatie en login                                          */
/* ------------------------------------------------------------------ */
function initTheme() {
  const saved = localStorage.getItem("hems-theme") || "dark";
  document.documentElement.dataset.theme = saved;
}
function toggleTheme() {
  const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  document.documentElement.dataset.theme = next;
  localStorage.setItem("hems-theme", next);
  redrawCharts();
}
function showLogin() {
  $("#loginModal").classList.remove("hidden");
  $("#loginError")?.classList.add("hidden");
  setTimeout(() => $("#loginToken")?.focus(), 80);
}
function hideLogin() { $("#loginModal").classList.add("hidden"); }

function applyRole() {
  const admin = state.role === "admin";
  document.body.dataset.role = admin ? "admin" : "viewer";
  const chip = $("#roleChip");
  if (chip) {
    chip.textContent = admin ? "Beheerder" : "Alleen lezen";
    chip.className = `role-chip ${admin ? "admin" : "viewer"}`;
  }
  $("#adminLoginBtn")?.classList.toggle("hidden", admin);
  $("#adminLogoutBtn")?.classList.toggle("hidden", !admin);
  $$(".nav-btn[data-tab='instellingen']").forEach((button) => button.classList.toggle("hidden", !admin));
  if (!admin && state.tab === "instellingen") {
    state.tab = "overzicht";
    if (location.hash === "#instellingen") location.hash = "overzicht";
  }
  const controls = ["#runPlanBtn", "#runPlanBtn2", "#evDirectBtn"];
  controls.forEach((selector) => {
    const button = $(selector);
    if (button) { button.disabled = !admin; button.title = admin ? "" : "Alleen beheerders kunnen dit uitvoeren"; }
  });
  $$("#evModeButtons button").forEach((button) => { button.disabled = !admin; });
  $$("#batteryManualModes button").forEach((button) => { button.disabled = !admin; });
  const vehicleSelect = $("#evVehicleSelect");
  if (vehicleSelect) vehicleSelect.disabled = !admin;
  $$("#diagDeyeActions button").forEach((button) => { button.disabled = !admin; });
  $$("[data-add-device]").forEach((button) => { button.disabled = !admin; button.classList.toggle("hidden", !admin); });
}

function route() {
  const hash = (location.hash || "#overzicht").replace("#", "");
  const allowed = ["overzicht", "planning", "kosten", "laden", "warmtepomp", "instellingen"];
  state.tab = allowed.includes(hash) ? hash : "overzicht";
  if (state.tab === "instellingen" && state.role !== "admin") state.tab = "overzicht";
  if (state.tab === "warmtepomp" && !hasHeatPump()) state.tab = "overzicht";
  $$(".nav-btn").forEach((btn) => btn.classList.toggle("active", btn.dataset.tab === state.tab));
  $$(".tab-page").forEach((page) => page.classList.toggle("active", page.id === `tab-${state.tab}`));
  if (state.tab === "kosten") loadCosts();
  if (state.tab === "laden") { loadSessions(); renderEvControl(); }
  if (state.tab === "instellingen") renderSettings();
  if (state.tab === "planning") { renderPlanSummary(); renderPlanTable(); drawFullPlan(); }
  if (state.tab === "warmtepomp") loadHeatPump();
  window.scrollTo({ top: 0, behavior: "smooth" });
}

function initNav() {
  $$(".nav-btn").forEach((btn) => btn.addEventListener("click", () => { location.hash = btn.dataset.tab; }));
  window.addEventListener("hashchange", route);
  $("#themeToggle").addEventListener("click", toggleTheme);
  $("#refreshBtn").addEventListener("click", () => refreshAll(true));
  $("#planWarningsClose")?.addEventListener("click", acknowledgePlanWarnings);
  $("#alertClose").addEventListener("click", () => {
    const text = $("#alertText").textContent || "";
    if (text) localStorage.setItem("hems-dismissed-warning", text);
    state.alertDismissed = true;
    $("#alertBanner").classList.add("hidden");
  });
  $$("#evModeButtons [data-ev-mode]").forEach((button) => button.addEventListener("click", () => setEvMode(button.dataset.evMode)));
  $("#evDirectBtn")?.addEventListener("click", toggleEvDirect);
  $("#adminLoginBtn")?.addEventListener("click", showLogin);
  $("#loginCancel")?.addEventListener("click", hideLogin);
  $("#adminLogoutBtn")?.addEventListener("click", async () => {
    try { await api("auth/logout", { method: "POST" }); } catch (error) { console.error(error); }
    state.role = "viewer";
    applyRole();
    await boot();
  });
  $("#loginForm").addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      await api("auth/login", { method: "POST", body: { token: $("#loginToken").value } });
      state.role = "admin";
      applyRole();
      hideLogin();
      await boot();
    } catch (error) {
      $("#loginError").classList.remove("hidden");
    }
  });
}

/* ------------------------------------------------------------------ */
/* Status en overzicht                                                */
/* ------------------------------------------------------------------ */
async function loadHealth() {
  state.health = await api("health");
  $("#appVersion").textContent = state.health.version || "1.0.0";
}
async function loadMeta() { state.meta = await api("meta"); }
async function loadConfig() {
  const data = await api("config");
  state.config = data.config;
  state.restartRequired = data.restart_required;
  state.setupCompleted = Boolean(data.config.setup_completed);
  state.wizardEditing = false;
  state.wizardStep = "source";
  state.wizardSource = data.config.tariffs?.price_source || "epexprijzen";
  state.wizardProvider = data.config.tariffs?.epexprijzen_provider || "energyzero";
  state.wizardInterval = data.config.tariffs?.contract_type === "dynamic_hour" ? "60m" : "15m";
  state.wizardSourceChosen = Boolean(data.config.setup_completed);
  updateStrategyUI();
  updateHeatPumpNav();
}
async function loadStatus() {
  state.status = await api("status");
  renderStatus(state.status);
  renderEvControl();
}
async function loadPrices() {
  state.prices = await api("prices?hours=48");
  renderCurrentPrice();
  try { drawPriceChart(); } catch (error) { console.error("Prijsgrafiek:", error); }
  try { renderTariffBreakdown(); } catch (error) { console.error("Tariefopbouw:", error); }
}
async function loadPlan() {
  const data = await api("plan");
  state.plan = data.plan;
  state.optimizer = data.optimizer;
  renderPlanSummary();
  renderUpcoming();
  drawPriceChart();
  drawPlanChart();
  drawFullPlan();
  renderPlanTable();
  renderEvPlan();
  renderPlannerStatus();
}
async function loadForecast() {
  try { state.forecast = await api("forecast"); } catch { state.forecast = null; }
}

async function refreshAll(showToast = false) {
  if (state.pending) return;
  state.pending = true;
  try {
    await loadStatus();
    await loadPrices();
    await loadPlan();
    if (state.tab === "kosten") await loadCosts();
    if (state.tab === "laden") await loadSessions();
    if (state.tab === "instellingen" && !state.config) await loadConfig();
    if (showToast) toast("Overzicht verversd.", "ok", 1800);
  } catch (error) {
    console.error(error);
    if (showToast) toast(error.message || "Verversen mislukt.", "err");
  } finally {
    state.pending = false;
    state.lastRefresh = Date.now();
  }
}

function setCardValue(id, value) {
  const el = document.getElementById(id);
  if (!el) return;
  el.textContent = value;
}

function renderCurrentPrice() {
  const price = state.prices?.current || null;
  if (!price) return;
  $("#priceNow").textContent = num(price.import_eur_kwh * 100, 1);
  const exportLabel = price.saldering ? "salderen" : "terugleveren";
  const exportSuffix = price.saldering ? " (tot jaarnetverbruik)" : "";
  $("#priceSub").textContent = `${timeLabel(price.start)}–${timeLabel(price.end)} · ${exportLabel} ${num(price.export_eur_kwh * 100, 1)} ct/kWh${exportSuffix}`;
  $("#priceSplit").innerHTML = [
    ["markt", price.components?.market],
    ["EB", price.components?.energy_tax],
    ["btw", price.components?.vat],
    ["opslag", price.components?.supplier_markup],
  ].filter(([, value]) => value !== undefined).map(([label, value]) => `<span>${label} ${num(value * 100, 1)} ct</span>`).join("");
}

function renderPlannerStatus(status = state.status) {
  const control = status?.battery_control;
  const controlEl = $("#batteryControlState");
  if (controlEl) {
    if (!control) {
      controlEl.textContent = "geen Deye-controller";
      controlEl.className = "muted";
    } else if (!control.enabled) {
      controlEl.textContent = "besturing uit";
      controlEl.className = "warn";
    } else if (!control.ready) {
      controlEl.textContent = `niet gereed${control.reason ? ` · ${control.reason}` : ""}`;
      controlEl.className = "neg";
    } else if (control.state && control.state !== "active" && control.state !== "idle") {
      controlEl.textContent = `${control.state}${control.last_error ? ` · ${control.last_error}` : ""}`;
      controlEl.className = "neg";
    } else {
      controlEl.textContent = "gereed";
      controlEl.className = "pos";
    }
  }
  const plan = state.plan?.slots || [];
  const now = Date.now();
  const slot = plan.find((item) => new Date(item.start).getTime() <= now && now < new Date(item.end).getTime());
  const batteryEl = $("#plannerBatteryState");
  if (batteryEl) {
    if (!slot) {
      batteryEl.textContent = "geen plan";
      batteryEl.className = "muted";
    } else {
      const planned = Number(slot.battery_charge_w || 0) - Number(slot.battery_discharge_w || 0);
      const reason = reasonLabel(slot.reason);
      if (planned > 50) {
        batteryEl.textContent = `laden ${num(planned)} W · ${reason}`;
        batteryEl.className = "pos";
      } else if (planned < -50) {
        batteryEl.textContent = `ontladen ${num(-planned)} W · ${reason}`;
        batteryEl.className = "neg";
      } else {
        const localCt = Boolean(
          state.config?.battery?.local_self_consumption
          && control?.enabled
          && control?.ready
          && control?.remote_active === false
        );
        batteryEl.textContent = localCt
          ? `lokaal eigen verbruik · CT-loop`
          : `hold · ${reason}`;
        batteryEl.className = localCt ? "pos" : "muted";
      }
    }
  }
  const evEl = $("#plannerEvState");
  if (evEl) {
    const evMode = state.config?.ev?.mode || "smart";
    if (!state.config?.ev?.enabled) {
      evEl.textContent = "niet geconfigureerd";
      evEl.className = "muted";
    } else if (slot && slot.ev_connected) {
      const label = EV_MODE_LABELS[evMode] || evMode;
      evEl.textContent = `${label} · ${num(slot.ev_power_w)} W`;
      evEl.className = slot.ev_power_w > 50 ? "pos" : "muted";
    } else {
      evEl.textContent = `${EV_MODE_LABELS[evMode] || evMode} · niet aangesloten`;
      evEl.className = "muted";
    }
  }
  const hpEl = $("#plannerHpState");
  if (hpEl) {
    const hpAsset = (state.config?.assets || []).find((asset) => asset.kind === "heat_pump");
    const hpCaps = new Set(hpAsset?.capabilities || []);
    const hpControllable = hpCaps.has("sg_ready") || hpCaps.has("set_on_off");
    if (!state.config?.heat_pump?.enabled) {
      hpEl.textContent = "niet geconfigureerd";
      hpEl.className = "muted";
    } else if (!hpControllable) {
      hpEl.textContent = "alleen meten";
      hpEl.className = "muted";
    } else if (slot && slot.hp_on) {
      hpEl.textContent = `aan ${num(slot.hp_power_w)} W`;
      hpEl.className = "pos";
    } else {
      hpEl.textContent = "uit";
      hpEl.className = "muted";
    }
  }

}

function renderStatus(status) {
  if (!status) return;
  const house = status.house || {};
  const now = new Date();
  $("#todayLabel").textContent = dayFmt.format(now);
  if (state.config?.site?.name) {
    $("#siteSubtitle").textContent = `${state.config.site.name} · live inzicht en slimme sturing.`;
    $("#greeting").textContent = `Goed ${now.getHours() < 12 ? "ochtend" : now.getHours() < 18 ? "middag" : "avond"}, ${state.config.site.name}.`;
  }
  const mode = status.mode || "simulation";
  const chip = $("#modeChip");
  chip.className = `mode-chip ${mode === "simulation" ? "simulation" : mode === "dry_run" ? "dry" : "live"}`;
  $("#modeLabel").textContent = mode === "simulation" ? "Demo" : mode === "dry_run" ? "Dry-run" : "Live";
  $("#lastUpdate").textContent = timeLabel(status.now);
  $("#solverInfo").textContent = status.optimizer?.solver ? `${status.optimizer.solver} · ${num(status.optimizer.last_solve_ms, 0)} ms` : "nog geen solve";
  $("#planInfo").textContent = status.optimizer?.feasible ? `${euro(status.optimizer.objective_eur)} vooruit` : "geen geldig plan";
  $("#strategySelect").value = status.strategy || "cost_minimization";
  updateStrategyUI();

  const meter = house.meter;
  const pv = Number(house.pv_power_w || 0);
  const battery = house.battery;
  const ev = house.ev;
  const thermal = house.thermal;
  const hp = thermal ? Number(thermal.power_w || 0) : 0;

  setCardValue("pvNow", num(pv));
  $("#pvSub").textContent = pv > 0 ? "eigen opwek achter de meter" : "geen opwek op dit moment";
  $("#pvBar").style.width = `${pct(pv, 6000)}%`;

  if (meter) {
    const net = Number(meter.net_power_w || 0);
    setCardValue("gridNow", `${net >= 0 ? "" : "−"}${num(Math.abs(net))}`);
    $("#gridNow").classList.toggle("neg", net < 0);
    $("#gridSub").textContent = net >= 0 ? "afname van het net" : "teruglevering aan het net";
    const currents = meter.current_l1_a !== undefined ? [meter.current_l1_a, meter.current_l2_a, meter.current_l3_a].slice(0, meter.phases || 3) : [];
    $("#phaseRow").innerHTML = currents.map((value, index) => `<span class="phase-pill ${value > (state.config?.grid?.fuse_a || 25) * 0.85 ? "hot" : ""}">L${index + 1}<br>${num(value, 1)} A</span>`).join("");
    const limit = status.safety?.fuse_limit_a || 24;
    const max = Math.max(...currents, 0);
    $("#fuseText").textContent = `${state.config?.grid?.connection || "3×25 A"} · ${num(limit, 0)} A`;
    $("#fuseFill").style.width = `${pct(max, limit)}%`;
    $("#fuseCaption").textContent = `${num(max, 1)} A hoogste fase · ${num(status.safety?.headroom_a ?? limit - max, 1)} A ruimte`;
    $("#fuseState").textContent = `${num(max, 1)} / ${num(limit, 0)} A`;
    $("#fuseState").className = max > limit ? "neg" : "pos";
  } else {
    setCardValue("gridNow", "—");
    $("#gridSub").textContent = "wacht op P1-meter";
    $("#phaseRow").innerHTML = "";
  }

  if (battery) {
    $("#batterySoc").textContent = num(battery.soc_pct, 0);
    const power = Number(battery.power_w || 0);
    $("#batterySub").textContent = power > 20 ? `laden met ${num(power)} W` : power < -20 ? `ontladen met ${num(-power)} W` : "stand-by";
    $("#batteryBar").style.width = `${pct(battery.soc_pct, 100)}%`;
  } else {
    $("#batterySoc").textContent = "—";
    $("#batterySub").textContent = "batterij niet geconfigureerd";
    $("#batteryBar").style.width = "0%";
  }

  if (ev) {
    setCardValue("evNow", num(ev.power_w));
    $("#evSub").textContent = ev.connected ? (ev.charging ? `laden · ${num(ev.current_a, 1)} A · ${num(ev.soc_pct, 0)}% SoC` : `aangesloten · ${num(ev.soc_pct, 0)}% SoC`) : "niet aangesloten";
    $("#evBar").style.width = `${pct(ev.power_w, 11000)}%`;
  } else {
    setCardValue("evNow", "—");
    $("#evSub").textContent = "EV-laden niet geconfigureerd";
    $("#evBar").style.width = "0%";
  }

  if (thermal) {
    setCardValue("hpNow", num(hp));
    const hpExtra = state.heatpump?.extra || {};
    const hpParts = [thermal.on ? "actief" : "stand-by"];
    if (hpExtra.cop !== undefined && hpExtra.cop !== null) hpParts.push(`COP ${num(hpExtra.cop, 1)}`);
    if (thermal.buffer_temp_c !== undefined && thermal.buffer_temp_c !== null) hpParts.push(`buffer ${num(thermal.buffer_temp_c, 0)} °C`);
    $("#hpSub").textContent = hpParts.join(" · ");
    $("#hpBar").style.width = `${pct(hp, 3000)}%`;
  } else {
    setCardValue("hpNow", "—");
    $("#hpSub").textContent = "warmtepomp niet geconfigureerd";
    $("#hpBar").style.width = "0%";
  }

  renderCurrentPrice();

  $("#safetyState").textContent = status.safety?.dlb_active ? "actief grijpt in" : "rustig";
  $("#safetyState").className = status.safety?.dlb_active ? "neg" : "pos";
  $("#watchdogState").textContent = status.watchdog?.triggered ? "dead-man actief" : status.watchdog?.ok === false ? "verouderd" : "in orde";
  $("#watchdogState").className = status.watchdog?.triggered ? "neg" : "pos";
  const adapters = Object.entries(status.adapters || {});
  const online = adapters.filter(([, value]) => value === "online" || value === "degraded").length;
  $("#adapterState").textContent = adapters.length ? `${online}/${adapters.length} online` : "geen adapters";
  $("#adapterState").className = adapters.length && online === adapters.length ? "pos" : adapters.length ? "neg" : "muted";
  const safeMode = Boolean(status.safe_mode);
  $("#safeModeState").textContent = safeMode ? "veilige modus · alleen lezen" : "normaal";
  $("#safeModeState").className = safeMode ? "warn" : "pos";
  $("#ledgerState").textContent = state.health?.database ? "database actief" : "databasefout";
  $("#ledgerState").className = state.health?.database ? "pos" : "neg";
  renderPlannerStatus(status);
  renderBatteryManual();
  $("#overallStatus").textContent = status.warnings?.length ? "Aandacht" : "Gezond";
  $("#overallStatus").className = `status-pill ${status.warnings?.length ? "warn" : "ok"}`;
  $("#footerDb").textContent = `${adapters.length} adapter(s) · ${state.health?.mode || ""}`;

  const warnings = status.warnings || [];
  const dismissedWarning = localStorage.getItem("hems-dismissed-warning") || "";
  if (dismissedWarning && !warnings.includes(dismissedWarning)) {
    localStorage.removeItem("hems-dismissed-warning");
  }
  const visibleWarnings = warnings.filter((warning) => warning !== dismissedWarning && warning !== localStorage.getItem("hems-dismissed-warning"));
  $("#warningList").innerHTML = warnings.slice(0, 5).map((warning) => `<div class="warning-item">${esc(warning)}</div>`).join("");
  const noDevices = Boolean(state.config?.setup_completed) && !(state.config.assets || []).length;
  [$("#runPlanBtn"), $("#runPlanBtn2")].forEach((button) => {
    if (!button) return;
    button.disabled = noDevices;
    button.title = noDevices ? "Voeg eerst een apparaat toe" : "";
  });
  if (noDevices && !state.alertDismissed) {
    $("#alertText").textContent = "Nog geen apparaat gekoppeld. Voeg je HomeWizard P1-meter toe via Instellingen → Apparaten & adapters.";
    $("#alertBanner").classList.remove("hidden");
  } else if (status.setup_required && !state.alertDismissed) {
    $("#alertText").textContent = "De installatie is nog niet afgerond. Kies je prijsbron en leverancier in Instellingen → Contract & tarief.";
    $("#alertBanner").classList.remove("hidden");
  } else if (visibleWarnings.length && !state.alertDismissed) {
    $("#alertText").textContent = visibleWarnings[0];
    $("#alertBanner").classList.remove("hidden");
  } else if (!visibleWarnings.length) {
    $("#alertBanner").classList.add("hidden");
  }
}

/* ------------------------------------------------------------------ */
/* EV-laadmodus                                                      */
/* ------------------------------------------------------------------ */
const EV_MODE_LABELS = { off: "Uit", pv: "PV", min_pv: "PV + min", fast: "Snel", smart: "Slim" };

function renderEvControl() {
  const buttons = $$("#evModeButtons [data-ev-mode]");
  if (!buttons.length) return;
  const ev = state.status?.house?.ev;
  const mode = state.config?.ev?.mode || ev?.mode || "smart";
  buttons.forEach((button) => button.classList.toggle("active", button.dataset.evMode === mode));
  const status = $("#evControlStatus");
  if (status) {
    status.textContent = EV_MODE_LABELS[mode] || mode;
    status.className = `status-pill ${ev?.connected ? "ok" : "warn"}`;
  }
  $("#evCurrent").textContent = ev ? `${num(ev.current_a, 1)} A` : "—";
  $("#evPower").textContent = ev ? `${num(ev.power_w, 0)} W` : "—";
  $("#evSoc").textContent = ev?.soc_pct !== null && ev?.soc_pct !== undefined ? `${num(ev.soc_pct, 0)}%` : "—";
  $("#evTarget").textContent = ev ? `${num(ev.target_soc_pct, 0)}%` : "—";
  $("#evRange").textContent = ev?.range_km !== null && ev?.range_km !== undefined ? `${num(ev.range_km, 0)} km` : "—";
  $("#evControlReason").textContent = !ev
    ? "Geen laadpaal geconfigureerd."
    : !ev.connected
      ? "Auto niet aangesloten."
      : (ev.status_reason || (mode === "smart" ? "De planner bepaalt het laadvenster." : "—"));
  const socSource = ev?.soc_source === "home_assistant" ? "Home Assistant" : ev?.soc_source === "charger" ? "laadpaal" : "onbekend";
  const socAge = ev?.soc_updated_at ? ` · bijgewerkt ${timeLabel(ev.soc_updated_at)}` : "";
  const socError = state.status?.vehicle_soc?.error;
  $("#evSocInfo").textContent = ev
    ? (ev.soc_pct !== null && ev.soc_pct !== undefined
        ? `Auto-SoC ${num(ev.soc_pct, 0)}% via ${socSource}${socAge}${ev.soc_stale ? " · verouderd" : ""}.${socError ? ` ${socError}` : ""}`
        : `Nog geen auto-SoC via ${socSource}.${socError ? ` ${socError}` : ""}`)
    : "—";
  renderEvVehicleSelect();
  const direct = $("#evDirectBtn");
  if (direct) {
    const isDirect = mode === "fast";
    direct.textContent = isDirect ? "Stop direct laden" : "Direct laden";
    direct.className = isDirect ? "danger-btn" : "primary-btn";
  }
}

function renderEvVehicleSelect() {
  const select = $("#evVehicleSelect");
  if (!select) return;
  const vehicles = state.config?.ev?.vehicles || [];
  const active = state.status?.active_vehicle || state.config?.ev?.active_vehicle || vehicles[0]?.id || "";
  select.innerHTML = vehicles.map((vehicle) => `<option value="${esc(vehicle.id)}" ${vehicle.id === active ? "selected" : ""}>${esc(vehicle.name)}</option>`).join("");
  select.onchange = () => { if (select.value) activateVehicle(select.value); };
}

async function toggleEvDirect() {
  const mode = state.config?.ev?.mode || state.status?.house?.ev?.mode || "smart";
  if (mode === "fast") {
    await setEvMode(state.evDirectReturnMode || "smart");
  } else {
    state.evDirectReturnMode = mode;
    await setEvMode("fast");
  }
}

function renderEvPlan() {
  const slots = state.plan?.slots || [];
  const now = Date.now();
  const evSlots = slots.filter((slot) => Number(slot.ev_power_w || 0) > 1 && new Date(slot.end).getTime() > now);
  const windowEl = $("#evPlanWindow");
  if (!evSlots.length) {
    windowEl.textContent = "geen laadplan";
    $("#evPlanCost").textContent = "—";
    $("#evPlanEarnings").textContent = "—";
    $("#evPlanReady").textContent = "—";
    $("#evPlanStatus").textContent = state.plan?.feasible === false ? "aandacht" : "geen EV-plan";
    return;
  }
  const first = evSlots[0];
  let group = [first];
  for (let index = 1; index < evSlots.length; index += 1) {
    if (evSlots[index].start === group[group.length - 1].end) group.push(evSlots[index]);
    else break;
  }
  const energy = group.reduce((sum, slot) => sum + Number(slot.ev_power_w || 0) * Number(slot.duration_h || 0.25) / 1000, 0);
  const cost = group.reduce((sum, slot) => sum + Number(slot.ev_power_w || 0) * Number(slot.duration_h || 0.25) / 1000 * Number(slot.price_import_eur_kwh || 0), 0);
  const activeSession = (state.sessions || []).find((session) => session.status === "active") || (state.sessions || [])[0];
  const rate = activeSession?.cost?.detail?.compensation?.rate_eur_kwh;
  const fixedRate = state.config?.compensation?.mode === "fixed" ? Number(state.config.compensation.rate_eur_kwh || 0) : 0;
  const compensation = energy * Number(rate ?? fixedRate ?? 0);
  const ere = ereEstimate({ energy_kwh: energy })?.eur || 0;
  windowEl.textContent = `${timeLabel(group[0].start)}–${timeLabel(group[group.length - 1].end)}`;
  $("#evPlanCost").textContent = euro(cost);
  $("#evPlanEarnings").textContent = euro(compensation + ere);
  $("#evPlanReady").textContent = timeLabel(group[group.length - 1].end);
  $("#evPlanStatus").textContent = `${num(energy, 1)} kWh · ${state.plan?.feasible ? "haalbaar" : "aandacht"}`;
}

async function setEvMode(mode) {
  try {
    await api("ev/mode", { method: "PUT", body: { mode } });
    if (state.config?.ev) state.config.ev.mode = mode;
    toast(`Laadmodus: ${EV_MODE_LABELS[mode] || mode}`, "ok");
    if (mode === "smart") {
      await api("plan/run", { method: "POST" });
      await loadPlan();
    }
    await loadStatus();
    renderEvPlan();
  } catch (error) {
    toast(`Laadmodus wijzigen mislukt: ${error.message}`, "neg");
  }
}

/* ------------------------------------------------------------------ */
/* Warmtepomp                                                        */
/* ------------------------------------------------------------------ */
function hasHeatPump() {
  return Boolean((state.config?.assets || []).some((asset) => asset.kind === "heat_pump"));
}

function updateHeatPumpNav() {
  const button = $("#navWarmtepomp");
  const present = hasHeatPump();
  if (button) button.classList.toggle("hidden", !present);
  if (!present && state.tab === "warmtepomp") location.hash = "overzicht";
}

async function loadHeatPump() {
  try {
    state.heatpump = await api("heatpump");
  } catch (error) {
    console.warn("Warmtepomp:", error);
    state.heatpump = null;
  }
  renderHeatPump();
  try { drawHeatPumpChart(); } catch (error) { console.error("Warmtepompgrafiek:", error); }
  if (state.status) renderStatus(state.status);
}

function renderHeatPump() {
  const data = state.heatpump;
  if (!data) return;
  const extra = data.extra || {};
  const current = data.state || {};
  const today = data.today || {};
  const season = data.season || {};

  const pill = $("#hpStatusPill");
  if (pill) {
    pill.textContent = extra.state || "onbekend";
    const healthy = data.health === "online" || data.health === "degraded";
    pill.className = `status-pill ${healthy ? "ok" : "warn"}`;
  }
  const updated = $("#hpUpdated");
  if (updated) {
    if (extra.measured_at) {
      const age = extra.age_s === undefined || extra.age_s === null ? null : Math.round(Number(extra.age_s));
      updated.textContent = `meting ${timeLabel(extra.measured_at)}${age !== null ? ` · ${age} s oud` : ""}`;
    } else {
      updated.textContent = data.health === "online" ? "wacht op eerste meting" : "geen meting";
    }
  }

  setCardValue("hpElectric", `${num(current.power_w)} W`);
  setCardValue("hpHeat", `${num(extra.power_out_w)} W`);
  setCardValue("hpCop", num(extra.cop, 1));
  setCardValue("hpSeasonCop", num(season.cop ?? extra.cop_seasonal, 2));
  setCardValue("hpCost", euro(today.cost_eur || 0));

  const rows = [
    ["Aanvoer", extra.water_out_c, "°C"],
    ["Retour", extra.water_in_c, "°C"],
    ["Huis-in (CV)", extra.water_house_in_c, "°C"],
    ["Buiten", extra.outdoor_temp_c, "°C"],
    ["Kamer", extra.indoor_temp_c, "°C"],
    ["Kamer-setpoint", extra.setpoint_c, "°C"],
    ["Tapwater boven", extra.dhw_top_c, "°C"],
    ["Tapwater onder", extra.dhw_bottom_c, "°C"],
    ["Tapwater-setpoint", extra.dhw_setpoint_c, "°C"],
    ["CV-flow", extra.ch_flow_m3h, "m³/h"],
    ["Tapwaterflow", extra.dhw_flow_m3h, "m³/h"],
  ].filter(([, value]) => value !== undefined && value !== null);
  const tempBody = $("#hpTempTable tbody");
  if (tempBody) {
    tempBody.innerHTML = rows.length
      ? rows.map(([label, value, unit]) => `<tr><td>${esc(label)}</td><td><strong>${num(value, 1)}</strong> ${esc(unit)}</td></tr>`).join("")
      : `<tr><td colspan="2" class="empty">Nog geen temperaturen.</td></tr>`;
  }

  setCardValue("hpTodayKwh", `${num(today.electric_kwh, 2)} kWh`);
  setCardValue("hpTodayHeat", `${num(today.heat_kwh, 1)} kWh`);
  setCardValue("hpTodayCop", num(today.cop, 2));
  setCardValue("hpTodayCost", euro(today.cost_eur || 0));
  const modeNote = $("#hpModeNote");
  if (modeNote) {
    const parts = [];
    if (season.electric_kwh !== undefined && season.electric_kwh !== null) {
      parts.push(`levenslang ${num(season.electric_kwh, 1)} kWh elektrisch en ${num(season.heat_kwh, 1)} kWh warmte`);
    }
    if (extra.gas_boiler) parts.push("gasboiler actief; gasverbruik wordt niet gemeten");
    modeNote.textContent = parts.join(" · ");
  }

  const tech = [
    ["Status", extra.state || "—"],
    ["Compressor", extra.compressor_pct !== undefined && extra.compressor_pct !== null ? `${num(extra.compressor_pct, 0)} %` : "—"],
    ["Toerental", extra.rpm !== undefined && extra.rpm !== null ? `${num(extra.rpm)} rpm` : "—"],
    ["CV-flow", extra.ch_flow_m3h !== undefined && extra.ch_flow_m3h !== null ? `${num(extra.ch_flow_m3h, 2)} m³/h` : "—"],
    ["Model", extra.model || data.asset?.model || "—"],
    ["Serienummer", extra.serial || "—"],
    ["Firmware", extra.firmware || "—"],
    ["Laatste meting", extra.measured_at ? timeLabel(extra.measured_at) : "—"],
  ];
  const techList = $("#hpTechList");
  if (techList) techList.innerHTML = tech.map(([label, value]) => `<li><span>${esc(label)}</span><strong>${esc(value)}</strong></li>`).join("");

  const warnBox = $("#hpWarnings");
  if (warnBox) {
    const warnings = data.warnings || [];
    warnBox.innerHTML = warnings.map((warning) => `<div class="warning-item">${esc(warning)}</div>`).join("");
  }
}

function drawHeatPumpChart() {
  const canvas = $("#hpChart");
  const setup = setupCanvas(canvas);
  if (!setup) return;
  const { ctx, width, height } = setup;
  const series = state.heatpump?.series || { ts: [], power_w: [], cop: [] };
  if (!series.ts || !series.ts.length) {
    drawEmpty(ctx, width, height, "Nog geen metingen");
    const emptySub = $("#hpChartSub");
    if (emptySub) emptySub.textContent = "Laatste 24 uur";
    return;
  }
  const pad = { left: 46, right: 40, top: 16, bottom: 24 };
  const powerKw = series.power_w.map((value) => Number(value || 0) / 1000);
  const pmax = Math.max(0.5, ...powerKw);
  const cops = series.cop.map((value) => (value === null || value === undefined ? null : Number(value)));
  const knownCops = cops.filter((value) => value !== null && Number.isFinite(value));
  const cmax = Math.max(2, ...knownCops);
  const plotW = width - pad.left - pad.right;
  const plotH = height - pad.top - pad.bottom;
  const x = (index) => pad.left + (plotW * index) / (powerKw.length - 1 || 1);
  const yPower = (value) => pad.top + plotH * (1 - clamp(value, 0, pmax) / pmax);
  const yCop = (value) => pad.top + plotH * (1 - clamp(value, 0, cmax) / cmax);

  ctx.clearRect(0, 0, width, height);
  drawGrid(ctx, width, height, pad, 0, pmax, 4);

  ctx.beginPath();
  powerKw.forEach((value, index) => {
    const px = x(index);
    const py = yPower(value);
    if (index === 0) ctx.moveTo(px, py); else ctx.lineTo(px, py);
  });
  ctx.strokeStyle = cssVar("--blue");
  ctx.lineWidth = 2;
  ctx.stroke();
  ctx.lineTo(x(powerKw.length - 1), yPower(0));
  ctx.lineTo(x(0), yPower(0));
  ctx.closePath();
  ctx.fillStyle = cssVar("--blue");
  ctx.globalAlpha = 0.12;
  ctx.fill();
  ctx.globalAlpha = 1;

  ctx.beginPath();
  let started = false;
  cops.forEach((value, index) => {
    if (value === null || !Number.isFinite(value)) { started = false; return; }
    const px = x(index);
    const py = yCop(value);
    if (!started) { ctx.moveTo(px, py); started = true; } else ctx.lineTo(px, py);
  });
  ctx.strokeStyle = cssVar("--amber");
  ctx.lineWidth = 1.8;
  ctx.setLineDash([4, 4]);
  ctx.stroke();
  ctx.setLineDash([]);

  ctx.fillStyle = cssVar("--muted-2");
  ctx.font = "10px " + cssVar("--font");
  ctx.textAlign = "left";
  ctx.fillText("kW", 8, pad.top + 6);
  ctx.textAlign = "right";
  ctx.fillText("COP", width - 6, pad.top + 6);
  ctx.fillText(cmax.toFixed(1), width - 6, yCop(cmax) + 3);
  ctx.fillText("0", width - 6, height - pad.bottom);
  ctx.textAlign = "center";
  const step = Math.max(1, Math.ceil(series.ts.length / 6));
  series.ts.forEach((ts, index) => {
    if (index % step) return;
    ctx.fillText(timeLabel(ts), x(index), height - 8);
  });

  const sub = $("#hpChartSub");
  if (sub) {
    sub.textContent = `${series.ts.length} metingen · ${timeLabel(series.ts[0])}–${timeLabel(series.ts[series.ts.length - 1])}`;
  }
}

/* ------------------------------------------------------------------ */
/* Grafieken                                                          */
/* ------------------------------------------------------------------ */
function cssVar(name) { return getComputedStyle(document.documentElement).getPropertyValue(name).trim(); }
function setupCanvas(canvas) {
  if (!canvas) return null;
  const rect = canvas.getBoundingClientRect();
  if (rect.width < 10) return null;
  if (!canvas.dataset.baseHeight) canvas.dataset.baseHeight = String(Number(canvas.getAttribute("height") || 260));
  const height = Number(canvas.dataset.baseHeight);
  const dpr = window.devicePixelRatio || 1;
  canvas.width = Math.floor(rect.width * dpr);
  canvas.height = Math.floor(height * dpr);
  canvas.style.height = `${height}px`;
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  return { ctx, width: rect.width, height, dpr };
}
function roundedRect(ctx, x, y, w, h, r) {
  const radius = Math.min(r, w / 2, Math.abs(h) / 2);
  ctx.beginPath();
  ctx.roundRect(x, y, w, h, radius);
}
function drawEmpty(ctx, width, height, text = "Nog geen gegevens") {
  ctx.clearRect(0, 0, width, height);
  ctx.fillStyle = cssVar("--muted-2");
  ctx.font = "12px " + cssVar("--font");
  ctx.textAlign = "center";
  ctx.fillText(text, width / 2, height / 2);
}
function drawGrid(ctx, width, height, pad, yMin, yMax, steps = 4) {
  ctx.strokeStyle = cssVar("--line");
  ctx.lineWidth = 1;
  ctx.fillStyle = cssVar("--muted-2");
  ctx.font = "10px " + cssVar("--font");
  ctx.textAlign = "right";
  for (let i = 0; i <= steps; i += 1) {
    const value = yMin + ((yMax - yMin) * i) / steps;
    const y = pad.top + (height - pad.top - pad.bottom) * (1 - i / steps);
    ctx.beginPath();
    ctx.moveTo(pad.left, y);
    ctx.lineTo(width - pad.right, y);
    ctx.stroke();
    ctx.fillText(num(value, Math.abs(yMax) < 20 ? 1 : 0), pad.left - 7, y + 3);
  }
}

function priceSlotsForChart() {
  const slots = state.prices?.series?.slots || [];
  const now = Date.now();
  const future = slots.filter((slot) => new Date(slot.end).getTime() > now - 15 * 60 * 1000);
  const source = (slot) => String(slot.source || "").toLowerCase();
  const lastKnown = future.reduce((last, slot, index) => (source(slot) !== "fallback" ? index : last), -1);
  if (lastKnown >= 0) return future.slice(0, lastKnown + 1);
  return future.length ? future : slots;
}

function drawPriceChart() {
  const canvas = $("#priceChart");
  const setup = setupCanvas(canvas);
  if (!setup) return;
  const { ctx, width, height } = setup;
  const slots = priceSlotsForChart();
  if (!slots.length) { drawEmpty(ctx, width, height); return; }
  const pad = { left: 42, right: 14, top: 16, bottom: 24 };
  const values = slots.map((slot) => Number(slot.import_eur_kwh) * 100);
  const knownValues = slots
    .filter((slot) => String(slot.source || "").toLowerCase() !== "fallback")
    .map((slot) => Number(slot.import_eur_kwh) * 100);
  const sorted = [...(knownValues.length ? knownValues : values)].sort((a, b) => a - b);
  const q33 = sorted[Math.floor(sorted.length * 0.33)] ?? 0;
  const q66 = sorted[Math.floor(sorted.length * 0.66)] ?? 0;
  const min = Math.min(0, ...values);
  const max = Math.max(0.01, ...values);
  const range = max - min || 1;
  const plotW = width - pad.left - pad.right;
  const plotH = height - pad.top - pad.bottom;
  const barW = Math.max(2, plotW / slots.length - 2);
  const y = (value) => pad.top + plotH * (1 - (value - min) / range);
  drawGrid(ctx, width, height, pad, min, max, 4);

  const planSlots = state.plan?.slots || [];
  const planByStart = new Map(planSlots.map((slot) => [new Date(slot.start).getTime(), slot]));
  let hasPlannedCharge = false;
  let hasPlannedDischarge = false;
  // Achtergrondbanden maken laad-/ontlaadvensters ook zonder naar de lijn te
  // kijken direct zichtbaar.
  slots.forEach((slot, index) => {
    const planSlot = planByStart.get(new Date(slot.start).getTime());
    if (!planSlot) return;
    const charge = Number(planSlot.battery_charge_w || 0);
    const discharge = Number(planSlot.battery_discharge_w || 0);
    if (charge <= 50 && discharge <= 50) return;
    const x = pad.left + (plotW * index) / slots.length;
    ctx.fillStyle = charge > 50 ? cssVar("--blue") : cssVar("--amber");
    ctx.globalAlpha = 0.16;
    ctx.fillRect(x, pad.top, Math.max(2, plotW / slots.length), plotH);
    ctx.globalAlpha = 1;
  });
  slots.forEach((slot, index) => {
    const value = values[index];
    const x = pad.left + (plotW * index) / slots.length;
    const zero = y(0);
    const top = y(Math.max(value, 0));
    const bottom = y(Math.min(value, 0));
    const isFallback = String(slot.source || "").toLowerCase() === "fallback";
    const color = isFallback ? cssVar("--muted-2") : value < 0 ? cssVar("--purple") : value <= q33 ? cssVar("--accent") : value >= q66 ? cssVar("--danger") : cssVar("--amber");
    ctx.fillStyle = color;
    ctx.globalAlpha = 0.9;
    roundedRect(ctx, x + 1, top, barW, Math.max(2, bottom - top), 2);
    ctx.fill();
    ctx.globalAlpha = 1;
    const planSlot = planByStart.get(new Date(slot.start).getTime());
    if (planSlot) {
      const charge = Number(planSlot.battery_charge_w || 0);
      const discharge = Number(planSlot.battery_discharge_w || 0);
      if (charge > 50 || discharge > 50) {
        ctx.strokeStyle = charge > 50 ? cssVar("--blue") : cssVar("--amber");
        ctx.lineWidth = 2;
        ctx.strokeRect(x + 1, top, barW, Math.max(2, bottom - top));
        if (charge > 50) hasPlannedCharge = true;
        if (discharge > 50) hasPlannedDischarge = true;
      }
    }
  });

  // planningsoverlay: netafname als lijn
  if (planSlots.length) {
    const byStart = planByStart;
    ctx.beginPath();
    let started = false;
    slots.forEach((slot, index) => {
      const planSlot = byStart.get(new Date(slot.start).getTime());
      if (!planSlot) return;
      const x = pad.left + (plotW * (index + 0.5)) / slots.length;
      const gridKw = Number(planSlot.grid_import_w - planSlot.grid_export_w) / 1000;
      const price = Number(planSlot.price_import_eur_kwh) * 100;
      const lineY = y(clamp(price + gridKw, min, max));
      if (!started) { ctx.moveTo(x, lineY); started = true; } else ctx.lineTo(x, lineY);
    });
    ctx.strokeStyle = cssVar("--blue");
    ctx.lineWidth = 1.4;
    ctx.globalAlpha = 0.8;
    ctx.stroke();
    ctx.globalAlpha = 1;
  }

  // nullijn
  ctx.strokeStyle = cssVar("--line-strong");
  ctx.beginPath();
  ctx.moveTo(pad.left, y(0));
  ctx.lineTo(width - pad.right, y(0));
  ctx.stroke();

  // x-labels
  ctx.fillStyle = cssVar("--muted-2");
  ctx.font = "10px " + cssVar("--font");
  ctx.textAlign = "center";
  const step = Math.ceil(slots.length / 8);
  slots.forEach((slot, index) => {
    if (index % step !== 0) return;
    const x = pad.left + (plotW * (index + 0.5)) / slots.length;
    ctx.fillText(timeLabel(slot.start), x, height - 8);
  });
  const fallback = slots.some((slot) => String(slot.source || "").toLowerCase() === "fallback")
    ? " · grijs = terugvalprijs (nog niet gepubliceerd)"
    : "";
  const planLegend = hasPlannedCharge || hasPlannedDischarge
    ? " · batterij: blauw = laden, oranje = ontladen"
    : "";
  const noBatteryPlan = planSlots.length && !hasPlannedCharge && !hasPlannedDischarge
    ? " · geen batterijactie in plan"
    : "";
  $("#priceChartSub").textContent = `${slots.length} kwartieren · ${timeLabel(slots[0].start)}–${timeLabel(slots[slots.length - 1].end)}${fallback}${planLegend}${noBatteryPlan}`;

  if (!canvas.dataset.bound) {
    canvas.dataset.bound = "1";
    canvas.addEventListener("mousemove", (event) => {
      const rect = canvas.getBoundingClientRect();
      const currentSlots = priceSlotsForChart();
      const index = clamp(Math.floor(((event.clientX - rect.left - pad.left) / plotW) * currentSlots.length), 0, currentSlots.length - 1);
      const slot = currentSlots[index];
      if (!slot) return;
      const tooltip = $("#priceTooltip");
      const planSlot = (state.plan?.slots || []).find((item) => new Date(item.start).getTime() === new Date(slot.start).getTime());
      let planText = "";
      if (planSlot) {
        const battery = Number(planSlot.battery_charge_w || 0) - Number(planSlot.battery_discharge_w || 0);
        const label = battery > 50 ? `laden ${num(battery)} W` : battery < -50 ? `ontladen ${num(-battery)} W` : "hold";
        planText = `<br>plan: ${label} · SOC ${num(planSlot.soc_pct, 0)}%`;
      }
      const fallbackText = String(slot.source || "").toLowerCase() === "fallback" ? " · terugvalprijs" : "";
      tooltip.innerHTML = `<strong>${timeLabel(slot.start)}–${timeLabel(slot.end)}</strong><br>inkoop ${num(slot.import_eur_kwh * 100, 1)} ct · verkoop ${num(slot.export_eur_kwh * 100, 1)} ct${fallbackText}${planText}`;
      tooltip.style.left = `${clamp(event.clientX - rect.left + 10, 8, rect.width - 180)}px`;
      tooltip.style.top = `${clamp(event.clientY - rect.top - 48, 4, rect.height - 60)}px`;
      tooltip.classList.remove("hidden");
    });
    canvas.addEventListener("mouseleave", () => $("#priceTooltip").classList.add("hidden"));
  }
}

function bindPlanTooltip(canvas, tooltipId, slotsGetter, pad, plotW) {
  if (!canvas || canvas.dataset.planTooltipBound) return;
  canvas.dataset.planTooltipBound = "1";
  canvas.addEventListener("mousemove", (event) => {
    const tooltip = $(tooltipId);
    const slots = slotsGetter();
    if (!tooltip || !slots.length) return;
    const rect = canvas.getBoundingClientRect();
    const ratio = (event.clientX - rect.left - pad.left) / Math.max(1, plotW);
    const index = clamp(Math.floor(ratio * slots.length), 0, slots.length - 1);
    const slot = slots[index];
    if (!slot) return;
    const net = Number(slot.grid_import_w || 0) - Number(slot.grid_export_w || 0);
    const battery = Number(slot.battery_charge_w || 0) - Number(slot.battery_discharge_w || 0);
    const batteryLabel = battery > 50 ? `laden ${num(battery)} W` : battery < -50 ? `ontladen ${num(-battery)} W` : "stand-by";
    const netLabel = net >= 0 ? `afname ${num(net)} W` : `teruglevering ${num(-net)} W`;
    tooltip.innerHTML = `<strong>${timeLabel(slot.start)}–${timeLabel(slot.end)}</strong><br>` +
      `inkoop ${num(Number(slot.price_import_eur_kwh || 0) * 100, 1)} ct · verkoop ${num(Number(slot.price_export_eur_kwh || 0) * 100, 1)} ct<br>` +
      `net: ${netLabel} · batterij: ${batteryLabel}<br>` +
      `EV ${num(slot.ev_power_w)} W · warmtepomp ${num(slot.hp_power_w)} W<br>` +
      `zon ${num(slot.pv_w)} W · baseload ${num(slot.baseload_w)} W<br>` +
      `SOC ${num(slot.soc_pct, 1)}% · ${esc(reasonLabel(slot.reason))}`;
    tooltip.style.left = `${clamp(event.clientX - rect.left + 12, 8, rect.width - 290)}px`;
    tooltip.style.top = `${clamp(event.clientY - rect.top - 90, 4, rect.height - 140)}px`;
    tooltip.classList.remove("hidden");
  });
  canvas.addEventListener("mouseleave", () => $(tooltipId)?.classList.add("hidden"));
}

function drawPlanChart() {
  const canvas = $("#planChart");
  const setup = setupCanvas(canvas);
  if (!setup) return;
  const { ctx, width, height } = setup;
  const slots = state.plan?.slots || [];
  if (!slots.length) { drawEmpty(ctx, width, height); return; }
  const pad = { left: 46, right: 48, top: 16, bottom: 24 };
  const series = {
    net: slots.map((slot) => (Number(slot.grid_import_w) - Number(slot.grid_export_w)) / 1000),
    ev: slots.map((slot) => Number(slot.ev_power_w) / 1000),
    battery: slots.map((slot) => (Number(slot.battery_charge_w) - Number(slot.battery_discharge_w)) / 1000),
    pv: slots.map((slot) => Number(slot.pv_w || 0) / 1000),
    soc: slots.map((slot) => Number(slot.soc_pct || 0)),
    price: slots.map((slot) => Number(slot.price_import_eur_kwh || 0) * 100),
  };
  const all = [...series.net, ...series.ev, ...series.battery, ...series.pv, 0];
  const min = Math.min(...all);
  const max = Math.max(...all);
  const range = max - min || 1;
  const priceMin = Math.min(...series.price);
  const priceMax = Math.max(...series.price);
  const priceRange = priceMax - priceMin || 1;
  const plotW = width - pad.left - pad.right;
  const plotH = height - pad.top - pad.bottom;
  const y = (value) => pad.top + plotH * (1 - (value - min) / range);
  const ySoc = (value) => pad.top + plotH * (1 - value / 100);
  const yPrice = (value) => pad.top + plotH * (1 - (value - priceMin) / priceRange);
  drawGrid(ctx, width, height, pad, min, max, 4);
  ctx.strokeStyle = cssVar("--line-strong");
  ctx.beginPath(); ctx.moveTo(pad.left, y(0)); ctx.lineTo(width - pad.right, y(0)); ctx.stroke();

  const drawLine = (values, color, widthPx = 1.8, scale = y) => {
    ctx.beginPath();
    values.forEach((value, index) => {
      const x = pad.left + (plotW * index) / (values.length - 1 || 1);
      const yy = scale(value);
      if (index === 0) ctx.moveTo(x, yy); else ctx.lineTo(x, yy);
    });
    ctx.strokeStyle = color; ctx.lineWidth = widthPx; ctx.globalAlpha = 0.92; ctx.stroke(); ctx.globalAlpha = 1;
  };
  drawLine(series.soc, cssVar("--purple"), 1.4, ySoc);
  drawLine(series.pv, cssVar("--solar"), 1.8);
  drawLine(series.battery, cssVar("--amber"), 2);
  drawLine(series.ev, cssVar("--accent"), 2);
  drawLine(series.net, cssVar("--blue"), 2.2);
  ctx.save();
  ctx.setLineDash([4, 3]); ctx.strokeStyle = cssVar("--muted-2"); ctx.lineWidth = 1.2; ctx.globalAlpha = 0.8;
  ctx.beginPath();
  series.price.forEach((value, index) => {
    const x = pad.left + (plotW * index) / (series.price.length - 1 || 1);
    if (index === 0) ctx.moveTo(x, yPrice(value)); else ctx.lineTo(x, yPrice(value));
  });
  ctx.stroke(); ctx.restore();
  ctx.fillStyle = cssVar("--muted-2"); ctx.font = "9px " + cssVar("--font"); ctx.textAlign = "right";
  ctx.fillText(`${Math.round(priceMax)} ct`, width - 4, pad.top + 4);
  ctx.fillText(`${Math.round(priceMin)} ct`, width - 4, pad.top + plotH);
  ctx.textAlign = "left"; ctx.fillStyle = cssVar("--purple");
  ctx.fillText(`SoC ${Math.round(series.soc[0])}%`, pad.left + 3, Math.max(pad.top + 9, ySoc(series.soc[0]) - 4));
  ctx.fillText(`SoC ${Math.round(series.soc[series.soc.length - 1])}%`, pad.left + 3, Math.min(pad.top + plotH - 4, ySoc(series.soc[series.soc.length - 1]) + 12));

  ctx.fillStyle = cssVar("--muted-2"); ctx.font = "10px " + cssVar("--font"); ctx.textAlign = "center";
  const step = Math.ceil(slots.length / 8);
  slots.forEach((slot, index) => {
    if (index % step) return;
    ctx.fillText(timeLabel(slot.start), pad.left + (plotW * index) / (slots.length - 1 || 1), height - 8);
  });
  ctx.textAlign = "left";
  ctx.fillText("kW", 8, pad.top + 6);
  bindPlanTooltip(canvas, "#planTooltip", () => state.plan?.slots || [], pad, plotW);
}

function drawFullPlan() {
  const canvas = $("#fullPlanChart");
  const setup = setupCanvas(canvas);
  if (!setup) return;
  const { ctx, width, height } = setup;
  const slots = state.plan?.slots || [];
  if (!slots.length) { drawEmpty(ctx, width, height); return; }
  const pad = { left: 46, right: 52, top: 18, bottom: 28 };
  const net = slots.map((slot) => (Number(slot.grid_import_w) - Number(slot.grid_export_w)) / 1000);
  const ev = slots.map((slot) => Number(slot.ev_power_w) / 1000);
  const battery = slots.map((slot) => (Number(slot.battery_charge_w) - Number(slot.battery_discharge_w)) / 1000);
  const pv = slots.map((slot) => Number(slot.pv_w || 0) / 1000);
  const soc = slots.map((slot) => Number(slot.soc_pct || 0));
  const price = slots.map((slot) => Number(slot.price_import_eur_kwh || 0) * 100);
  const all = [...net, ...ev, ...battery, ...pv, 0];
  const min = Math.min(...all), max = Math.max(...all), range = max - min || 1;
  const priceMin = Math.min(...price), priceMax = Math.max(...price), priceRange = priceMax - priceMin || 1;
  const plotW = width - pad.left - pad.right, plotH = height - pad.top - pad.bottom;
  const y = (value) => pad.top + plotH * (1 - (value - min) / range);
  const ySoc = (value) => pad.top + plotH * (1 - value / 100);
  const yPrice = (value) => pad.top + plotH * (1 - (value - priceMin) / priceRange);
  drawGrid(ctx, width, height, pad, min, max, 4);
  ctx.strokeStyle = cssVar("--line-strong"); ctx.beginPath(); ctx.moveTo(pad.left, y(0)); ctx.lineTo(width - pad.right, y(0)); ctx.stroke();

  const drawLine = (values, color, scale = y, widthPx = 2) => {
    ctx.beginPath();
    values.forEach((value, index) => {
      const x = pad.left + (plotW * index) / (values.length - 1 || 1);
      const yy = scale(value);
      if (index === 0) ctx.moveTo(x, yy); else ctx.lineTo(x, yy);
    });
    ctx.strokeStyle = color; ctx.lineWidth = widthPx; ctx.stroke();
  };
  // vlak onder netlijn
  ctx.beginPath();
  ctx.moveTo(pad.left, y(0));
  net.forEach((value, index) => ctx.lineTo(pad.left + (plotW * index) / (net.length - 1 || 1), y(value)));
  ctx.lineTo(width - pad.right, y(0)); ctx.closePath();
  ctx.fillStyle = "rgba(74,168,255,.10)"; ctx.fill();

  drawLine(soc, cssVar("--purple"), ySoc, 1.4);
  drawLine(pv, cssVar("--solar"), y, 1.8);
  drawLine(battery, cssVar("--amber"), y, 1.9);
  drawLine(ev, cssVar("--accent"), y, 2);
  drawLine(net, cssVar("--blue"), y, 2.3);
  ctx.save();
  ctx.setLineDash([4, 3]); ctx.strokeStyle = cssVar("--muted-2"); ctx.lineWidth = 1.2; ctx.globalAlpha = 0.85;
  ctx.beginPath();
  price.forEach((value, index) => {
    const x = pad.left + (plotW * index) / (price.length - 1 || 1);
    if (index === 0) ctx.moveTo(x, yPrice(value)); else ctx.lineTo(x, yPrice(value));
  });
  ctx.stroke(); ctx.restore();

  ctx.fillStyle = cssVar("--muted-2"); ctx.font = "10px " + cssVar("--font");
  ctx.textAlign = "center";
  const step = Math.ceil(slots.length / 10);
  slots.forEach((slot, index) => {
    if (index % step) return;
    ctx.fillText(timeLabel(slot.start), pad.left + (plotW * index) / (slots.length - 1 || 1), height - 8);
  });
  ctx.textAlign = "left"; ctx.fillStyle = cssVar("--purple");
  ctx.fillText(`SoC ${Math.round(soc[0])}%`, pad.left + 4, Math.max(pad.top + 10, ySoc(soc[0]) - 4));
  ctx.fillText(`SoC ${Math.round(soc[soc.length - 1])}%`, pad.left + 4, Math.min(pad.top + plotH - 4, ySoc(soc[soc.length - 1]) + 12));
  ctx.textAlign = "right"; ctx.fillStyle = cssVar("--muted-2");
  ctx.fillText(`${Math.round(priceMax)} ct`, width - 6, pad.top + 4);
  ctx.fillText(`${Math.round(priceMin)} ct`, width - 6, pad.top + plotH);
  ctx.fillText("prijs", width - 6, pad.top + plotH / 2);
  bindPlanTooltip(canvas, "#fullPlanTooltip", () => state.plan?.slots || [], pad, plotW);
}

function drawCostOverview() {
  const canvas = $("#costOverviewChart");
  const setup = setupCanvas(canvas);
  if (!setup || !state.costs?.series) return;
  const { ctx, width, height } = setup;
  const series = state.costs.series;
  if (!series.length) { drawEmpty(ctx, width, height); return; }
  const metric = state.costMetric || "total_eur";
  const values = series.map((item) => Number(item[metric] || 0));
  const previous = (state.costs.previous_series || []).map((item) => Number(item[metric] || 0));
  const all = [...values, ...previous, 0];
  const min = Math.min(...all), max = Math.max(...all), range = max - min || 1;
  const pad = { left: 48, right: 14, top: 18, bottom: 28 };
  const plotW = width - pad.left - pad.right, plotH = height - pad.top - pad.bottom;
  const y = (value) => pad.top + plotH * (1 - (value - min) / range);
  drawGrid(ctx, width, height, pad, min, max, 4);
  const barW = Math.max(3, plotW / series.length - 3);
  series.forEach((item, index) => {
    const value = values[index];
    const x = pad.left + (plotW * index) / series.length + 1.5;
    const top = y(Math.max(value, 0));
    const bottom = y(Math.min(value, 0));
    ctx.fillStyle = value < 0 ? cssVar("--accent") : cssVar("--blue");
    ctx.globalAlpha = 0.82;
    roundedRect(ctx, x, top, barW, Math.max(2, bottom - top), 3); ctx.fill();
    ctx.globalAlpha = 1;
  });
  if (previous.length) {
    ctx.beginPath();
    previous.forEach((value, index) => {
      const x = pad.left + (plotW * (index + 0.5)) / previous.length;
      const yy = y(value);
      if (index === 0) ctx.moveTo(x, yy); else ctx.lineTo(x, yy);
    });
    ctx.strokeStyle = cssVar("--muted-2"); ctx.lineWidth = 1.4; ctx.setLineDash([4, 3]);
    ctx.globalAlpha = 0.9; ctx.stroke(); ctx.setLineDash([]); ctx.globalAlpha = 1;
  }
  ctx.fillStyle = cssVar("--muted-2"); ctx.font = "10px " + cssVar("--font"); ctx.textAlign = "center";
  const step = Math.max(1, Math.ceil(series.length / 9));
  series.forEach((item, index) => {
    if (index % step) return;
    ctx.fillText(item.label, pad.left + (plotW * (index + 0.5)) / series.length, height - 8);
  });
  ctx.textAlign = "left"; ctx.fillText("€", 8, pad.top + 6);
  if (!canvas.dataset.costBound) {
    canvas.dataset.costBound = "1";
    canvas.addEventListener("mousemove", (event) => {
      const current = state.costs;
      if (!current?.series?.length) return;
      const rect = canvas.getBoundingClientRect();
      const index = clamp(Math.floor(((event.clientX - rect.left - pad.left) / plotW) * current.series.length), 0, current.series.length - 1);
      const item = current.series[index];
      const tooltip = $("#costChartTooltip");
      if (!item || !tooltip) return;
      tooltip.innerHTML = `<strong>${esc(item.label)}</strong><br>netto ${euro(item.total_eur)} · energie ${euro(item.net_eur)}<br>import ${num(item.import_kwh, 1)} kWh · export ${num(item.export_kwh, 1)} kWh`;
      tooltip.style.left = `${clamp(event.clientX - rect.left + 12, 8, rect.width - 220)}px`;
      tooltip.style.top = `${clamp(event.clientY - rect.top - 56, 4, rect.height - 70)}px`;
      tooltip.classList.remove("hidden");
    });
    canvas.addEventListener("mouseleave", () => $("#costChartTooltip")?.classList.add("hidden"));
    canvas.addEventListener("click", (event) => {
      const current = state.costs;
      if (!current?.series?.length) return;
      const rect = canvas.getBoundingClientRect();
      const index = clamp(Math.floor(((event.clientX - rect.left - pad.left) / plotW) * current.series.length), 0, current.series.length - 1);
      costDrill(index);
    });
  }
}

function redrawCharts() {
  drawPriceChart(); drawPlanChart(); drawFullPlan();
  drawCostOverview();
  if (state.heatpump) drawHeatPumpChart();
}

/* ------------------------------------------------------------------ */
/* Planning                                                           */
/* ------------------------------------------------------------------ */
function reasonLabel(reason) {
  return { price: "prijs", self_consumption: "eigen zon", peak: "piek", comfort: "comfort", reserve: "reserve", idle: "rust", curtail: "curtail", grid_charge: "netladen" }[reason] || reason || "—";
}
function dismissedPlanWarnings() {
  try { return JSON.parse(localStorage.getItem("hems-dismissed-plan-warnings") || "[]"); }
  catch { return []; }
}

function renderPlanWarnings() {
  const box = $("#planWarnings");
  const items = $("#planWarningsItems");
  if (!box || !items) return;
  const warnings = state.plan?.warnings || [];
  if (!warnings.length) localStorage.removeItem("hems-dismissed-plan-warnings");
  const dismissed = new Set(dismissedPlanWarnings());
  const visible = warnings.filter((warning) => !dismissed.has(warning));
  items.innerHTML = visible.map((warning) => `<div class="warning-item">${esc(warning)}</div>`).join("");
  box.classList.toggle("hidden", !visible.length);
}

function acknowledgePlanWarnings() {
  const warnings = state.plan?.warnings || [];
  const dismissed = new Set(dismissedPlanWarnings());
  warnings.forEach((warning) => dismissed.add(warning));
  localStorage.setItem("hems-dismissed-plan-warnings", JSON.stringify([...dismissed]));
  renderPlanWarnings();
}

function renderBatteryManual() {
  const mode = state.status?.battery_manual || "auto";
  $$("#batteryManualModes [data-battery-manual]").forEach((button) => {
    button.classList.toggle("active", button.dataset.batteryManual === mode);
  });
  const label = { auto: "planner leidend", charge: "laden op max. vermogen", discharge: "ontladen op max. vermogen" }[mode] || mode;
  const status = $("#batteryManualStatus");
  if (status) {
    status.textContent = mode === "auto" ? label : `${label} · actief`;
    status.className = mode === "auto" ? "muted" : "warn";
  }
}

function renderPlanSummary() {
  const plan = state.plan;
  const optimizer = state.optimizer;
  $("#planCost").textContent = plan ? euro(plan.objective_eur) : "—";
  $("#planSolver").textContent = plan?.solver || "—";
  $("#planSolveTime").textContent = plan ? `${num(plan.solve_ms, 0)} ms` : "—";
  $("#planNext").textContent = optimizer?.next_run ? timeLabel(optimizer.next_run) : "—";
  renderPlanWarnings();
  renderBatteryManual();
  const target = state.status?.battery_target;
  $("#planTarget").textContent = target
    ? `${num(target.target_soc_pct, 0)}% (${num(target.target_kwh, 1)} kWh) om ${target.start_label}`
    : "—";
  $("#planSlotCount").textContent = plan ? `${plan.slots.length} kwartieren · ${plan.feasible ? "haalbaar" : "aandacht"}` : "—";
  $$(".strategy-card").forEach((card) => card.classList.toggle("active", card.dataset.strategy === (state.status?.strategy || "")));
}
function renderUpcoming() {
  const body = $("#upcomingTable tbody");
  const slots = (state.plan?.slots || []).slice(0, 8);
  if (!slots.length) { body.innerHTML = `<tr><td colspan="6" class="empty">Nog geen plan beschikbaar.</td></tr>`; return; }
  body.innerHTML = slots.map((slot) => {
    const net = Number(slot.grid_import_w) - Number(slot.grid_export_w);
    const battery = Number(slot.battery_charge_w) - Number(slot.battery_discharge_w);
    return `<tr>
      <td>${timeLabel(slot.start)}</td>
      <td>${num(slot.price_import_eur_kwh * 100, 1)} ct</td>
      <td>${num(slot.pv_w)} W</td>
      <td>${num(slot.ev_power_w)} W</td>
      <td class="${battery >= 0 ? "pos" : "neg"}">${battery >= 0 ? "+" : ""}${num(battery)} W</td>
      <td class="${net <= 0 ? "pos" : ""}">${net > 0 ? "+" : ""}${num(net)} W</td>
    </tr>`;
  }).join("");
}
function renderPlanTable() {
  const body = $("#planTable tbody");
  const slots = state.plan?.slots || [];
  if (!slots.length) { body.innerHTML = `<tr><td colspan="11" class="empty">Nog geen plan beschikbaar.</td></tr>`; return; }
  body.innerHTML = slots.map((slot) => {
    const net = Number(slot.grid_import_w) - Number(slot.grid_export_w);
    const battery = Number(slot.battery_charge_w) - Number(slot.battery_discharge_w);
    return `<tr>
      <td>${dateTimeLabel(slot.start)}</td>
      <td>${num(slot.price_import_eur_kwh * 100, 1)} ct</td>
      <td>${num(slot.price_export_eur_kwh * 100, 1)} ct</td>
      <td>${num(slot.pv_w)} W</td>
      <td>${num(slot.baseload_w)} W</td>
      <td>${num(slot.ev_power_w)} W</td>
      <td>${num(slot.hp_power_w)} W</td>
      <td class="${battery >= 0 ? "pos" : "neg"}">${battery >= 0 ? "+" : ""}${num(battery)} W</td>
      <td class="${net <= 0 ? "pos" : ""}">${net > 0 ? "+" : ""}${num(net)} W</td>
      <td>${num(slot.soc_pct, 0)}%</td>
      <td><span class="badge">${esc(reasonLabel(slot.reason))}</span></td>
    </tr>`;
  }).join("");
}

let strategyBusy = false;
async function changeStrategy(strategy) {
  if (strategyBusy) return;
  strategyBusy = true;
  try {
    await api("strategy", { method: "PUT", body: { strategy } });
    state.status.strategy = strategy;
    if (state.config) state.config.optimizer.strategy = strategy;
    updateStrategyUI();
    toast("Strategie gewijzigd. Nieuwe planning wordt berekend…", "ok");
    // De strategiewijziging alleen opslaan is niet genoeg: het bestaande
    // plan blijft anders van de oude strategie. Forceer daarom een nieuwe
    // optimalisatie voordat we het plan opnieuw laden.
    await api("plan/run", { method: "POST" });
    await refreshAll();
  } catch (error) { toast(error.message, "err"); }
  finally { strategyBusy = false; }
}
function updateStrategyUI() {
  const strategy = state.config?.optimizer?.strategy || state.status?.strategy || "cost_minimization";
  $("#strategySelect").value = strategy;
  $$(".strategy-card").forEach((card) => card.classList.toggle("active", card.dataset.strategy === strategy));
}
function initPlanning() {
  $("#strategySelect").addEventListener("change", (event) => changeStrategy(event.target.value));
  $$(".strategy-card").forEach((card) => card.addEventListener("click", () => changeStrategy(card.dataset.strategy)));
  const run = async () => {
    const button = $("#runPlanBtn"); const button2 = $("#runPlanBtn2");
    button.disabled = true; button2.disabled = true;
    try { await api("plan/run", { method: "POST" }); toast("Nieuwe planning berekend.", "ok"); await loadPlan(); }
    catch (error) { toast(error.message, "err"); }
    finally { button.disabled = false; button2.disabled = false; }
  };
  $("#runPlanBtn").addEventListener("click", run);
  $("#runPlanBtn2").addEventListener("click", run);
  $$("#batteryManualModes [data-battery-manual]").forEach((button) => {
    button.addEventListener("click", async () => {
      const mode = button.dataset.batteryManual;
      if (mode !== "auto" && !confirm(mode === "charge" ? "Accu geforceerd laden op maximaal vermogen? De planner wordt tijdelijk genegeerd." : "Accu geforceerd ontladen op maximaal vermogen? De planner wordt tijdelijk genegeerd.")) return;
      try {
        await api("battery/manual", { method: "POST", body: { mode } });
        toast(mode === "auto" ? "Handmatige batterijmodus uit." : `Handmatige modus: ${mode === "charge" ? "laden" : "ontladen"}.`, "ok");
        await loadStatus();
        await loadPlan();
      } catch (error) { toast(error.message, "err"); }
    });
  });
}

/* ------------------------------------------------------------------ */
/* Kosten                                                             */
/* ------------------------------------------------------------------ */
function costRange() {
  const base = state.costAnchor || new Date();
  const year = base.getFullYear(), month = base.getMonth(), day = base.getDate();
  let start, end;
  if (state.costMode === "day") {
    start = new Date(year, month, day);
    end = new Date(year, month, day + 1);
  } else if (state.costMode === "week") {
    const weekday = (base.getDay() + 6) % 7;
    start = new Date(year, month, day - weekday);
    end = new Date(year, month, day - weekday + 7);
  } else if (state.costMode === "year") {
    start = new Date(year, 0, 1);
    end = new Date(year + 1, 0, 1);
  } else {
    start = new Date(year, month, 1);
    end = new Date(year, month + 1, 1);
  }
  return { start, end };
}

function costGroup() {
  return state.costMode === "day" ? "hour" : state.costMode === "year" ? "month" : "day";
}

function costPeriodLabel() {
  const { start, end } = costRange();
  if (state.costMode === "day") return dayFmt.format(start);
  if (state.costMode === "week") return `Week van ${shortDayFmt.format(start)} – ${shortDayFmt.format(new Date(end.getTime() - 86400000))}`;
  if (state.costMode === "year") return String(start.getFullYear());
  return new Intl.DateTimeFormat("nl-NL", { month: "long", year: "numeric" }).format(start);
}

function updateCostControls() {
  $("#costPeriodLabel").textContent = costPeriodLabel();
  $("#costDate").value = `${state.costAnchor.getFullYear()}-${String(state.costAnchor.getMonth() + 1).padStart(2, "0")}-${String(state.costAnchor.getDate()).padStart(2, "0")}`;
  $$("#costModes [data-cost-mode]").forEach((button) => button.classList.toggle("active", button.dataset.costMode === state.costMode));
  $$("#costMetrics [data-cost-metric]").forEach((button) => button.classList.toggle("active", button.dataset.costMetric === (state.costMetric || "total_eur")));
}

async function loadCosts() {
  const { start, end } = costRange();
  updateCostControls();
  const compare = Boolean($("#costCompare")?.checked);
  try {
    state.costs = await api(`ledger/overview?start=${encodeURIComponent(start.toISOString())}&end=${encodeURIComponent(end.toISOString())}&group=${costGroup()}&compare=${compare}`);
    renderCosts();
  } catch (error) {
    toast(error.message, "err");
  }
}

function renderCosts() {
  const data = state.costs;
  if (!data) return;
  const totals = data.totals || {};
  $("#costKpiTotal").textContent = euro(totals.total_eur);
  $("#costKpiTotalSub").textContent = `${num(totals.import_kwh, 1)} kWh import · ${num(totals.export_kwh, 1)} kWh export`;
  $("#costKpiEnergy").textContent = euro(totals.energy_eur);
  $("#costKpiEnergySub").textContent = `import ${euro(totals.import_eur)} · export ${euro(totals.export_eur)}`;
  $("#costKpiStanding").textContent = euro(totals.standing_eur);
  $("#costKpiSolar").textContent = totals.self_consumption_pct !== null && totals.self_consumption_pct !== undefined ? `${num(totals.self_consumption_pct, 0)}%` : "—";
  $("#costKpiSolarSub").textContent = `${num(totals.solar_kwh, 1)} kWh eigen zon`;
  if (data.delta) {
    const delta = Number(data.delta.total_eur || 0);
    $("#costKpiDelta").textContent = `${delta > 0 ? "+" : ""}${euro(delta)}`;
    $("#costKpiDelta").className = delta > 0 ? "neg" : delta < 0 ? "pos" : "";
    $("#costKpiDeltaSub").textContent = data.delta.pct === null || data.delta.pct === undefined ? "vorige periode" : `${data.delta.pct > 0 ? "+" : ""}${num(data.delta.pct, 1)}%`;
  } else {
    $("#costKpiDelta").textContent = "—";
    $("#costKpiDelta").className = "";
    $("#costKpiDeltaSub").textContent = "geen vergelijking";
  }
  $("#costChartSub").textContent = `${costPeriodLabel()} · ${({ total_eur: "netto", import_eur: "importkosten", export_eur: "exportopbrengst" })[state.costMetric] || state.costMetric}`;
  $("#costPeriodMeta").textContent = `${data.series?.length || 0} periode(n)`;
  const quality = data.data_quality || {};
  $("#costDataQuality").textContent = quality.complete
    ? `${quality.intervals} kwartieren verwerkt.`
    : `Let op: ${quality.intervals} van ${quality.expected_intervals} kwartieren aanwezig; bedragen kunnen onvolledig zijn.`;
  renderCostAssets();
  renderCostTable();
  drawCostOverview();
}

function renderCostAssets() {
  const totals = state.costs?.totals || {};
  const assets = totals.per_asset || [];
  const box = $("#costAssetBars");
  const max = Math.max(1, ...assets.map((item) => Math.abs(Number(item.cost_eur || 0))));
  const rows = assets.map((item) => {
    const value = Number(item.cost_eur || 0);
    return `<div class="cost-bar-row"><span>${esc(item.name)}</span><div class="cost-bar-track"><i style="width:${Math.min(100, Math.abs(value) / max * 100)}%"></i></div><strong>${euro(value)}</strong><small>${num(item.kwh, 1)} kWh</small></div>`;
  });
  if (Number(totals.standing_eur || 0)) {
    rows.push(`<div class="cost-bar-row"><span>Vaste kosten</span><div class="cost-bar-track"><i style="width:${Math.min(100, Math.abs(Number(totals.standing_eur)) / max * 100)}%"></i></div><strong>${euro(totals.standing_eur)}</strong><small>netbeheer</small></div>`);
  }
  box.innerHTML = rows.length ? rows.join("") : `<p class="muted">Nog geen toerekening.</p>`;
  const insights = state.costs?.insights || {};
  const expensive = insights.most_expensive;
  const cheapest = insights.cheapest;
  const biggest = insights.biggest_asset;
  $("#costInsights").innerHTML = [
    expensive ? `<div><span>Duurste periode</span><strong>${esc(expensive.label)} · ${euro(expensive.total_eur)}</strong></div>` : "",
    cheapest ? `<div><span>Goedkoopste periode</span><strong>${esc(cheapest.label)} · ${euro(cheapest.total_eur)}</strong></div>` : "",
    biggest ? `<div><span>Grootste kostenpost</span><strong>${esc(biggest.name)} · ${euro(biggest.cost_eur)}</strong></div>` : "",
  ].filter(Boolean).join("");
}

function renderCostTable() {
  const data = state.costs;
  const body = $("#costPeriodTable tbody");
  if (!data?.series?.length) {
    body.innerHTML = `<tr><td colspan="8" class="empty">Nog geen data voor deze periode.</td></tr>`;
    return;
  }
  const previous = data.previous_series || [];
  body.innerHTML = data.series.map((item, index) => {
    const prev = previous[index] ? Number(previous[index].total_eur || 0) : null;
    const delta = prev === null ? null : Number(item.total_eur || 0) - prev;
    const deltaText = delta === null ? "—" : `${delta > 0 ? "+" : ""}${euro(delta)}`;
    const deltaClass = delta === null ? "muted" : delta > 0 ? "neg" : delta < 0 ? "pos" : "";
    return `<tr data-cost-index="${index}"><td><strong>${esc(item.label)}</strong></td><td class="num">${num(item.import_kwh, 1)}</td><td class="num">${num(item.export_kwh, 1)}</td><td class="num">${euro(item.import_eur)}</td><td class="num">${euro(item.export_eur)}</td><td class="num">${euro(item.standing_eur)}</td><td class="num">${euro(item.total_eur)}</td><td class="num ${deltaClass}">${deltaText}</td></tr>`;
  }).join("");
}

async function costDrill(index) {
  const item = state.costs?.series?.[index];
  if (!item) return;
  const start = new Date(item.start);
  if (state.costMode === "day") {
    await loadCostDetail(String(item.key || item.start).slice(0, 10));
    return;
  }
  state.costAnchor = start;
  state.costMode = "day";
  await loadCosts();
}

async function loadCostDetail(day) {
  try {
    const data = await api(`ledger/day?day=${encodeURIComponent(day)}`);
    state.costDetailDay = day;
    const totals = data.totals || {};
    const intervals = data.intervals || [];
    const assets = data.per_asset || [];
    $("#costDetailTitle").textContent = `Dagdetail · ${dayFmt.format(new Date(`${day}T12:00:00`))}`;
    $("#costDetailBody").innerHTML = `
      <div class="metric-row four">
        <div class="metric"><span>Totaal</span><strong>${euro(totals.total_eur)}</strong></div>
        <div class="metric"><span>Import</span><strong>${euro(totals.grid_import_eur)}</strong></div>
        <div class="metric"><span>Export</span><strong>${euro(totals.grid_export_eur)}</strong></div>
        <div class="metric"><span>Vast</span><strong>${euro(totals.standing_charges_eur)}</strong></div>
      </div>
      <div class="split-grid">
        <div><h3>Duurste kwartieren</h3><div class="table-wrap"><table class="data-table compact"><thead><tr><th>Tijd</th><th class="num">Import</th><th class="num">Export</th><th class="num">Kosten</th></tr></thead><tbody>${intervals.map((item) => `<tr><td>${timeLabel(item.start)}</td><td class="num">${num(item.import_kwh, 1)} kWh</td><td class="num">${num(item.export_kwh, 1)} kWh</td><td class="num">${euro(Number(item.import_eur) - Number(item.export_eur))}</td></tr>`).join("")}</tbody></table></div></div>
        <div><h3>Per apparaat</h3><div class="table-wrap"><table class="data-table compact"><thead><tr><th>Apparaat</th><th class="num">kWh</th><th class="num">Kosten</th></tr></thead><tbody>${assets.map((item) => `<tr><td>${esc(item.name)}</td><td class="num">${num(item.kwh, 1)}</td><td class="num">${euro(item.cost_eur)}</td></tr>`).join("")}</tbody></table></div></div>
      </div>`;
    $("#costDetailPanel").classList.remove("hidden");
    $("#costDetailPanel").scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (error) { toast(error.message, "err"); }
}

function initCosts() {
  $("#costPrev")?.addEventListener("click", () => {
    const mode = state.costMode;
    const d = new Date(state.costAnchor);
    if (mode === "day") d.setDate(d.getDate() - 1);
    else if (mode === "week") d.setDate(d.getDate() - 7);
    else if (mode === "year") d.setFullYear(d.getFullYear() - 1);
    else d.setMonth(d.getMonth() - 1, 1);
    state.costAnchor = d;
    loadCosts();
  });
  $("#costNext")?.addEventListener("click", () => {
    const mode = state.costMode;
    const d = new Date(state.costAnchor);
    if (mode === "day") d.setDate(d.getDate() + 1);
    else if (mode === "week") d.setDate(d.getDate() + 7);
    else if (mode === "year") d.setFullYear(d.getFullYear() + 1);
    else d.setMonth(d.getMonth() + 1, 1);
    state.costAnchor = d;
    loadCosts();
  });
  $("#costToday")?.addEventListener("click", () => { state.costAnchor = new Date(); loadCosts(); });
  $("#costDate")?.addEventListener("change", (event) => {
    if (!event.target.value) return;
    state.costAnchor = new Date(`${event.target.value}T12:00:00`);
    loadCosts();
  });
  $$("#costModes [data-cost-mode]").forEach((button) => button.addEventListener("click", () => {
    state.costMode = button.dataset.costMode;
    loadCosts();
  }));
  $$("#costMetrics [data-cost-metric]").forEach((button) => button.addEventListener("click", () => {
    state.costMetric = button.dataset.costMetric;
    updateCostControls();
    drawCostOverview();
    $("#costChartSub").textContent = `${costPeriodLabel()} · ${({ total_eur: "netto", import_eur: "importkosten", export_eur: "exportopbrengst" })[state.costMetric] || state.costMetric}`;
  }));
  $("#costCompare")?.addEventListener("change", loadCosts);
  $("#costPeriodTable tbody")?.addEventListener("click", (event) => {
    const row = event.target.closest("tr[data-cost-index]");
    if (row) costDrill(Number(row.dataset.costIndex));
  });
  $("#costDetailClose")?.addEventListener("click", () => $("#costDetailPanel").classList.add("hidden"));
  $("#backtestBtn")?.addEventListener("click", runBacktest);
}

function renderTariffBreakdown() {
  const price = state.prices?.current;
  const container = $("#tariffBreakdown");
  if (!price) { container.innerHTML = `<span class="muted">Nog geen prijsinformatie.</span>`; return; }
  $("#tariffTime").textContent = `${timeLabel(price.start)}–${timeLabel(price.end)} · ${price.source}`;
  const labels = {
    market: "markt",
    supplier_markup: "opslag",
    purchase_fee: "inkoopkosten",
    energy_tax: "energiebelasting",
    vat: "btw",
    export_fee: "terugleververgoeding",
    teruglever_kosten: "terugleverkosten",
    saldering: "saldering",
    all_in: "all-in",
  };
  const chips = Object.entries(price.components || {}).filter(([, value]) => abs(value) > 0.000001).map(([key, value]) => `<div class="tariff-chip"><span>${esc(labels[key] || key)}</span><strong>${num(value * 100, 2)} ct</strong></div>`);
  chips.push(`<div class="tariff-chip"><span>inkoop totaal</span><strong>${num(price.import_eur_kwh * 100, 2)} ct</strong></div>`);
  chips.push(`<div class="tariff-chip"><span>verkoop netto</span><strong>${num(price.export_eur_kwh * 100, 2)} ct</strong></div>`);
  container.innerHTML = chips.join("");
}
function abs(value) { return Math.abs(Number(value || 0)); }
async function runBacktest() {
  $("#backtestStatus").textContent = "Bezig…"; $("#backtestStatus").className = "status-pill work";
  $("#backtestBtn").disabled = true;
  try {
    const result = await api("backtest?days=7");
    $("#backtestStatus").textContent = "Klaar"; $("#backtestStatus").className = "status-pill ok";
    $("#backtestBody").innerHTML = `
      <div class="metric-row">
        <div class="metric"><span>Werkelijke kosten</span><strong>${euro(result.actual_cost_eur)}</strong></div>
        <div class="metric"><span>Optimaal met voorkennis</span><strong>${euro(result.optimized_cost_eur)}</strong></div>
        <div class="metric"><span>Mogelijke besparing</span><strong>${euro(result.savings_eur)} (${num(result.savings_pct, 1)}%)</strong></div>
        <div class="metric"><span>Kwartieren</span><strong>${num(result.slots)}</strong></div>
      </div>
      <p class="form-note">${(result.notes || []).map(esc).join(" ")}</p>`;
  } catch (error) {
    $("#backtestStatus").textContent = "Mislukt"; $("#backtestStatus").className = "status-pill warn";
    $("#backtestBody").textContent = error.message;
  } finally { $("#backtestBtn").disabled = false; }
}
/* ------------------------------------------------------------------ */
/* EV en declaratie                                                   */
/* ------------------------------------------------------------------ */
async function loadSessions() {
  try {
    const data = await api("ev/sessions?limit=50");
    state.sessions = data.sessions || [];
    await loadEreSummary();
    renderSessions();
  } catch (error) { toast(error.message, "err"); }
}

function ereEstimate(session) {
  const data = state.ereSummary;
  const energy = data?.energy || {};
  const totalKwh = Number(energy.total_kwh_all || energy.total_kwh || 0);
  const sessionKwh = Number(session?.energy_kwh || 0);
  if (!data?.position || totalKwh <= 0 || sessionKwh <= 0) return null;
  const totalEre = Number(energy.total_ere_credits || data.position.year_ere || 0);
  const expected = Number(data.position.total_expected_eur ?? data.position.ytd_expected_eur ?? 0);
  const price = Number(data.price?.current?.mid_eur || 0);
  const erePerKwh = totalEre > 0 ? totalEre / totalKwh : 0;
  let eurPerKwh = expected > 0 ? expected / totalKwh : 0;
  if (eurPerKwh <= 0 && price > 0 && erePerKwh > 0) eurPerKwh = erePerKwh * price;
  if (eurPerKwh <= 0) return null;
  return { eur: sessionKwh * eurPerKwh, ere: sessionKwh * erePerKwh, price, eurPerKwh };
}

function evStatusLabel(status) {
  return status === "active" ? "Bezig" : status === "completed" ? "Afgerond" : status || "—";
}

function renderSessions() {
  const body = $("#sessionTable tbody");
  const sessions = state.sessions || [];
  $("#sessionCount").textContent = `${sessions.length} sessie(s)`;
  const active = sessions.find((session) => session.status === "active") || sessions[0] || null;
  $("#evSessionEnergy").textContent = active ? `${num(active.energy_kwh, 1)} kWh` : "—";
  $("#evSessionCost").textContent = active ? euro(active.cost?.total_eur) : "—";
  $("#evSessionComp").textContent = active ? euro(active.compensation_eur) : "—";
  $("#evSessionNet").textContent = active ? euro(active.cost?.net_eur) : "—";

  const completed = sessions.filter((session) => session.status !== "active");
  const totalKwh = completed.reduce((sum, session) => sum + Number(session.energy_kwh || 0), 0);
  const totalCost = completed.reduce((sum, session) => sum + Number(session.cost?.total_eur || 0), 0);
  const totalComp = completed.reduce((sum, session) => sum + Number(session.compensation_eur || 0), 0);
  const totalEre = completed.reduce((sum, session) => sum + (ereEstimate(session)?.eur || 0), 0);
  $("#sessionTotals").textContent = completed.length
    ? `Recent: ${completed.length} afgeronde sessie(s) · ${num(totalKwh, 1)} kWh · ${euro(totalCost)} kosten · ${euro(totalComp)} E-Flux · ${euro(totalEre)} ERE* · ${euro(totalCost - totalComp)} netto. ERE* is een schatting op basis van het Joulo-jaartotaal.`
    : "Nog geen afgeronde sessies.";

  if (!sessions.length) {
    body.innerHTML = `<tr><td colspan="8" class="empty">Nog geen laadsessies.</td></tr>`;
    return;
  }
  body.innerHTML = sessions.map((session) => `<tr class="clickable" data-session="${esc(session.session_id)}">
    <td>${dateTimeLabel(session.started_at)}</td>
    <td>${esc(session.vehicle || "—")}</td>
    <td>${num(session.energy_kwh, 1)}</td>
    <td>${euro(session.cost?.total_eur)}</td>
    <td>${euro(session.compensation_eur)}</td>
    <td>${(() => { const estimate = ereEstimate(session); return estimate ? `${euro(estimate.eur)}<span class="muted">*</span>` : "—"; })()}</td>
    <td>${euro(session.cost?.net_eur)}</td>
    <td><span class="badge">${esc(evStatusLabel(session.status))}</span></td>
  </tr>`).join("");
  $$("#sessionTable tbody tr[data-session]").forEach((row) => row.addEventListener("click", () => loadSessionDetail(row.dataset.session)));
}

async function loadSessionDetail(sessionId) {
  try {
    const data = await api(`ev/sessions/${encodeURIComponent(sessionId)}`);
    const session = data.session;
    const cost = session.cost || {};
    const rate = cost.detail?.compensation?.rate_eur_kwh;
    const ere = ereEstimate(session);
    $("#sessionDetailBody").innerHTML = `
      <div class="declaration-summary">
        <div><span>Energie</span><strong>${num(session.energy_kwh, 2)} kWh</strong></div>
        <div><span>Kosten</span><strong>${euro(cost.total_eur)}</strong></div>
        <div><span>E-Flux vergoeding</span><strong>${euro(session.compensation_eur)}</strong></div>
        <div><span>ERE (schatting)</span><strong>${ere ? euro(ere.eur) : "—"}</strong></div>
        <div><span>Netto</span><strong>${euro(cost.net_eur)}</strong></div>
      </div>
      <p class="form-note">Herkomst: net ${num(cost.grid_kwh, 2)} kWh · zon ${num(cost.solar_kwh, 2)} kWh · batterij ${num(cost.battery_kwh || 0, 2)} kWh. Effectieve prijs ${num(cost.effective_price_eur_kwh * 100, 2)} ct/kWh${rate !== undefined && rate !== null ? ` · vergoeding ${num(rate * 100, 2)} ct/kWh` : ""}.</p>
      <p class="form-note">ERE* is een schatting: ${ere ? `${num(ere.ere, 2)} ERE × ${euro(ere.price)}/ERE, afgeleid van het Joulo-jaartotaal` : "Joulo-ERE-data niet beschikbaar"}. ERE wordt jaarlijks en portfoliobreed verrekend en is niet per sessie afgerekend.</p>
      <div class="table-wrap"><table class="data-table compact"><thead><tr><th>Tijd</th><th>Meterstand</th><th>Vermogen</th><th>SoC</th></tr></thead><tbody>
      ${(data.meter_values || []).map((row) => `<tr><td>${dateTimeLabel(row.ts)}</td><td>${num(row.meter_kwh, 3)} kWh</td><td>${num(row.power_w)} W</td><td>${num(row.soc_pct, 0)}%</td></tr>`).join("") || `<tr><td colspan="4" class="empty">Geen MeterValues vastgelegd.</td></tr>`}
      </tbody></table></div>
      <div class="form-actions"><button class="secondary-btn" type="button" id="sessionRecalcBtn">Kosten en vergoeding herberekenen</button></div>`;
    $("#sessionRecalcBtn")?.addEventListener("click", () => recalcSession(sessionId));
  } catch (error) { toast(error.message, "err"); }
}

async function recalcSession(sessionId) {
  try {
    await api(`ev/sessions/${encodeURIComponent(sessionId)}/finalize`, { method: "POST" });
    toast("Sessie herberekend.", "ok");
    await loadSessionDetail(sessionId);
    await loadSessions();
  } catch (error) {
    toast(`Herberekenen mislukt: ${error.message}`, "err");
  }
}

async function loadEreSummary(force = false) {
  const box = $("#ereSummary");
  if (!box) return;
  const cfg = state.config?.ere;
  if (!cfg?.api_token_set) {
    state.ereSummary = null;
    box.textContent = "Joulo is niet gekoppeld. Koppel ERE via Instellingen → Laadvergoeding & ERE.";
    const revenue = $("#evEreRevenue");
    if (revenue) revenue.textContent = "—";
    return;
  }
  box.textContent = force ? "ERE verversen…" : "ERE laden…";
  try {
    const data = await api(force ? "ere/refresh" : "ere", force ? { method: "POST" } : {});
    state.ereSummary = data;
    renderEreSummary(data);
  } catch (error) {
    box.textContent = error.message;
  }
}

function renderEreSummary(data) {
  const pos = data.position;
  const box = $("#ereSummary");
  if (!pos) { box.textContent = "Joulo is niet geconfigureerd."; return; }
  const paid = Number(pos.paid?.net_eur || 0);
  const expected = Number(pos.total_expected_eur ?? pos.ytd_expected_eur ?? 0);
  const unsold = Number(pos.unsold?.ere || 0);
  const price = data.price?.current?.mid_eur;
  const year = pos.compliance_year ?? new Date().getFullYear();
  $("#evEreRevenue").textContent = paid > 0 ? euro(paid) : expected > 0 ? euro(expected) : "—";
  box.innerHTML = `
    <div class="declaration-summary">
      <div><span>Boekjaar</span><strong>${esc(String(year))}</strong></div>
      <div><span>Uitbetaald</span><strong>${euro(paid)}</strong></div>
      <div><span>Verwacht dit jaar</span><strong>${euro(expected)}</strong></div>
      <div><span>Nog te verkopen</span><strong>${num(unsold, 2)} ERE</strong></div>
      <div><span>Marktprijs</span><strong>${price !== undefined && price !== null ? `${euro(price)}/ERE` : "—"}</strong></div>
    </div>
    <p class="form-note">Beschikbaar ${num(pos.allocatable_ere || 0, 2)} ERE · openstaand ${num(pos.pending_ere || 0, 2)} ERE · te ontvangen ${euro(pos.payable?.net_eur || 0)}${data.fetched_at ? ` · opgehaald ${timeLabel(data.fetched_at)}` : ""}. ERE wordt door Joulo jaarlijks verrekend en is niet per laadsessie toe te wijzen.</p>`;
}

function initEv() {
  $("#evRefreshBtn").addEventListener("click", () => loadSessions());
  $("#ereSummaryRefresh")?.addEventListener("click", async () => { await loadEreSummary(true); renderSessions(); });
}

/* ------------------------------------------------------------------ */
/* Instellingen                                                       */
/* ------------------------------------------------------------------ */
function getPath(object, path) {
  return path.split(".").reduce((current, key) => (current == null ? undefined : current[key]), object);
}
function setPath(object, path, value) {
  const keys = path.split(".");
  let current = object;
  keys.slice(0, -1).forEach((key) => { if (!(key in current)) current[key] = {}; current = current[key]; });
  current[keys[keys.length - 1]] = value;
}
function fillConfigInputs() {
  if (!state.config) return;
  $$("#configForm [data-config]").forEach((input) => {
    const value = getPath(state.config, input.dataset.config);
    if (input.type === "checkbox") input.checked = Boolean(value);
    else input.value = value ?? "";
  });
}

function providerCatalog() {
  return state.meta?.epexprijzen_providers || [];
}

function providerEntry(providerId) {
  return providerCatalog().find((entry) => entry.id === providerId) || null;
}

function providerLabel(entry) {
  if (!entry) return "—";
  return entry.product ? `${entry.name} — ${entry.product}` : entry.name;
}

function intervalLabel(interval) {
  return interval === "60m" ? "1 uur" : "15 minuten";
}

function feedInLabel(value) {
  const amount = Math.abs(Number(value || 0));
  if (!amount) return "geen teruglevercomponent";
  return value < 0 ? `terugleverbonus € ${num(amount, 3)}/kWh` : `terugleverkosten € ${num(amount, 3)}/kWh`;
}

function mergeTariff(updates) {
  Object.assign(state.config.tariffs, updates);
  fillConfigInputs();
}

function applyEpexDefaults(providerId, interval = "15m") {
  const entry = providerEntry(providerId) || providerCatalog()[0];
  const id = entry?.id || providerId;
  const chosenInterval = interval || entry?.interval || "15m";
  const fee = Number(entry?.feed_in_fee_excl_vat || 0);
  state.wizardSource = "epexprijzen";
  state.wizardProvider = id;
  state.wizardInterval = chosenInterval;
  mergeTariff({
    price_source: "epexprijzen",
    contract_type: chosenInterval === "60m" ? "dynamic_hour" : "dynamic_quarter",
    epexprijzen_provider: id,
    supplier: entry ? providerLabel(entry) : id,
    supplier_markup_eur_kwh: 0,
    purchase_fee_eur_kwh: 0,
    export_fee_pct_of_supply: null,
    export_fee_eur_kwh: fee < 0 ? Math.abs(fee) : 0,
    teruglever_kosten_eur_kwh: fee > 0 ? fee : 0,
    saldering_enabled: true,
    saldering_applies_dynamic: false,
    enforce_export_minimum: true,
  });
}

function applyManualDefaults() {
  state.wizardSource = "manual";
  state.wizardProvider = "";
  state.wizardInterval = "";
  mergeTariff({
    price_source: "manual",
    contract_type: "fixed",
    supplier: "Handmatig",
    epexprijzen_provider: "",
    supplier_markup_eur_kwh: 0,
    purchase_fee_eur_kwh: 0,
    export_fee_pct_of_supply: null,
    export_fee_eur_kwh: 0,
    teruglever_kosten_eur_kwh: 0,
    fixed_import_eur_kwh: 0.30,
    fixed_export_eur_kwh: 0.05,
    saldering_enabled: true,
    saldering_applies_dynamic: false,
    enforce_export_minimum: false,
  });
}

function applyInterval(interval) {
  state.wizardInterval = interval;
  state.config.tariffs.contract_type = interval === "60m" ? "dynamic_hour" : "dynamic_quarter";
  fillConfigInputs();
}

function currentSetupTitle() {
  const tariffs = state.config?.tariffs || {};
  if (tariffs.price_source === "manual") return "Handmatig vast tarief";
  const entry = providerEntry(tariffs.epexprijzen_provider);
  return entry ? `epexprijzen.nl · ${providerLabel(entry)}` : `epexprijzen.nl · ${tariffs.epexprijzen_provider || "—"}`;
}

function currentSetupSub() {
  const tariffs = state.config?.tariffs || {};
  if (tariffs.price_source === "manual") {
    return `Vast contract · import € ${num(tariffs.fixed_import_eur_kwh, 3)}/kWh · export € ${num(tariffs.fixed_export_eur_kwh, 3)}/kWh`;
  }
  return `Dynamisch per ${intervalLabel(state.wizardInterval)} · ${feedInLabel(state.config.tariffs.teruglever_kosten_eur_kwh ? state.config.tariffs.teruglever_kosten_eur_kwh : -Number(state.config.tariffs.export_fee_eur_kwh || 0))}`;
}

function fillProviderSelect() {
  const select = $("#setupProvider");
  if (!select) return;
  const catalog = providerCatalog();
  select.innerHTML = catalog.map((entry) => `<option value="${esc(entry.id)}">${esc(providerLabel(entry))}</option>`).join("");
  if (!catalog.length) {
    select.innerHTML = `<option value="${esc(state.wizardProvider || "energyzero")}">${esc(state.wizardProvider || "energyzero")}</option>`;
  }
  select.value = state.wizardProvider;
  if (!select.value && select.options.length) {
    select.selectedIndex = 0;
    state.wizardProvider = select.value;
  }
}

function renderProviderInfo() {
  const entry = providerEntry(state.wizardProvider);
  const info = $("#setupProviderInfo");
  if (!entry) {
    info.innerHTML = `<strong>Geen catalogusgegevens.</strong> Controleer de leveranciersnaam en tarieven handmatig.`;
    return;
  }
  info.innerHTML = `<strong>${esc(providerLabel(entry))}</strong><br>
    Standaardafrekening: ${esc(entry.interval === "60m" ? "per uur" : "per kwartier")} ·
    Vastrecht: € ${num(entry.monthly_fee_eur, 2)}/maand ·
    ${esc(feedInLabel(entry.feed_in_fee_excl_vat))}<br>
    <span class="muted">Catalogus gecontroleerd op ${esc(state.meta?.epexprijzen_verified || "—")}. Alle waarden zijn in de laatste stap aanpasbaar.</span>`;
}

function renderWizard() {
  if (!state.config) return;
  const completed = Boolean(state.config.setup_completed);
  const setupLocked = !completed;
  $(".settings-savebar")?.classList.toggle("hidden", setupLocked);
  $("#saveConfigBtn")?.classList.toggle("hidden", setupLocked);
  const badge = $("#setupBadge");
  badge.textContent = completed ? "Voltooid" : "Setup vereist";
  badge.className = `status-pill ${completed ? "ok" : "warn"}`;
  $("#setupCurrent").classList.toggle("hidden", !completed || state.wizardEditing);
  $("#setupWizard").classList.toggle("hidden", completed && !state.wizardEditing);
  $("#setupCurrentTitle").textContent = currentSetupTitle();
  $("#setupCurrentSub").textContent = currentSetupSub();
  if (completed && !state.wizardEditing) return;

  const steps = ["source"];
  if (state.wizardSource === "epexprijzen") steps.push("provider", "interval");
  steps.push("review");
  if (!steps.includes(state.wizardStep)) state.wizardStep = "source";
  $$("#setupWizard [data-wizard-panel]").forEach((panel) => panel.classList.toggle("active", panel.dataset.wizardPanel === state.wizardStep));
  $$("#setupWizard [data-wizard-indicator]").forEach((item) => {
    const step = item.dataset.wizardIndicator;
    const index = ["source", "provider", "interval", "review"].indexOf(step);
    const current = ["source", "provider", "interval", "review"].indexOf(state.wizardStep);
    item.classList.toggle("hidden", state.wizardSource === "manual" && (step === "provider" || step === "interval"));
    item.classList.toggle("active", step === state.wizardStep);
    item.classList.toggle("complete", index >= 0 && index < current);
  });
  $$("#setupWizard [data-source]").forEach((button) => button.classList.toggle("active", state.wizardSourceChosen && button.dataset.source === state.wizardSource));
  fillProviderSelect();
  renderProviderInfo();
  $$("#setupWizard [data-interval]").forEach((button) => button.classList.toggle("active", button.dataset.interval === state.wizardInterval));
  const entry = providerEntry(state.wizardProvider);
  $("#setupIntervalInfo").textContent = entry
    ? `${providerLabel(entry)} rekent standaard per ${entry.interval === "60m" ? "uur" : "kwartier"}. Je mag hier afwijken; de optimizer werkt intern altijd per kwartier.`
    : "Kies hoe je wilt afrekenen.";
  $$("#tariffReviewFields [data-show-for]").forEach((field) => field.classList.toggle("hidden", field.dataset.showFor !== state.wizardSource));
  $("#setupSummary").innerHTML = state.wizardSource === "manual"
    ? `<div><span>Prijsbron</span><strong>Handmatig vast</strong></div><div><span>Contract</span><strong>Vast</strong></div><div><span>Import / export</span><strong>€ ${num(state.config.tariffs.fixed_import_eur_kwh, 3)} / € ${num(state.config.tariffs.fixed_export_eur_kwh, 3)}</strong></div>`
    : `<div><span>Prijsbron</span><strong>epexprijzen.nl</strong></div><div><span>Leverancier</span><strong>${esc(entry ? providerLabel(entry) : state.wizardProvider)}</strong></div><div><span>Afrekening</span><strong>${esc(intervalLabel(state.wizardInterval))}</strong></div>`;
  $("#setupCatalogueNote").textContent = state.wizardSource === "epexprijzen"
    ? `Voorstel uit de epexprijzen.nl-catalogus (gecontroleerd ${state.meta?.epexprijzen_verified || "—"}). De teruglevercomponent is exclusief btw en blijft aanpasbaar. Controleer je actuele tariefkaart.`
    : "Vul je werkelijke all-in import- en exporttarieven in. Handmatig is alleen voor een vast contract.";
}

function setWizardStep(step) {
  state.wizardStep = step;
  state.wizardEditing = true;
  renderWizard();
}

function initWizard() {
  const wizard = $("#setupWizard");
  wizard.addEventListener("click", (event) => {
    const source = event.target.closest("[data-source]");
    if (source) {
      state.wizardSource = source.dataset.source;
      state.wizardSourceChosen = true;
      if (source.dataset.source === "manual") {
        applyManualDefaults();
        setWizardStep("review");
      } else {
        const entry = providerEntry(state.wizardProvider) || providerCatalog()[0];
        applyEpexDefaults(state.wizardProvider || entry?.id || "energyzero", state.wizardInterval || entry?.interval || "15m");
        setWizardStep("provider");
      }
      return;
    }
    const next = event.target.closest("[data-wizard-next]");
    if (next) {
      const target = next.dataset.wizardNext;
      if (target === "interval") {
        state.wizardProvider = $("#setupProvider").value || state.wizardProvider;
        const entry = providerEntry(state.wizardProvider);
        applyEpexDefaults(state.wizardProvider, state.wizardInterval || entry?.interval || "15m");
      } else if (target === "review") {
        applyInterval(state.wizardInterval || "15m");
      }
      setWizardStep(target);
      return;
    }
    const back = event.target.closest("[data-wizard-back]");
    if (back) {
      setWizardStep(back.dataset.wizardBack);
    }
  });
  $("#setupProvider").addEventListener("change", () => {
    state.wizardProvider = $("#setupProvider").value;
    const entry = providerEntry(state.wizardProvider);
    if (entry) {
      state.wizardInterval = entry.interval;
      applyEpexDefaults(state.wizardProvider, entry.interval);
    }
    renderWizard();
  });
  wizard.addEventListener("click", (event) => {
    const interval = event.target.closest("[data-interval]");
    if (interval) {
      applyInterval(interval.dataset.interval);
      renderWizard();
    }
  });
  $("#setupEditBtn").addEventListener("click", () => {
    state.wizardEditing = true;
    state.wizardStep = "source";
    state.wizardSource = state.config.tariffs.price_source || "epexprijzen";
    state.wizardProvider = state.config.tariffs.epexprijzen_provider || "energyzero";
    state.wizardInterval = state.config.tariffs.contract_type === "dynamic_hour" ? "60m" : "15m";
    state.wizardSourceChosen = true;
    renderWizard();
  });
  $("#setupSave").addEventListener("click", () => saveConfig(null, { completeSetup: true }));
}

function renderSettings() {
  renderVehicles();
  renderDeviceSections();
  if (!state.config) return;
  fillConfigInputs();
  updateBatteryTargetVisibility();
  renderAdapterForms();
  renderWizard();
  const saved = localStorage.getItem("hems-settings-section") || "algemeen";
  showSettingsSection(saved);
}
function showSettingsSection(section) {
  state.settingsSection = section;
  localStorage.setItem("hems-settings-section", section);
  $$("#configForm .settings-section").forEach((node) => node.classList.toggle("active", node.dataset.section === section));
  $$("#settingsNav button").forEach((button) => button.classList.toggle("active", button.dataset.settings === section));
  if (section === "adapters") { loadDiscovery(); loadDeviceSetup(); }
  if (section === "declaratie") {
    showEreStep(state.ereStep || "connect");
    showCompensationStep(state.compensationStep || "model");
    loadEre();
    loadCompensationPreview();
  }
}
const ADAPTER_FIELDS = {
  homewizard_p1: [
    { key: "host", label: "IP-adres", type: "text" },
    { key: "api_version", label: "API-versie", type: "select", options: [["1", "v1 (lokaal, geen token)"], ["2", "v2 (HTTPS + token)"]] },
    { key: "port", label: "Poort", type: "number", step: "1" },
    { key: "serial", label: "Serienummer (P1)", type: "text" },
    { key: "token", label: "API-token", type: "password" },
    { key: "poll_interval_s", label: "Pollinterval (s)", type: "number", step: "0.5" },
    { key: "stale_after_s", label: "Offline na (s)", type: "number", step: "1" },
    { key: "verify_tls", label: "TLS-certificaat valideren", type: "select", options: [["true", "Ja (aanbevolen)"], ["false", "Nee (tijdelijk)"]] },
  ],
  simulator: [
    { key: "pv_kwp", label: "PV-piekvermogen (kWp)", type: "number", step: "0.1" },
    { key: "battery_kwh", label: "Batterijcapaciteit (kWh)", type: "number", step: "0.1" },
    { key: "household_base_w", label: "Basisverbruik (W)", type: "number", step: "50" },
    { key: "seed", label: "Seed", type: "number", step: "1" },
  ],
  dsmr_p1: [
    { key: "mode", label: "Modus", type: "select", options: [["tcp", "P1-over-IP (TCP)"], ["serial", "USB-serieel"]] },
    { key: "host", label: "Host", type: "text" },
    { key: "port", label: "Poort", type: "number", step: "1" },
    { key: "serial_port", label: "Seriële poort", type: "text" },
    { key: "baudrate", label: "Baudrate", type: "number", step: "1" },
  ],
  ocpp: [
    { key: "host", label: "Bind-adres", type: "text" },
    { key: "port", label: "OCPP-poort", type: "number", step: "1" },
    { key: "charge_point_id", label: "Laadpaal-ID (optioneel)", type: "text" },
    { key: "default_profile_a", label: "Veilig terugvalprofiel (A)", type: "number", step: "1" },
    { key: "max_current_a", label: "Max. stroom (A)", type: "number", step: "1" },
    { key: "phases", label: "Fasen", type: "select", options: [["1", "1-fase"], ["3", "3-fase"]] },
  ],
  modbus: [
    { key: "host", label: "Host", type: "text" },
    { key: "port", label: "Poort", type: "number", step: "1" },
    { key: "unit_id", label: "Unit ID", type: "number", step: "1" },
    { key: "register_map", label: "Registermap", type: "text" },
    { key: "battery_capacity_kwh", label: "Batterijcapaciteit (kWh)", type: "number", step: "0.1" },
    { key: "max_charge_w", label: "Max. laden (W)", type: "number", step: "100" },
  ],
  weheat: [
    { key: "url", label: "Home Assistant-URL", type: "text" },
    { key: "token", label: "Langlevend token", type: "password" },
  ],
  ha_bridge: [
    { key: "url", label: "Home Assistant-URL", type: "text" },
    { key: "token", label: "Langlevend token", type: "password" },
  ],
  sg_ready: [
    { key: "relay_1_entity", label: "Relais 1-entiteit", type: "text" },
    { key: "relay_2_entity", label: "Relais 2-entiteit", type: "text" },
  ],
};
const ADAPTER_SECTION_TYPES = {
  algemeen: ["homewizard_p1", "dsmr_p1"],
  batterij: ["deye"],
  ev: ["raedian", "alfen", "ocpp"],
  warmtepomp: ["weheat", "sg_ready"],
  pv: ["modbus"],
};

function deviceSectionForType(type) {
  return Object.entries(ADAPTER_SECTION_TYPES).find(([, types]) => types.includes(type))?.[0] || "adapters";
}

function moveDeviceWizard(sectionId) {
  const wizard = $("#deviceWizard");
  const slot = document.querySelector(`[data-device-wizard-slot="${sectionId}"]`);
  if (!wizard || !slot) return;
  slot.appendChild(wizard);
}

function renderDeviceSections() {
  if (!state.config) return;
  const adapters = state.config.adapters || [];
  Object.keys(ADAPTER_SECTION_TYPES).forEach((sectionId) => {
    const box = $(`#deviceCards-${sectionId}`);
    if (!box) return;
    const types = ADAPTER_SECTION_TYPES[sectionId] || [];
    const items = adapters.filter((adapter) => types.includes(adapter.type));
    box.innerHTML = items.length
      ? items.map((adapter) => {
          const assets = (state.config.assets || []).filter((asset) => asset.adapter === adapter.id);
          return `<div class="device-card">
            <div><strong>${esc(adapter.id)}</strong><span>${esc(adapter.type)} · ${adapter.enabled ? "actief" : "uit"}</span><span>${assets.length} apparaat/apparaten</span></div>
            <div class="device-card-actions">
              <button class="secondary-btn" type="button" data-edit-adapter="${esc(adapter.id)}">Wijzig setup</button>
              <button class="secondary-btn" type="button" data-diagnostics="${esc(adapter.id)}">Diagnose</button>
              <button class="danger-btn" type="button" data-delete-adapter="${esc(adapter.id)}">Verwijderen</button>
            </div>
          </div>`;
        }).join("")
      : `<p class="muted">Nog geen apparaat in deze categorie.</p>`;
  });
  $$("#deviceCards-algemeen [data-edit-adapter], #deviceCards-batterij [data-edit-adapter], #deviceCards-ev [data-edit-adapter], #deviceCards-warmtepomp [data-edit-adapter], #deviceCards-pv [data-edit-adapter]").forEach((button) => {
    button.addEventListener("click", () => openDeviceEdit(button.dataset.editAdapter));
  });
  $$("#deviceCards-algemeen [data-diagnostics], #deviceCards-batterij [data-diagnostics], #deviceCards-ev [data-diagnostics], #deviceCards-warmtepomp [data-diagnostics], #deviceCards-pv [data-diagnostics]").forEach((button) => {
    button.addEventListener("click", () => openDiagnostics(button.dataset.diagnostics));
  });
  $$("#deviceCards-algemeen [data-delete-adapter], #deviceCards-batterij [data-delete-adapter], #deviceCards-ev [data-delete-adapter], #deviceCards-warmtepomp [data-delete-adapter], #deviceCards-pv [data-delete-adapter]").forEach((button) => {
    button.addEventListener("click", () => deleteAdapter(button.dataset.deleteAdapter));
  });
}

function openDeviceSetup(category, sectionId) {
  state.setup.category = category;
  state.setup.categoryLocked = true;
  state.setup.plugin = null;
  state.setup.values = {};
  state.setup.preview = null;
  state.setup.pumps = [];
  state.setup.devices = [];
  state.setup.discovered = null;
  state.setup.editingAdapterId = "";
  state.setup.assetNames = {};
  state.setup.step = "brand";
  moveDeviceWizard(sectionId);
  $("#deviceWizard")?.classList.remove("hidden");
  loadDeviceBrands();
}

async function openAdvancedAdapters() {
  state.setup.categoryLocked = false;
  state.setup.step = "category";
  moveDeviceWizard("adapters");
  showSettingsSection("adapters");
  await loadDeviceSetup();
}

function updateBatteryTargetVisibility() {
  const toggle = $("#configForm [data-config=\"battery.dynamic_target\"]");
  const fields = $("#batteryTargetFields");
  if (toggle && fields) fields.classList.toggle("hidden", !toggle.checked);
}

function renderAdapterForms() {
  const container = $("#adapterForms");
  if (!state.config) return;
  $("#deviceEmptyState")?.classList.toggle("hidden", Boolean(state.config.assets?.length));
  container.innerHTML = (state.config.adapters || []).map((adapter) => {
    const fields = ADAPTER_FIELDS[adapter.type] || [];
    const inputs = fields.map((field) => {
      const value = adapter.options?.[field.key] ?? "";
      if (field.type === "select") {
        return `<label>${esc(field.label)}<select data-adapter="${esc(adapter.id)}" data-option="${field.key}">${field.options.map(([key, label]) => `<option value="${esc(key)}" ${String(value) === String(key) ? "selected" : ""}>${esc(label)}</option>`).join("")}</select></label>`;
      }
      return `<label>${esc(field.label)}<input type="${field.type}" ${field.step ? `step="${field.step}"` : ""} data-adapter="${esc(adapter.id)}" data-option="${field.key}" value="${esc(value)}"></label>`;
    }).join("");
    const entities = adapter.options?.entities ? `<label class="wide">Entiteiten (JSON)<textarea data-adapter="${esc(adapter.id)}" data-option="entities" rows="3">${esc(JSON.stringify(adapter.options.entities, null, 2))}</textarea></label>` : "";
    return `<div class="adapter-card">
      <div class="adapter-card-head">
        <div><strong>${esc(adapter.id)}</strong><br><span>${esc(adapter.type)}</span></div>
        <div class="adapter-card-actions">
          <label class="check-line"><input type="checkbox" data-adapter="${esc(adapter.id)}" data-adapter-enabled="1" ${adapter.enabled ? "checked" : ""}><span>Actief</span></label>
          <button class="secondary-btn" type="button" data-edit-adapter="${esc(adapter.id)}">Bewerken</button>
          <button class="secondary-btn" type="button" data-diagnostics="${esc(adapter.id)}">Ruwe data</button>
          <button class="danger-btn" type="button" data-delete-adapter="${esc(adapter.id)}">Verwijderen</button>
        </div>
      </div>
      <div class="adapter-fields">${inputs}${entities}</div>
    </div>`;
  }).join("") + assetMappingHtml();
  $$("#adapterForms [data-delete-adapter]").forEach((button) => {
    button.addEventListener("click", () => deleteAdapter(button.dataset.deleteAdapter));
  });
  $$("#adapterForms [data-diagnostics]").forEach((button) => {
    button.addEventListener("click", () => openDiagnostics(button.dataset.diagnostics));
  });
  $$("#adapterForms [data-edit-adapter]").forEach((button) => {
    button.addEventListener("click", () => openDeviceEdit(button.dataset.editAdapter));
  });
  $$("#adapterForms [data-delete-asset]").forEach((button) => {
    button.addEventListener("click", () => deleteAsset(button.dataset.deleteAsset));
  });
}

let diagnosticsTimer = null;
let diagnosticsData = null;

function renderDiagnostics(data) {
  diagnosticsData = data;
  const isDeye = data.type === "deye" || data.plugin === "deye";
  $("#diagDeyeActions")?.classList.toggle("hidden", !isDeye);
  if (!isDeye) $("#diagDeyeResult")?.classList.add("hidden");
  $("#diagTitle").textContent = `${data.adapter_id || "Adapter"} · ${data.type || ""}`;
  $("#diagSummary").innerHTML = `
    <div><span>Health</span><strong>${esc(data.health || "—")}</strong></div>
    <div><span>Laatste meting</span><strong>${esc(data.last_read_at || "—")}</strong></div>
    <div><span>Melding</span><strong>${esc(data.health_message || "—")}</strong></div>
  `;
  const body = $("#diagBody");
  let html = "";
  if (Array.isArray(data.points) && data.points.length) {
    html += `<table class="diag-table"><thead><tr><th>Key</th><th>Adres</th><th>Rauw</th><th>Waarde</th><th>Eenheid</th></tr></thead><tbody>`;
    html += data.points.map((point) => `<tr><td><strong>${esc(point.key)}</strong></td><td>${esc(point.address)}</td><td>${esc(JSON.stringify(point.raw))}</td><td>${esc(num(point.value, 3))}</td><td>${esc(point.unit || "")}</td></tr>`).join("");
    html += `</tbody></table>`;
  }
  if (data.raw && typeof data.raw === "object" && Object.keys(data.raw).length) {
    html += `<h4>Ruwe payload</h4><pre class="diag-json">${esc(JSON.stringify(data.raw, null, 2))}</pre>`;
  }
  if (data.decoded && typeof data.decoded === "object") {
    html += `<h4>Gedecodeerd</h4><pre class="diag-json">${esc(JSON.stringify(data.decoded, null, 2))}</pre>`;
  }
  html += `<details><summary>Volledige diagnostiek</summary><pre class="diag-json">${esc(JSON.stringify(data, null, 2))}</pre></details>`;
  body.innerHTML = html;
  const auto = $("#diagAuto");
  if (auto) {
    auto.checked = state.diagnosticsAuto;
    auto.addEventListener("change", () => {
      state.diagnosticsAuto = auto.checked;
      startDiagnosticsTimer();
    });
  }
}

function startDiagnosticsTimer() {
  if (diagnosticsTimer) clearInterval(diagnosticsTimer);
  diagnosticsTimer = null;
  state.diagnosticsAuto = false;
  if (state.diagnosticsAuto && state.diagnosticsAdapter) {
    diagnosticsTimer = setInterval(refreshDiagnostics, 3000);
  }
}

async function refreshDiagnostics() {
  if (!state.diagnosticsAdapter) return;
  try {
    const data = await api(`diagnostics/${encodeURIComponent(state.diagnosticsAdapter)}`);
    if (state.diagnosticsAdapter) renderDiagnostics(data);
  } catch (error) { toast(error.message, "err", 5000); }
}

async function openDiagnostics(adapterId) {
  state.diagnosticsAdapter = adapterId;
  $("#diagnosticsModal").classList.remove("hidden");
  $("#diagTitle").textContent = adapterId;
  $("#diagBody").innerHTML = `<p class="muted">Laden…</p>`;
  $("#diagDeyeStatus").textContent = "";
  $("#diagDeyeResult").classList.add("hidden");
  $("#diagDeyeResult").textContent = "";
  bindDeyeActions();
  await refreshDiagnostics();
  startDiagnosticsTimer();
}

function bindDeyeActions() {
  const actions = {
    diagDeyeHold: "hold",
    diagDeyeCharge: "charge",
    diagDeyeHighCharge: "charge_high",
    diagDeyeDischarge: "discharge",
    diagDeyeWatchdog: "watchdog",
    diagDeyeRampCharge: "ramp_charge",
    diagDeyeRampDischarge: "ramp_discharge",
  };
  Object.entries(actions).forEach(([id, action]) => {
    const button = $(`#${id}`);
    if (button) button.onclick = () => runDeyeAction(action);
  });
}

async function runDeyeAction(action) {
  const adapterId = state.diagnosticsAdapter;
  if (!adapterId) return;
  const labels = {
    allow_remote: "Allow_Remote aanzetten op register 228? Dit is een persistente instelling.",
    hold: "Hold-test starten? De batterij wordt op 0 W gehouden.",
    charge: "Laadtest starten met het ingevulde vermogen? Zet batterijbesturing eerst uit.",
    charge_high: "Test 12 kW laden starten? De omvormer laadt met maximaal toegestaan vermogen; de veiligheidslaag blijft actief.",
    discharge: "Ontlaadtest starten met het ingevulde vermogen? Zet batterijbesturing eerst uit.",
    watchdog: "Watchdogtest starten? De test activeert Remote Mode, stopt de heartbeat en wacht tot de omvormer terugvalt. Duurt ongeveer 30 seconden.",
    ramp_charge: "Traptest laden starten? Drie oplopende laadstappen met hold ertussen.",
    ramp_discharge: "Traptest ontladen starten? Drie oplopende ontlaadstappen met hold ertussen.",
  };
  const busy = {
    allow_remote: "Allow_Remote instellen…",
    hold: "Hold-test bezig…",
    charge: "Laadtest bezig…",
    charge_high: "12 kW-test bezig (30 s)…",
    discharge: "Ontlaadtest bezig…",
    watchdog: "Watchdogtest bezig… (±30 s)",
    ramp_charge: "Traptest laden bezig…",
    ramp_discharge: "Traptest ontladen bezig…",
  };
  if (!confirm(labels[action] || "Deye-test starten?")) return;
  const buttons = [
    "diagDeyeHold", "diagDeyeCharge", "diagDeyeHighCharge", "diagDeyeDischarge",
    "diagDeyeWatchdog", "diagDeyeRampCharge", "diagDeyeRampDischarge",
  ].map((id) => $(`#${id}`)).filter(Boolean);
  const status = $("#diagDeyeStatus");
  const resultBox = $("#diagDeyeResult");
  buttons.forEach((button) => { button.disabled = true; });
  if (status) status.textContent = busy[action] || "Test bezig…";
  if (resultBox) resultBox.classList.add("hidden");
  try {
    const power = Number($("#diagDeyePower")?.value || 600);
    const duration = Number($("#diagDeyeDuration")?.value || 20);
    const highDuration = Number($("#diagDeyeHighDuration")?.value || 30);
    const settle = Number($("#diagDeyeSettle")?.value ?? 10);
    const result = await api(`diagnostics/${encodeURIComponent(adapterId)}/deye-test`, {
      method: "POST",
      body: {
        action,
        power_w: action === "watchdog" ? 0 : action === "charge_high" ? 12000 : power,
        duration_s: action === "watchdog" ? 15 : action === "charge_high" ? highDuration : duration,
        settle_s: action === "watchdog" ? 0 : action === "charge_high" ? 5 : settle,
        confirm: true,
      },
    });
    if (resultBox) {
      resultBox.classList.remove("hidden");
      resultBox.textContent = JSON.stringify(result, null, 2);
    }
    if (status) status.textContent = result.ok ? "Gelukt." : (result.message || "Niet gelukt.");
    await refreshDiagnostics();
  } catch (error) {
    if (status) status.textContent = error.message;
    if (resultBox) {
      resultBox.classList.remove("hidden");
      resultBox.textContent = error.message;
    }
  } finally {
    buttons.forEach((button) => { button.disabled = false; });
  }
}

function closeDiagnostics() {
  state.diagnosticsAdapter = "";
  $("#diagnosticsModal").classList.add("hidden");
  if (diagnosticsTimer) clearInterval(diagnosticsTimer);
  diagnosticsTimer = null;
  state.diagnosticsAuto = false;
}

async function deleteAdapter(adapterId) {
  if (!confirm(`Adapter ${adapterId} en bijbehorende apparaten verwijderen?`)) return;
  try {
    const result = await api(`adapters/${encodeURIComponent(adapterId)}`, { method: "DELETE" });
    toast(`Adapter ${adapterId} verwijderd.${result.restart_required ? " Herstart de App." : " De koppeling is direct gestopt."}`, "ok", 6000);
    if (result.restart_required) {
      state.alertDismissed = false;
      $("#alertText").textContent = "Adapter verwijderd. Herstart de App om de wijziging door te voeren.";
      $("#alertBanner").classList.remove("hidden");
    }
    await loadConfig();
    renderSettings();
  } catch (error) { toast(error.message, "err", 6000); }
}

async function deleteAsset(assetId) {
  if (!confirm(`Apparaat ${assetId} verwijderen?`)) return;
  try {
    const result = await api(`assets/${encodeURIComponent(assetId)}`, { method: "DELETE" });
    toast(`Apparaat ${assetId} verwijderd.${result.restart_required ? " Herstart de App." : " De koppeling is direct bijgewerkt."}`, "ok", 6000);
    if (result.restart_required) {
      state.alertDismissed = false;
      $("#alertText").textContent = "Apparaat verwijderd. Herstart de App om de wijziging door te voeren.";
      $("#alertBanner").classList.remove("hidden");
    }
    await loadConfig();
    renderSettings();
  } catch (error) { toast(error.message, "err", 6000); }
}

function assetMappingHtml() {
  if (!state.config?.assets?.length) return "";
  const adapters = state.config.adapters || [];
  return `<div class="adapter-card">
    <div class="adapter-card-head">
      <div><strong>Apparaattoewijzing</strong><br><span>welke adapter beheert welk apparaat</span></div>
    </div>
    <div class="table-wrap"><table class="data-table compact">
      <thead><tr><th>Apparaat</th><th>Type</th><th>Adapter</th><th>Actief</th><th>Actie</th></tr></thead>
      <tbody>${state.config.assets.map((asset) => `<tr>
        <td>${esc(asset.name)} <span class="muted">(${esc(asset.id)})</span></td>
        <td>${esc(asset.kind)}</td>
        <td><select data-asset-adapter="${esc(asset.id)}">${adapters.map((adapter) => `<option value="${esc(adapter.id)}" ${asset.adapter === adapter.id ? "selected" : ""}>${esc(adapter.id)} — ${esc(adapter.type)}${adapter.enabled ? "" : " (uit)"}</option>`).join("")}</select></td>
        <td><input type="checkbox" data-asset-enabled="${esc(asset.id)}" ${asset.enabled ? "checked" : ""}></td>
        <td><button class="danger-btn" type="button" data-delete-asset="${esc(asset.id)}">Verwijderen</button></td>
      </tr>`).join("")}</tbody>
    </table></div>
    <p class="form-note">Zet de simulator uit zodra een echte meter, laadpaal of omvormer is gekoppeld. Elk apparaat hoort precies één adapter te hebben.</p>
  </div>`;
}
function collectConfig() {
  const config = JSON.parse(JSON.stringify(state.config));
  if (config.ere) delete config.ere.api_token_set;
  const seenPaths = new Set();
  $$("#configForm [data-config]").forEach((input) => {
    if (seenPaths.has(input.dataset.config)) {
      console.warn(`Dubbel configuratieveld genegeerd: ${input.dataset.config}`);
      return;
    }
    seenPaths.add(input.dataset.config);
    let value = input.type === "checkbox" ? input.checked : input.value;
    if (input.type === "number") value = value === "" ? null : Number(value);
    if (input.dataset.config === "tariffs.tax_year") value = value === "" ? null : Number(value);
    if (input.dataset.config === "grid.phases" || input.dataset.config === "ev.phases") value = Number(value);
    setPath(config, input.dataset.config, value);
  });
  (config.adapters || []).forEach((adapter) => {
    const enabled = $(`#adapterForms [data-adapter="${CSS.escape(adapter.id)}"][data-adapter-enabled]`);
    if (enabled) adapter.enabled = enabled.checked;
    $$(`#adapterForms [data-adapter="${CSS.escape(adapter.id)}"][data-option]`).forEach((input) => {
      let value = input.value;
      if (input.dataset.option === "entities") {
        try { value = JSON.parse(input.value); } catch { value = adapter.options?.entities || {}; }
      } else if (input.type === "number") value = value === "" ? null : Number(value);
      else if (["port", "baudrate", "default_profile_a", "max_current_a", "phases", "unit_id", "max_charge_w", "max_power_w", "poll_interval_s", "stale_after_s"].includes(input.dataset.option)) value = Number(value);
      if (!adapter.options) adapter.options = {};
      adapter.options[input.dataset.option] = value;
    });
  });
  (config.assets || []).forEach((asset) => {
    const adapterSelect = $(`#adapterForms [data-asset-adapter="${CSS.escape(asset.id)}"]`);
    if (adapterSelect) asset.adapter = adapterSelect.value;
    const enabled = $(`#adapterForms [data-asset-enabled="${CSS.escape(asset.id)}"]`);
    if (enabled) asset.enabled = enabled.checked;
  });
  return config;
}
async function saveConfig(event, options = {}) {
  if (event) event.preventDefault();
  const button = $("#saveConfigBtn");
  const wizardButton = $("#setupSave");
  if (button) button.disabled = true;
  if (wizardButton) wizardButton.disabled = true;
  $("#configSaveState").textContent = "Bezig met opslaan…";
  try {
    const config = collectConfig();
    const complete = Boolean(options.completeSetup || (!state.config.setup_completed && state.wizardStep === "review"));
    if (!state.config.setup_completed && !complete) {
      toast("Rond eerst de prijsbron-setup af in de wizard.", "err", 5000);
      return false;
    }
    if (complete) config.setup_completed = true;
    const result = await api("config", { method: "PUT", body: config });
    state.config = result.config;
    state.ereEditing = false;
    state.compensationEditing = false;
    state.setupCompleted = Boolean(result.config.setup_completed);
    state.wizardEditing = false;
    state.restartRequired = result.restart_required;
    state.wizardSource = result.config.tariffs?.price_source || "epexprijzen";
    state.wizardProvider = result.config.tariffs?.epexprijzen_provider || "energyzero";
    state.wizardInterval = result.config.tariffs?.contract_type === "dynamic_hour" ? "60m" : "15m";
    $("#configSaveState").textContent = result.restart_required ? "Opgeslagen. Herstart de app om adapterwijzigingen te laden." : "Opgeslagen.";
    toast(complete ? "Setup voltooid. De eerste planning wordt gemaakt." : "Configuratie opgeslagen.", "ok");
    if (result.restart_required) {
      state.alertDismissed = false;
      $("#alertText").textContent = "Adapterconfiguratie is gewijzigd. Herstart de app (Docker of Home Assistant App) om de nieuwe koppelingen te activeren.";
      $("#alertBanner").classList.remove("hidden");
    }
    renderSettings();
    if (complete) {
      setTimeout(async () => {
        try { await api("plan/run", { method: "POST" }); await refreshAll(); } catch (error) { console.warn(error); }
      }, 900);
    }
    return true;
  } catch (error) {
    $("#configSaveState").textContent = "Opslaan mislukt.";
    toast(error.message, "err", 6000);
    return false;
  } finally {
    if (button) button.disabled = false;
    if (wizardButton) wizardButton.disabled = false;
  }
}
function deviceSteps() {
  const steps = state.setup.skipModel
    ? ["category", "brand", "connection", "review"]
    : ["category", "brand", "model", "connection", "review"];
  return state.setup.categoryLocked ? steps.filter((step) => step !== "category") : steps;
}

async function loadDeviceSetup() {
  try {
    const data = await api("setup/categories");
    state.setup.categories = data.categories || [];
    if (!state.setup.categoryLocked && !state.setup.category && state.setup.categories.length) {
      state.setup.category = state.setup.categories[0].id;
    }
    if (state.setup.categoryLocked && state.setup.step === "category") {
      state.setup.step = "brand";
    }
    state.setup.error = "";
    renderDeviceWizard();
  } catch (error) {
    console.warn("Device setup:", error);
    state.setup.error = error.message;
    renderDeviceWizard();
  }
}

function deviceStepIndex() {
  return deviceSteps().indexOf(state.setup.step);
}

function renderDeviceWizard() {
  const setup = state.setup;
  if (!setup) return;
  const badge = $("#deviceWizardBadge");
  if (badge) badge.textContent = setup.editingAdapterId ? "Bewerken" : `Stap ${Math.max(1, deviceStepIndex() + 1)}`;
  const saveButton = $("#deviceSaveBtn");
  if (saveButton) saveButton.textContent = setup.editingAdapterId ? "Wijzigingen opslaan" : "Apparaat toevoegen";
  if (setup.categoryLocked && setup.step === "category") setup.step = "brand";
  $$("#deviceWizard [data-device-panel]").forEach((panel) => panel.classList.toggle("active", panel.dataset.devicePanel === setup.step));
  $$("#deviceWizard [data-device-indicator]").forEach((item) => {
    const steps = deviceSteps();
    const index = steps.indexOf(item.dataset.deviceIndicator);
    const current = deviceStepIndex();
    item.classList.toggle("hidden", index < 0);
    if (index >= 0) {
      const number = item.querySelector("span");
      if (number) number.textContent = String(index + 1);
    }
    item.classList.toggle("active", index === current);
    item.classList.toggle("complete", index >= 0 && index < current);
  });

  const categories = $("#deviceCategories");
  if (categories) {
    categories.innerHTML = setup.categories.length
      ? setup.categories.map((category) => `<button class="device-type-card ${category.id === setup.category ? "active" : ""}" type="button" data-device-category="${esc(category.id)}"><strong>${esc(category.label)}</strong><span>${category.plugins} plugin(s)</span></button>`).join("")
      : `<p class="muted">${setup.error ? `Kon apparaattypen niet laden: ${esc(setup.error)}` : "Geen apparaattypen beschikbaar."}</p>`;
  }

  const brands = $("#deviceBrands");
  if (brands) {
    brands.innerHTML = setup.plugins.length
      ? setup.plugins.map((plugin) => `<button class="device-type-card ${setup.plugin?.id === plugin.id ? "active" : ""}" type="button" data-device-plugin="${esc(plugin.id)}"><strong>${esc(plugin.name)}</strong><span>${esc(plugin.vendor || "")}${plugin.discovery ? " · discovery" : ""}</span></button>`).join("")
      : `<p class="muted">Geen merken voor dit type.</p>`;
  }

  const model = $("#deviceModel");
  if (model) {
    const models = setup.plugin?.models || [];
    model.innerHTML = models.map((item) => `<option value="${esc(item.id)}" ${item.id === setup.model ? "selected" : ""}>${esc(item.name || item.label || item.model || item.id)}${item.verified === false ? " (experimenteel)" : ""}</option>`).join("");
    if (!setup.model && models.length) setup.model = models[0].id;
  }
  const modelNote = $("#deviceModelNote");
  const selected = (setup.plugin?.models || []).find((item) => item.id === setup.model);
  if (modelNote) modelNote.textContent = selected
    ? `${selected.description || ""}${selected.read_only ? " · alleen lezen" : ""}`
    : "";

  renderDeviceConnection();
  renderDeviceReview();
}

function renderDeviceConnection() {
  const setup = state.setup;
  const container = $("#deviceConnectionFields");
  if (!container || !setup.plugin) return;
  const plugin = setup.plugin;
  if (plugin.setup?.mode === "discover") {
    renderAccountConnection(plugin);
    return;
  }
  const transports = plugin.transports || [];
  if (!setup.transport && transports.length) setup.transport = transports[0].id;
  const isHomeWizard = plugin.id === "homewizard_p1";
  const isRaedian = plugin.id === "raedian";
  const isAlfen = plugin.id === "alfen";
  const isDeye = plugin.id === "deye";
  const isMarstek = plugin.id === "marstek";
  const isMarstekRtu = isMarstek && setup.transport === "modbus_rtu";
  const isSolarman = isDeye && setup.transport === "solarman_v5";
  const isSerial = (isRaedian && setup.transport === "rs485") || isMarstekRtu;
  const transportOptions = transports.map((item) => `<option value="${esc(item.id)}" ${item.id === setup.transport ? "selected" : ""}>${esc(item.label || item.id)}</option>`).join("");
  const port = setup.values.port || (transports.find((item) => item.id === setup.transport)?.default_port ?? 502);
  container.innerHTML = `
    ${!isSerial ? `<label><span>IP-adres / host</span><input type="text" id="deviceHost" value="${esc(setup.values.host || "")}" placeholder="192.168.1.50"></label>` : ""}
    ${transports.length ? `<label><span>Verbinding</span><select id="deviceTransport">${transportOptions}</select></label>` : ""}
    ${!isSerial ? `<label><span>Poort</span><input type="number" id="devicePort" value="${esc(port)}"></label>` : ""}
    ${isSerial ? `<label><span>Seriële poort</span><input type="text" id="deviceSerialPort" value="${esc(setup.values.device || "/dev/ttyUSB0")}" placeholder="/dev/ttyUSB0"></label><label><span>Baudrate</span><input type="number" id="deviceBaudrate" value="${esc(setup.values.baudrate || 9600)}"></label>` : ""}
    ${(isRaedian || isAlfen || isDeye || isMarstek) ? `<label><span>Unit ID</span><input type="number" id="deviceUnit" value="${esc(setup.values.unit_id || 1)}"></label>` : ""}
    ${isRaedian ? `<label class="check-line"><input type="checkbox" id="deviceRaedianMid" ${setup.values.mid_meter !== false ? "checked" : ""}><span>MID-gecertificeerde meter (0x801E)</span></label>` : ""}
    ${isHomeWizard ? `<label><span>API-versie</span><select id="deviceApiVersion"><option value="1" ${setup.values.api_version === "1" ? "selected" : ""}>v1 · lokaal, geen token</option><option value="2" ${setup.values.api_version !== "1" ? "selected" : ""}>v2 · HTTPS + token</option></select></label>
    <label><span>API-token (v2)</span><input type="password" id="deviceToken" value="${esc(setup.values.token || "")}"></label>` : ""}
    ${(isDeye || isMarstek) ? `
      ${isSolarman ? `<label><span>Solarman loggerserie</span><input type="number" id="deviceLoggerSerial" value="${esc(setup.values.logger_serial || 0)}" placeholder="Staat op de dongle"></label>` : ""}
      <div class="device-deye-specs">
        <label><span>Batterijcapaciteit (kWh)</span><input type="number" step="0.1" id="deviceBatteryKwh" value="${esc(setup.values.battery_capacity_kwh ?? "")}" placeholder="Bijv. 5.12"></label>
        <label><span>Max. laadvermogen (W)</span><input type="number" step="100" id="deviceBatteryChargeW" value="${esc(setup.values.battery_max_charge_w ?? "")}" placeholder="Bijv. 2500"></label>
        <label><span>Max. ontlaadvermogen (W)</span><input type="number" step="100" id="deviceBatteryDischargeW" value="${esc(setup.values.battery_max_discharge_w ?? "")}" placeholder="Bijv. 2500"></label>
        <label><span>Min. SOC (%)</span><input type="number" step="1" id="deviceBatteryMinSoc" value="${esc(setup.values.battery_min_soc_pct ?? "")}" placeholder="Bijv. 10"></label>
        <label><span>Max. SOC (%)</span><input type="number" step="1" id="deviceBatteryMaxSoc" value="${esc(setup.values.battery_max_soc_pct ?? "")}" placeholder="Bijv. 100"></label>
        <label><span>Reserve-SOC (%)</span><input type="number" step="1" id="deviceBatteryReserveSoc" value="${esc(setup.values.battery_reserve_soc_pct ?? "")}" placeholder="Bijv. 10"></label>
        <label><span>Fase (1/2/3)</span><select id="devicePhase">
          <option value="0" ${!setup.values.phase ? "selected" : ""}>Onbekend / symmetrisch</option>
          <option value="1" ${Number(setup.values.phase) === 1 ? "selected" : ""}>L1</option>
          <option value="2" ${Number(setup.values.phase) === 2 ? "selected" : ""}>L2</option>
          <option value="3" ${Number(setup.values.phase) === 3 ? "selected" : ""}>L3</option>
        </select></label>
      </div>
      ${isDeye ? `
      <label class="check-line"><input type="checkbox" id="deviceDeyeCt" ${setup.values.ct_as_grid_meter ? "checked" : ""}><span>Deye-CT als netmeter (alleen als de CT op de hoofdvoeding zit)</span></label>
      <label class="check-line"><input type="checkbox" id="deviceDeyeControl" ${setup.values.control_enabled ? "checked" : ""}><span>Batterijbesturing via Remote Mode (standaard uit)</span></label>
      <p class="muted small">Verwijder de WiFi-dongle wanneer je de bekabelde Modbus TCP-route gebruikt. Bij Solarman V5 is de dongle de transportlaag; zet dan de cloud uit.</p>
      ` : ""}
      ${isMarstek ? `
      <label><span>Netaansluiting regelen</span><select id="deviceGridControl">
        <option value="hems" ${setup.values.grid_control !== "marstek_ct" && setup.values.grid_control !== "hybrid" ? "selected" : ""}>HEMS-P1 (aanbevolen)</option>
        <option value="marstek_ct" ${setup.values.grid_control === "marstek_ct" ? "selected" : ""}>Marstek-CT (alleen lezen/terugval)</option>
        <option value="hybrid" ${setup.values.grid_control === "hybrid" ? "selected" : ""}>Hybride (experimenteel)</option>
      </select></label>
      <label><span>Terugval bij wegvallen HEMS</span><select id="deviceOnControlLoss">
        <option value="idle" ${setup.values.on_control_loss !== "auto_ct" && setup.values.on_control_loss !== "last_setpoint" ? "selected" : ""}>0 W / passief (veilig)</option>
        <option value="auto_ct" ${setup.values.on_control_loss === "auto_ct" ? "selected" : ""}>Auto / Marstek-CT</option>
        <option value="last_setpoint" ${setup.values.on_control_loss === "last_setpoint" ? "selected" : ""}>Laatste setpoint (Modbus)</option>
      </select></label>
      <label class="check-line"><input type="checkbox" id="deviceMarstekControl" ${setup.values.control_enabled ? "checked" : ""}><span>Batterijbesturing via HEMS (aanbevolen)</span></label>
      <p class="muted small">De HEMS-P1-lus is leidend; de interne Marstek-CT is optioneel. Eén adapter per fysieke unit; voeg elke unit apart toe.</p>
      ` : ""}
    ` : ""}
  `;
  $("#deviceTransport")?.addEventListener("change", () => {
    setup.transport = $("#deviceTransport").value;
    const selectedTransport = transports.find((item) => item.id === setup.transport);
    setup.values.port = selectedTransport?.default_port ?? setup.values.port;
    renderDeviceConnection();
  });
  $("#deviceApiVersion")?.addEventListener("change", () => {
    setup.values.api_version = $("#deviceApiVersion").value;
    setup.values.port = setup.values.api_version === "1" ? 80 : 443;
    renderDeviceConnection();
  });
  $("#deviceRaedianMid")?.addEventListener("change", (event) => {
    setup.values.mid_meter = Boolean(event.target.checked);
  });
}

function pluginSetupOptions(setup, values, includeSecrets = false) {
  const options = {};
  (setup.plugin?.setup?.fields || []).forEach((field) => {
    if (field.secret && !includeSecrets) return;
    if (values[field.key] !== undefined && values[field.key] !== null) options[field.key] = values[field.key];
  });
  if (setup.plugin?.id === "raedian") {
    options.mid_meter = values.mid_meter !== false;
  }
  if (values.device_id) options.device_id = values.device_id;
  if (values.discovered) Object.assign(options, values.discovered);
  return { ...options, ...deyeSetupOptions(setup, values), ...marstekSetupOptions(setup, values) };
}

function renderPreviewResult(result) {
  const setup = state.setup;
  const box = $("#devicePreview");
  if (!box) return;
  const valuesHtml = Object.entries(result.values || {}).map(([key, value]) =>
    `<div><strong>${esc(num(value, 2))}</strong><span>${esc(key)}</span></div>`
  ).join("");
  const note = result.message ? `<p class="muted small">${esc(result.message)}</p>` : "";
  box.innerHTML = `<strong>Verbinding OK · ${esc(result.model || setup.model)}</strong>${note}<div class="preview-values">${valuesHtml}</div>`;
}

function renderAccountConnection(plugin) {
  const setup = state.setup;
  const container = $("#deviceConnectionFields");
  if (!container) return;
  const fields = plugin.setup?.fields || [];
  const inputs = fields.map((field) => {
    const key = esc(field.key);
    const value = field.secret ? "" : (setup.values[field.key] ?? field.default ?? "");
    const type = field.type === "password" ? "password" : field.type === "number" ? "number" : "text";
    const placeholder = field.secret && setup.values.logged_in
      ? "laat leeg om het bestaande token te houden"
      : (field.placeholder || "");
    const minimum = type === "number" && field.minimum !== undefined ? `min="${esc(field.minimum)}"` : "";
    return `<label><span>${esc(field.label)}${field.required ? " *" : ""}</span><input type="${type}" id="deviceField-${key}" value="${esc(value)}" placeholder="${esc(placeholder)}" ${minimum} autocomplete="off"></label>
      ${field.help ? `<p class="muted small wide">${esc(field.help)}</p>` : ""}`;
  }).join("");

  const devices = setup.devices || [];
  const deviceList = devices.length
    ? `<div class="wide pump-list"><span class="field-label">${esc(plugin.setup?.selection?.label || "Kies de integratie")}</span>${devices.map((device) => `
        <label class="check-line pump-option">
          <input type="radio" name="deviceSetupTarget" value="${esc(device.id)}" ${setup.values.device_id === device.id ? "checked" : ""}>
          <span><strong>${esc(device.name || device.platform)}</strong> · ${esc(device.manufacturer || device.platform)} ${esc(device.model || "")} · ${esc(device.entity_count)} entiteiten</span>
        </label>`).join("")}</div>`
    : "";

  const mapped = setup.preview?.mapped
    ? `<p class="muted small wide">${esc(setup.preview.message || "")}${setup.preview.unmapped?.length ? ` · niet gebruikt: ${esc(setup.preview.unmapped.slice(0, 6).join(", "))}` : ""}</p>`
    : "";

  container.innerHTML = `
    ${inputs}
    <div class="wide account-action">
      <button class="secondary-btn" type="button" id="deviceDiscoverBtn">${esc(plugin.setup?.action?.label || "Integraties ophalen")}</button>
      <span class="muted small" id="deviceLoginState">${setup.values.device_id ? "Kies indien nodig een andere integratie." : "Nog niet opgehaald."}</span>
    </div>
    ${deviceList}
    ${mapped}
    <p class="muted small wide">Weheat wordt via de officiële Home Assistant-integratie gelezen. De app zoekt de entiteiten zelf op; je hoeft geen entity-ID's te typen.</p>
  `;
  $("#deviceDiscoverBtn")?.addEventListener("click", runSetupDiscovery);
  $$('input[name="deviceSetupTarget"]').forEach((input) => input.addEventListener("change", () => {
    setup.values.device_id = input.value;
    setup.values.discovered = null;
    setup.preview = null;
    runSetupDiscovery();
  }));
}

async function runSetupDiscovery() {
  const setup = state.setup;
  const values = collectDeviceConnection();
  const box = $("#devicePreview");
  if (!values.url) {
    toast("Vul de Home Assistant-URL in.", "err");
    return;
  }
  if (!values.token && !setup.values.logged_in) {
    toast("Vul een langlevend toegangstoken in.", "err");
    return;
  }
  const button = $("#deviceDiscoverBtn");
  if (button) button.disabled = true;
  if (box) box.innerHTML = `<p class="muted">Home Assistant uitlezen…</p>`;
  try {
    const result = await api("setup/preview", {
      method: "POST",
      body: { plugin_id: setup.plugin.id, options: pluginSetupOptions(setup, values) },
    });
    if (!result.ok) {
      if (box) box.innerHTML = `<p class="muted">${esc(result.message || "Uitlezen mislukt.")}</p>`;
      toast(result.message || "Uitlezen mislukt.", "err", 9000);
      return;
    }
    if (result.devices) {
      setup.devices = result.devices;
      setup.preview = null;
      setup.values.discovered = null;
      renderDeviceConnection();
      if (box) box.innerHTML = `<p class="muted">${esc(result.message || "Kies een integratie.")}</p>`;
      return;
    }
    setup.preview = result;
    setup.values.device_id = result.device_id || setup.values.device_id;
    setup.values.logged_in = true;
    if (result.options) setup.values.discovered = result.options;
    const tokenField = $("#deviceField-token");
    if (tokenField) tokenField.value = "";
    renderDeviceConnection();
    renderDeviceReview();
    renderPreviewResult(result);
    toast(result.message || "Integratie herkend.", "ok", 7000);
  } catch (error) {
    if (box) box.innerHTML = `<p class="muted">${esc(error.message)}</p>`;
  } finally {
    if (button) button.disabled = false;
  }
}

function optionalDeviceNumber(selector) {
  const raw = $(selector)?.value;
  if (raw === undefined || raw === "") return null;
  const value = Number(raw);
  return Number.isFinite(value) ? value : null;
}

function collectDeviceConnection() {
  const setup = state.setup;
  setup.values = {
    ...setup.values,
    host: $("#deviceHost")?.value?.trim() || "",
    port: Number($("#devicePort")?.value || 0),
    transport: $("#deviceTransport")?.value || setup.transport || "",
    unit_id: Number($("#deviceUnit")?.value || 1),
    device: $("#deviceSerialPort")?.value?.trim() || setup.values.device || "",
    baudrate: Number($("#deviceBaudrate")?.value || setup.values.baudrate || 9600),
    parity: setup.values.parity || "N",
    stopbits: setup.values.stopbits || 1,
    api_version: $("#deviceApiVersion")?.value || setup.values.api_version || "2",
    token: $("#deviceToken")?.value?.trim() || "",
    enabled: setup.values.enabled !== false,
  };
  if (setup.plugin?.id === "deye") {
    setup.values.logger_serial = Number($("#deviceLoggerSerial")?.value || 0);
    setup.values.ct_as_grid_meter = Boolean($("#deviceDeyeCt")?.checked);
    setup.values.control_enabled = Boolean($("#deviceDeyeControl")?.checked);
    setup.values.battery_capacity_kwh = optionalDeviceNumber("#deviceBatteryKwh");
    setup.values.battery_max_charge_w = optionalDeviceNumber("#deviceBatteryChargeW");
    setup.values.battery_max_discharge_w = optionalDeviceNumber("#deviceBatteryDischargeW");
    setup.values.battery_min_soc_pct = optionalDeviceNumber("#deviceBatteryMinSoc");
    setup.values.battery_max_soc_pct = optionalDeviceNumber("#deviceBatteryMaxSoc");
    setup.values.battery_reserve_soc_pct = optionalDeviceNumber("#deviceBatteryReserveSoc");
    setup.values.phase = Number($("#devicePhase")?.value || 0);
  }
  if (setup.plugin?.id === "marstek") {
    setup.values.phase = Number($("#devicePhase")?.value || 0);
    setup.values.control_enabled = Boolean($("#deviceMarstekControl")?.checked);
    setup.values.grid_control = $("#deviceGridControl")?.value || "hems";
    setup.values.on_control_loss = $("#deviceOnControlLoss")?.value || "idle";
    setup.values.battery_capacity_kwh = optionalDeviceNumber("#deviceBatteryKwh");
    setup.values.battery_max_charge_w = optionalDeviceNumber("#deviceBatteryChargeW");
    setup.values.battery_max_discharge_w = optionalDeviceNumber("#deviceBatteryDischargeW");
    setup.values.battery_min_soc_pct = optionalDeviceNumber("#deviceBatteryMinSoc");
    setup.values.battery_max_soc_pct = optionalDeviceNumber("#deviceBatteryMaxSoc");
    setup.values.battery_reserve_soc_pct = optionalDeviceNumber("#deviceBatteryReserveSoc");
  }
  (setup.plugin?.setup?.fields || []).forEach((field) => {
    const input = $(`#deviceField-${field.key}`);
    if (!input) return;
    const raw = input.value;
    setup.values[field.key] = field.type === "number"
      ? (raw === "" ? (field.default ?? null) : Number(raw))
      : raw.trim();
  });
  const checkedTarget = document.querySelector('input[name="deviceSetupTarget"]:checked');
  if (checkedTarget) setup.values.device_id = checkedTarget.value;
  return setup.values;
}

function deyeSetupOptions(setup, values) {
  if (setup.plugin?.id !== "deye") return {};
  return {
    profile: setup.model || "auto",
    logger_serial: Number(values.logger_serial || 0),
    ct_as_grid_meter: Boolean(values.ct_as_grid_meter),
    battery_capacity_kwh: values.battery_capacity_kwh,
    battery_max_charge_w: values.battery_max_charge_w,
    battery_max_discharge_w: values.battery_max_discharge_w,
    battery_min_soc_pct: values.battery_min_soc_pct,
    battery_max_soc_pct: values.battery_max_soc_pct,
    battery_reserve_soc_pct: values.battery_reserve_soc_pct,
    control_enabled: Boolean(values.control_enabled),
    watchdog_s: 120,
    interval_s: 5,
  };
}

function marstekSetupOptions(setup, values) {
  if (setup.plugin?.id !== "marstek") return {};
  return {
    model: setup.model || "auto",
    phase: Number(values.phase || 0),
    control_enabled: values.control_enabled !== false,
    grid_control: values.grid_control || "hems",
    on_control_loss: values.on_control_loss || "idle",
    battery_capacity_kwh: values.battery_capacity_kwh,
    battery_max_charge_w: values.battery_max_charge_w,
    battery_max_discharge_w: values.battery_max_discharge_w,
    battery_min_soc_pct: values.battery_min_soc_pct,
    battery_max_soc_pct: values.battery_max_soc_pct,
    battery_reserve_soc_pct: values.battery_reserve_soc_pct,
    generation: "auto",
    poll_interval_s: 15,
    request_gap_s: 2.5,
  };
}

function assetKindLabel(kind) {
  return ({
    grid_meter: "Slimme meter",
    pv_inverter: "PV-omvormer",
    battery: "Batterij",
    ev_charger: "EV-lader",
    heat_pump: "Warmtepomp",
    smart_plug: "Slim stopcontact",
    baseload: "Vaste last",
  })[kind] || kind || "Apparaat";
}

function renderDeviceReview() {
  const setup = state.setup;
  const container = $("#deviceReview");
  if (!container) return;
  const plugin = setup.plugin;
  const model = (plugin?.models || []).find((item) => item.id === setup.model);
  const categoryLabels = (setup.category || "")
    .split(",")
    .map((id) => setup.categories.find((item) => item.id === id.trim())?.label)
    .filter(Boolean);
  const categoryLabel = categoryLabels.join(" / ") || "—";
  const discover = plugin?.setup?.mode === "discover";
  const assets = setup.proposedAssets || [];
  const namedAssets = assets.map((asset) => ({
    ...asset,
    name: setup.assetNames?.[asset.id] ?? asset.name ?? "",
  }));
  const nameBlock = namedAssets.length
    ? `<div class="wide asset-name-box">
        <span class="field-label">Apparaatnamen</span>
        <div class="asset-name-grid">${namedAssets.map((asset) => `
          <label><span>${esc(assetKindLabel(asset.kind))}</span><input type="text" data-asset-name="${esc(asset.id)}" value="${esc(asset.name)}" placeholder="${esc(assetKindLabel(asset.kind))}"></label>`).join("")}
        </div>
        <p class="muted small">Deze naam verschijnt in het overzicht, het grootboek en de systeemstatus.</p>
      </div>`
    : "";
  container.innerHTML = `
    <div><span>Type</span><strong>${esc(categoryLabel)}</strong></div>
    <div><span>Merk</span><strong>${esc(plugin?.name || "—")}</strong></div>
    <div><span>Model</span><strong>${esc(plugin?.setup?.skip_model ? "automatisch (via HA)" : (model?.name || model?.label || model?.model || "—"))}</strong></div>
    <div><span>Verbinding</span><strong>${esc(discover ? "Home Assistant" : (setup.transport || "—"))}</strong></div>
    ${discover
      ? `<div><span>HA-URL</span><strong>${esc(setup.values.url || "—")}</strong></div>
         <div><span>Integratie</span><strong>${esc(setup.values.discovered?.device_name || setup.values.device_id || "—")}</strong></div>
         <div><span>Herkende velden</span><strong>${esc(setup.preview?.mapped ?? "—")}</strong></div>`
      : `<div><span>Host</span><strong>${esc(setup.values.host || "—")}</strong></div>`}
    <div><span>Modus</span><strong>${model?.read_only || discover ? "Alleen lezen" : "Standaard"}</strong></div>
    ${plugin?.id === "deye" ? `
      <div><span>Batterij</span><strong>${setup.values.battery_capacity_kwh ? `${esc(setup.values.battery_capacity_kwh)} kWh` : "—"}</strong></div>
      <div><span>Netmeter</span><strong>${setup.values.ct_as_grid_meter ? "Deye CT" : "P1"}</strong></div>
      <div><span>Besturing</span><strong>${setup.values.control_enabled ? "Remote Mode (beperkt)" : "Alleen lezen"}</strong></div>
    ` : ""}
    ${plugin?.id === "marstek" ? `
      <div><span>Batterij</span><strong>${setup.values.battery_capacity_kwh ? `${esc(setup.values.battery_capacity_kwh)} kWh` : "automatisch"}</strong></div>
      <div><span>Fase</span><strong>${setup.values.phase ? `L${esc(setup.values.phase)}` : "onbekend"}</strong></div>
      <div><span>Netregeling</span><strong>${setup.values.grid_control === "marstek_ct" ? "Marstek-CT" : setup.values.grid_control === "hybrid" ? "Hybride" : "HEMS-P1"}</strong></div>
      <div><span>Besturing</span><strong>${setup.values.control_enabled !== false ? "HEMS setpoints" : "Alleen lezen"}</strong></div>
    ` : ""}
    ${nameBlock}
  `;
  $$("[data-asset-name]", container).forEach((input) => input.addEventListener("input", () => {
    state.setup.assetNames = state.setup.assetNames || {};
    state.setup.assetNames[input.dataset.assetName] = input.value;
  }));
  if (setup.editingAdapterId) {
    container.insertAdjacentHTML("beforeend", `<label class="check-line"><input type="checkbox" id="deviceEnabled" ${setup.values.enabled !== false ? "checked" : ""}><span>Adapter actief</span></label>`);
    $("#deviceEnabled")?.addEventListener("change", () => { state.setup.values.enabled = $("#deviceEnabled").checked; });
  }
}

async function loadSetupAssets() {
  const setup = state.setup;
  if (!setup.plugin) return;
  if (setup.editingAdapterId) {
    const assets = (state.config?.assets || [])
      .filter((asset) => asset.adapter === setup.editingAdapterId)
      .map((asset) => ({ id: asset.id, name: asset.name, kind: asset.kind }));
    setup.proposedAssets = assets;
    const defaults = Object.fromEntries(assets.map((asset) => [asset.id, asset.name]));
    setup.assetNames = { ...defaults, ...(setup.assetNames || {}) };
    renderDeviceReview();
    return;
  }
  const values = collectDeviceConnection();
  try {
    const data = await api("setup/assets", {
      method: "POST",
      body: {
        plugin_id: setup.plugin.id,
        model: setup.model,
        host: values.host,
        port: values.port,
        options: pluginSetupOptions(setup, values),
      },
    });
    const assets = data.assets || [];
    setup.proposedAssets = assets;
    const defaults = Object.fromEntries(assets.map((asset) => [asset.id, asset.name]));
    setup.assetNames = { ...defaults, ...(setup.assetNames || {}) };
    renderDeviceReview();
  } catch (error) {
    console.warn("Apparaatnamen:", error);
  }
}

async function loadDeviceBrands() {
  try {
    const data = await api(`setup/plugins?category=${encodeURIComponent(state.setup.category)}`);
    state.setup.plugins = data.plugins || [];
    if (state.setup.plugins.length === 1) {
      await selectDevicePlugin(state.setup.plugins[0]);
    } else {
      state.setup.step = "brand";
      renderDeviceWizard();
    }
  } catch (error) { toast(error.message, "err", 6000); }
}

async function selectDevicePlugin(plugin) {
  state.setup.plugin = plugin;
  state.setup.models = plugin.models || [];
  state.setup.model = state.setup.models[0]?.id || "";
  state.setup.transport = plugin.transports?.[0]?.id || "";
  state.setup.pumps = [];
  state.setup.preview = null;
  state.setup.devices = [];
  state.setup.discovered = null;
  state.setup.skipModel = Boolean(plugin.setup?.skip_model);
  state.setup.assetNames = {};
  state.setup.proposedAssets = [];
  const setupDefaults = {};
  if (plugin.setup?.mode === "discover") {
    (plugin.setup.fields || []).forEach((field) => { setupDefaults[field.key] = field.default ?? ""; });
  }
  state.setup.values = {
    port: plugin.transports?.[0]?.default_port || 502,
    api_version: "1",
    ...setupDefaults,
    ...(plugin.id === "deye" ? {
      unit_id: 1,
      logger_serial: 0,
      ct_as_grid_meter: false,
      control_enabled: false,
      battery_capacity_kwh: "",
      battery_max_charge_w: "",
      battery_max_discharge_w: "",
      battery_min_soc_pct: "",
      battery_max_soc_pct: "",
      battery_reserve_soc_pct: "",
      phase: 0,
    } : {}),
    ...(plugin.id === "marstek" ? {
      unit_id: 1,
      baudrate: 115200,
      phase: 0,
      control_enabled: true,
      grid_control: "hems",
      on_control_loss: "idle",
      battery_capacity_kwh: "",
      battery_max_charge_w: "",
      battery_max_discharge_w: "",
      battery_min_soc_pct: "",
      battery_max_soc_pct: "",
      battery_reserve_soc_pct: "",
    } : {}),
  };
  state.setup.step = state.setup.skipModel ? "connection" : "model";
  renderDeviceWizard();
}

async function openDeviceEdit(adapterId) {
  const adapter = (state.config?.adapters || []).find((item) => item.id === adapterId);
  if (!adapter) return;
  try {
    const data = await api("setup/plugins");
    const plugin = (data.plugins || []).find((item) => item.id === adapter.type);
    if (!plugin) { toast("Geen plugin voor deze adapter.", "err"); return; }
    const options = adapter.options || {};
    const models = plugin.models || [];
    const model = adapter.type === "deye"
      ? (options.profile || "auto")
      : adapter.type === "marstek"
        ? (options.model || "auto")
        : (models[0]?.id || "");
    const transports = plugin.transports || [];
    const transport = adapter.type === "homewizard_p1"
      ? (options.api_version === "1" ? "v1" : "v2")
      : (options.transport || transports[0]?.id || "");
    const setupPlugin = plugin.setup?.mode === "discover";
    const defaultPort = setupPlugin
      ? 0
      : (adapter.type === "deye"
        ? (transport === "solarman_v5" ? 8899 : 502)
        : (adapter.type === "homewizard_p1" ? (options.api_version === "1" ? 80 : 443) : 502));
    const assets = (state.config.assets || []).filter((asset) => asset.adapter === adapterId);
    state.setup.editingAdapterId = adapterId;
    state.setup.plugin = plugin;
    state.setup.models = models;
    state.setup.model = model;
    state.setup.category = plugin.categories?.[0] || "hybrid_inverter";
    state.setup.categoryLocked = true;
    moveDeviceWizard(deviceSectionForType(adapter.type));
    state.setup.transport = transport;
    state.setup.pumps = [];
    state.setup.preview = null;
    state.setup.devices = [];
    state.setup.discovered = null;
    state.setup.skipModel = Boolean(plugin.setup?.skip_model);
    state.setup.values = {
      host: options.host || "",
      port: options.port || defaultPort,
      unit_id: options.unit_id || 1,
      device: options.device || "",
      baudrate: options.baudrate || 9600,
      mid_meter: options.mid_meter !== false,
      parity: options.parity || "N",
      stopbits: options.stopbits || 1,
      token: "",
      api_version: options.api_version || "2",
      enabled: adapter.enabled !== false,
      ...(setupPlugin ? {
        url: options.url || "",
        device_id: options.device_id || "",
        discovered: options.entities ? {
          device_id: options.device_id || "",
          integration: options.integration || "",
          device_name: options.device_name || "",
          manufacturer: options.manufacturer || "",
          model: options.model || "",
          entities: options.entities,
        } : null,
        logged_in: Boolean(options.url && options.entities),
      } : {}),
      ...(adapter.type === "deye" ? {
        logger_serial: options.logger_serial || 0,
        ct_as_grid_meter: Boolean(options.ct_as_grid_meter),
        control_enabled: Boolean(options.control_enabled),
        battery_capacity_kwh: options.battery_capacity_kwh ?? "",
        battery_max_charge_w: options.battery_max_charge_w ?? "",
        battery_max_discharge_w: options.battery_max_discharge_w ?? "",
        battery_min_soc_pct: options.battery_min_soc_pct ?? "",
        battery_max_soc_pct: options.battery_max_soc_pct ?? "",
        battery_reserve_soc_pct: options.battery_reserve_soc_pct ?? "",
        phase: options.phase ?? 0,
      } : {}),
      ...(adapter.type === "marstek" ? {
        baudrate: options.baudrate || 115200,
        phase: options.phase ?? 0,
        control_enabled: options.control_enabled !== false,
        grid_control: options.grid_control || "hems",
        on_control_loss: options.on_control_loss || "idle",
        battery_capacity_kwh: options.battery_capacity_kwh ?? "",
        battery_max_charge_w: options.battery_max_charge_w ?? "",
        battery_max_discharge_w: options.battery_max_discharge_w ?? "",
        battery_min_soc_pct: options.battery_min_soc_pct ?? "",
        battery_max_soc_pct: options.battery_max_soc_pct ?? "",
        battery_reserve_soc_pct: options.battery_reserve_soc_pct ?? "",
      } : {}),
    };
    state.setup.assetNames = Object.fromEntries(assets.map((asset) => [asset.id, asset.name]));
    state.setup.step = "connection";
    renderDeviceWizard();
    $("#deviceWizard")?.scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (error) { toast(error.message, "err", 6000); }
}

async function previewDevice() {
  const setup = state.setup;
  if (setup.plugin?.setup?.mode === "discover") {
    await runSetupDiscovery();
    return;
  }
  const values = collectDeviceConnection();
  const box = $("#devicePreview");
  box.innerHTML = `<p class="muted">Verbinden…</p>`;
  try {
    const result = await api("setup/preview", {
      method: "POST",
      body: {
        plugin_id: setup.plugin.id,
        model: setup.model,
        transport: values.transport,
        host: values.host,
        port: values.port,
        unit_id: values.unit_id,
        device: values.device,
        baudrate: values.baudrate,
        parity: values.parity,
        stopbits: values.stopbits,
        token: values.token,
        api_version: values.api_version,
        options: pluginSetupOptions(setup, values),
      },
    });
    if (!result.ok) {
      box.innerHTML = `<p class="muted">${esc(result.message || "Geen preview beschikbaar.")}</p>`;
      return;
    }
    renderPreviewResult(result);
  } catch (error) { box.innerHTML = `<p class="muted">${esc(error.message)}</p>`; }
}

async function saveDevice() {
  const setup = state.setup;
  const values = collectDeviceConnection();
  const discover = setup.plugin?.setup?.mode === "discover";
  if (discover) {
    if (!values.url) {
      toast("Vul de Home Assistant-URL in.", "err");
      return;
    }
    if (!values.device_id || !values.discovered?.entities) {
      toast("Haal de integraties op en kies een apparaat.", "err", 7000);
      return;
    }
  } else if (values.transport === "rs485" ? !values.device : !values.host) {
    toast(values.transport === "rs485" ? "Vul een seriële poort in." : "Vul een IP-adres of host in.", "err");
    return;
  }
  if (setup.plugin?.id === "deye") {
    if (values.transport === "solarman_v5" && !values.logger_serial) {
      toast("Vul het serienummer van de Solarman-logger in.", "err");
      return;
    }
    const batteryFields = [
      "battery_capacity_kwh",
      "battery_max_charge_w",
      "battery_max_discharge_w",
      "battery_min_soc_pct",
      "battery_max_soc_pct",
      "battery_reserve_soc_pct",
    ];
    if (batteryFields.some((key) => values[key] === null || values[key] === undefined)) {
      toast("Vul alle batterijspecificaties in.", "err", 7000);
      return;
    }
    if (values.battery_capacity_kwh <= 0 || values.battery_max_charge_w <= 0 || values.battery_max_discharge_w <= 0) {
      toast("Capaciteit en laad-/ontlaadvermogen moeten groter dan 0 zijn.", "err", 7000);
      return;
    }
    if (!(values.battery_min_soc_pct < values.battery_max_soc_pct)) {
      toast("Min. SOC moet lager zijn dan max. SOC.", "err", 7000);
      return;
    }
    if (values.battery_reserve_soc_pct < values.battery_min_soc_pct || values.battery_reserve_soc_pct > values.battery_max_soc_pct) {
      toast("Reserve-SOC moet tussen min. en max. SOC liggen.", "err", 7000);
      return;
    }
  }
  const button = $("#deviceSaveBtn");
  if (button) button.disabled = true;
  try {
    const editing = Boolean(setup.editingAdapterId);
    const endpoint = editing ? `setup/devices/${encodeURIComponent(setup.editingAdapterId)}` : "setup/complete";
    const result = await api(endpoint, {
      method: editing ? "PUT" : "POST",
      body: {
        plugin_id: setup.plugin.id,
        model: setup.model,
        transport: values.transport,
        host: values.host,
        port: values.port,
        unit_id: values.unit_id,
        device: values.device,
        baudrate: values.baudrate,
        parity: values.parity,
        stopbits: values.stopbits,
        token: values.token,
        api_version: values.api_version,
        enabled: values.enabled !== false,
        asset_names: state.setup.assetNames || {},
        options: pluginSetupOptions(setup, values),
      },
    });
    toast(editing ? "Apparaat bijgewerkt; de adapter start direct." : `Apparaat toegevoegd als ${result.adapter_id}; de adapter start direct.`, "ok", 7000);
    await loadConfig();
    await loadDiscovery();
    renderSettings();
    state.setup.step = "category";
    state.setup.categoryLocked = false;
    state.setup.plugin = null;
    state.setup.values = {};
    state.setup.pumps = [];
    state.setup.preview = null;
    state.setup.devices = [];
    state.setup.discovered = null;
    state.setup.editingAdapterId = "";
    state.setup.assetNames = {};
    $("#deviceWizard")?.classList.add("hidden");
    renderDeviceWizard();
  } catch (error) { toast(error.message, "err", 7000); }
  finally { if (button) button.disabled = false; }
}

async function loadDiscovery() {
  try {
    const data = await api("discovery");
    state.discovery.devices = data.devices || [];
    state.discovery.scannedAt = data.scanned_at;
    renderDiscovery();
  } catch (error) { console.warn("Discovery:", error); }
}

function renderDiscovery() {
  const container = $("#discoveryResults");
  if (!container) return;
  const devices = state.discovery.devices || [];
  if (!devices.length) {
    container.innerHTML = `<p class="muted">Geen apparaten gevonden. Gebruik “Scan netwerk” of vul een IP-adres in.</p>`;
    return;
  }
  container.innerHTML = devices.map((device) => {
    const key = device.device_id || device.host;
    const requiresPairing = device.auth_required !== false;
    const v1Disabled = device.api_version === "1" && device.metadata?.api_enabled === "0";
    const token = requiresPairing ? (state.discovery.tokens[key] || state.discovery.tokens[device.serial] || "") : "";
    const message = state.discovery.messages[key] || (v1Disabled ? "Zet Lokale API aan in de HomeWizard-app en scan opnieuw." : "");
    return `<div class="discovery-card">
      <div>
        <strong>${esc(device.name || device.product || "Gevonden apparaat")}</strong>
        <span>${esc(device.host)}:${esc(device.port || 443)} · ${esc(device.serial || "serie onbekend")} · API ${esc(device.api_version || "2")} · ${esc(device.metadata?.source || "netwerk")}</span>
        ${message ? `<div class="discovery-message">${esc(message)}</div>` : ""}
      </div>
      <div class="discovery-card-actions">
        ${v1Disabled
          ? `<button class="secondary-btn" type="button" disabled>Lokale API uit</button>`
          : (!requiresPairing || token)
            ? `<button class="primary-btn" type="button" data-discovery-add="${esc(key)}">Voeg toe als slimme meter</button>`
            : `<button class="secondary-btn" type="button" data-discovery-pair="${esc(key)}">Koppel P1-meter</button>`}
      </div>
    </div>`;
  }).join("");
  $$("#discoveryResults [data-discovery-pair]").forEach((button) => {
    button.addEventListener("click", () => pairDiscovered(button.dataset.discoveryPair));
  });
  $$("#discoveryResults [data-discovery-add]").forEach((button) => {
    button.addEventListener("click", () => addDiscovered(button.dataset.discoveryAdd));
  });
}

async function scanDiscovery() {
  const button = $("#discoveryScanBtn");
  const subnet = $("#discoverySubnet")?.value?.trim() || null;
  if (button) { button.disabled = true; button.textContent = "Scannen…"; }
  try {
    const data = await api("discovery/scan", { method: "POST", body: { subnet } });
    state.discovery.devices = data.devices || [];
    state.discovery.scannedAt = data.scanned_at;
    renderDiscovery();
    toast(state.discovery.devices.length ? `${state.discovery.devices.length} apparaat/apparaten gevonden.` : "Geen HomeWizard P1 gevonden.", "ok");
  } catch (error) { toast(error.message, "err", 6000); }
  finally {
    if (button) { button.disabled = false; button.textContent = "Scan netwerk"; }
  }
}

async function pairDiscovered(key) {
  const device = state.discovery.devices.find((item) => String(item.device_id) === String(key) || String(item.serial) === String(key));
  if (!device) return;
  await performPair(device);
}

async function performPair(device) {
  const key = device.device_id || device.host;
  try {
    const result = await api("discovery/pair", {
      method: "POST",
      body: {
        plugin_id: device.plugin_id || "homewizard_p1",
        host: device.host,
        port: device.port || 443,
        serial: device.serial || "",
        product: device.product || "P1 Meter",
        tls_hostname: device.metadata?.tls_hostname || "",
        api_version: device.api_version || "2",
      },
    });
    if (result.status === "paired" && result.token) {
      const pairedDevice = result.device || device;
      const newKey = pairedDevice.device_id || pairedDevice.serial || key;
      state.discovery.tokens[newKey] = result.token;
      state.discovery.tokens[device.serial || key] = result.token;
      state.discovery.messages[key] = "";
      const index = state.discovery.devices.findIndex((item) => (item.device_id || item.host) === key);
      if (index >= 0) state.discovery.devices[index] = { ...device, ...pairedDevice };
      else state.discovery.devices.push(pairedDevice);
      toast("P1-meter gekoppeld. Controleer de gegevens en voeg hem toe.", "ok");
    } else if (result.status === "button_required") {
      state.discovery.messages[key] = result.message || "Druk op de knop van de P1-meter en probeer opnieuw.";
    } else {
      state.discovery.messages[key] = result.message || "Koppelen mislukt.";
      toast(result.message || "Koppelen mislukt.", "err");
    }
    renderDiscovery();
  } catch (error) {
    state.discovery.messages[key] = error.message;
    renderDiscovery();
    toast(error.message, "err", 6000);
  }
}

async function pairManualDevice() {
  const host = $("#discoveryHost")?.value?.trim();
  if (!host) { toast("Vul eerst een IP-adres in.", "err"); return; }
  const apiVersion = $("#discoveryApiVersion")?.value || "2";
  if (apiVersion === "1") {
    const device = {
      plugin_id: "homewizard_p1",
      device_id: host,
      host,
      port: 80,
      name: "HomeWizard P1 (v1)",
      product: "P1 Meter",
      serial: "",
      api_version: "1",
      auth_required: false,
      metadata: { source: "handmatig IP · v1", path: "/api/v1" },
    };
    const index = state.discovery.devices.findIndex((item) => item.host === host);
    if (index >= 0) state.discovery.devices[index] = device;
    else state.discovery.devices.unshift(device);
    renderDiscovery();
    toast("v1-apparaat klaargezet. Controleer of Lokale API in de HomeWizard-app aan staat en voeg het toe.", "ok", 6000);
    return;
  }
  let device = state.discovery.devices.find((item) => item.host === host && item.api_version !== "1");
  if (!device) {
    device = {
      plugin_id: "homewizard_p1",
      device_id: host,
      host,
      port: 443,
      name: "HomeWizard P1",
      product: "P1 Meter",
      serial: "",
      api_version: "2",
      metadata: { source: "handmatig IP" },
    };
    state.discovery.devices.unshift(device);
    renderDiscovery();
  }
  await performPair(device);
}

async function addDiscovered(key) {
  const device = state.discovery.devices.find((item) => String(item.device_id) === String(key) || String(item.serial) === String(key));
  if (!device) return;
  const requiresPairing = device.auth_required !== false;
  const token = requiresPairing ? (state.discovery.tokens[device.device_id] || state.discovery.tokens[device.serial] || "") : "";
  if (requiresPairing && !token) { toast("Koppel de meter eerst.", "err"); return; }
  try {
    const result = await api("discovery/add", {
      method: "POST",
      body: {
        plugin_id: device.plugin_id || "homewizard_p1",
        host: device.host,
        port: device.port || 443,
        serial: device.serial || "",
        product: device.product || "P1 Meter",
        tls_hostname: device.metadata?.tls_hostname || "",
        api_version: device.api_version || "2",
        token,
        name: device.name || "HomeWizard P1",
        as_grid: true,
      },
    });
    toast(`Toegevoegd als ${result.asset_id}. Herstart de App om de adapter te starten.`, "ok", 7000);
    state.alertDismissed = false;
    $("#alertText").textContent = "Het apparaat is toegevoegd. Herstart de App om de nieuwe adapter te activeren.";
    $("#alertBanner").classList.remove("hidden");
    await loadConfig();
    renderSettings();
  } catch (error) { toast(error.message, "err", 6000); }
}

async function loadEre(force = false) {
  const box = $("#ereStatus");
  if (!box) return;
  const cfg = state.config?.ere;
  if (!cfg?.api_token_set) { box.textContent = "Vul een Joulo API-token in en sla de configuratie op."; return; }
  box.textContent = force ? "ERE verversen…" : "ERE laden…";
  try {
    const data = await api(force ? "ere/refresh" : "ere", force ? { method: "POST" } : {});
    if (!data.position) { box.textContent = "Joulo is niet geconfigureerd."; return; }
    const pos = data.position;
    const price = data.price?.current?.mid_eur;
    const unsold = pos.unsold?.ere ?? 0;
    const rows = [
      `Boekjaar: ${pos.compliance_year ?? new Date().getFullYear()} (automatisch)`,
      `Verwacht dit jaar: ${num(pos.year_ere ?? 0, 2)} ERE`,
      `Verwachte opbrengst: ${euro(pos.total_expected_eur ?? pos.ytd_expected_eur ?? 0)}`,
      `Beschikbaar: ${num(pos.allocatable_ere ?? 0, 2)} ERE`,
      `Openstaand: ${num(pos.pending_ere ?? 0, 2)} ERE`,
      `Nog te verkopen: ${num(unsold, 2)} ERE`,
      `Geblokkeerd: ${num(pos.blocked?.ere ?? 0, 2)} ERE${pos.blocked?.reason ? ` (${pos.blocked.reason})` : ""}`,
      `Uitbetaald: ${num(pos.paid?.ere ?? 0, 2)} ERE · ${euro(pos.paid?.net_eur ?? 0)}`,
      `Te ontvangen: ${num(pos.payable?.ere ?? 0, 2)} ERE · ${euro(pos.payable?.net_eur ?? 0)}`,
      `Gereserveerd: ${num(pos.reserved?.ere ?? 0, 2)} ERE · ${euro(pos.reserved?.net_eur ?? 0)}`,
    ];
    if (data.energy) {
      rows.push(`Totaal MID: ${num(data.energy.total_kwh ?? 0, 1)} kWh`);
      rows.push(`Totaal ERE-credits: ${num(data.energy.total_ere_credits ?? 0, 2)}`);
      rows.push(`Totaal alle kWh: ${num(data.energy.total_kwh_all ?? 0, 1)} kWh`);
    }
    if (price !== undefined && price !== null) rows.push(`Marktprijs: ${euro(price)}/ERE`);
    if (data.fetched_at) rows.push(`Opgehaald: ${timeLabel(data.fetched_at)}`);
    box.textContent = rows.join("\n");
    renderEreState();
  } catch (error) {
    box.textContent = error.message;
  }
}

async function loadCompensationPreview() {
  const box = $("#compensationPreview");
  if (!box) return;
  const mode = $("#compensationWizard [data-config=\"compensation.mode\"]")?.value || state.config?.compensation?.mode || "fixed";
  const body = {
    mode,
    rate_eur_kwh: Number($("#compensationWizard [data-config=\"compensation.rate_eur_kwh\"]")?.value || 0),
    dynamic_surcharge_eur_kwh: Number($("#compensationWizard [data-config=\"compensation.dynamic_surcharge_eur_kwh\"]")?.value || 0),
    dynamic_surcharge_pct: Number($("#compensationWizard [data-config=\"compensation.dynamic_surcharge_pct\"]")?.value || 0),
    dynamic_interval: $("#compensationWizard [data-config=\"compensation.dynamic_interval\"]")?.value || "hour",
    backup_rate_eur_kwh: Number($("#compensationWizard [data-config=\"compensation.backup_rate_eur_kwh\"]")?.value || 0),
  };
  const strong = box.querySelector("strong");
  const detail = box.querySelector(".muted");
  try {
    const data = await api("compensation/preview", { method: "POST", body });
    if (strong) strong.textContent = `${euro(data.rate_eur_kwh, 3)}/kWh`;
    if (detail) {
      if (data.mode === "fixed") {
        detail.textContent = "Vast tarief per kWh";
      } else if (data.using_backup) {
        detail.textContent = `Back-uptarief · geen bruikbare marktprijs · ${data.interval === "quarter" ? "kwartier" : "uur"}`;
      } else {
        const factor = 1 + Number(data.surcharge_pct || 0) / 100;
        detail.textContent = `Marktprijs ${euro(data.market_price_eur_kwh, 3)} + toeslag ${euro(data.surcharge_eur_kwh, 3)} × ${factor.toFixed(2)} · ${data.interval === "quarter" ? "kwartier" : "uur"}`;
      }
    }
  } catch (error) {
    if (strong) strong.textContent = "—";
    if (detail) detail.textContent = error.message;
  }
}

function renderCompensationModel() {
  const mode = $("#compensationWizard [data-config=\"compensation.mode\"]")?.value || state.config?.compensation?.mode || "fixed";
  $$("#compensationWizard [data-compensation-fixed]").forEach((node) => node.classList.toggle("hidden", mode !== "fixed"));
  $$("#compensationWizard [data-compensation-dynamic]").forEach((node) => node.classList.toggle("hidden", mode !== "dynamic"));
}

function renderCompensationSummary() {
  const box = $("#compensationSummary");
  if (!box) return;
  const mode = $("#compensationWizard [data-config=\"compensation.mode\"]")?.value || state.config?.compensation?.mode || "fixed";
  if (mode === "fixed") {
    const rate = Number($("#compensationWizard [data-config=\"compensation.rate_eur_kwh\"]")?.value || 0);
    box.innerHTML = `<div><span>Model</span><strong>Vast tarief</strong></div><div><span>Tarief</span><strong>€ ${rate.toFixed(3)}/kWh</strong></div>`;
  } else {
    const surcharge = Number($("#compensationWizard [data-config=\"compensation.dynamic_surcharge_eur_kwh\"]")?.value || 0);
    const surchargePct = Number($("#compensationWizard [data-config=\"compensation.dynamic_surcharge_pct\"]")?.value || 0);
    const interval = $("#compensationWizard [data-config=\"compensation.dynamic_interval\"]")?.value || "hour";
    const backup = Number($("#compensationWizard [data-config=\"compensation.backup_rate_eur_kwh\"]")?.value || 0);
    box.innerHTML = `<div><span>Model</span><strong>Dynamisch per ${interval === "quarter" ? "kwartier" : "uur"}</strong></div><div><span>Vaste toeslag</span><strong>€ ${surcharge.toFixed(3)}/kWh</strong></div><div><span>Toeslagpercentage</span><strong>${surchargePct.toFixed(0)}%</strong></div><div><span>Back-up</span><strong>€ ${backup.toFixed(3)}/kWh</strong></div>`;
  }
}

function renderEreState() {
  const cfg = state.config?.ere;
  const configured = Boolean(cfg?.api_token_set);
  const badge = $("#ereWizardState");
  if (badge) {
    badge.textContent = configured ? "Gekoppeld" : "Token nodig";
    badge.className = `status-pill ${configured ? "ok" : "warn"}`;
  }
  $("#ereCurrent")?.classList.toggle("hidden", !configured || state.ereEditing);
  $("#ereWizard")?.classList.toggle("hidden", configured && !state.ereEditing);
  const title = $("#ereCurrentTitle");
  const sub = $("#ereCurrentSub");
  if (title) title.textContent = "Joulo";
  if (sub) sub.textContent = configured ? `API-token gekoppeld · boekjaar automatisch (${new Date().getFullYear()})` : "Nog geen token";
  renderCompensationModel();
  renderCompensationState();
}

function renderCompensationState() {
  const cfg = state.config?.compensation;
  const mode = cfg?.mode || "fixed";
  const configured = mode === "dynamic"
    ? Number(cfg?.dynamic_surcharge_eur_kwh || 0) > 0 || Number(cfg?.backup_rate_eur_kwh || 0) > 0
    : Number(cfg?.rate_eur_kwh || 0) > 0;
  const badge = $("#compensationWizardState");
  if (badge) {
    badge.textContent = configured ? (mode === "dynamic" ? "Dynamisch" : "Vast") : "Niet ingesteld";
    badge.className = `status-pill ${configured ? "ok" : "warn"}`;
  }
  $("#compensationCurrent")?.classList.toggle("hidden", !configured || state.compensationEditing);
  $("#compensationWizard")?.classList.toggle("hidden", configured && !state.compensationEditing);
  const title = $("#compensationCurrentTitle");
  const sub = $("#compensationCurrentSub");
  if (title) title.textContent = mode === "dynamic" ? "Dynamische vergoeding" : "Vaste vergoeding";
  if (sub) {
    if (mode === "dynamic") {
      const interval = cfg?.dynamic_interval === "quarter" ? "kwartier" : "uur";
      sub.textContent = `Per ${interval} · vaste toeslag € ${Number(cfg?.dynamic_surcharge_eur_kwh || 0).toFixed(3)}/kWh · toeslagpercentage ${Number(cfg?.dynamic_surcharge_pct || 0).toFixed(0)}% · back-up € ${Number(cfg?.backup_rate_eur_kwh || 0).toFixed(3)}/kWh`;
    } else {
      sub.textContent = `€ ${Number(cfg?.rate_eur_kwh || 0).toFixed(3)}/kWh`;
    }
  }
}

function showEreStep(step, editing = false) {
  const allowed = ["connect", "token", "status"];
  if (!allowed.includes(step)) step = "connect";
  state.ereStep = step;
  if (editing) state.ereEditing = true;
  $$("#ereWizard [data-ere-panel]").forEach((panel) => panel.classList.toggle("active", panel.dataset.erePanel === step));
  $$("#ereWizard [data-ere-indicator]").forEach((item) => {
    const current = allowed.indexOf(step);
    const index = allowed.indexOf(item.dataset.ereIndicator);
    item.classList.toggle("active", item.dataset.ereIndicator === step);
    item.classList.toggle("complete", index >= 0 && index < current);
  });
  renderEreState();
}

function showCompensationStep(step, editing = false) {
  const allowed = ["model", "review"];
  if (!allowed.includes(step)) step = "model";
  state.compensationStep = step;
  if (editing) state.compensationEditing = true;
  $$("#compensationWizard [data-compensation-panel]").forEach((panel) => panel.classList.toggle("active", panel.dataset.compensationPanel === step));
  $$("#compensationWizard [data-compensation-indicator]").forEach((item) => {
    const current = allowed.indexOf(step);
    const index = allowed.indexOf(item.dataset.compensationIndicator);
    item.classList.toggle("active", item.dataset.compensationIndicator === step);
    item.classList.toggle("complete", index >= 0 && index < current);
  });
  renderCompensationModel();
  renderCompensationSummary();
  renderCompensationState();
  loadCompensationPreview();
}

function vehicleDefaults() {
  return {
    id: "",
    name: "",
    capacity_kwh: 60,
    target_soc_pct: 80,
    soc_source: "home_assistant",
    soc_entity: "",
    range_entity: "",
    target_soc_entity: "",
    plug_entity: "",
    schedule: {},
    deadline_hard: true,
  };
}

function renderVehicles() {
  const list = $("#vehicleList");
  if (!list) return;
  const vehicles = state.config?.ev?.vehicles || [];
  const active = state.status?.active_vehicle || state.config?.ev?.active_vehicle || "";
  if (!vehicles.length) {
    list.innerHTML = `<p class="muted">Nog geen auto's.</p>`;
    return;
  }
  list.innerHTML = vehicles.map((vehicle) => {
    const schedule = Object.entries(vehicle.schedule || {}).map(([day, time]) => `${day} ${time}`).join(" · ") || "geen schema";
    return `<div class="vehicle-card">
      <div><strong>${esc(vehicle.name)}</strong><span class="muted">${num(vehicle.capacity_kwh, 1)} kWh · doel ${num(vehicle.target_soc_pct, 0)}%</span><span class="muted">${esc(schedule)}</span></div>
      <div class="vehicle-actions">
        ${vehicle.id === active ? `<span class="status-pill ok">Actief</span>` : `<button class="secondary-btn" type="button" data-vehicle-activate="${esc(vehicle.id)}">Activeren</button>`}
        <button class="secondary-btn" type="button" data-vehicle-edit="${esc(vehicle.id)}">Bewerken</button>
        <button class="danger-btn" type="button" data-vehicle-delete="${esc(vehicle.id)}" ${vehicles.length <= 1 ? "disabled" : ""}>Verwijderen</button>
      </div>
    </div>`;
  }).join("");
  $$("#vehicleList [data-vehicle-edit]").forEach((button) => button.addEventListener("click", () => openVehicleWizard(button.dataset.vehicleEdit)));
  $$("#vehicleList [data-vehicle-delete]").forEach((button) => button.addEventListener("click", () => deleteVehicle(button.dataset.vehicleDelete)));
  $$("#vehicleList [data-vehicle-activate]").forEach((button) => button.addEventListener("click", () => activateVehicle(button.dataset.vehicleActivate)));
}

function openVehicleWizard(vehicleId = "") {
  const existing = (state.config?.ev?.vehicles || []).find((vehicle) => vehicle.id === vehicleId);
  state.vehicleEditingId = vehicleId;
  state.vehicleDraft = existing ? JSON.parse(JSON.stringify(existing)) : vehicleDefaults();
  state.vehicleStep = 1;
  $("#vehicleWizard").classList.remove("hidden");
  loadVehicleEntities();
  renderVehicleWizard();
}

function renderVehicleWizard() {
  const draft = state.vehicleDraft;
  if (!draft) return;
  const step = state.vehicleStep;
  const order = ["auto", "ha", "schedule", "review"];
  $$("#vehicleWizard [data-vehicle-panel]").forEach((panel) => panel.classList.toggle("active", panel.dataset.vehiclePanel === order[step - 1]));
  $$("#vehicleWizard [data-vehicle-indicator]").forEach((item) => {
    const index = order.indexOf(item.dataset.vehicleIndicator);
    item.classList.toggle("active", index === step - 1);
    item.classList.toggle("complete", index >= 0 && index < step - 1);
  });
  $("#vehicleName").value = draft.name || "";
  $("#vehicleCapacity").value = draft.capacity_kwh ?? 60;
  $("#vehicleTarget").value = draft.target_soc_pct ?? 80;
  setVehicleSelect("#vehicleSocEntity", draft.soc_entity || "");
  setVehicleSelect("#vehicleRangeEntity", draft.range_entity || "");
  setVehicleSelect("#vehicleTargetEntity", draft.target_soc_entity || "");
  setVehicleSelect("#vehiclePlugEntity", draft.plug_entity || "");
  $$("#vehicleWizard [data-vehicle-day]").forEach((input) => { input.value = draft.schedule?.[input.dataset.vehicleDay] || ""; });
  $("#vehicleDeadlineHard").checked = draft.deadline_hard !== false;
  $("#vehicleSaveBtn").classList.toggle("hidden", step !== 4);
  $$("#vehicleWizard [data-vehicle-next]").forEach((button) => button.classList.toggle("hidden", step === 4));
  $("#vehicleReview").innerHTML = `<div><span>Auto</span><strong>${esc(draft.name || "—")}</strong></div><div><span>Accu</span><strong>${num(draft.capacity_kwh, 1)} kWh</strong></div><div><span>Doel (fallback)</span><strong>${num(draft.target_soc_pct, 0)}%</strong></div><div><span>SoC</span><strong>${esc(draft.soc_entity || "—")}</strong></div><div><span>Range</span><strong>${esc(draft.range_entity || "—")}</strong></div><div><span>Target</span><strong>${esc(draft.target_soc_entity || "—")}</strong></div><div><span>Schema</span><strong>${esc(Object.entries(draft.schedule || {}).map(([day, time]) => `${day} ${time}`).join(", ") || "geen")}</strong></div>`;
}

function collectVehicleStep() {
  const draft = state.vehicleDraft;
  if (!draft) return;
  if (state.vehicleStep === 1) {
    draft.name = $("#vehicleName").value.trim();
    draft.capacity_kwh = Number($("#vehicleCapacity").value || 60);
    draft.target_soc_pct = Number($("#vehicleTarget").value || 80);
  } else if (state.vehicleStep === 2) {
    draft.soc_source = $("#vehicleSocEntity").value.trim() ? "home_assistant" : "charger";
    draft.soc_entity = $("#vehicleSocEntity").value.trim();
    draft.range_entity = $("#vehicleRangeEntity").value.trim();
    draft.target_soc_entity = $("#vehicleTargetEntity").value.trim();
    draft.plug_entity = $("#vehiclePlugEntity").value.trim();
  } else if (state.vehicleStep === 3) {
    draft.schedule = {};
    $$("#vehicleWizard [data-vehicle-day]").forEach((input) => { if (input.value) draft.schedule[input.dataset.vehicleDay] = input.value; });
    draft.deadline_hard = $("#vehicleDeadlineHard").checked;
  }
}

function setVehicleSelect(selector, value) {
  const select = $(selector);
  if (!select) return;
  if (value && !Array.from(select.options).some((option) => option.value === value)) {
    select.add(new Option(`Huidig: ${value}`, value));
  }
  select.value = value || "";
}

function vehicleSelectOptions(kind) {
  const all = state.vehicleEntities || [];
  let items = all;
  if (kind === "plug") {
    items = all.filter((item) => item.entity_id.startsWith("binary_sensor."));
  } else if (kind === "range") {
    items = all.filter((item) => item.unit === "km" || item.device_class === "distance");
  } else {
    items = all.filter((item) => item.unit === "%" || item.device_class === "battery");
  }
  if (!items.length) items = all;
  return items;
}

function fillVehicleSelect(selector, kind) {
  const select = $(selector);
  if (!select) return;
  select.innerHTML = `<option value="">— geen —</option>` + vehicleSelectOptions(kind).map((item) =>
    `<option value="${esc(item.entity_id)}">${esc(item.name)} · ${esc(item.entity_id)}${item.unit ? ` (${esc(item.unit)})` : ""}</option>`
  ).join("");
}

async function loadVehicleEntities() {
  try {
    const data = await api("vehicles/ha-entities");
    state.vehicleEntities = data.entities || [];
    ["#vehicleSocEntity|soc", "#vehicleRangeEntity|range", "#vehicleTargetEntity|target", "#vehiclePlugEntity|plug"].forEach((entry) => {
      const [selector, kind] = entry.split("|");
      fillVehicleSelect(selector, kind);
    });
    renderVehicleWizard();
    $("#vehicleEntityStatus").textContent = data.error || `${state.vehicleEntities.length} HA-entiteiten gevonden.`;
  } catch (error) {
    $("#vehicleEntityStatus").textContent = error.message;
  }
}

async function saveVehicle() {
  collectVehicleStep();
  const draft = state.vehicleDraft;
  if (!draft?.name) { toast("Geef de auto een naam.", "err"); state.vehicleStep = 1; renderVehicleWizard(); return; }
  const vehicles = (state.config?.ev?.vehicles || []).map((vehicle) => ({ ...vehicle }));
  if (!draft.id) {
    draft.id = draft.name.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "") || `auto_${Date.now()}`;
  }
  const index = vehicles.findIndex((vehicle) => vehicle.id === draft.id);
  if (index >= 0) vehicles[index] = draft; else vehicles.push(draft);
  try {
    const data = await api("vehicles", { method: "PUT", body: { vehicles, active_vehicle: state.config?.ev?.active_vehicle || vehicles[0].id } });
    state.config.ev.vehicles = data.vehicles;
    state.config.ev.active_vehicle = data.active_vehicle;
    $("#vehicleWizard").classList.add("hidden");
    toast("Auto opgeslagen.", "ok");
    await loadStatus();
    renderVehicles();
  } catch (error) {
    toast(`Auto opslaan mislukt: ${error.message}`, "err");
  }
}

async function deleteVehicle(vehicleId) {
  if (!confirm("Deze auto verwijderen?")) return;
  const vehicles = (state.config?.ev?.vehicles || []).filter((vehicle) => vehicle.id !== vehicleId);
  try {
    const data = await api("vehicles", { method: "PUT", body: { vehicles, active_vehicle: state.config?.ev?.active_vehicle } });
    state.config.ev.vehicles = data.vehicles;
    state.config.ev.active_vehicle = data.active_vehicle;
    await loadStatus();
    renderVehicles();
  } catch (error) { toast(error.message, "err"); }
}

async function activateVehicle(vehicleId) {
  try {
    await api("ev/vehicle", { method: "PUT", body: { vehicle_id: vehicleId } });
    state.config.ev.active_vehicle = vehicleId;
    await loadStatus();
    renderVehicles();
    renderEvControl();
    renderEvPlan();
  } catch (error) { toast(error.message, "err"); }
}

function initSettings() {
  $$("#settingsNav button").forEach((button) => button.addEventListener("click", () => showSettingsSection(button.dataset.settings)));
  $("#configForm").addEventListener("submit", saveConfig);
  $("#configForm [data-config=\"battery.dynamic_target\"]")?.addEventListener("change", updateBatteryTargetVisibility);
  $("#saveConfigBtn").addEventListener("click", saveConfig);
  $$("#configForm [data-add-device]").forEach((button) => button.addEventListener("click", () => openDeviceSetup(button.dataset.addDevice, button.dataset.deviceSection)));
  $("#openAdvancedAdapters")?.addEventListener("click", openAdvancedAdapters);
  $("#vehicleAddBtn")?.addEventListener("click", () => openVehicleWizard());
  $("#vehicleSaveBtn")?.addEventListener("click", saveVehicle);
  $$("#vehicleWizard [data-vehicle-next]").forEach((button) => button.addEventListener("click", () => { collectVehicleStep(); state.vehicleStep = Math.min(4, state.vehicleStep + 1); renderVehicleWizard(); }));
  $$("#vehicleWizard [data-vehicle-back]").forEach((button) => button.addEventListener("click", () => { state.vehicleStep = Math.max(1, state.vehicleStep - 1); renderVehicleWizard(); }));
  $("#vehicleWeekdaysBtn")?.addEventListener("click", () => { const value = $("#vehicleWizard [data-vehicle-day=\"mon\"]")?.value || "07:30"; ["mon", "tue", "wed", "thu", "fri"].forEach((day) => { const input = $("#vehicleWizard [data-vehicle-day=\"" + day + "\"]"); if (input) input.value = value; }); });
  $("#vehicleWeekendBtn")?.addEventListener("click", () => { const value = $("#vehicleWizard [data-vehicle-day=\"sat\"]")?.value || "09:00"; ["sat", "sun"].forEach((day) => { const input = $("#vehicleWizard [data-vehicle-day=\"" + day + "\"]"); if (input) input.value = value; }); });
  const deviceWizard = $("#deviceWizard");
  deviceWizard?.addEventListener("click", async (event) => {
    const category = event.target.closest("[data-device-category]");
    if (category) {
      state.setup.editingAdapterId = "";
      state.setup.category = category.dataset.deviceCategory;
      await loadDeviceBrands();
      return;
    }
    const plugin = event.target.closest("[data-device-plugin]");
    if (plugin) {
      const found = state.setup.plugins.find((item) => item.id === plugin.dataset.devicePlugin);
      if (found) await selectDevicePlugin(found);
      return;
    }
    const next = event.target.closest("[data-device-next]");
    if (next) {
      const target = next.dataset.deviceNext;
      if (target === "connection") { state.setup.model = $("#deviceModel")?.value || state.setup.model; state.setup.step = "connection"; renderDeviceWizard(); }
      else if (target === "review") {
        state.setup.values = collectDeviceConnection();
        state.setup.step = "review";
        renderDeviceWizard();
        void loadSetupAssets();
      }
      return;
    }
    const back = event.target.closest("[data-device-back]");
    if (back) {
      let target = back.dataset.deviceBack;
      if (target === "model" && state.setup.skipModel) target = "brand";
      if (target === "category" && state.setup.categoryLocked) {
        $("#deviceWizard")?.classList.add("hidden");
        return;
      }
      state.setup.step = target;
      renderDeviceWizard();
    }
  });
  $("#diagClose")?.addEventListener("click", closeDiagnostics);
  $("#diagRefresh")?.addEventListener("click", refreshDiagnostics);
  $("#diagCopy")?.addEventListener("click", async () => {
    if (!diagnosticsData) return;
    try { await navigator.clipboard.writeText(JSON.stringify(diagnosticsData, null, 2)); toast("Diagnostiek gekopieerd.", "ok"); }
    catch (error) { toast(error.message, "err"); }
  });
  $("#ereEditBtn")?.addEventListener("click", () => { state.ereEditing = true; showEreStep("connect", true); });
  $("#ereRefreshBtn")?.addEventListener("click", async () => { if (await saveConfig()) await loadEre(true); });
  $("#ereSaveBtn")?.addEventListener("click", async () => { await saveConfig(); });
  $("#compensationEditBtn")?.addEventListener("click", () => { state.compensationEditing = true; showCompensationStep("model", true); });
  $("#compensationSaveBtn")?.addEventListener("click", async () => { await saveConfig(); });
  $("#compensationWizard")?.addEventListener("click", (event) => {
    const next = event.target.closest("[data-compensation-next]");
    if (next) { showCompensationStep(next.dataset.compensationNext, true); return; }
    const back = event.target.closest("[data-compensation-back]");
    if (back) showCompensationStep(back.dataset.compensationBack, true);
  });
  $("#compensationWizard [data-config=\"compensation.mode\"]")?.addEventListener("change", () => { renderCompensationModel(); renderCompensationSummary(); loadCompensationPreview(); });
  let compensationPreviewTimer = null;
  $("#compensationWizard")?.addEventListener("input", () => {
    clearTimeout(compensationPreviewTimer);
    compensationPreviewTimer = setTimeout(loadCompensationPreview, 250);
  });
  $("#ereWizard")?.addEventListener("click", (event) => {
    const next = event.target.closest("[data-ere-next]");
    if (next) { showEreStep(next.dataset.ereNext, true); return; }
    const back = event.target.closest("[data-ere-back]");
    if (back) showEreStep(back.dataset.ereBack, true);
  });
  $("#devicePreviewBtn")?.addEventListener("click", previewDevice);
  $("#deviceSaveBtn")?.addEventListener("click", saveDevice);
  $("#discoveryScanBtn")?.addEventListener("click", scanDiscovery);
  $("#discoveryPairBtn")?.addEventListener("click", pairManualDevice);
  initWizard();
}

/* ------------------------------------------------------------------ */
/* Boot en polling                                                    */
/* ------------------------------------------------------------------ */
async function boot() {
  try {
    await loadHealth();
    const auth = await api("auth/status");
    state.authRequired = Boolean(auth.auth_required);
    state.role = auth.role || (auth.authenticated ? "admin" : "viewer");
    applyRole();
  } catch (error) {
    console.error("Health:", error);
    toast(`Verbinding mislukt: ${error.message}`, "err", 7000);
    return;
  }
  const steps = [
    ["meta", loadMeta], ["config", loadConfig], ["status", loadStatus],
    ["prijzen", loadPrices], ["plan", loadPlan], ["voorspelling", loadForecast],
  ];
  for (const [label, fn] of steps) {
    try { await fn(); } catch (error) { console.error(label, error); }
  }
  state.lastRefresh = Date.now();
  updateHeatPumpNav();
  if (hasHeatPump()) await loadHeatPump();
  try { renderSettings(); } catch (error) { console.error("Instellingen:", error); }
  route();
  if (state.config && !state.config.setup_completed && state.role === "admin") {
    location.hash = "instellingen";
    showSettingsSection("tarief");
    toast("Kies eerst je prijsbron en leverancier om de installatie af te ronden.", "ok", 6000);
  }
  if (!state.pollTimer) state.pollTimer = setInterval(async () => {
    try {
      await loadStatus();
      const age = Date.now() - state.lastRefresh;
      if (age > 60_000) { await loadPrices(); await loadPlan(); state.lastRefresh = Date.now(); }
      if (state.tab === "kosten" && age > 55_000) await loadCosts();
      if (state.tab === "warmtepomp") await loadHeatPump();
    } catch (error) { console.warn(error); }
  }, 5_000);
}

document.addEventListener("DOMContentLoaded", () => {
  initTheme();
  initNav();
  initPlanning();
  initCosts();
  initEv();
  initSettings();
  boot();
  window.addEventListener("resize", () => { clearTimeout(window.__resizeTimer); window.__resizeTimer = setTimeout(redrawCharts, 180); });
});
