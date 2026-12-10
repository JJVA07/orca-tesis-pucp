"use strict";
const $ = id => document.getElementById(id);
let CFG = {}, HOSTS = [], JOB = null, CUR = null;
const sel = new Set();

function toast(m) { const t = $("toast"); t.textContent = m; t.classList.add("on"); setTimeout(() => t.classList.remove("on"), 3500); }
let CSRF = "";
async function api(path, body, method) {
  const m = method || (body ? "POST" : "GET");
  const h = { "Content-Type": "application/json" };
  if (m !== "GET") h["X-CSRF-Token"] = CSRF;
  const r = await fetch(path, { method: m, credentials: "same-origin", headers: h, body: body ? JSON.stringify(body) : undefined });
  if (r.status === 401) { showLogin(); throw new Error("Sesión cerrada: vuelva a ingresar"); }
  const ct = r.headers.get("content-type") || "";
  const data = ct.includes("json") ? await r.json() : await r.text();
  if (!r.ok) throw new Error((data && data.detail) || r.statusText);
  return data;
}
function showLogin() { $("login").classList.remove("hidden"); $("lgPass").value = ""; $("lgPass").focus(); }
$("loginForm").onsubmit = async ev => {
  ev.preventDefault(); $("lgErr").textContent = "";
  try {
    const r = await fetch("/auth/login", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ user: $("lgUser").value.trim(), password: $("lgPass").value }) });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) { $("lgErr").textContent = d.detail || "No se pudo ingresar"; $("lgPass").value = ""; return; }
    CSRF = d.csrf; $("who").textContent = d.user; $("login").classList.add("hidden"); $("lgPass").value = ""; start();
  } catch (e) { $("lgErr").textContent = "Sin conexión con el orquestador"; }
};
$("btnLogout").onclick = async () => { try { await api("/auth/logout", {}); } catch (e) {} location.reload(); };
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const ipNum = ip => ip.split(".").reduce((a, b) => a * 256 + (+b), 0);

/* ---------- 1. SUT + sonda ---------- */
async function refreshSut() {
  try {
    const s = await api("/sut/status");
    const f = (el, up, txt) => { $(el).innerHTML = `<span class="${up ? "up" : "down"}">● ${up ? "activo" : "detenido"}</span>`; $(el.replace("State", "Info")).textContent = txt; };
    f("sutState", s.sut.up, `${s.host}:${s.sut.port} · ${s.sut.has_small ? "small.html" : "falta small.html"} · ${s.sut.has_video ? "video" : "sin video"}`);
    f("probeState", s.probe.up, `${s.host}:${s.probe.port}` + (s.probe.configured ? "" : " · falta PROBE_API_KEY"));
    if (s.iperf) f("iperfState", s.iperf.up > 0, s.iperf.installed ? `${s.iperf.up} de ${s.iperf.wanted} activos · puertos ${s.iperf.first_port}–${s.iperf.first_port + s.iperf.wanted - 1}` : "iperf3 no está instalado en esta laptop");
    $("orchState").textContent = "orquestador conectado"; $("orchState").className = "pill ok";
  } catch (e) { $("orchState").textContent = "sin conexión"; $("orchState").className = "pill bad"; }
}
$("btnSutStart").onclick = async () => { try { const r = await api("/sut/start", { what: "all" }); toast(Object.values(r.result).join(" · ")); refreshSut(); } catch (e) { toast(e.message); } };
$("btnSutStop").onclick = async () => { try { await api("/sut/stop", { what: "all" }); refreshSut(); } catch (e) { toast(e.message); } };

