# Prototipo v1 (historico): orquestador con descubrimiento de agentes en el puerto 9100
# y envio de comandos libres {"cmd": ...}. Reemplazado por orchestrator/ (operaciones cerradas).
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, HttpUrl
from typing import List, Dict, Any, Optional
import requests
import time
import uuid
import datetime
import socket
import ipaddress
import subprocess
from concurrent.futures import ThreadPoolExecutor, as_completed

app = FastAPI(title="ORCA Orchestrator (Dynamic Discovery)", version="2.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

AGENT_PORT = 9100
AGENT_GET_TIMEOUT = 1.2
AGENT_POST_TIMEOUT = 5.0

# Cache de hosts detectados (dinámico)
HOST_CACHE: Dict[str, Dict[str, Any]] = {}  # key = ip, value = info
LAST_DISCOVERY: Optional[str] = None

def now_iso() -> str:
    return datetime.datetime.now().isoformat(timespec="seconds")

def agent_url(ip: str, port: int = AGENT_PORT) -> str:
    return f"http://{ip}:{port}"

def safe_get(ip: str, path: str, timeout: float) -> Dict[str, Any]:
    url = agent_url(ip) + path
    try:
        r = requests.get(url, timeout=timeout)
        return {"ok": r.ok, "status_code": r.status_code, "data": r.json() if r.text else {}, "url": url}
    except Exception as e:
        return {"ok": False, "error": str(e), "url": url}

def safe_post(ip: str, path: str, payload: Dict[str, Any], timeout: float) -> Dict[str, Any]:
    url = agent_url(ip) + path
    try:
        r = requests.post(url, json=payload, timeout=timeout)
        return {"ok": r.ok, "status_code": r.status_code, "data": r.json() if r.text else {}, "url": url}
    except Exception as e:
        return {"ok": False, "error": str(e), "url": url}

def get_local_ipv4_candidates() -> List[str]:
    """
    Retorna IPs IPv4 locales que sirvan para inferir subredes.
    En Windows, usamos un truco simple: socket para obtener IP principal.
    (Más adelante lo refinamos si quieres multi-interfaz).
    """
    ips = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        # No importa si 8.8.8.8 bloquea; solo se usa para elegir interfaz
        s.connect(("8.8.8.8", 80))
        ips.append(s.getsockname()[0])
        s.close()
    except:
        pass
    # fallback
    try:
        hostname = socket.gethostname()
        ips += socket.gethostbyname_ex(hostname)[2]
    except:
        pass

    # filtrar loopback y duplicados
    out = []
    for ip in ips:
        if ip.startswith("127."):
            continue
        if ip not in out:
            out.append(ip)
    return out

def build_default_cidrs(local_ips: List[str]) -> List[ipaddress.IPv4Network]:
    """
    Asume /24 por simplicidad (es lo típico en LAN).
    Si tu red fuera /23 o /16, luego lo afinamos con netmask real.
    """
    cidrs = []
    for ip in local_ips:
        try:
            net = ipaddress.ip_network(f"{ip}/24", strict=False)
            cidrs.append(net)
        except:
            pass
    # quitar duplicados
    unique = []
    seen = set()
    for n in cidrs:
        if str(n) not in seen:
            unique.append(n)
            seen.add(str(n))
    return unique

def ping_host(ip: str) -> bool:
    """
    Ping rápido en Windows/Linux.
    """
    try:
        # Windows: -n 1 -w 200ms
        # Linux: -c 1 -W 1
        if subprocess.run(["cmd", "/c", "ver"], capture_output=True).returncode == 0:
            r = subprocess.run(["ping", "-n", "1", "-w", "200", ip], capture_output=True, text=True)
            return r.returncode == 0
        else:
            r = subprocess.run(["ping", "-c", "1", "-W", "1", ip], capture_output=True, text=True)
            return r.returncode == 0
    except:
        return False

def probe_agent(ip: str) -> Optional[Dict[str, Any]]:
    """
    Verifica si existe un agente en ip:9100.
    """
    r = safe_get(ip, "/health", timeout=AGENT_GET_TIMEOUT)
    if r.get("ok"):
        data = r.get("data", {})
        return {
            "name": data.get("name", ip),     # si tu agente no manda nombre, usamos ip
            "ip": ip,
            "agent_port": AGENT_PORT,
            "online": True,
            "metrics": data,
            "last_seen": time.time(),
        }
    return None

def discover_hosts(cidr_list: List[ipaddress.IPv4Network], max_workers: int = 64, limit_per_net: int = 254) -> Dict[str, Any]:
    """
    Descubre agentes en las subredes dadas.
    Estrategia: ping (rápido) + /health.
    """
    found = []
    checked = 0

    targets = []
    for net in cidr_list:
        # limitamos a /24 típico (254 hosts)
        for i, host in enumerate(net.hosts()):
            if i >= limit_per_net:
                break
            targets.append(str(host))

    # escaneo concurrente
    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        futs = {}
        for ip in targets:
            futs[ex.submit(ping_host, ip)] = ip

        alive_ips = []
        for f in as_completed(futs):
            ip = futs[f]
            checked += 1
            try:
                if f.result():
                    alive_ips.append(ip)
            except:
                pass

    # probe agente solo a vivos
    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        futs = {ex.submit(probe_agent, ip): ip for ip in alive_ips}
        for f in as_completed(futs):
            res = f.result()
            if res:
                found.append(res)

    # actualizar cache
    now = time.time()
    for h in found:
        HOST_CACHE[h["ip"]] = h

    # marcar offline hosts viejos (si quieres)
    # (por ahora solo cachea lo encontrado)

    return {
        "ok": True,
        "ts": now_iso(),
        "local_ips": [str(x) for x in get_local_ipv4_candidates()],
        "cidrs": [str(c) for c in cidr_list],
        "checked": checked,
        "found": found,
        "cache_size": len(HOST_CACHE),
    }

# =========================
# Requests
# =========================

class DiscoverReq(BaseModel):
    cidrs: Optional[List[str]] = None  # ej ["192.168.56.0/24"]
    max_workers: int = Field(64, ge=8, le=256)

class WebClientReq(BaseModel):
    targets: List[str] = Field(..., description="IPs o nombres (si existieran)")
    url: str = Field(..., description="URL a solicitar")
    repeats: int = Field(1, ge=1, le=50, description="Cuántas veces se hace la solicitud por host")
    timeout_s: int = Field(10, ge=2, le=60, description="Timeout del curl (por request)")
    sleep_ms: int = Field(0, ge=0, le=5000, description="Pausa entre requests por host")

class RestoreReq(BaseModel):
    targets: List[str]

def resolve_target_to_ip(t: str) -> Optional[str]:
    """
    Acepta IP directo o name si algún día manejamos name real.
    Por ahora: si es IP y está en cache -> ok; si es IP sin cache -> ok igual.
    """
    try:
        ipaddress.ip_address(t)
        return t
    except:
        # buscar por name en cache
        for ip, info in HOST_CACHE.items():
            if info.get("name") == t:
                return ip
    return None

# =========================
# Endpoints
# =========================

@app.get("/health")
def health():
    return {"ok": True, "ts": now_iso()}

@app.post("/discover")
def discover(req: DiscoverReq):
    global LAST_DISCOVERY
    if req.cidrs:
        cidr_list = []
        for c in req.cidrs:
            try:
                cidr_list.append(ipaddress.ip_network(c, strict=False))
            except:
                raise HTTPException(status_code=400, detail=f"CIDR inválido: {c}")
    else:
        local_ips = get_local_ipv4_candidates()
        cidr_list = build_default_cidrs(local_ips)

    result = discover_hosts(cidr_list, max_workers=req.max_workers)
    LAST_DISCOVERY = result["ts"]
    return result

@app.get("/hosts")
def hosts():
    """
    Devuelve hosts detectados en cache.
    Si está vacío, sugiere llamar /discover.
    """
    out = []
    for ip, h in HOST_CACHE.items():
        # refrescar métricas en vivo
        r = safe_get(ip, "/health", timeout=AGENT_GET_TIMEOUT)
        if r.get("ok"):
            h["online"] = True
            h["metrics"] = r.get("data", {})
            h["last_seen"] = time.time()
        else:
            h["online"] = False
            h["error"] = r.get("error")
        out.append({
            "name": h.get("name", ip),
            "ip": ip,
            "agent_port": AGENT_PORT,
            "online": h.get("online", False),
            "metrics": h.get("metrics", {}),
        })

    return {
        "ok": True,
        "ts": now_iso(),
        "last_discovery": LAST_DISCOVERY,
        "hosts": out,
        "hint": "Si hosts está vacío, llama POST /discover"
    }

@app.post("/run/webclient")
def run_webclient(req: WebClientReq):
    """
    Todos los hosts actúan como clientes: hacen GET a la URL con curl.
    """
    run_id = str(uuid.uuid4())[:8]
    out: Dict[str, Any] = {
        "ok": True,
        "run_id": run_id,
        "ts": now_iso(),
        "params": req.dict(),
        "results": []
    }

    # construir comando curl (medimos http_code y tiempo)
    # -L: seguir redirects
    # -o /dev/null: no guardar contenido
    # -s: silencioso
    # -m: timeout total
    # -w: formato de salida con métricas
    base_cmd = (
        f'curl -L -o /dev/null -s -m {req.timeout_s} '
        f'-w "http=%{{http_code}} total=%{{time_total}}s connect=%{{time_connect}}s\\n" '
        f'"{req.url}"'
    )

    for t in req.targets:
        ip = resolve_target_to_ip(t)
        if not ip:
            out["ok"] = False
            out["results"].append({"target": t, "ok": False, "error": "target inválido (usa IP o host detectado)"})
            continue

        # loop de repeats
        cmd = "bash -lc '" + " ; ".join(
            [base_cmd + (f" ; sleep {req.sleep_ms/1000:.3f}" if req.sleep_ms > 0 else "") for _ in range(req.repeats)]
        ) + "'"

        resp = safe_post(ip, "/run", {"cmd": cmd}, timeout=req.repeats * req.timeout_s + 10)
        out["results"].append({"target": t, "ip": ip, "response": resp})
        if not resp.get("ok"):
            out["ok"] = False

    return out

@app.post("/restore/select")
def restore_select(req: RestoreReq):
    """
    Restore: mata procesos potenciales (iperf3/stress-ng/curl loops si quisieras).
    Por ahora: iperf3 y stress-ng.
    """
    run_id = str(uuid.uuid4())[:8]
    out: Dict[str, Any] = {"ok": True, "run_id": run_id, "ts": now_iso(), "results": []}

    for t in req.targets:
        ip = resolve_target_to_ip(t)
        if not ip:
            out["ok"] = False
            out["results"].append({"target": t, "ok": False, "error": "target inválido"})
            continue

        kill_iperf = safe_post(ip, "/run", {"cmd": "pkill -f iperf3 || true"}, timeout=AGENT_POST_TIMEOUT)
        kill_stress = safe_post(ip, "/run", {"cmd": "pkill -f stress-ng || true"}, timeout=AGENT_POST_TIMEOUT)

        out["results"].append({
            "target": t,
            "ip": ip,
            "kill_iperf3": kill_iperf,
            "kill_stressng": kill_stress
        })

        if not (kill_iperf.get("ok") and kill_stress.get("ok")):
            out["ok"] = False

    return out
