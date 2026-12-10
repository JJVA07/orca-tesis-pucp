"""
ORCA Orchestrator - Fase 0/1/2
===============================

Orquestador central. Habla con los agentes (agent/agent.py) usando EXACTAMENTE
el mismo protocolo que ellos exponen: mismo puerto, mismas operaciones
cerradas, misma API key.

Cada llamada a /ops/* queda guardada automaticamente en SQLite (storage.py),
sobreviviendo reinicios del proceso.

Configuracion via variables de entorno (ver .env.example):
    ORCH_API_KEY, ORCH_PORT, AGENT_PORT, AGENT_API_KEY
"""

import datetime
import ipaddress
import os
import socket
import subprocess
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional

import requests
import contextvars
import hmac

import urllib3
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field

import security
import storage

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

ORCH_API_KEY = os.environ.get("ORCH_API_KEY", "").strip()
ORCH_PORT = int(os.environ.get("ORCH_PORT", "8000"))
AGENT_PORT = int(os.environ.get("AGENT_PORT", "5000"))
AGENT_API_KEY = os.environ.get("AGENT_API_KEY", "").strip()

# Seguridad (ver security.py): HTTPS en el panel/API, TLS hacia los agentes y
# una clave distinta por agente derivada de AGENT_API_KEY (clave maestra).
ORCH_TLS = os.environ.get("ORCH_TLS", "1").strip().lower() not in ("0", "false", "no")
AGENT_TLS = os.environ.get("AGENT_TLS", "1").strip().lower() not in ("0", "false", "no")
AGENT_KEY_MODE = os.environ.get("AGENT_KEY_MODE", "per_agent").strip().lower()   # per_agent | shared
if AGENT_TLS:
    # certificados autofirmados de cada agente: el canal va cifrado; la identidad
    # del agente se acota por IP del laboratorio y por su clave propia.
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

AGENT_GET_TIMEOUT = 1.5
AGENT_POST_TIMEOUT = 15.0

if not ORCH_API_KEY:
    raise RuntimeError("ORCH_API_KEY no esta configurada (ver orchestrator/.env.example)")
if not AGENT_API_KEY:
    raise RuntimeError("AGENT_API_KEY no esta configurada; debe coincidir con la del agente")

app = FastAPI(title="ORCA Orchestrator", version="0.4.0-panel")
# Sin CORS: el panel se sirve desde el mismo orquestador (mismo origen).
_CURRENT_SESSION: contextvars.ContextVar = contextvars.ContextVar("orca_session", default=None)
SESSION_COOKIE = "orca_session"
_OPEN_PATHS = ("/health", "/panel", "/auth/login", "/pkg/", "/enroll")


@app.middleware("http")
async def _session_mw(request: Request, call_next):
    sess = security.get_session(request.cookies.get(SESSION_COOKIE))
    if sess and request.method not in ("GET", "HEAD", "OPTIONS") \
            and not request.url.path.startswith(_OPEN_PATHS) and not request.headers.get("x-api-key"):
        if not hmac.compare_digest(request.headers.get("x-csrf-token", ""), sess["csrf"]):
            security.log(f"CSRF rechazado desde {request.client.host if request.client else '?'} en {request.url.path}")
            return JSONResponse({"detail": "csrf"}, status_code=403)
    token = _CURRENT_SESSION.set(sess)
    try:
        resp = await call_next(request)
    finally:
        _CURRENT_SESSION.reset(token)
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["Cache-Control"] = "no-store"
    return resp

HOST_CACHE: Dict[str, Dict[str, Any]] = {}
LAST_DISCOVERY: Optional[str] = None

storage.init_db()


def _require_orch_key(x_api_key: Optional[str]):
    """Acceso permitido con sesion valida del panel o con la clave del orquestador
    (scripts de linea de comandos)."""
    if _CURRENT_SESSION.get() is not None:
        return
    if x_api_key and hmac.compare_digest(x_api_key.encode(), ORCH_API_KEY.encode()):
        return
    raise HTTPException(status_code=401, detail="unauthorized")


def now_iso() -> str:
    return datetime.datetime.now().isoformat(timespec="seconds")