/* ---------- 2. agentes ---------- */
function renderHosts() {
  const tb = $("hosts").querySelector("tbody");
  tb.innerHTML = HOSTS.map((h, i) => `<tr><td><input type="checkbox" data-ip="${h.ip}" ${sel.has(h.ip) ? "checked" : ""} ${h.online ? "" : "disabled"}></td>
    <td>${i + 1}</td><td>${h.ip}</td><td>${esc(h.name)}</td><td>${esc(h.os)}</td>
    <td><span class="dot ${!h.online ? "off" : h.busy ? "busy" : "on"}"></span>${!h.online ? "sin respuesta" : h.busy ? "ocupado" : "listo"}</td></tr>`).join("");
  tb.querySelectorAll("input").forEach(c => c.onchange = () => { c.checked ? sel.add(c.dataset.ip) : sel.delete(c.dataset.ip); counts(); });
  counts();
}
function counts() {
  const on = HOSTS.filter(h => h.online).length;
  $("hostSummary").textContent = HOSTS.length ? `${on} en línea de ${HOSTS.length} encontrados` : "";
  $("selCount").textContent = `${sel.size} clientes seleccionados`;
}
function setHosts(list) { const first = !sel.size; HOSTS = list.sort((a, b) => ipNum(a.ip) - ipNum(b.ip)); if (first) HOSTS.forEach(h => { if (h.online) sel.add(h.ip); }); renderHosts(); }
$("btnDiscover").onclick = async () => {
  $("btnDiscover").disabled = true; $("hostSummary").textContent = "buscando…";
  try { const r = await api("/discover", { cidrs: [$("cidr").value.trim()], max_workers: 128 });
    sel.clear(); setHosts(r.found.map(h => ({ ...h, online: true }))); toast(`${r.found.length} agentes encontrados`);
  } catch (e) { toast(e.message); } finally { $("btnDiscover").disabled = false; }
};
async function refreshHosts() { try { const r = await api("/hosts"); if (r.hosts.length) setHosts(r.hosts); } catch (e) {} }
$("btnSelAll").onclick = () => { HOSTS.filter(h => h.online).forEach(h => sel.add(h.ip)); renderHosts(); };
$("btnSelNone").onclick = () => { sel.clear(); renderHosts(); };

$("btnDeployUb").onclick = async () => {
  const hosts = $("ubHosts").value.split(/[,\s]+/).filter(Boolean);
  if (!hosts.length || !$("ubPass").value) return toast("Indique IPs y contraseña");
  $("deployOut").classList.remove("hidden"); $("deployOut").textContent = `Instalando en ${hosts.length} equipos… (puede tardar varios minutos)`;
  try { const r = await api("/deploy/ubuntu", { hosts, user: $("ubUser").value, password: $("ubPass").value });
    $("deployOut").textContent = r.results.map(x => `${x.ok ? "OK    " : "FALLO "} ${x.ip}\n${x.ok ? "" : "   " + x.out.split("\n").slice(-3).join("\n   ")}`).join("\n");
    $("ubPass").value = ""; refreshHosts();
  } catch (e) { $("deployOut").textContent = e.message; }
};
let WINCMD = "";
function showWin(r) { WINCMD = r.short_win || r.command; $("winCmd").textContent = r.command; $("winShort").textContent = r.short_win || "—"; $("ubShort").textContent = r.short_ubuntu || "—"; $("tokInfo").textContent = `código válido por ${r.expires_in_min} min`; }
async function loadWinCmd() { try { showWin(await api("/deploy/windows_cmd")); } catch (e) {} }
$("btnRotate").onclick = async () => { try { showWin(await api("/deploy/enroll_rotate", {})); toast("Código nuevo generado; el anterior ya no sirve"); } catch (e) { toast(e.message); } };
$("btnCopyWin").onclick = async () => { try { await navigator.clipboard.writeText(WINCMD); toast("Comando copiado"); } catch (e) { toast("No se pudo copiar"); } };

