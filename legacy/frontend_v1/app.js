const API_BASE = "http://localhost:8000";

const el = (id) => document.getElementById(id);

const apiStatus = el("apiStatus");
const discoveryInfo = el("discoveryInfo");

const hostsBody = el("hostsBody");
const prettyOut = el("prettyOut");
const rawOut = el("rawOut");

const webUrl = el("webUrl");
const webRepeats = el("webRepeats");
const webTimeout = el("webTimeout");
const webSleep = el("webSleep");

el("apiBase").textContent = API_BASE;

let hosts = [];
let selected = new Set();

function timeStr(ts) {
    if (!ts) return "-";
    const d = new Date(ts * 1000);
    return d.toLocaleString();
}

function badge(online) {
    return online
        ? `<span class="badge ok">ONLINE</span>`
        : `<span class="badge bad">OFFLINE</span>`;
}

function setOutput(obj) {
    const raw = JSON.stringify(obj, null, 2);
    rawOut.textContent = raw;

    let view = "";

    if (obj?.ok === false || obj?.error) {
        view += "⚠️ Estado: ERROR/PARCIAL\n";
        if (obj.error) view += `- error: ${obj.error}\n`;
        if (obj.detail) view += `- detail: ${obj.detail}\n`;
        view += "\n";
    } else {
        view += "✅ Estado: OK\n\n";
    }

    // Vista especial para WebClient Test
    if (obj?.params?.url && obj?.results) {
        view += `🌐 URL: ${obj.params.url}\n`;
        view += `🔁 repeats: ${obj.params.repeats} | timeout_s: ${obj.params.timeout_s} | sleep_ms: ${obj.params.sleep_ms}\n\n`;

        view += "Resultados por host:\n";
        for (const r of obj.results) {
            const ip = r.ip || r.target;
            const ok = r.response?.ok;
            const outt = r.response?.data?.out || "";
            const err = r.response?.data?.err || r.response?.error || "";
            view += `- ${r.target} (${ip}) => ${ok ? "OK" : "FAIL"}\n`;
            if (outt) view += `  ${outt.trim().split("\n").join("\n  ")}\n`;
            if (err) view += `  err: ${String(err).trim()}\n`;
        }
        view += "\n";
    }

    view += "— JSON completo en pestaña JSON —\n";
    prettyOut.textContent = view;
}

async function fetchJSON(path, opts = {}) {
    const url = API_BASE + path;
    const r = await fetch(url, opts);
    const text = await r.text();
    let data;
    try { data = JSON.parse(text); } catch { data = { raw: text }; }
    if (!r.ok) throw new Error(`${r.status} ${r.statusText}: ${text}`);
    return data;
}

function renderHosts() {
    hostsBody.innerHTML = "";

    const onlineHosts = hosts.filter(h => h.online);

    // autoselect online si no hay selección
    if (selected.size === 0) {
        onlineHosts.forEach(h => selected.add(h.ip)); // usamos IP como key
    }

    for (const h of hosts) {
        const key = h.ip; // key por IP (porque name puede ser IP)
        const checked = selected.has(key) ? "checked" : "";
        const cpu = h.metrics?.cpu ?? "-";
        const ram = h.metrics?.ram ?? "-";
        const last = h.metrics?.ts ? timeStr(h.metrics.ts) : "-";

        const tr = document.createElement("tr");
        tr.innerHTML = `
      <td><input type="checkbox" data-host="${key}" ${checked} /></td>
      <td>${h.name ?? h.ip}</td>
      <td>${h.ip}</td>
      <td>${badge(h.online)}</td>
      <td>${cpu}</td>
      <td>${ram}</td>
      <td>${last}</td>
    `;
        hostsBody.appendChild(tr);
    }

    hostsBody.querySelectorAll('input[type="checkbox"]').forEach(cb => {
        cb.addEventListener("change", (e) => {
            const key = e.target.dataset.host;
            if (e.target.checked) selected.add(key);
            else selected.delete(key);
        });
    });
}