def agent_url(ip: str, path: str) -> str:
    return f"{'https' if AGENT_TLS else 'http'}://{ip}:{AGENT_PORT}{path}"


def key_for_agent(ip: str) -> str:
    return security.agent_key(AGENT_API_KEY, ip) if AGENT_KEY_MODE == "per_agent" else AGENT_API_KEY


def agent_headers(ip: str) -> Dict[str, str]:
    return {"X-API-Key": key_for_agent(ip)}


def safe_get(ip: str, path: str, timeout: float) -> Dict[str, Any]:
    url = agent_url(ip, path)
    try:
        r = requests.get(url, timeout=timeout, headers=agent_headers(ip), verify=False)
        return {"ok": r.ok, "status_code": r.status_code, "data": r.json() if r.text else {}, "url": url}
    except Exception as e:
        return {"ok": False, "error": str(e), "url": url}


def safe_post(ip: str, path: str, payload: Dict[str, Any], timeout: float) -> Dict[str, Any]:
    url = agent_url(ip, path)
    try:
        r = requests.post(url, json=payload, timeout=timeout, headers=agent_headers(ip), verify=False)
        return {"ok": r.ok, "status_code": r.status_code, "data": r.json() if r.text else {}, "url": url}
    except Exception as e:
        return {"ok": False, "error": str(e), "url": url}


def get_local_ipv4_candidates() -> List[str]:
    ips = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ips.append(s.getsockname()[0])
        s.close()
    except Exception:
        pass
    try:
        hostname = socket.gethostname()
        ips += socket.gethostbyname_ex(hostname)[2]
    except Exception:
        pass
    return [ip for ip in dict.fromkeys(ips) if not ip.startswith("127.")]


def build_default_cidrs(local_ips: List[str]) -> List[ipaddress.IPv4Network]:
    cidrs, seen = [], set()
    for ip in local_ips:
        try:
            net = ipaddress.ip_network(f"{ip}/24", strict=False)
            if str(net) not in seen:
                cidrs.append(net)
                seen.add(str(net))
        except Exception:
            pass
    return cidrs


def ping_host(ip: str) -> bool:
    try:
        is_windows = os.name == "nt"
        cmd = ["ping", "-n", "1", "-w", "300", ip] if is_windows else ["ping", "-c", "1", "-W", "1", ip]
        r = subprocess.run(cmd, capture_output=True, text=True)
        return r.returncode == 0
    except Exception:
        return False


def probe_agent(ip: str) -> Optional[Dict[str, Any]]:
    r = safe_get(ip, "/health", timeout=3.0)
    if r.get("ok"):
        data = r.get("data", {})
        host_info = data.get("host", {})
        return {
            "name": host_info.get("hostname", ip),
            "ip": ip,
            "os": host_info.get("os"),
            "online": True,
            "busy": data.get("busy", False),
            "metrics": host_info,
            "last_seen": time.time(),
        }
    return None


def discover_hosts(cidr_list: List[ipaddress.IPv4Network], max_workers: int = 64, limit_per_net: int = 254) -> Dict[str, Any]:
    targets = []
    for net in cidr_list:
        for i, host in enumerate(net.hosts()):
            if i >= limit_per_net:
                break
            targets.append(str(host))

    # Se pregunta directamente al agente de cada IP (sin filtrar antes por ping):
    # algunas PCs no responden el ping a tiempo o lo tienen bloqueado y quedaban fuera.
    alive_ips = targets

    found = []
    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        futs = {ex.submit(probe_agent, ip): ip for ip in alive_ips}
        for f in as_completed(futs):
            res = f.result()
            if res:
                found.append(res)

    for h in found:
        HOST_CACHE[h["ip"]] = h

    return {
        "ok": True,
        "ts": now_iso(),
        "local_ips": get_local_ipv4_candidates(),
        "cidrs": [str(c) for c in cidr_list],
        "checked": len(targets),
        "found": found,
        "cache_size": len(HOST_CACHE),
    }


class DiscoverReq(BaseModel):
    cidrs: Optional[List[str]] = None
    max_workers: int = Field(64, ge=8, le=256)