/* ---------- 3. escenario ---------- */
const PARAMS = {
  http_load: () => [["url", "URL", CFG.http_url], ["requests", "Solicitudes por cliente", 10000], ["concurrency", "Concurrencia", 5]],
  stream_client: () => [["url", "URL del video", CFG.stream_url], ["duration", "Duración (s)", 30], ["bitrate_mbps", "Bitrate (Mbps)", 20], ["startup_buffer_s", "Buffer de inicio (s)", 2], ["rebuffer_buffer_s", "Buffer de rebuffer (s)", 2], ["max_buffer_s", "Buffer máximo (s)", 10]],
  cpu_stress: () => [["duration", "Duración (s)", 30], ["workers", "Hilos", 1], ["level", "Nivel (etiqueta)", "medio"]],
  net_test: () => [["server", "Servidor iperf3", CFG.sut_host], ["port", "Puerto inicial (cada PC usa uno distinto)", 5201], ["duration", "Duración (s)", 20], ["protocol", "Protocolo (tcp o udp)", "tcp"], ["bitrate", "Tasa por PC (vacío = máxima en TCP; ej. 10M en UDP)", ""]],
};
const HELP = {
  http_load: "Cada PC pide la página de prueba muchas veces a la vez. Mide solicitudes por segundo, tiempos de respuesta (p50/p95/p99) y errores.",
  stream_client: "Cada PC reproduce el video de prueba como un reproductor (con búfer). Mide Mbps por sesión, tiempo de inicio y cortes.",
  cpu_stress: "Ocupa el procesador de cada PC durante un tiempo. Sirve para ver cuánta carga genera y soporta cada equipo. Ajuste «Hilos» en opciones avanzadas.",
  net_test: "Mide la red entre cada PC y esta laptop con iperf3. Requiere los servidores iperf3 encendidos (paso 1). Para UDP escriba udp y una tasa, por ejemplo 10M.",
};
function renderParams() {
  $("kindHelp").textContent = HELP[$("kind").value];
  $("params").innerHTML = PARAMS[$("kind").value]().map(([k, l, v]) => `<label>${l}<input data-p="${k}" value="${esc(v)}"></label>`).join("");
  const d = new Date().toISOString().slice(0, 10).replace(/-/g, "");
  $("sid").value = ({ http_load: "http", stream_client: "stream", cpu_stress: "cpu", net_test: "red" })[$("kind").value] + "_" + d;
}
$("kind").onchange = renderParams;
function collectParams() {
  const o = {}; $("params").querySelectorAll("input").forEach(i => { const v = i.value.trim(); if (v === "" && i.dataset.p === "bitrate") return; o[i.dataset.p] = v !== "" && !isNaN(v) && !["level", "bitrate"].includes(i.dataset.p) ? Number(v) : v; }); return o;
}
$("btnRun").onclick = async () => {
  const targets = HOSTS.filter(h => h.online && sel.has(h.ip)).map(h => h.ip);
  const stages = $("stages").value.split(/[,\s]+/).filter(Boolean).map(Number);
  if (!targets.length) return toast("Marque las PCs en el paso 2");
  if (stages.some(n => !n || n > targets.length)) return toast(`Etapas inválidas: hay ${targets.length} clientes`);
  try {
    const r = await api("/jobs", { kind: $("kind").value, scenario_id: $("sid").value.trim(), targets, stages, reps: +$("reps").value, pause_s: +$("pause").value, use_probe: $("useProbe").checked, params: collectParams() });
    JOB = r.job_id; $("btnRun").disabled = true; $("btnAbort").disabled = false; pollJob();
  } catch (e) { toast(e.message); }
};
$("btnAbort").onclick = async () => { if (JOB) { try { await api(`/jobs/${JOB}/abort`, {}); toast("Abortando…"); } catch (e) { toast(e.message); } } };
async function pollJob() {
  if (!JOB) return;
  try {
    const j = (await api(`/jobs/${JOB}`)).job;
    const p = j.progress; $("bar").style.width = (p.total ? 100 * p.done / p.total : 0) + "%";
    $("jobLine").textContent = `${j.scenario_id} · ${j.current || ""} · ${p.done}/${p.total} · ${j.state}`;
    $("jobLog").textContent = j.log.join("\n"); $("jobLog").scrollTop = 1e9;
    if (j.state !== "running") {
      $("btnRun").disabled = false; $("btnAbort").disabled = true; JOB = null; loadScenarios(); refreshHosts(); toast(`Escenario ${j.state === "done" ? "terminado" : j.state}`); return;
    }
  } catch (e) {}
  setTimeout(pollJob, 1500);
}


