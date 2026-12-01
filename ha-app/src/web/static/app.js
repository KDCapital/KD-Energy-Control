/* KD Energy Control — Nederlandstalige dashboard-logica (vanilla JS, geen CDN). */
"use strict";

const API = "api";
const TZ = "Europe/Amsterdam";
const state = {
  health: null,
  status: null,
  config: null,
  meta: null,
  prices: null,
  plan: null,
  forecast: null,
  costs: null,
  sessions: [],
  declaration: null,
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
  ereStep: "connect",
  ereEditing: false,
  compensationStep: "model",
  compensationEditing: false,
  diagnosticsRegister: { address: 1100, count: 64, result: "Nog niet uitgelezen." },
  setup: {
    categories: [], plugins: [], models: [], step: "category",
    category: "", plugin: null, model: "", transport: "", values: {}, preview: null,
    editingAdapterId: "", assetNames: {},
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
function currentMonth() { return isoLocalInput(new Date()).slice(0, 7); }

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
  setTimeout(() => $("#loginToken")?.focus(), 80);
}
function hideLogin() { $("#loginModal").classList.add("hidden"); }

function route() {
  const hash = (location.hash || "#overzicht").replace("#", "");
  const allowed = ["overzicht", "planning", "kosten", "laden", "instellingen"];
  state.tab = allowed.includes(hash) ? hash : "overzicht";
  $$(".nav-btn").forEach((btn) => btn.classList.toggle("active", btn.dataset.tab === state.tab));
  $$(".tab-page").forEach((page) => page.classList.toggle("active", page.id === `tab-${state.tab}`));
  if (state.tab === "kosten") loadCosts();
  if (state.tab === "laden") loadSessions();
  if (state.tab === "instellingen") renderSettings();
  if (state.tab === "planning") { renderPlanSummary(); renderPlanTable(); drawFullPlan(); }
  window.scrollTo({ top: 0, behavior: "smooth" });
}

function initNav() {
  $$(".nav-btn").forEach((btn) => btn.addEventListener("click", () => { location.hash = btn.dataset.tab; }));
  window.addEventListener("hashchange", route);
  $("#themeToggle").addEventListener("click", toggleTheme);
  $("#refreshBtn").addEventListener("click", () => refreshAll(true));
  $("#alertClose").addEventListener("click", () => { state.alertDismissed = true; $("#alertBanner").classList.add("hidden"); });
  $("#loginForm").addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      await api("auth/login", { method: "POST", body: { token: $("#loginToken").value } });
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
  if (state.health.auth_required) {
    const auth = await api("auth/status");
    if (!auth.authenticated && !auth.ingress) showLogin();
  }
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
}
async function loadStatus() {
  state.status = await api("status");
  renderStatus(state.status);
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
  $("#priceSub").textContent = `${timeLabel(price.start)}–${timeLabel(price.end)} · terugleveren ${num(price.export_eur_kwh * 100, 1)} ct/kWh`;
  $("#priceSplit").innerHTML = [
    ["markt", price.components?.market],
    ["EB", price.components?.energy_tax],
    ["btw", price.components?.vat],
    ["opslag", price.components?.supplier_markup],
  ].filter(([, value]) => value !== undefined).map(([label, value]) => `<span>${label} ${num(value * 100, 1)} ct</span>`).join("");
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
    $("#hpSub").textContent = thermal.on ? `actief · buffer ${num(thermal.buffer_temp_c, 0)} °C` : "stand-by";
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
  $("#ledgerState").textContent = state.health?.database ? "database actief" : "databasefout";
  $("#ledgerState").className = state.health?.database ? "pos" : "neg";
  $("#overallStatus").textContent = status.warnings?.length ? "Aandacht" : "Gezond";
  $("#overallStatus").className = `status-pill ${status.warnings?.length ? "warn" : "ok"}`;
  $("#footerDb").textContent = `${adapters.length} adapter(s) · ${state.health?.mode || ""}`;

  const warnings = status.warnings || [];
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
  } else if (warnings.length && !state.alertDismissed) {
    $("#alertText").textContent = warnings[0];
    $("#alertBanner").classList.remove("hidden");
  } else if (!warnings.length) {
    $("#alertBanner").classList.add("hidden");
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
  return (future.length ? future : slots).slice(0, 96);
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
  const sorted = [...values].sort((a, b) => a - b);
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

  slots.forEach((slot, index) => {
    const value = values[index];
    const x = pad.left + (plotW * index) / slots.length;
    const zero = y(0);
    const top = y(Math.max(value, 0));
    const bottom = y(Math.min(value, 0));
    const color = value < 0 ? cssVar("--purple") : value <= q33 ? cssVar("--accent") : value >= q66 ? cssVar("--danger") : cssVar("--amber");
    ctx.fillStyle = color;
    ctx.globalAlpha = 0.9;
    roundedRect(ctx, x + 1, top, barW, Math.max(2, bottom - top), 2);
    ctx.fill();
    ctx.globalAlpha = 1;
  });

  // planningsoverlay: netafname als lijn
  const planSlots = state.plan?.slots || [];
  if (planSlots.length) {
    const byStart = new Map(planSlots.map((slot) => [new Date(slot.start).getTime(), slot]));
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
  const fallback = (state.prices?.series?.warnings || []).length ? " · deels terugvalprijs (morgen nog niet gepubliceerd)" : "";
  $("#priceChartSub").textContent = `${slots.length} kwartieren · ${timeLabel(slots[0].start)}–${timeLabel(slots[slots.length - 1].end)}${fallback}`;

  if (!canvas.dataset.bound) {
    canvas.dataset.bound = "1";
    canvas.addEventListener("mousemove", (event) => {
      const rect = canvas.getBoundingClientRect();
      const currentSlots = priceSlotsForChart();
      const index = clamp(Math.floor(((event.clientX - rect.left - pad.left) / plotW) * currentSlots.length), 0, currentSlots.length - 1);
      const slot = currentSlots[index];
      if (!slot) return;
      const tooltip = $("#priceTooltip");
      tooltip.innerHTML = `<strong>${timeLabel(slot.start)}–${timeLabel(slot.end)}</strong><br>inkoop ${num(slot.import_eur_kwh * 100, 1)} ct · verkoop ${num(slot.export_eur_kwh * 100, 1)} ct`;
      tooltip.style.left = `${clamp(event.clientX - rect.left + 10, 8, rect.width - 180)}px`;
      tooltip.style.top = `${clamp(event.clientY - rect.top - 48, 4, rect.height - 60)}px`;
      tooltip.classList.remove("hidden");
    });
    canvas.addEventListener("mouseleave", () => $("#priceTooltip").classList.add("hidden"));
  }
}

function drawPlanChart() {
  const canvas = $("#planChart");
  const setup = setupCanvas(canvas);
  if (!setup) return;
  const { ctx, width, height } = setup;
  const slots = (state.plan?.slots || []).slice(0, 96);
  if (!slots.length) { drawEmpty(ctx, width, height); return; }
  const pad = { left: 46, right: 14, top: 16, bottom: 24 };
  const series = {
    net: slots.map((slot) => (Number(slot.grid_import_w) - Number(slot.grid_export_w)) / 1000),
    ev: slots.map((slot) => Number(slot.ev_power_w) / 1000),
    battery: slots.map((slot) => (Number(slot.battery_charge_w) - Number(slot.battery_discharge_w)) / 1000),
  };
  const all = [...series.net, ...series.ev, ...series.battery, 0];
  const min = Math.min(...all);
  const max = Math.max(...all);
  const range = max - min || 1;
  const plotW = width - pad.left - pad.right;
  const plotH = height - pad.top - pad.bottom;
  const y = (value) => pad.top + plotH * (1 - (value - min) / range);
  drawGrid(ctx, width, height, pad, min, max, 4);
  ctx.strokeStyle = cssVar("--line-strong");
  ctx.beginPath(); ctx.moveTo(pad.left, y(0)); ctx.lineTo(width - pad.right, y(0)); ctx.stroke();

  const drawLine = (values, color, widthPx = 1.8) => {
    ctx.beginPath();
    values.forEach((value, index) => {
      const x = pad.left + (plotW * index) / (values.length - 1 || 1);
      const yy = y(value);
      if (index === 0) ctx.moveTo(x, yy); else ctx.lineTo(x, yy);
    });
    ctx.strokeStyle = color; ctx.lineWidth = widthPx; ctx.globalAlpha = 0.92; ctx.stroke(); ctx.globalAlpha = 1;
  };
  drawLine(series.battery, cssVar("--amber"), 2);
  drawLine(series.ev, cssVar("--accent"), 2);
  drawLine(series.net, cssVar("--blue"), 2.2);

  ctx.fillStyle = cssVar("--muted-2"); ctx.font = "10px " + cssVar("--font"); ctx.textAlign = "center";
  const step = Math.ceil(slots.length / 8);
  slots.forEach((slot, index) => {
    if (index % step) return;
    ctx.fillText(timeLabel(slot.start), pad.left + (plotW * index) / (slots.length - 1 || 1), height - 8);
  });
  ctx.textAlign = "left";
  ctx.fillText("kW", 8, pad.top + 6);
}

function drawFullPlan() {
  const canvas = $("#fullPlanChart");
  const setup = setupCanvas(canvas);
  if (!setup) return;
  const { ctx, width, height } = setup;
  const slots = state.plan?.slots || [];
  if (!slots.length) { drawEmpty(ctx, width, height); return; }
  const pad = { left: 46, right: 46, top: 18, bottom: 28 };
  const net = slots.map((slot) => (Number(slot.grid_import_w) - Number(slot.grid_export_w)) / 1000);
  const ev = slots.map((slot) => Number(slot.ev_power_w) / 1000);
  const battery = slots.map((slot) => (Number(slot.battery_charge_w) - Number(slot.battery_discharge_w)) / 1000);
  const soc = slots.map((slot) => Number(slot.soc_pct || 0));
  const all = [...net, ...ev, ...battery, 0];
  const min = Math.min(...all), max = Math.max(...all), range = max - min || 1;
  const plotW = width - pad.left - pad.right, plotH = height - pad.top - pad.bottom;
  const y = (value) => pad.top + plotH * (1 - (value - min) / range);
  const ySoc = (value) => pad.top + plotH * (1 - value / 100);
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
  drawLine(battery, cssVar("--amber"), y, 1.9);
  drawLine(ev, cssVar("--accent"), y, 2);
  drawLine(net, cssVar("--blue"), y, 2.3);

  ctx.fillStyle = cssVar("--muted-2"); ctx.font = "10px " + cssVar("--font");
  ctx.textAlign = "center";
  const step = Math.ceil(slots.length / 10);
  slots.forEach((slot, index) => {
    if (index % step) return;
    ctx.fillText(timeLabel(slot.start), pad.left + (plotW * index) / (slots.length - 1 || 1), height - 8);
  });
  ctx.textAlign = "right";
  ctx.fillText("SoC %", width - 8, pad.top + 4);
}

function drawCostChart(days) {
  const canvas = $("#costChart");
  const setup = setupCanvas(canvas);
  if (!setup) return;
  const { ctx, width, height } = setup;
  if (!days || !days.length) { drawEmpty(ctx, width, height); return; }
  const pad = { left: 46, right: 14, top: 16, bottom: 26 };
  const values = days.map((day) => Number(day.cost_eur || 0));
  const min = Math.min(0, ...values), max = Math.max(0.01, ...values), range = max - min || 1;
  const plotW = width - pad.left - pad.right, plotH = height - pad.top - pad.bottom;
  const y = (value) => pad.top + plotH * (1 - (value - min) / range);
  drawGrid(ctx, width, height, pad, min, max, 4);
  const barW = Math.max(4, plotW / days.length - 3);
  days.forEach((day, index) => {
    const x = pad.left + (plotW * index) / days.length + 1;
    const value = Number(day.cost_eur || 0);
    const top = y(Math.max(value, 0));
    const bottom = y(Math.min(value, 0));
    ctx.fillStyle = value >= 0 ? cssVar("--blue") : cssVar("--accent");
    ctx.globalAlpha = 0.85;
    roundedRect(ctx, x, top, barW, Math.max(2, bottom - top), 3); ctx.fill();
    ctx.globalAlpha = 1;
  });
  ctx.fillStyle = cssVar("--muted-2"); ctx.font = "10px " + cssVar("--font"); ctx.textAlign = "center";
  const step = Math.ceil(days.length / 8);
  days.forEach((day, index) => {
    if (index % step) return;
    ctx.fillText(shortDayFmt.format(new Date(`${day.day}T12:00:00Z`)), pad.left + (plotW * (index + 0.5)) / days.length, height - 8);
  });
}

function redrawCharts() {
  drawPriceChart(); drawPlanChart(); drawFullPlan();
  if (state.costs?.days) drawCostChart(state.costs.days);
}

/* ------------------------------------------------------------------ */
/* Planning                                                           */
/* ------------------------------------------------------------------ */
function reasonLabel(reason) {
  return { price: "prijs", self_consumption: "eigen zon", peak: "piek", comfort: "comfort", reserve: "reserve", idle: "rust", curtail: "curtail", grid_charge: "netladen" }[reason] || reason || "—";
}
function renderPlanSummary() {
  const plan = state.plan;
  const optimizer = state.optimizer;
  $("#planCost").textContent = plan ? euro(plan.objective_eur) : "—";
  $("#planSolver").textContent = plan?.solver || "—";
  $("#planSolveTime").textContent = plan ? `${num(plan.solve_ms, 0)} ms` : "—";
  $("#planNext").textContent = optimizer?.next_run ? timeLabel(optimizer.next_run) : "—";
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

async function changeStrategy(strategy) {
  try {
    await api("strategy", { method: "PUT", body: { strategy } });
    state.status.strategy = strategy;
    if (state.config) state.config.optimizer.strategy = strategy;
    updateStrategyUI();
    toast("Strategie gewijzigd. Nieuwe planning wordt berekend…", "ok");
    setTimeout(() => refreshAll(), 1200);
  } catch (error) { toast(error.message, "err"); }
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
}

/* ------------------------------------------------------------------ */
/* Kosten                                                             */
/* ------------------------------------------------------------------ */
async function loadCosts() {
  const period = $("#costPeriod")?.value || "today";
  try {
    const [summary, daily] = await Promise.all([api(`ledger/summary?period=${encodeURIComponent(period)}`), api("ledger/daily?days=30")]);
    state.costs = { summary, days: daily.days };
    renderCosts();
  } catch (error) { toast(error.message, "err"); }
}
function renderCosts() {
  if (!state.costs) return;
  const { summary, days } = state.costs;
  $("#costTotal").textContent = euro(summary.total_eur);
  $("#costImport").textContent = `${num(summary.grid_import_kwh, 1)} kWh`;
  $("#costExport").textContent = `${num(summary.grid_export_kwh, 1)} kWh`;
  $("#costSolar").textContent = `${num(summary.solar_kwh, 1)} kWh`;
  $("#costStanding").textContent = euro(summary.standing_charges_eur);
  const names = summary.per_asset_names || {};
  const body = $("#assetCostTable tbody");
  const entries = Object.entries(summary.per_asset || {}).sort(([, a], [, b]) => b - a);
  body.innerHTML = entries.length ? entries.map(([asset, cost]) => `<tr><td>${esc(names[asset] || asset)}</td><td class="num">${num(summary.per_asset_kwh?.[asset], 1)}</td><td class="num">${euro(cost)}</td></tr>`).join("") : `<tr><td colspan="3" class="empty">Nog geen toerekening.</td></tr>`;
  $("#reconcileNote").textContent = (summary.notes || []).join(" ");
  drawCostChart(days);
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
function initCosts() {
  $("#costPeriod").addEventListener("change", loadCosts);
  $("#backtestBtn").addEventListener("click", runBacktest);
}

/* ------------------------------------------------------------------ */
/* EV en declaratie                                                   */
/* ------------------------------------------------------------------ */
async function loadSessions() {
  try {
    const data = await api("ev/sessions?limit=50");
    state.sessions = data.sessions || [];
    renderSessions();
  } catch (error) { toast(error.message, "err"); }
}
function renderSessions() {
  const body = $("#sessionTable tbody");
  $("#sessionCount").textContent = `${state.sessions.length} sessie(s)`;
  if (!state.sessions.length) { body.innerHTML = `<tr><td colspan="8" class="empty">Nog geen laadsessies.</td></tr>`; return; }
  body.innerHTML = state.sessions.map((session) => `<tr class="clickable" data-session="${esc(session.session_id)}">
    <td>${dateTimeLabel(session.started_at)}</td>
    <td>${esc(session.vehicle || "—")}</td>
    <td>${esc(session.tag || "—")}</td>
    <td>${num(session.energy_kwh, 2)}</td>
    <td>${euro(session.cost?.total_eur)}</td>
    <td>${euro(session.compensation_eur)}</td>
    <td>${euro(session.cost?.net_eur)}</td>
    <td>${session.cost?.detail?.mid_meter ? `<span class="badge mid">MID</span>` : `<span class="badge">sessie</span>`}</td>
  </tr>`).join("");
  $$("#sessionTable tbody tr[data-session]").forEach((row) => row.addEventListener("click", () => loadSessionDetail(row.dataset.session)));
}
async function loadSessionDetail(sessionId) {
  try {
    const data = await api(`ev/sessions/${encodeURIComponent(sessionId)}`);
    const session = data.session;
    const cost = session.cost || {};
    $("#sessionDetailBody").innerHTML = `
      <div class="declaration-summary">
        <div><span>Energie</span><strong>${num(session.energy_kwh, 2)} kWh</strong></div>
        <div><span>Kostprijs</span><strong>${euro(cost.total_eur)}</strong></div>
        <div><span>Laadvergoeding</span><strong>${euro(session.compensation_eur)}</strong></div>
        <div><span>Netto</span><strong>${euro(cost.net_eur)}</strong></div>
      </div>
      <p class="form-note">Herkomst: net ${num(cost.grid_kwh, 2)} kWh · zon ${num(cost.solar_kwh, 2)} kWh · batterij ${num(cost.battery_kwh, 2)} kWh. Effectieve prijs ${num(cost.effective_price_eur_kwh * 100, 2)} ct/kWh.</p>
      <div class="table-wrap"><table class="data-table compact"><thead><tr><th>Tijd</th><th>Meterstand</th><th>Vermogen</th><th>SoC</th></tr></thead><tbody>
      ${(data.meter_values || []).map((row) => `<tr><td>${dateTimeLabel(row.ts)}</td><td>${num(row.meter_kwh, 3)} kWh</td><td>${num(row.power_w)} W</td><td>${num(row.soc_pct, 0)}%</td></tr>`).join("") || `<tr><td colspan="4" class="empty">Geen MeterValues vastgelegd.</td></tr>`}
      </tbody></table></div>`;
  } catch (error) { toast(error.message, "err"); }
}
function declarationPeriodValue() {
  return $("#declarationPeriod").value || currentMonth();
}
function declarationQuery() {
  const params = new URLSearchParams({
    period: declarationPeriodValue(),
    employee: $("#declarationEmployee").value || "",
    vehicle: $("#declarationVehicle").value || "",
    apply_compensation: $("#declarationCompensation").checked ? "true" : "false",
    market_doorlevering: $("#declarationMarket").checked ? "true" : "false",
  });
  return params.toString();
}
async function loadDeclaration(event) {
  if (event) event.preventDefault();
  try {
    const report = await api(`ev/declaration?${declarationQuery()}`);
    state.declaration = report;
    const sessions = report.sessions || [];
    $("#declarationBody").innerHTML = `
      <div class="declaration-summary">
        <div><span>Totaal kWh</span><strong>${num(report.total_kwh, 2)}</strong></div>
        <div><span>Integrale kostprijs</span><strong>${euro(report.integral_cost_eur)}</strong></div>
        <div><span>Laadvergoeding</span><strong>${euro(report.compensation_eur)}</strong></div>
        <div><span>Netto</span><strong>${euro(report.net_cost_eur)}</strong></div>
      </div>
      <div class="table-wrap"><table class="data-table compact"><thead><tr><th>Start</th><th>Voertuig</th><th>kWh</th><th>Kostprijs</th><th>Laadvergoeding</th><th>Netto</th></tr></thead><tbody>
      ${sessions.map((session) => `<tr><td>${dateTimeLabel(session.started_at)}</td><td>${esc(session.vehicle || "—")}</td><td>${num(session.energy_kwh, 2)}</td><td>${euro(session.cost?.total_eur)}</td><td>${euro(session.compensation_eur)}</td><td>${euro(session.cost?.net_eur)}</td></tr>`).join("") || `<tr><td colspan="6" class="empty">Geen sessies in deze periode.</td></tr>`}
      </tbody></table></div>
      <p class="form-note">${(report.notes || []).map(esc).join(" ")}</p>`;
  } catch (error) { toast(error.message, "err"); }
}
function downloadDeclaration(kind) {
  window.location.href = `${API}/ev/declaration.${kind}?${declarationQuery()}`;
}
function initEv() {
  $("#declarationPeriod").value = currentMonth();
  $("#evRefreshBtn").addEventListener("click", loadSessions);
  $("#declarationForm").addEventListener("submit", loadDeclaration);
  $("#downloadCsv").addEventListener("click", () => downloadDeclaration("csv"));
  $("#downloadPdf").addEventListener("click", () => downloadDeclaration("pdf"));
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
  if (!state.config) return;
  fillConfigInputs();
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
  ha_bridge: [
    { key: "url", label: "Home Assistant-URL", type: "text" },
    { key: "token", label: "Langlevend token", type: "password" },
  ],
  sg_ready: [
    { key: "relay_1_entity", label: "Relais 1-entiteit", type: "text" },
    { key: "relay_2_entity", label: "Relais 2-entiteit", type: "text" },
  ],
};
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
  if (data.plugin === "deye") {
    html += `<h4>Deye-besturing</h4>
      <p class="form-note">Native modi gebruiken geen Remote Mode. Alleen inschakelen als de Deye-plugin native sturing heeft en je de gevolgen voor de batterij hebt gecontroleerd.</p>
      <div class="diag-actions">
        <button class="secondary-btn" type="button" id="diagNativeStatus">Status lezen</button>
        <button class="secondary-btn" type="button" id="diagNativeNormal">Normal</button>
        <button class="secondary-btn" type="button" id="diagNativeHold">Ontladen blokkeren</button>
        <button class="secondary-btn" type="button" id="diagNativeTestCharge">Test laden 1 min</button>
        <button class="primary-btn" type="button" id="diagFullTest">Volledige Deye-sweep</button>
        <button class="danger-btn" type="button" id="diagRemoteStop">Remote Mode uitschakelen</button>
      </div>
      <div class="form-grid">
        <label><span>Doel-SoC (%)</span><input type="number" id="diagNativeSoc" value="80" min="0" max="100"></label>
        <label><span>Laadvermogen (W)</span><input type="number" id="diagNativePower" value="2000" min="0" max="50000"></label>
        <label><span>&nbsp;</span><button class="primary-btn" type="button" id="diagNativeCharge">Laden naar doel</button></label>
      </div>
      <pre class="diag-json" id="diagNativeResult">Nog niet opgehaald.</pre>
      <pre class="diag-json" id="diagRemoteResult">Nog niet gestart.</pre>`;
    const register = state.diagnosticsRegister;
    html += `<h4>Registerblok uitlezen</h4><div class="diag-register-read">
      <label><span>Startadres</span><input type="number" id="diagRegAddress" value="${esc(register.address)}"></label>
      <label><span>Aantal</span><input type="number" id="diagRegCount" value="${esc(register.count)}" min="1" max="125"></label>
      <button class="secondary-btn" type="button" id="diagRegRead">Lees registers</button>
    </div><pre class="diag-json" id="diagRegResult">${esc(register.result)}</pre>`;
  }
  html += `<details><summary>Volledige diagnostiek</summary><pre class="diag-json">${esc(JSON.stringify(data, null, 2))}</pre></details>`;
  body.innerHTML = html;
  $("#diagRegRead")?.addEventListener("click", readDeyeRegisters);
  $("#diagRemoteStop")?.addEventListener("click", stopRemoteMode);
  $("#diagNativeStatus")?.addEventListener("click", nativeStatus);
  $("#diagNativeNormal")?.addEventListener("click", () => nativeMode("normal"));
  $("#diagNativeHold")?.addEventListener("click", () => nativeMode("hold_discharge"));
  $("#diagNativeCharge")?.addEventListener("click", () => nativeMode("charge", Number($("#diagNativeSoc")?.value || 80), Number($("#diagNativePower")?.value || 2000)));
  $("#diagNativeTestCharge")?.addEventListener("click", () => nativeTest("charge"));
  $("#diagFullTest")?.addEventListener("click", fullDeyeTest);
  const auto = $("#diagAuto");
  if (auto) {
    auto.checked = state.diagnosticsAuto;
    auto.addEventListener("change", () => {
      state.diagnosticsAuto = auto.checked;
      startDiagnosticsTimer();
    });
  }
}

async function nativeStatus() {
  if (!state.diagnosticsAdapter) return;
  const box = $("#diagNativeResult");
  if (box) box.textContent = "Lezen…";
  try {
    const data = await api(`diagnostics/${encodeURIComponent(state.diagnosticsAdapter)}/native-status`);
    if (box) box.textContent = JSON.stringify(data, null, 2);
  } catch (error) {
    if (box) box.textContent = error.message;
  }
}

async function nativeMode(mode, targetSoc = null, chargePower = null) {
  if (!state.diagnosticsAdapter) return;
  const labels = { normal: "normaal", hold_discharge: "ontladen blokkeren", charge: "laden naar doel" };
  if (!confirm(`Deye-modus ${labels[mode]} nu toepassen?`)) return;
  const box = $("#diagNativeResult");
  if (box) box.textContent = "Toepassen…";
  try {
    const data = await api(`diagnostics/${encodeURIComponent(state.diagnosticsAdapter)}/native-mode`, {
      method: "POST",
      body: { mode, target_soc: targetSoc, charge_power_w: chargePower },
    });
    if (box) box.textContent = JSON.stringify(data, null, 2);
  } catch (error) {
    if (box) box.textContent = error.message;
  }
}

async function fullDeyeTest() {
  if (!state.diagnosticsAdapter) return;
  if (!confirm("Volledige Deye-sweep starten? De test schakelt kort tussen normaal, ontlaadblokkade, laden en TOU-ontlading. Zorg dat de batterij en installatie dit aankunnen.")) return;
  const box = $("#diagNativeResult");
  if (box) box.textContent = "Volledige test starten…";
  try {
    const data = await api(`diagnostics/${encodeURIComponent(state.diagnosticsAdapter)}/full-test`, {
      method: "POST",
      body: { phase_s: 6 },
    });
    if (box) box.textContent = JSON.stringify(data, null, 2) + "\n\nTest loopt; resultaat verschijnt automatisch.";
    const adapterId = state.diagnosticsAdapter;
    let attempts = 0;
    const timer = setInterval(async () => {
      attempts += 1;
      try {
        const status = await api(`diagnostics/${encodeURIComponent(adapterId)}`);
        const full = status.native_control?.full_test_result;
        const progress = status.native_control?.full_test_progress;
        if (full) {
          clearInterval(timer);
          if (box) box.textContent = JSON.stringify(full, null, 2);
        } else if (attempts >= 60) {
          clearInterval(timer);
          if (box) box.textContent = `Test duurt te lang; laatste fase: ${progress || "onbekend"}.`;
        } else if (box) {
          box.textContent = `Volledige sweep loopt… fase: ${progress || "starten"}`;
        }
      } catch (error) {
        clearInterval(timer);
        if (box) box.textContent = error.message;
      }
    }, 3000);
  } catch (error) {
    if (box) box.textContent = error.message;
  }
}

async function nativeTest(mode) {
  if (!state.diagnosticsAdapter) return;
  if (!confirm(`Deye ${mode === "charge" ? "laden" : "ontladen"} testen met de maximale ingestelde waarden gedurende 60 seconden?`)) return;
  const box = $("#diagNativeResult");
  if (box) box.textContent = "Test starten…";
  try {
    const data = await api(`diagnostics/${encodeURIComponent(state.diagnosticsAdapter)}/native-test`, {
      method: "POST",
      body: { mode, duration_s: 60 },
    });
    if (box) box.textContent = JSON.stringify(data, null, 2) + "\n\nTest loopt; resultaat verschijnt automatisch.";
    const adapterId = state.diagnosticsAdapter;
    let attempts = 0;
    const timer = setInterval(async () => {
      attempts += 1;
      try {
        const status = await api(`diagnostics/${encodeURIComponent(adapterId)}/native-status`);
        if (status.test_result) {
          clearInterval(timer);
          if (box) box.textContent = JSON.stringify(status.test_result, null, 2);
        } else if (attempts >= 40) {
          clearInterval(timer);
        }
      } catch (error) {
        clearInterval(timer);
        if (box) box.textContent = error.message;
      }
    }, 3000);
  } catch (error) {
    if (box) box.textContent = error.message;
  }
}

async function stopRemoteMode() {
  if (!state.diagnosticsAdapter) return;
  if (!confirm("Remote Mode nu uitschakelen? Setpoint wordt 0 en Remote Mode wordt uitgeschakeld.")) return;
  const box = $("#diagRemoteResult");
  if (box) box.textContent = "Uitschakelen…";
  try {
    const data = await api(`diagnostics/${encodeURIComponent(state.diagnosticsAdapter)}/remote-stop`, { method: "POST" });
    if (box) box.textContent = JSON.stringify(data, null, 2);
  } catch (error) {
    if (box) box.textContent = error.message;
  }
}

async function readDeyeRegisters() {
  if (!state.diagnosticsAdapter) return;
  const address = Number($("#diagRegAddress")?.value || 1100);
  const count = Number($("#diagRegCount")?.value || 64);
  state.diagnosticsRegister.address = address;
  state.diagnosticsRegister.count = count;
  const result = $("#diagRegResult");
  result.textContent = "Lezen…";
  try {
    const data = await api(`diagnostics/${encodeURIComponent(state.diagnosticsAdapter)}/registers`, {
      method: "POST", body: { address, count },
    });
    state.diagnosticsRegister.result = JSON.stringify(data, null, 2);
    result.textContent = state.diagnosticsRegister.result;
  } catch (error) {
    state.diagnosticsRegister.result = error.message;
    result.textContent = error.message;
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
  state.diagnosticsRegister = { address: 1100, count: 64, result: "Nog niet uitgelezen." };
  $("#diagnosticsModal").classList.remove("hidden");
  $("#diagTitle").textContent = adapterId;
  $("#diagBody").innerHTML = `<p class="muted">Laden…</p>`;
  await refreshDiagnostics();
  startDiagnosticsTimer();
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
  $$("#configForm [data-config]").forEach((input) => {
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
      else if (["port", "baudrate", "default_profile_a", "max_current_a", "phases", "unit_id", "max_charge_w", "poll_interval_s", "stale_after_s"].includes(input.dataset.option)) value = Number(value);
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
const DEVICE_STEP_ORDER = ["category", "brand", "model", "connection", "review"];

async function loadDeviceSetup() {
  try {
    const data = await api("setup/categories");
    state.setup.categories = data.categories || [];
    if (!state.setup.category && state.setup.categories.length) {
      state.setup.category = state.setup.categories[0].id;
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
  return DEVICE_STEP_ORDER.indexOf(state.setup.step);
}

function renderDeviceWizard() {
  const setup = state.setup;
  if (!setup) return;
  const badge = $("#deviceWizardBadge");
  if (badge) badge.textContent = setup.editingAdapterId ? "Bewerken" : `Stap ${Math.max(1, deviceStepIndex() + 1)}`;
  const saveButton = $("#deviceSaveBtn");
  if (saveButton) saveButton.textContent = setup.editingAdapterId ? "Wijzigingen opslaan" : "Apparaat toevoegen";
  $$("#deviceWizard [data-device-panel]").forEach((panel) => panel.classList.toggle("active", panel.dataset.devicePanel === setup.step));
  $$("#deviceWizard [data-device-indicator]").forEach((item) => {
    const index = DEVICE_STEP_ORDER.indexOf(item.dataset.deviceIndicator);
    const current = deviceStepIndex();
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
    model.innerHTML = models.map((item) => `<option value="${esc(item.id)}" ${item.id === setup.model ? "selected" : ""}>${esc(item.name || item.model || item.id)}${item.verified === false ? " (experimenteel)" : ""}</option>`).join("");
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
  const transports = plugin.transports || [];
  if (!setup.transport && transports.length) setup.transport = transports[0].id;
  const isDeye = plugin.id === "deye";
  const isHomeWizard = plugin.id === "homewizard_p1";
  const isRaedian = plugin.id === "raedian";
  const isAlfen = plugin.id === "alfen";
  const isSerial = isRaedian && setup.transport === "rs485";
  const transportOptions = transports.map((item) => `<option value="${esc(item.id)}" ${item.id === setup.transport ? "selected" : ""}>${esc(item.label || item.id)}</option>`).join("");
  const port = setup.values.port || (transports.find((item) => item.id === setup.transport)?.default_port ?? (isDeye ? 8899 : 443));
  container.innerHTML = `
    ${!isSerial ? `<label><span>IP-adres / host</span><input type="text" id="deviceHost" value="${esc(setup.values.host || "")}" placeholder="192.168.1.50"></label>` : ""}
    ${transports.length ? `<label><span>Verbinding</span><select id="deviceTransport">${transportOptions}</select></label>` : ""}
    ${!isSerial ? `<label><span>Poort</span><input type="number" id="devicePort" value="${esc(port)}"></label>` : ""}
    ${isSerial ? `<label><span>Seriële poort</span><input type="text" id="deviceSerialPort" value="${esc(setup.values.device || "/dev/ttyUSB0")}" placeholder="/dev/ttyUSB0"></label><label><span>Baudrate</span><input type="number" id="deviceBaudrate" value="${esc(setup.values.baudrate || 9600)}"></label>` : ""}
    ${(isDeye || isRaedian || isAlfen) ? `<label><span>Unit ID</span><input type="number" id="deviceUnit" value="${esc(setup.values.unit_id || 1)}"></label>` : ""}
    ${isDeye ? `<label><span>Solarman logger-serial</span><input type="number" id="deviceSerial" value="${esc(setup.values.logger_serial || "")}" placeholder="alleen bij Solarman"></label>
    <label><span>Inverter netingang zekering/fase (A)</span><input type="number" step="0.1" id="deviceInverterGridFuse" value="${esc(setup.values.inverter_grid_fuse_a ?? 16)}"></label>
    <label><span>Inverter netingang limiet/fase (A)</span><input type="number" step="0.1" id="deviceInverterGridLimit" value="${esc(setup.values.inverter_grid_limit_a ?? 16)}"></label>
    <label><span>Inverter loaduitgang zekering/fase (A)</span><input type="number" step="0.1" id="deviceInverterLoadFuse" value="${esc(setup.values.inverter_load_fuse_a ?? 16)}"></label>
    <label><span>Inverter loaduitgang limiet/fase (A)</span><input type="number" step="0.1" id="deviceInverterLoadLimit" value="${esc(setup.values.inverter_load_limit_a ?? 16)}"></label>
    <label><span>Loaduitgang fasen</span><select id="deviceInverterLoadPhases"><option value="1" ${setup.values.inverter_load_phases === 1 ? "selected" : ""}>1-fase</option><option value="3" ${setup.values.inverter_load_phases !== 1 ? "selected" : ""}>3-fase</option></select></label>
    <label class="check-line"><input type="checkbox" id="deviceNativeControl" ${setup.values.native_control_enabled ? "checked" : ""}><span>Profiel read/write · native batterijsturing (experimenteel)</span></label>
    <label><span>Max. ontlaadstroom (A)</span><input type="number" step="1" id="deviceNativeMaxDischarge" value="${esc(setup.values.native_max_discharge_current_a ?? 100)}"></label>
    <label><span>Max. grid-laadstroom (A)</span><input type="number" step="1" id="deviceNativeGridCharge" value="${esc(setup.values.native_grid_charge_current_a ?? 60)}"></label>` : ""}
    ${isHomeWizard ? `<label><span>API-versie</span><select id="deviceApiVersion"><option value="1" ${setup.values.api_version === "1" ? "selected" : ""}>v1 · lokaal, geen token</option><option value="2" ${setup.values.api_version !== "1" ? "selected" : ""}>v2 · HTTPS + token</option></select></label>
    <label><span>API-token (v2)</span><input type="password" id="deviceToken" value="${esc(setup.values.token || "")}"></label>` : ""}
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
}

function collectDeviceConnection() {
  const setup = state.setup;
  setup.values = {
    ...setup.values,
    host: $("#deviceHost")?.value?.trim() || "",
    port: Number($("#devicePort")?.value || 0),
    transport: $("#deviceTransport")?.value || setup.transport || "",
    unit_id: Number($("#deviceUnit")?.value || 1),
    logger_serial: Number($("#deviceSerial")?.value || 0),
    device: $("#deviceSerialPort")?.value?.trim() || setup.values.device || "",
    baudrate: Number($("#deviceBaudrate")?.value || setup.values.baudrate || 9600),
    parity: setup.values.parity || "N",
    stopbits: setup.values.stopbits || 1,
    api_version: $("#deviceApiVersion")?.value || setup.values.api_version || "2",
    token: $("#deviceToken")?.value?.trim() || "",
    ct_as_grid_meter: setup.values.ct_as_grid_meter === true,
    inverter_grid_fuse_a: Number($("#deviceInverterGridFuse")?.value || setup.values.inverter_grid_fuse_a || 16),
    inverter_grid_limit_a: Number($("#deviceInverterGridLimit")?.value || setup.values.inverter_grid_limit_a || 16),
    inverter_load_fuse_a: Number($("#deviceInverterLoadFuse")?.value || setup.values.inverter_load_fuse_a || 16),
    inverter_load_limit_a: Number($("#deviceInverterLoadLimit")?.value || setup.values.inverter_load_limit_a || 16),
    inverter_load_phases: Number($("#deviceInverterLoadPhases")?.value || setup.values.inverter_load_phases || 3),
    native_control_enabled: $("#deviceNativeControl")?.checked === true,
    native_max_discharge_current_a: Number($("#deviceNativeMaxDischarge")?.value || setup.values.native_max_discharge_current_a || 100),
    native_grid_charge_current_a: Number($("#deviceNativeGridCharge")?.value || setup.values.native_grid_charge_current_a || 60),
    enabled: setup.values.enabled !== false,
  };
  return setup.values;
}

function renderDeviceReview() {
  const setup = state.setup;
  const container = $("#deviceReview");
  if (!container) return;
  const plugin = setup.plugin;
  const model = (plugin?.models || []).find((item) => item.id === setup.model);
  const category = setup.categories.find((item) => item.id === setup.category);
  container.innerHTML = `
    <div><span>Type</span><strong>${esc(category?.label || "—")}</strong></div>
    <div><span>Merk</span><strong>${esc(plugin?.name || "—")}</strong></div>
    <div><span>Model</span><strong>${esc(model?.name || model?.model || "—")}</strong></div>
    <div><span>Verbinding</span><strong>${esc(setup.transport || "—")}</strong></div>
    <div><span>Host</span><strong>${esc(setup.values.host || "—")}</strong></div>
    <div><span>Modus</span><strong>${model?.read_only ? "Alleen lezen" : "Standaard"}</strong></div>
  `;
  if (setup.editingAdapterId) {
    container.insertAdjacentHTML("beforeend", `<label class="check-line"><input type="checkbox" id="deviceEnabled" ${setup.values.enabled !== false ? "checked" : ""}><span>Adapter actief</span></label>`);
    $("#deviceEnabled")?.addEventListener("change", () => { state.setup.values.enabled = $("#deviceEnabled").checked; });
  }
  if (plugin?.id === "deye") {
    container.insertAdjacentHTML("beforeend", `<label class="check-line device-ct-option"><input type="checkbox" id="deviceCt" ${setup.values.ct_as_grid_meter ? "checked" : ""}><span>Externe CT-klemmen zitten direct na de hoofdzekeringen en mogen de P1 als netmeter vervangen.</span></label>
      <p class="form-note">Alleen aanvinken als de drie CT-klemmen volgens de Deye-handleiding op L1/L2/L3 na de hoofdzekeringen zijn geplaatst. De P1 blijft als fallback beschikbaar als de CT tijdelijk wegvalt.</p>`);
    $("#deviceCt")?.addEventListener("change", () => {
      state.setup.values.ct_as_grid_meter = $("#deviceCt").checked;
    });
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
  state.setup.values = { port: plugin.transports?.[0]?.default_port || (plugin.id === "deye" ? 8899 : 443), api_version: "1" };
  state.setup.step = "model";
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
    const model = options.profile || models[0]?.id || "";
    const transports = plugin.transports || [];
    const transport = adapter.type === "homewizard_p1"
      ? (options.api_version === "1" ? "v1" : "v2")
      : (options.transport || transports[0]?.id || "");
    const assets = (state.config.assets || []).filter((asset) => asset.adapter === adapterId);
    state.setup.editingAdapterId = adapterId;
    state.setup.plugin = plugin;
    state.setup.models = models;
    state.setup.model = model;
    state.setup.category = plugin.categories?.[0] || "hybrid_inverter";
    state.setup.transport = transport;
    state.setup.values = {
      host: options.host || "",
      port: options.port || (adapter.type === "homewizard_p1" ? (options.api_version === "1" ? 80 : 443) : (options.transport === "modbus_tcp" ? 502 : 8899)),
      unit_id: options.unit_id || 1,
      logger_serial: options.logger_serial || 0,
      device: options.device || "",
      baudrate: options.baudrate || 9600,
      parity: options.parity || "N",
      stopbits: options.stopbits || 1,
      token: options.token || "",
      api_version: options.api_version || "2",
      ct_as_grid_meter: options.ct_as_grid_meter === true,
      inverter_grid_fuse_a: options.inverter_grid_fuse_a || options.grid_fuse_a || 16,
      inverter_grid_limit_a: options.inverter_grid_limit_a || options.grid_limit_a || 16,
      inverter_load_fuse_a: options.inverter_load_fuse_a || options.load_fuse_a || 16,
      inverter_load_limit_a: options.inverter_load_limit_a || options.load_limit_a || 16,
      inverter_load_phases: options.inverter_load_phases || options.load_phases || 3,
      native_control_enabled: options.native_control_enabled === true,
      native_max_discharge_current_a: options.native_max_discharge_current_a ?? 100,
      native_grid_charge_current_a: options.native_grid_charge_current_a ?? 60,
      enabled: adapter.enabled !== false,
    };
    state.setup.assetNames = Object.fromEntries(assets.map((asset) => [asset.id, asset.name]));
    state.setup.step = "connection";
    renderDeviceWizard();
    $("#deviceWizard")?.scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (error) { toast(error.message, "err", 6000); }
}

async function previewDevice() {
  const setup = state.setup;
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
        logger_serial: values.logger_serial,
        device: values.device,
        baudrate: values.baudrate,
        parity: values.parity,
        stopbits: values.stopbits,
        token: values.token,
        api_version: values.api_version,
      },
    });
    if (!result.ok) {
      box.innerHTML = `<p class="muted">${esc(result.message || "Geen preview beschikbaar.")}</p>`;
      return;
    }
    const valuesHtml = Object.entries(result.values || {}).map(([key, value]) =>
      `<div><strong>${esc(num(value, 2))}</strong><span>${esc(key)}</span></div>`
    ).join("");
    const ctText = setup.plugin.id === "deye"
      ? (result.ct_available
        ? `<p class="muted">CT-registers gevonden; je kunt de CT-netmeter optie aanvinken.</p>`
        : `<p class="muted">Geen volledige CT-registers gevonden; de P1 blijft de netmeter.</p>`)
      : "";
    box.innerHTML = `<strong>Verbinding OK · ${esc(result.model || setup.model)}</strong><div class="preview-values">${valuesHtml}</div>${ctText}`;
  } catch (error) { box.innerHTML = `<p class="muted">${esc(error.message)}</p>`; }
}

async function saveDevice() {
  const setup = state.setup;
  const values = collectDeviceConnection();
  if (values.transport === "rs485" ? !values.device : !values.host) {
    toast(values.transport === "rs485" ? "Vul een seriële poort in." : "Vul een IP-adres of host in.", "err");
    return;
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
        profile: setup.model,
        transport: values.transport,
        host: values.host,
        port: values.port,
        unit_id: values.unit_id,
        logger_serial: values.logger_serial,
        device: values.device,
        baudrate: values.baudrate,
        parity: values.parity,
        stopbits: values.stopbits,
        token: values.token,
        api_version: values.api_version,
        ct_as_grid_meter: Boolean(values.ct_as_grid_meter),
        inverter_grid_fuse_a: values.inverter_grid_fuse_a,
        inverter_grid_limit_a: values.inverter_grid_limit_a,
        inverter_load_fuse_a: values.inverter_load_fuse_a,
        inverter_load_limit_a: values.inverter_load_limit_a,
        inverter_load_phases: values.inverter_load_phases,
        native_control_enabled: Boolean(values.native_control_enabled),
        native_max_discharge_current_a: values.native_max_discharge_current_a,
        native_grid_charge_current_a: values.native_grid_charge_current_a,
        enabled: values.enabled !== false,
        asset_names: state.setup.assetNames || {},
      },
    });
    toast(editing ? "Apparaat bijgewerkt; de adapter start direct." : `Apparaat toegevoegd als ${result.adapter_id}; de adapter start direct.`, "ok", 7000);
    await loadConfig();
    await loadDiscovery();
    renderSettings();
    state.setup.step = "category";
    state.setup.plugin = null;
    state.setup.values = {};
    state.setup.editingAdapterId = "";
    state.setup.assetNames = {};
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

function initSettings() {
  $$("#settingsNav button").forEach((button) => button.addEventListener("click", () => showSettingsSection(button.dataset.settings)));
  $("#configForm").addEventListener("submit", saveConfig);
  $("#saveConfigBtn").addEventListener("click", saveConfig);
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
      else if (target === "review") { state.setup.values = collectDeviceConnection(); state.setup.step = "review"; renderDeviceWizard(); }
      return;
    }
    const back = event.target.closest("[data-device-back]");
    if (back) { state.setup.step = back.dataset.deviceBack; renderDeviceWizard(); }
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
    if (auth.auth_required && !auth.authenticated && !auth.ingress) { showLogin(); return; }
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
  try { renderSettings(); } catch (error) { console.error("Instellingen:", error); }
  route();
  if (state.config && !state.config.setup_completed) {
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