class HttpLoadReq(BaseModel):
    targets: List[str] = Field(..., description="IPs de agentes a usar")
    url: str
    requests: int = Field(2000, ge=1, le=200000)
    concurrency: int = Field(50, ge=1, le=1000)
    run_id: Optional[str] = None
    scenario_id: Optional[str] = None


class CpuStressReq(BaseModel):
    targets: List[str]
    duration: int = Field(10, ge=1, le=600)
    workers: int = Field(1, ge=1, le=64)
    level: str = "na"
    run_id: Optional[str] = None
    scenario_id: Optional[str] = None


class NetTestReq(BaseModel):
    targets: List[str]
    server: str = Field(..., description="IP/host del servidor iperf3")
    port: int = Field(5201, ge=1, le=65535)
    duration: int = Field(10, ge=1, le=600)
    protocol: str = Field("tcp", pattern="^(tcp|udp)$")
    level: str = "na"
    run_id: Optional[str] = None
    scenario_id: Optional[str] = None


class StreamReq(BaseModel):
    targets: List[str]
    url: str = Field(..., description="URL del video (HTTP) en el servidor de streaming")
    duration: int = Field(30, ge=5, le=900, description="segundos de reproduccion a emular")
    bitrate_mbps: float = Field(4.0, gt=0, le=200)
    startup_buffer_s: float = Field(2.0, gt=0)
    rebuffer_buffer_s: float = Field(2.0, gt=0)
    max_buffer_s: float = Field(10.0, gt=0)
    level: str = "na"
    run_id: Optional[str] = None
    scenario_id: Optional[str] = None


class TargetsReq(BaseModel):
    targets: List[str]


@app.get("/health")
def health():
    return {"ok": True, "ts": now_iso()}


@app.post("/discover")
def discover(req: DiscoverReq, x_api_key: Optional[str] = Header(None)):
    _require_orch_key(x_api_key)
    global LAST_DISCOVERY
    if req.cidrs:
        try:
            cidr_list = [ipaddress.ip_network(c, strict=False) for c in req.cidrs]
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"CIDR invalido: {e}")
    else:
        cidr_list = build_default_cidrs(get_local_ipv4_candidates())

    result = discover_hosts(cidr_list, max_workers=req.max_workers)
    LAST_DISCOVERY = result["ts"]
    return result


@app.get("/hosts")
def hosts(x_api_key: Optional[str] = Header(None)):
    _require_orch_key(x_api_key)
    out = []
    for ip, h in HOST_CACHE.items():
        r = safe_get(ip, "/health", timeout=AGENT_GET_TIMEOUT)
        if r.get("ok"):
            data = r["data"]
            h["online"] = True
            h["busy"] = data.get("busy", False)
            h["metrics"] = data.get("host", {})
            h["last_seen"] = time.time()
        else:
            h["online"] = False
            h["error"] = r.get("error")
        out.append(h)
    return {"ok": True, "ts": now_iso(), "last_discovery": LAST_DISCOVERY, "hosts": out}


def _dispatch(op_path: str, targets: List[str], payload_base: Dict[str, Any], run_id: str,
              agent_timeout: float = AGENT_POST_TIMEOUT) -> Dict[str, Any]:
    results = []
    ok = True
    with ThreadPoolExecutor(max_workers=max(1, len(targets))) as ex:
        futs = {}
        for ip in targets:
            payload = dict(payload_base)
            payload["run_id"] = run_id
            futs[ex.submit(safe_post, ip, op_path, payload, agent_timeout)] = ip
        for f in as_completed(futs):
            ip = futs[f]
            resp = f.result()
            results.append({"ip": ip, "response": resp})
            if not resp.get("ok"):
                ok = False
    return {"ok": ok, "run_id": run_id, "ts": now_iso(), "results": results}


@app.post("/ops/http_load")
def ops_http_load(req: HttpLoadReq, x_api_key: Optional[str] = Header(None)):
    _require_orch_key(x_api_key)
    run_id = req.run_id or str(uuid.uuid4())
    payload = {"url": req.url, "requests": req.requests, "concurrency": req.concurrency}
    timeout = max(60.0, req.requests / 10)
    result = _dispatch("/ops/http_load", req.targets, payload, run_id, agent_timeout=timeout)
    storage.save_run(run_id, req.scenario_id, "http_load", result["ts"], payload,
                      result["ok"], result["results"])
    return result