async function refresh() {
    try {
        apiStatus.textContent = "API: OK";
        apiStatus.style.color = "#91a4c7";

        const data = await fetchJSON("/hosts");
        hosts = data.hosts || [];
        discoveryInfo.textContent = `Último discovery: ${data.last_discovery || "—"} | Hosts: ${hosts.length}`;

        renderHosts();
    } catch (e) {
        apiStatus.textContent = "API: OFF";
        apiStatus.style.color = "#ff5c5c";
        setOutput({ ok: false, error: String(e) });
    }
}

function setBusy(btn, busy) {
    btn.disabled = busy;
    btn.textContent = busy ? "Ejecutando..." : btn.dataset.label;
}

async function discover() {
    const btn = el("btnDiscover");
    btn.dataset.label = btn.dataset.label || btn.textContent;
    setBusy(btn, true);

    try {
        const data = await fetchJSON("/discover", {
            method: "POST",
            headers: {"Content-Type":"application/json"},
            body: JSON.stringify({})
        });
        setOutput(data);
    } catch (e) {
        setOutput({ ok: false, error: String(e) });
    } finally {
        setBusy(btn, false);
        await refresh();
    }
}

async function runWebClient() {
    const btn = el("btnRunWeb");
    btn.dataset.label = btn.dataset.label || btn.textContent;
    setBusy(btn, true);

    try {
        const targets = Array.from(selected);
        if (targets.length === 0) {
            setOutput({ ok: false, error: "No hay hosts seleccionados." });
            return;
        }

        const url = String(webUrl.value || "").trim();
        if (!url.startsWith("http://") && !url.startsWith("https://")) {
            setOutput({ ok: false, error: "La URL debe empezar con http:// o https:// (ej: https://example.com)" });
            return;
        }

        const body = {
            targets,
            url,
            repeats: Number(webRepeats.value || 1),
            timeout_s: Number(webTimeout.value || 10),
            sleep_ms: Number(webSleep.value || 0),
        };

        const data = await fetchJSON("/run/webclient", {
            method: "POST",
            headers: {"Content-Type":"application/json"},
            body: JSON.stringify(body)
        });

        setOutput(data);
    } catch (e) {
        setOutput({ ok: false, error: String(e) });
    } finally {
        setBusy(btn, false);
        await refresh();
    }
}

async function restoreAll() {
    const btn = el("btnRestoreAll");
    btn.dataset.label = btn.dataset.label || btn.textContent;
    setBusy(btn, true);

    try {
        const targets = hosts.map(h => h.ip);
        const data = await fetchJSON("/restore/select", {
            method: "POST",
            headers: {"Content-Type":"application/json"},
            body: JSON.stringify({ targets })
        });
        setOutput(data);
    } catch (e) {
        setOutput({ ok: false, error: String(e) });
    } finally {
        setBusy(btn, false);
        await refresh();
    }
}

async function restoreSelected() {
    const btn = el("btnRestoreSel");
    btn.dataset.label = btn.dataset.label || btn.textContent;
    setBusy(btn, true);

    try {
        const targets = Array.from(selected);
        if (targets.length === 0) {
            setOutput({ ok: false, error: "No hay hosts seleccionados para restore." });
            return;
        }

        const data = await fetchJSON("/restore/select", {
            method: "POST",
            headers: {"Content-Type":"application/json"},
            body: JSON.stringify({ targets })
        });

        setOutput(data);
    } catch (e) {
        setOutput({ ok: false, error: String(e) });
    } finally {
        setBusy(btn, false);
        await refresh();
    }
}

// Tabs
document.querySelectorAll(".tab").forEach(t => {
    t.addEventListener("click", () => {
        document.querySelectorAll(".tab").forEach(x => x.classList.remove("active"));
        t.classList.add("active");
        const tab = t.dataset.tab;
        if (tab === "pretty") { prettyOut.classList.remove("hidden"); rawOut.classList.add("hidden"); }
        else { rawOut.classList.remove("hidden"); prettyOut.classList.add("hidden"); }
    });
});

// Buttons
el("btnRefresh").addEventListener("click", refresh);
el("btnDiscover").addEventListener("click", discover);
el("btnRunWeb").addEventListener("click", runWebClient);
el("btnRestoreAll").addEventListener("click", restoreAll);
el("btnRestoreSel").addEventListener("click", restoreSelected);

// init
refresh();
setInterval(refresh, 5000);