/* ---------- gráficos (SVG puro, fondo blanco, listos para pegar en el documento) ---------- */
const PAL = ["#1f6feb", "#d9730d", "#12805c", "#8250df"];
function niceMax(v) { if (!(v > 0)) return 1; const p = Math.pow(10, Math.floor(Math.log10(v))); const m = v / p; return (m <= 1 ? 1 : m <= 2 ? 2 : m <= 5 ? 5 : 10) * p; }
const fmtN = v => Math.abs(v) >= 100 ? Math.round(v).toString() : (Math.round(v * 100) / 100).toString();
function frame(W, H, title, inner) {
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" font-family="Arial,Helvetica,sans-serif">
  <rect width="${W}" height="${H}" fill="#fff"/><text x="${W / 2}" y="24" text-anchor="middle" font-size="15" font-weight="700" fill="#14213d">${esc(title)}</text>${inner}</svg>`;
}
function axes(W, H, L, R, T, B, ymax, yLabel, xLabel, ticks) {
  let g = "";
  for (let i = 0; i <= 5; i++) {
    const y = H - B - (H - B - T) * i / 5, v = ymax * i / 5;
    g += `<line x1="${L}" x2="${W - R}" y1="${y}" y2="${y}" stroke="#e3e6ec"/><text x="${L - 8}" y="${y + 4}" text-anchor="end" font-size="11" fill="#555">${fmtN(v)}</text>`;
  }
  g += `<line x1="${L}" x2="${W - R}" y1="${H - B}" y2="${H - B}" stroke="#888"/><line x1="${L}" x2="${L}" y1="${T}" y2="${H - B}" stroke="#888"/>`;
  g += ticks;
  g += `<text x="${(L + W - R) / 2}" y="${H - 8}" text-anchor="middle" font-size="12" fill="#333">${esc(xLabel)}</text>`;
  g += `<text transform="translate(16,${(T + H - B) / 2}) rotate(-90)" text-anchor="middle" font-size="12" fill="#333">${esc(yLabel)}</text>`;
  return g;
}
function legend(series, W) {
  if (series.length < 2) return "";
  let x = 70, o = "";
  series.forEach((s, i) => { o += `<rect x="${x}" y="36" width="12" height="3" fill="${s.color || PAL[i]}"/><text x="${x + 17}" y="41" font-size="11" fill="#333">${esc(s.name)}</text>`; x += 30 + s.name.length * 6.5; });
  return o;
}
function lineChart({ title, xLabel, yLabel, xs, series }) {
  const W = 640, H = 380, L = 66, R = 24, T = 52, B = 54;
  const all = series.flatMap(s => s.ys.concat(s.hi || [])).filter(v => v !== null && v !== undefined);
  if (!all.length) return "";
  const ymax = niceMax(Math.max(...all) * 1.08), xmax = Math.max(...xs) * 1.04;
  const X = x => L + (W - L - R) * x / xmax, Y = y => H - B - (H - B - T) * y / ymax;
  let ticks = xs.map(x => `<line x1="${X(x)}" x2="${X(x)}" y1="${H - B}" y2="${H - B + 4}" stroke="#888"/><text x="${X(x)}" y="${H - B + 17}" text-anchor="middle" font-size="11" fill="#555">${x}</text>`).join("");
  let g = axes(W, H, L, R, T, B, ymax, yLabel, xLabel, ticks);
  series.forEach((s, i) => {
    const col = s.color || PAL[i], pts = xs.map((x, k) => [x, s.ys[k]]).filter(p => p[1] !== null && p[1] !== undefined);
    if (s.lo && s.hi) xs.forEach((x, k) => { if (s.lo[k] != null && s.hi[k] != null) g += `<line x1="${X(x)}" x2="${X(x)}" y1="${Y(s.lo[k])}" y2="${Y(s.hi[k])}" stroke="${col}" stroke-width="2" opacity=".45"/><line x1="${X(x) - 5}" x2="${X(x) + 5}" y1="${Y(s.hi[k])}" y2="${Y(s.hi[k])}" stroke="${col}" opacity=".45"/><line x1="${X(x) - 5}" x2="${X(x) + 5}" y1="${Y(s.lo[k])}" y2="${Y(s.lo[k])}" stroke="${col}" opacity=".45"/>`; });
    g += `<polyline fill="none" stroke="${col}" stroke-width="2.4" points="${pts.map(p => X(p[0]) + "," + Y(p[1])).join(" ")}"/>`;
    pts.forEach(p => { g += `<circle cx="${X(p[0])}" cy="${Y(p[1])}" r="4" fill="${col}"/>`; if (series.length === 1) g += `<text x="${X(p[0])}" y="${Y(p[1]) - 9}" text-anchor="middle" font-size="11" font-weight="700" fill="${col}">${fmtN(p[1])}</text>`; });
  });
  return frame(W, H, title, g + legend(series, W));
}
function barChart({ title, xLabel, yLabel, labels, values, color }) {
  const W = 640, H = 360, L = 66, R = 24, T = 52, B = 54;
  const v2 = values.filter(v => v !== null && v !== undefined); if (!v2.length) return "";
  const ymax = niceMax(Math.max(...v2) * 1.1), n = labels.length, bw = Math.min(70, (W - L - R) / n * 0.6);
  const cx = i => L + (W - L - R) * (i + 0.5) / n, Y = y => H - B - (H - B - T) * y / ymax;
  let ticks = labels.map((l, i) => `<text x="${cx(i)}" y="${H - B + 17}" text-anchor="middle" font-size="11" fill="#555">${esc(l)}</text>`).join("");
  let g = axes(W, H, L, R, T, B, ymax, yLabel, xLabel, ticks);
  values.forEach((v, i) => { if (v == null) return; g += `<rect x="${cx(i) - bw / 2}" y="${Y(v)}" width="${bw}" height="${H - B - Y(v)}" fill="${color || PAL[0]}" rx="2"/><text x="${cx(i)}" y="${Y(v) - 6}" text-anchor="middle" font-size="11" font-weight="700" fill="#14213d">${fmtN(v)}</text>`; });
  return frame(W, H, title, g);
}
function addChart(host, svg, name) {
  if (!svg) return;
  const d = document.createElement("div"); d.className = "chartbox"; d.innerHTML = svg + `<button class="ghost">PNG</button>`;
  d.querySelector("button").onclick = () => {
    const el = d.querySelector("svg"), w = +el.getAttribute("width"), h = +el.getAttribute("height");
    const img = new Image(); img.onload = () => { const c = document.createElement("canvas"); c.width = w * 2; c.height = h * 2; const x = c.getContext("2d"); x.scale(2, 2); x.drawImage(img, 0, 0);
      c.toBlob(b => { const a = document.createElement("a"); a.href = URL.createObjectURL(b); a.download = name + ".png"; a.click(); }); };
    img.src = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(new XMLSerializer().serializeToString(el));
  };
  host.appendChild(d);
}
function repCharts(sid, op, s) {
  const h = $("repCharts"); h.innerHTML = "";
  const labels = s.per_repetition_totals.map((_, i) => "Rep. " + (i + 1));
  addChart(h, barChart({ title: `${s.metric_label} por repetición`, xLabel: "Repetición", yLabel: s.metric_label, labels, values: s.per_repetition_totals }), sid + "_repeticiones");
  const l = s.pooled_latency_stats;
  if (l) addChart(h, barChart({ title: "Latencia por percentil (todas las solicitudes)", xLabel: "Percentil", yLabel: "Latencia (ms)", labels: ["p50", "p95", "p99", "media"], values: [l.p50_ms, l.p95_ms, l.p99_ms, l.mean_ms], color: PAL[1] }), sid + "_latencia");
}
function sweepGroups(list) {
  const g = {};
  list.forEach(s => { const m = s.scenario_id.match(/^(.*)_n(\d+)(.*)$/); if (!m) return; const base = m[1] + m[3]; (g[base] = g[base] || { op: s.op_type, pts: [] }).pts.push({ n: +m[2], sid: s.scenario_id }); });
  Object.values(g).forEach(x => x.pts.sort((a, b) => a.n - b.n));
  return Object.fromEntries(Object.entries(g).filter(([, x]) => x.pts.length >= 2));
}
let SWEEPS = {};
function fillSweeps(list) {
  SWEEPS = sweepGroups(list);
  $("sweepSel").innerHTML = Object.entries(SWEEPS).map(([b, x]) => `<option value="${esc(b)}">${esc(b)} · ${x.op} · ${x.pts.map(p => p.n).join("/")} clientes</option>`).join("") || "<option value=''>(sin series de 2 o más etapas)</option>";
}
$("btnSweep").onclick = async () => {
  const b = $("sweepSel").value, g = SWEEPS[b]; if (!g) return toast("No hay serie para graficar");
  const host = $("sweepCharts"); host.innerHTML = "";
  const rows = (await Promise.all(g.pts.map(async p => { try { return { n: p.n, s: (await api(`/summary/${encodeURIComponent(p.sid)}?op=${g.op}`)).summary }; } catch (e) { return null; } }))).filter(Boolean);
  if (rows.length < 2) return toast("Faltan resultados");
  const xs = rows.map(r => r.n), pick = f => rows.map(r => { try { const v = f(r.s); return v === undefined ? null : v; } catch (e) { return null; } });
  const x = "Clientes simultáneos (PCs)";
  addChart(host, lineChart({ title: "Rendimiento total vs. número de clientes", xLabel: x, yLabel: rows[0].s.metric_label, xs, series: [{ name: "media (barra = mín–máx)", ys: pick(s => s.throughput_mean), lo: pick(s => s.throughput_min), hi: pick(s => s.throughput_max) }] }), b + "_rendimiento");
  if (g.op === "http_load") {
    addChart(host, lineChart({ title: "Latencia vs. número de clientes", xLabel: x, yLabel: "Latencia (ms)", xs, series: [{ name: "p50", ys: pick(s => s.pooled_latency_stats.p50_ms) }, { name: "p95", ys: pick(s => s.pooled_latency_stats.p95_ms) }, { name: "p99", ys: pick(s => s.pooled_latency_stats.p99_ms) }] }), b + "_latencia");
    addChart(host, lineChart({ title: "Variabilidad entre repeticiones (CV)", xLabel: x, yLabel: "CV (%)", xs, series: [{ name: "CV", ys: pick(s => s.throughput_cv_pct) }] }), b + "_cv");
  }
  if (g.op === "stream_client") {
    addChart(host, lineChart({ title: "Calidad de experiencia vs. número de clientes", xLabel: x, yLabel: "Stalls totales", xs, series: [{ name: "stalls totales", ys: pick(s => s.qoe.stalls_total) }] }), b + "_stalls");
    addChart(host, lineChart({ title: "Tiempo de inicio de reproducción", xLabel: x, yLabel: "Inicio medio (s)", xs, series: [{ name: "inicio medio", ys: pick(s => s.qoe.startup_mean_s) }, { name: "inicio máximo", ys: pick(s => s.qoe.startup_max_s) }] }), b + "_inicio");
  }
  if (rows.some(r => r.s.server_probe)) {
    addChart(host, lineChart({ title: "Recursos del servidor (sonda) vs. clientes", xLabel: x, yLabel: "Uso (%)", xs, series: [{ name: "CPU media", ys: pick(s => s.server_probe.cpu_avg_pct) }, { name: "CPU máxima", ys: pick(s => s.server_probe.cpu_max_pct) }, { name: "RAM media", ys: pick(s => s.server_probe.mem_avg_pct) }] }), b + "_servidor");
    addChart(host, lineChart({ title: "Tráfico de red del servidor vs. clientes", xLabel: x, yLabel: "Mbps", xs, series: [{ name: "enviado", ys: pick(s => s.server_probe.net_tx_mbps) }, { name: "recibido", ys: pick(s => s.server_probe.net_rx_mbps) }] }), b + "_red");
  }
  if (rows.some(r => r.s.clients_resources && r.s.clients_resources.cpu_avg_pct != null))
    addChart(host, lineChart({ title: "Recursos de los clientes (agentes) vs. clientes", xLabel: x, yLabel: "Uso (%)", xs, series: [{ name: "CPU media por PC", ys: pick(s => s.clients_resources.cpu_avg_pct) }, { name: "CPU máx. de un PC", ys: pick(s => s.clients_resources.cpu_max_pct) }, { name: "RAM media por PC", ys: pick(s => s.clients_resources.mem_avg_pct) }] }), b + "_clientes");
  host.scrollIntoView({ behavior: "smooth" });
};

/* ---------- 4. resultados ---------- */
async function loadScenarios() {
  try {
    const r = await api("/scenarios"); $("dbName").textContent = "base: " + r.db;
    $("scen").querySelector("tbody").innerHTML = r.scenarios.map(s => `<tr><td>${esc(s.scenario_id)}</td><td>${s.op_type}</td><td>${s.runs}</td><td>${s.ts.replace("T", " ")}</td><td><button class="ghost" data-s="${esc(s.scenario_id)}" data-o="${s.op_type}">Ver</button></td></tr>`).join("");
    $("scen").querySelectorAll("button").forEach(b => b.onclick = () => showSummary(b.dataset.s, b.dataset.o));
    fillSweeps(r.scenarios);
  } catch (e) {}
}
const kpi = (v, l, u = "") => (v === null || v === undefined) ? "" : `<div class="kpi"><b>${v}${u}</b><span>${l}</span></div>`;
async function showSummary(sid, op) {
  try {
    const s = (await api(`/summary/${encodeURIComponent(sid)}?op=${op}`)).summary; CUR = { sid, op };
    $("sumBox").classList.remove("hidden"); $("sumTitle").textContent = `${sid} (${op}) · ${s.n_repetitions} repeticiones`;
    let h = kpi(s.throughput_mean, s.metric_label) + kpi(s.throughput_cv_pct, "CV entre repeticiones", " %") + kpi(s.n_host_failures, "fallos de cliente");
    const l = s.pooled_latency_stats; if (l) h += kpi(l.p50_ms, "p50", " ms") + kpi(l.p95_ms, "p95", " ms") + kpi(l.p99_ms, "p99", " ms");
    const q = s.qoe; if (q) h += kpi(q.client_sessions, "sesiones") + kpi(q.stalls_total, "stalls totales") + kpi(q.startup_mean_s, "inicio medio", " s") + kpi(q.rebuffer_ratio_mean, "rebuffer ratio");
    if (s.cpu_avg_mean_across_reps !== undefined) h += kpi(s.cpu_avg_mean_across_reps, "CPU media de clientes", " %");
    const sp = s.server_probe; if (sp) h += `<div class="kpi h">Servidor (sonda, ${sp.n} mediciones)</div>` + kpi(sp.cpu_avg_pct, "CPU media", " %") + kpi(sp.cpu_max_pct, "CPU máxima", " %") + kpi(sp.mem_avg_pct, "RAM media", " %") + kpi(sp.net_tx_mbps, "Red enviada", " Mbps") + kpi(sp.net_rx_mbps, "Red recibida", " Mbps");
    const cr = s.clients_resources; if (cr && cr.cpu_avg_pct !== null) h += `<div class="kpi h">Clientes (agentes)</div>` + kpi(cr.cpu_avg_pct, "CPU media por PC", " %") + kpi(cr.cpu_max_pct, "CPU máxima de un PC", " %") + kpi(cr.mem_avg_pct, "RAM media por PC", " %");
    $("kpis").innerHTML = h; repCharts(sid, op, s); $("sumBox").scrollIntoView({ behavior: "smooth" });
  } catch (e) { toast(e.message); }
}
$("btnCsv").onclick = async () => {
  if (!CUR) return;
  try { const t = await api(`/export/${encodeURIComponent(CUR.sid)}?op=${CUR.op}`);
    const a = document.createElement("a"); a.href = URL.createObjectURL(new Blob([t], { type: "text/csv" })); a.download = CUR.sid + ".csv"; a.click();
  } catch (e) { toast(e.message); }
};
$("btnRefresh").onclick = loadScenarios;

/* ---------- 5. retirar ---------- */
$("btnRetire").onclick = async () => {
  const targets = HOSTS.filter(h => sel.has(h.ip)).map(h => h.ip);
  if (!targets.length) return toast("No hay agentes seleccionados");
  if (!confirm(`Se terminarán ${targets.length} agentes${$("purge").checked ? " y se borrará su carpeta" : ""}. ¿Continuar?`)) return;
  $("retireOut").classList.remove("hidden"); $("retireOut").textContent = "Retirando…";
  try { const r = await api("/ops/shutdown", { targets, purge: $("purge").checked });
    const ok = r.results.filter(x => x.response.ok).length;
    $("retireOut").textContent = `Orden aceptada por ${ok}/${targets.length} agentes.\nSiguen respondiendo: ${r.still_online.length ? r.still_online.join(", ") : "ninguno"}`;
    setTimeout(refreshHosts, 3000);
  } catch (e) { $("retireOut").textContent = e.message; }
};
/* ---------- inicio ---------- */
async function start() {
  try { CFG = (await api("/config")); } catch (e) { return; }
  const sc = CFG.security || {};
  $("secState").textContent = (sc.panel_https ? "🔒 HTTPS" : "⚠ sin HTTPS") + " · " + (sc.agent_tls ? "agentes cifrados" : "agentes sin cifrar") + (sc.agent_key_mode === "per_agent" ? " · clave por PC" : "");
  $("secState").className = "pill " + (sc.panel_https && sc.agent_tls ? "ok" : "bad");
  $("cidr").value = CFG.cidr_default; renderParams(); loadWinCmd(); refreshSut(); refreshHosts(); loadScenarios();
  if (!window._sutTimer) window._sutTimer = setInterval(refreshSut, 6000);
}
(async function () {
  try { const me = await api("/auth/me"); CSRF = me.csrf; $("who").textContent = me.user; start(); } catch (e) { showLogin(); }
})();