@app.post("/ops/cpu_stress")
def ops_cpu_stress(req: CpuStressReq, x_api_key: Optional[str] = Header(None)):
    _require_orch_key(x_api_key)
    run_id = req.run_id or str(uuid.uuid4())
    payload = {"duration": req.duration, "workers": req.workers, "level": req.level}
    timeout = req.duration + 30.0
    result = _dispatch("/ops/cpu_stress", req.targets, payload, run_id, agent_timeout=timeout)
    storage.save_run(run_id, req.scenario_id, "cpu_stress", result["ts"], payload,
                      result["ok"], result["results"])
    return result


@app.post("/ops/stream_client")
def ops_stream_client(req: StreamReq, x_api_key: Optional[str] = Header(None)):
    _require_orch_key(x_api_key)
    run_id = req.run_id or str(uuid.uuid4())
    payload = {
        "url": req.url, "duration": req.duration, "bitrate_mbps": req.bitrate_mbps,
        "startup_buffer_s": req.startup_buffer_s, "rebuffer_buffer_s": req.rebuffer_buffer_s,
        "max_buffer_s": req.max_buffer_s, "level": req.level,
    }
    # el agente aborta a duration*3+30 s; margen para conexion y cierre
    timeout = req.duration * 3 + 60.0
    result = _dispatch("/ops/stream_client", req.targets, payload, run_id, agent_timeout=timeout)
    storage.save_run(run_id, req.scenario_id, "stream_client", result["ts"], payload,
                      result["ok"], result["results"])
    return result


@app.post("/ops/net_test")
def ops_net_test(req: NetTestReq, x_api_key: Optional[str] = Header(None)):
    _require_orch_key(x_api_key)
    run_id = req.run_id or str(uuid.uuid4())
    payload = {
        "server": req.server, "port": req.port, "duration": req.duration,
        "protocol": req.protocol, "level": req.level,
    }
    # margen generoso: duracion de iperf3 + tiempo de arranque/parada del proceso
    timeout = req.duration + 30.0
    result = _dispatch("/ops/net_test", req.targets, payload, run_id, agent_timeout=timeout)
    storage.save_run(run_id, req.scenario_id, "net_test", result["ts"], payload,
                      result["ok"], result["results"])
    return result


@app.post("/ops/abort")
def ops_abort(req: TargetsReq, x_api_key: Optional[str] = Header(None)):
    _require_orch_key(x_api_key)
    run_id = str(uuid.uuid4())
    return _dispatch("/ops/abort", req.targets, {}, run_id)


@app.post("/ops/restore")
def ops_restore(req: TargetsReq, x_api_key: Optional[str] = Header(None)):
    _require_orch_key(x_api_key)
    run_id = str(uuid.uuid4())
    return _dispatch("/ops/restore", req.targets, {}, run_id)


@app.get("/runs")
def get_runs(limit: int = 50, scenario_id: Optional[str] = None,
             x_api_key: Optional[str] = Header(None)):
    _require_orch_key(x_api_key)
    return {"ok": True, "runs": storage.list_runs(limit=limit, scenario_id=scenario_id)}


@app.get("/runs/{run_id}")
def get_run_detail(run_id: str, x_api_key: Optional[str] = Header(None)):
    _require_orch_key(x_api_key)
    run = storage.get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run_id no encontrado")
    return {"ok": True, "run": run}


@app.get("/runs/{run_id}/verify")
def verify_run(run_id: str, x_api_key: Optional[str] = Header(None)):
    """Comprueba la integridad de una corrida (huella SHA-256 guardada vs. recalculada)."""
    _require_orch_key(x_api_key)
    return storage.verify_run(run_id)


# ---------------------------------------------------------------- autenticacion
class LoginReq(BaseModel):
    user: str = Field(..., max_length=64)
    password: str = Field(..., max_length=256)


@app.post("/auth/login")
def auth_login(req: LoginReq, request: Request):
    ip = request.client.host if request.client else "?"
    wait = security.login_blocked(ip)
    if wait:
        raise HTTPException(status_code=429, detail=f"demasiados intentos; espera {wait} s")
    res = security.check_login(ip, req.user, req.password)
    if not res:
        time.sleep(1.0)  # frena intentos automaticos
        raise HTTPException(status_code=401, detail="usuario o contrasena incorrectos")
    sid, csrf = res
    r = JSONResponse({"ok": True, "user": req.user, "csrf": csrf})
    r.set_cookie(SESSION_COOKIE, sid, httponly=True, samesite="strict", secure=ORCH_TLS, path="/")
    return r


@app.post("/auth/logout")
def auth_logout(request: Request):
    security.logout(request.cookies.get(SESSION_COOKIE))
    r = JSONResponse({"ok": True})
    r.delete_cookie(SESSION_COOKIE, path="/")
    return r


@app.get("/auth/me")
def auth_me():
    s = _CURRENT_SESSION.get()
    if not s:
        raise HTTPException(status_code=401, detail="sin sesion")
    return {"ok": True, "user": s["user"], "csrf": s["csrf"],
            "idle_min": security.SESSION_IDLE_S // 60, "panel_configured": True}


@app.get("/enroll", include_in_schema=False)
def enroll(t: str, request: Request):
    """El instalador de Windows pide aqui SU clave (derivada de su IP) con el token
    de inscripcion de corta vida que muestra el panel."""
    ip = request.client.host if request.client else "?"
    if not security.enroll_ok(t):
        security.log(f"inscripcion rechazada desde {ip} (token invalido o vencido)")
        raise HTTPException(status_code=403, detail="token de inscripcion invalido o vencido")
    security.log(f"inscripcion: clave entregada al agente {ip}")
    return PlainTextResponse(key_for_agent(ip))


import panel  # noqa: E402  (panel web: despliegue, escenarios, resultados)
panel.register(app, globals())


def _quiet_windows_resets():
    """En Windows, cuando el navegador cierra una conexion HTTPS de golpe, asyncio
    imprime un ConnectionResetError (WinError 10054) inofensivo. Se silencia."""
    if os.name != "nt":
        return
    try:
        from asyncio import proactor_events as _pe
        _orig = _pe._ProactorBasePipeTransport._call_connection_lost

        def _safe(self, exc):
            try:
                _orig(self, exc)
            except (ConnectionResetError, ConnectionAbortedError):
                pass
        _pe._ProactorBasePipeTransport._call_connection_lost = _safe
    except Exception:  # noqa: BLE001
        pass


if __name__ == "__main__":
    import uvicorn
    _quiet_windows_resets()
    print(f"[ORCA Orchestrator] puerto={ORCH_PORT} -> agentes en puerto {AGENT_PORT}")
    if not os.environ.get("PANEL_PASS_HASH", "").strip():
        print("AVISO: no hay contrasena del panel. Creala con:  .\\venv\\Scripts\\python.exe security.py set-password")
    tls = security.tls_files((get_local_ipv4_candidates() or ["127.0.0.1"])[0]) if ORCH_TLS else None
    if tls:
        os.environ["ORCH_SCHEME"] = "https"
        print(f"Panel: https://localhost:{ORCH_PORT}/panel  (certificado propio: acepta el aviso del navegador)")
        # uvicorn por defecto solo ofrece suites antiguas ("TLSv1"); Windows PowerShell 5.1
        # (Schannel) necesita las de TLS 1.2 con AES-GCM.
        uvicorn.run(app, host="0.0.0.0", port=ORCH_PORT, ssl_certfile=tls[0], ssl_keyfile=tls[1],
                    ssl_ciphers="ECDHE+AESGCM:ECDHE+CHACHA20:DHE+AESGCM:ECDHE+AES:!aNULL:!eNULL:!MD5")
    else:
        os.environ["ORCH_SCHEME"] = "http"
        print(f"Panel: http://localhost:{ORCH_PORT}/panel  (SIN cifrar)")
        uvicorn.run(app, host="0.0.0.0", port=ORCH_PORT)
