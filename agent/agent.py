"""
ORCA - Agente de pruebas (agent.py)

Expone un conjunto CERRADO de operaciones HTTP tipadas para ejecutar pruebas
de estres sobre infraestructura AUTORIZADA. Nunca ejecuta comandos de shell
arbitrarios ni acepta un campo tipo {"cmd": "..."}.

Operaciones disponibles:
  GET  /health          (publico, no requiere API key)
  POST /ops/http_load    -> generador HTTP propio (httpx async) con percentiles
  POST /ops/cpu_stress    -> generador de carga de CPU propio (multiprocessing,
                             identico en Linux y Windows, sin dependencias externas)
  POST /ops/net_test      -> iperf3 (TCP/UDP)
  POST /ops/abort
  POST /ops/restore

Seguridad:
  - X-API-Key obligatorio en toda operacion real (no en /health)
  - Allow-list de destinos (host:port) para cualquier operacion que apunte
    a un objetivo externo (http_load, net_test)
  - Un solo run a la vez (lock), con posibilidad de abortar
"""

import asyncio
import hmac
import json
import os
import platform
import shutil
import statistics
import subprocess
import threading
import time
import uuid
from concurrent.futures import ProcessPoolExecutor
from urllib.parse import urlparse

import httpx
import psutil
from dotenv import load_dotenv
from flask import Flask, jsonify, request

load_dotenv()

AGENT_API_KEY = os.environ.get("AGENT_API_KEY")
if not AGENT_API_KEY:
    raise RuntimeError(
        "AGENT_API_KEY no esta configurada. Define AGENT_API_KEY en el "
        "entorno o en un archivo .env antes de arrancar el agente."
    )

AGENT_PORT = int(os.environ.get("AGENT_PORT", "5000"))
AGENT_BASE_DIR = os.environ.get("AGENT_BASE_DIR", "/tmp/orca-tests")
ALLOWED_TARGETS = {
    t.strip() for t in os.environ.get("ALLOWED_TARGETS", "").split(",") if t.strip()
}

AGENT_TLS = os.environ.get("AGENT_TLS", "0").strip().lower() in ("1", "true", "si", "yes")

os.makedirs(AGENT_BASE_DIR, exist_ok=True)

app = Flask(__name__)

# ---------------------------------------------------------------------------
# Estado de ejecucion (un run a la vez)
# ---------------------------------------------------------------------------
_run_lock = threading.Lock()
_abort_event = threading.Event()  # lo activa /ops/abort; los generadores lo consultan
_current_run = {"run_id": None, "operation": None, "process": None, "started_at": None}


def _hostinfo():
    return {
        "hostname": platform.node(),
        "os": platform.system().lower(),  # "linux" / "windows" / "darwin"
        "cpu_logical": psutil.cpu_count(logical=True),
        "cpu_physical": psutil.cpu_count(logical=False),
    }


def _which(binary_name):
    """Busca en el PATH y, si no esta, en la carpeta del agente (en Windows el
    instalador copia iperf3 a <carpeta del agente>\\iperf3)."""
    found = shutil.which(binary_name)
    if found:
        return found
    here = os.path.dirname(os.path.abspath(__file__))
    for cand in (os.path.join(here, binary_name, binary_name + ".exe"),
                 os.path.join(here, binary_name, binary_name)):
        if os.path.isfile(cand):
            return cand
    return None


# --- Seguridad de acceso: clave comparada en tiempo constante, registro de
# intentos fallidos y bloqueo temporal de la IP que insiste con claves malas.
AUTH_MAX_FAILS = int(os.environ.get("AGENT_AUTH_MAX_FAILS", "5"))      # fallos permitidos
AUTH_WINDOW_S = int(os.environ.get("AGENT_AUTH_WINDOW_S", "120"))       # en esta ventana
AUTH_BLOCK_S = int(os.environ.get("AGENT_AUTH_BLOCK_S", "300"))         # bloqueo
_auth_fails = {}      # ip -> [marcas de tiempo de fallos recientes]
_auth_blocked = {}    # ip -> hora hasta la que esta bloqueada
_auth_stats = {"failed": 0, "blocked": 0}
_auth_lock = threading.Lock()
_SEC_LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "security.log")


def _sec_log(msg):
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    print("[SEGURIDAD] " + line, flush=True)
    try:
        with open(_SEC_LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def require_api_key(fn):
    def wrapper(*args, **kwargs):
        ip = request.remote_addr or "?"
        now = time.time()
        with _auth_lock:
            until = _auth_blocked.get(ip, 0)
            if until > now:
                return jsonify({"status": "ERROR", "error": "blocked",
                                "retry_after_s": int(until - now)}), 429
        key = request.headers.get("X-API-Key", "")
        if not hmac.compare_digest(key.encode("utf-8"), AGENT_API_KEY.encode("utf-8")):
            with _auth_lock:
                fails = [t for t in _auth_fails.get(ip, []) if now - t < AUTH_WINDOW_S] + [now]
                _auth_fails[ip] = fails
                _auth_stats["failed"] += 1
                if len(fails) >= AUTH_MAX_FAILS:
                    _auth_blocked[ip] = now + AUTH_BLOCK_S
                    _auth_fails[ip] = []
                    _auth_stats["blocked"] += 1
                    _sec_log(f"IP {ip} bloqueada {AUTH_BLOCK_S} s tras {AUTH_MAX_FAILS} claves invalidas")
                else:
                    _sec_log(f"clave invalida desde {ip} en {request.path} ({len(fails)}/{AUTH_MAX_FAILS})")
            return jsonify({"status": "ERROR", "error": "unauthorized"}), 401
        return fn(*args, **kwargs)

    wrapper.__name__ = fn.__name__
    return wrapper


def _target_host_port_allowed(host, port):
    return f"{host}:{port}" in ALLOWED_TARGETS


def _target_allowed(url):
    parsed = urlparse(url)
    if not parsed.hostname:
        return False
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    return _target_host_port_allowed(parsed.hostname, port)


def _begin_run(operation):
    acquired = _run_lock.acquire(blocking=False)
    if not acquired:
        return None
    _abort_event.clear()
    run_id = str(uuid.uuid4())
    _current_run.update(
        {"run_id": run_id, "operation": operation, "process": None, "started_at": time.time()}
    )
    return run_id


def _end_run():
    _current_run.update({"run_id": None, "operation": None, "process": None, "started_at": None})
    if _run_lock.locked():
        _run_lock.release()


def _save_result(run_id, operation, payload):
    path = os.path.join(AGENT_BASE_DIR, f"{run_id}_{operation}.json")
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, default=str)
    except OSError:
        pass  # la evidencia en disco es best-effort; la respuesta HTTP ya la lleva


# ---------------------------------------------------------------------------
# GET /health (publico)
# ---------------------------------------------------------------------------
@app.route("/health", methods=["GET"])
def health():
    busy = _run_lock.locked()
    return jsonify(
        {
            "status": "OK",
            "host": _hostinfo(),
            "busy": busy,
            "current_operation": _current_run["operation"] if busy else None,
            "tls": AGENT_TLS,
            "auth_failed": _auth_stats["failed"],
            "auth_blocked": _auth_stats["blocked"],
        }
    )


# ---------------------------------------------------------------------------
# Generador HTTP propio (Fase 4) - reemplaza a `ab` como motor por defecto
# ---------------------------------------------------------------------------
def _percentile(sorted_samples, pct):
    """
    Percentil por interpolacion lineal sobre una lista YA ordenada
    (metodo "linear" / tipo 7 de R, el mismo que usa numpy.percentile
    por defecto). pct en [0, 100].
    """
    if not sorted_samples:
        return None
    if len(sorted_samples) == 1:
        return sorted_samples[0]
    k = (len(sorted_samples) - 1) * (pct / 100.0)
    f = int(k)
    c = min(f + 1, len(sorted_samples) - 1)
    if f == c:
        return sorted_samples[f]
    d0 = sorted_samples[f] * (c - k)
    d1 = sorted_samples[c] * (k - f)
    return d0 + d1


def compute_latency_stats(latencies_ms):
    """
    latencies_ms: lista de floats, latencia en milisegundos de cada
    solicitud que SI obtuvo respuesta (exitosa o con error HTTP, pero con
    respuesta). Devuelve un dict con p50/p95/p99/mean/min/max.
    Funcion pura, sin I/O -> testeable con datos conocidos (ver
    tests/test_percentiles.py).
    """
    if not latencies_ms:
        return {"p50_ms": None, "p95_ms": None, "p99_ms": None, "mean_ms": None, "min_ms": None, "max_ms": None}
    s = sorted(latencies_ms)
    return {
        "p50_ms": round(_percentile(s, 50), 3),
        "p95_ms": round(_percentile(s, 95), 3),
        "p99_ms": round(_percentile(s, 99), 3),
        "mean_ms": round(statistics.fmean(s), 3),
        "min_ms": round(s[0], 3),
        "max_ms": round(s[-1], 3),
    }


async def _worker(client, url, method, n_per_worker, results, errors, stop_event):
    for _ in range(n_per_worker):
        if stop_event.is_set() or _abort_event.is_set():
            return
        t0 = time.perf_counter()
        try:
            resp = await client.request(method, url)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            results.append(elapsed_ms)
            if resp.status_code >= 400:
                errors.append({"type": "http_status", "status_code": resp.status_code})
        except Exception as exc:  # noqa: BLE001 - queremos capturar cualquier fallo de red
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            errors.append({"type": "exception", "message": str(exc)})
            # No agregamos el tiempo a `results`: una solicitud que nunca
            # obtuvo respuesta no es una "latencia de respuesta" real.


async def _run_http_load_async(url, total_requests, concurrency, method="GET", timeout_s=30.0):
    """
    Lanza `concurrency` workers concurrentes vía httpx.AsyncClient,
    repartiendo `total_requests` entre ellos (round-robin simple:
    el resto de la division se agrega a los primeros workers).
    Devuelve (latencies_ms, errors, wall_time_s).
    """
    base = total_requests // concurrency
    remainder = total_requests % concurrency
    per_worker = [base + (1 if i < remainder else 0) for i in range(concurrency)]

    results = []
    errors = []
    stop_event = asyncio.Event()

    limits = httpx.Limits(max_connections=concurrency, max_keepalive_connections=concurrency)
    timeout = httpx.Timeout(timeout_s)

    t_start = time.perf_counter()
    async with httpx.AsyncClient(limits=limits, timeout=timeout, verify=False) as client:
        tasks = [
            asyncio.create_task(_worker(client, url, method, n, results, errors, stop_event))
            for n in per_worker
            if n > 0
        ]
        async def _abort_watcher():
            # cancela las solicitudes en vuelo si llega /ops/abort
            while not _abort_event.is_set():
                await asyncio.sleep(0.1)
            for t in tasks:
                t.cancel()

        watcher = asyncio.create_task(_abort_watcher())
        await asyncio.gather(*tasks, return_exceptions=True)
        watcher.cancel()
    wall_time_s = time.perf_counter() - t_start

    return results, errors, wall_time_s


def op_http_load(payload):
    """
    payload: {"url": str, "requests": int, "concurrency": int, "method": "GET"}
    Devuelve metricas de percentiles + rps + error_rate + muestras crudas
    (para agregacion combinada entre hosts en Fase 5).
    """
    url = payload.get("url")
    total_requests = int(payload.get("requests", 100))
    concurrency = int(payload.get("concurrency", 10))
    method = payload.get("method", "GET").upper()

    if not url:
        return {"status": "ERROR", "error": "falta 'url'"}, 400
    if not _target_allowed(url):
        return {"status": "ERROR", "error": f"destino no autorizado: {url}"}, 403
    if total_requests <= 0 or concurrency <= 0:
        return {"status": "ERROR", "error": "'requests' y 'concurrency' deben ser > 0"}, 400
    if concurrency > total_requests:
        concurrency = total_requests

    # timeout por-solicitud generoso; el timeout del orquestador ya escala
    # con el tamano total de la prueba (ver orchestrator/main.py)
    per_request_timeout = 30.0

    # muestreo de recursos DEL CLIENTE mientras dura la carga (CPU y RAM del PC)
    _cpu_s, _mem_s, _stop_s = [], [], threading.Event()

    def _sampler():
        psutil.cpu_percent(interval=None)
        while not _stop_s.is_set():
            _cpu_s.append(psutil.cpu_percent(interval=0.5))
            _mem_s.append(psutil.virtual_memory().percent)

    _th = threading.Thread(target=_sampler, daemon=True)
    _th.start()
    try:
        latencies_ms, errors, wall_time_s = asyncio.run(
            _run_http_load_async(url, total_requests, concurrency, method, per_request_timeout)
        )
    except Exception as exc:  # noqa: BLE001
        _stop_s.set()
        return {"status": "ERROR", "error": f"fallo el generador HTTP: {exc}"}, 500
    _stop_s.set()
    _th.join(timeout=2)

    if _abort_event.is_set():
        return {"status": "ABORTED", "error": "abortado por el orquestador", "requests_completed_ok": len(latencies_ms)}, 200

    completed = len(latencies_ms) + len(errors)
    error_rate = round(len(errors) / completed, 4) if completed else None
    stats = compute_latency_stats(latencies_ms)
    rps = round(len(latencies_ms) / wall_time_s, 2) if wall_time_s > 0 else None

    result = {
        "status": "OK",
        "tool": "orca-http-generator",
        "tool_version": "1.0",
        "url": url,
        "method": method,
        "requests_planned": total_requests,
        "requests_completed_ok": len(latencies_ms),
        "requests_failed": len(errors),
        "error_rate": error_rate,
        "concurrency": concurrency,
        "wall_time_s": round(wall_time_s, 3),
        "requests_per_sec": rps,
        "client_cpu_avg_pct": round(sum(_cpu_s) / len(_cpu_s), 2) if _cpu_s else None,
        "client_cpu_max_pct": round(max(_cpu_s), 2) if _cpu_s else None,
        "client_mem_avg_pct": round(sum(_mem_s) / len(_mem_s), 2) if _mem_s else None,
        **stats,
        "raw_latencies_ms": [round(x, 3) for x in latencies_ms],
        "errors_sample": errors[:10],
    }
    return result, 200


@app.route("/ops/http_load", methods=["POST"])
@require_api_key
def http_load():
    payload = request.get_json(force=True, silent=True) or {}
    run_id = _begin_run("http_load")
    if run_id is None:
        return jsonify({"status": "ERROR", "error": "agente ocupado con otra prueba"}), 409
    try:
        result, status_code = op_http_load(payload)
        result["run_id"] = run_id
        _save_result(run_id, "http_load", result)
        return jsonify(result), status_code
    finally:
        _end_run()


# ---------------------------------------------------------------------------
# POST /ops/cpu_stress -- generador de carga de CPU propio (multiprocessing)
#
# Se abandono stress-ng por la misma razon que ab en Fase 4: no da
# consistencia cross-platform. stress-ng no tiene build nativo para
# Windows (solo Linux/BSD/macOS -- ver github.com/ColinIanKing/stress-ng),
# asi que en Windows solo corre dentro de WSL. Instalar y mantener WSL en
# cada uno de los ~30 hosts del laboratorio no es viable operativamente
# (y ya demostro ser fragil incluso en un solo host de prueba). Un
# generador propio en Python puro (solo libreria estandar + psutil, que
# el agente ya requiere) corre identico en Linux y Windows sin instalar
# nada adicional en ningun host.
# ---------------------------------------------------------------------------
def _cpu_burn_worker(duration_s):
    """
    Funcion de trabajo de un proceso hijo: satura un nucleo de CPU con
    operaciones de punto flotante durante duration_s segundos, y devuelve
    cuantas iteraciones logro completar (analogo a "bogo ops" de stress-ng
    -- una cantidad de trabajo computacional, no una unidad estandar).

    Debe ser una funcion de MODULO (no anidada/lambda) para que
    ProcessPoolExecutor pueda serializarla con pickle -- esto es
    obligatorio en Windows, que usa 'spawn' en vez de 'fork'.
    """
    end = time.time() + duration_s
    x = 0.0001
    count = 0
    check_every = 50_000
    while True:
        for _ in range(check_every):
            x = (x * 1.0000001) % 1_000_000.0
            count += 1
        if time.time() >= end:
            break
    return count


def op_cpu_stress(payload):
    workers = int(payload.get("workers", psutil.cpu_count(logical=True) or 1))
    duration = int(payload.get("duration", 10))

    if workers <= 0 or duration <= 0:
        return {"status": "ERROR", "error": "'workers' y 'duration' deben ser > 0"}, 400

    samples = []
    stop_sampling = threading.Event()

    def sample_loop():
        while not stop_sampling.is_set():
            samples.append(psutil.cpu_percent(interval=0.5))

    sampler = threading.Thread(target=sample_loop, daemon=True)
    sampler.start()

    done_flag = threading.Event()

    def abort_watcher():
        # si llega /ops/abort, mata los procesos hijo (los workers de carga)
        while not done_flag.is_set():
            if _abort_event.wait(0.2):
                for child in psutil.Process().children(recursive=True):
                    try:
                        child.kill()
                    except Exception:  # noqa: BLE001
                        pass
                return

    watcher = threading.Thread(target=abort_watcher, daemon=True)
    watcher.start()

    try:
        with ProcessPoolExecutor(max_workers=workers) as executor:
            futures = [executor.submit(_cpu_burn_worker, duration) for _ in range(workers)]
            counts = [f.result(timeout=duration + 30) for f in futures]
    except Exception as exc:  # noqa: BLE001
        done_flag.set()
        stop_sampling.set()
        sampler.join(timeout=2)
        if _abort_event.is_set():
            return {"status": "ABORTED", "error": "abortado por el orquestador"}, 200
        return {"status": "ERROR", "error": f"fallo el generador de carga de CPU: {exc}"}, 500
    done_flag.set()

    stop_sampling.set()
    sampler.join(timeout=2)

    total_ops = sum(counts)
    ops_per_sec = round(total_ops / duration, 2) if duration > 0 else None

    return {
        "status": "OK",
        "tool": "orca-cpu-generator",
        "tool_version": "1.0",
        "workers": workers,
        "duration_s": duration,
        "cpu_avg": round(statistics.fmean(samples), 2) if samples else None,
        "cpu_max": round(max(samples), 2) if samples else None,
        "samples": len(samples),
        "bogo_ops_per_sec": ops_per_sec,
    }, 200


@app.route("/ops/cpu_stress", methods=["POST"])
@require_api_key
def cpu_stress():
    payload = request.get_json(force=True, silent=True) or {}
    run_id = _begin_run("cpu_stress")
    if run_id is None:
        return jsonify({"status": "ERROR", "error": "agente ocupado con otra prueba"}), 409
    try:
        result, status_code = op_cpu_stress(payload)
        result["run_id"] = run_id
        _save_result(run_id, "cpu_stress", result)
        return jsonify(result), status_code
    finally:
        _end_run()


# ---------------------------------------------------------------------------
# POST /ops/stream_client -- cliente de streaming (emulacion de reproductor)
# Descarga el video por HTTP al ritmo de un reproductor: espera un buffer
# inicial, consume a `bitrate_mbps` y, si el buffer se vacia, se detiene
# (stall) hasta recuperar `rebuffer_buffer_s`. Mide QoE: tiempo de inicio,
# numero y duracion de stalls y razon de rebuffering. Funciona contra
# cualquier URL HTTP (servidor de archivos, Jellyfin/Emby en direct play:
# /Videos/{id}/stream?static=true&api_key=...). No decodifica video.
# ---------------------------------------------------------------------------
def op_stream_client(payload):
    url = payload.get("url")
    duration = float(payload.get("duration", 30))
    bitrate_mbps = float(payload.get("bitrate_mbps", 4.0))
    startup_buf = float(payload.get("startup_buffer_s", 2.0))
    rebuf_buf = float(payload.get("rebuffer_buffer_s", 2.0))
    max_buf = float(payload.get("max_buffer_s", 10.0))

    if not url:
        return {"status": "ERROR", "error": "falta 'url'"}, 400
    if not _target_allowed(url):
        return {"status": "ERROR", "error": f"destino no autorizado: {url}"}, 403
    if duration <= 0 or bitrate_mbps <= 0 or startup_buf <= 0 or rebuf_buf <= 0 or max_buf <= max(startup_buf, rebuf_buf):
        return {"status": "ERROR", "error": "parametros invalidos (duration, bitrate_mbps > 0; max_buffer_s > buffers de inicio/rebuffer)"}, 400

    bps = bitrate_mbps * 1e6 / 8.0  # bytes por segundo de video
    deadline_s = duration * 3 + 30
    downloaded = 0
    played = 0.0
    playing = False
    stalls = 0
    stall_time = 0.0
    startup_s = None
    error = None
    aborted = False
    t0 = time.perf_counter()
    t_last = t0

    def account(now, bytes_before):
        """Avanza el reloj de reproduccion hasta `now` usando el buffer previo."""
        nonlocal played, playing, stalls, stall_time, t_last
        dt = now - t_last
        t_last = now
        if playing:
            buffered_before = bytes_before / bps - played
            consume = max(0.0, min(dt, buffered_before, duration - played))
            played += consume
            if consume < dt and played < duration:
                playing = False
                stalls += 1
                stall_time += dt - consume
        elif startup_s is not None:
            stall_time += dt

    try:
        timeout = httpx.Timeout(connect=10.0, read=15.0, write=10.0, pool=10.0)
        with httpx.Client(timeout=timeout, verify=False, follow_redirects=True) as client:
            while played < duration and error is None and not aborted and not _abort_event.is_set():
                with client.stream("GET", url) as resp:
                    if resp.status_code >= 400:
                        error = f"HTTP {resp.status_code}"
                        break
                    got_bytes = False
                    for chunk in resp.iter_bytes(chunk_size=65536):
                        got_bytes = True
                        now = time.perf_counter()
                        account(now, downloaded)
                        downloaded += len(chunk)
                        buffered = downloaded / bps - played
                        if not playing and played < duration:
                            need = startup_buf if startup_s is None else rebuf_buf
                            if buffered >= need:
                                playing = True
                                if startup_s is None:
                                    startup_s = now - t0
                        # pacing: un reproductor real no descarga sin limite
                        while playing and (downloaded / bps - played) > max_buf and played < duration and not _abort_event.is_set():
                            time.sleep(0.05)
                            account(time.perf_counter(), downloaded)
                        if played >= duration:
                            break
                        if time.perf_counter() - t0 > deadline_s or _abort_event.is_set():
                            aborted = True
                            break
                    if not got_bytes:
                        error = "respuesta vacia"
                        break
    except Exception as exc:  # noqa: BLE001
        error = f"fallo el cliente de streaming: {exc}"

    wall = time.perf_counter() - t0
    if _abort_event.is_set():
        return {"status": "ABORTED", "error": "abortado por el orquestador", "played_s": round(played, 3)}, 200
    if error and downloaded == 0:
        return {"status": "ERROR", "error": error}, 502

    total_view = played + stall_time
    result = {
        "status": "OK",
        "tool": "orca-stream-client",
        "tool_version": "1.0",
        "url": url,
        "bitrate_mbps_target": bitrate_mbps,
        "duration_target_s": duration,
        "played_s": round(played, 3),
        "startup_time_s": round(startup_s, 3) if startup_s is not None else None,
        "stall_count": stalls,
        "stall_time_s": round(stall_time, 3),
        "rebuffer_ratio": round(stall_time / total_view, 4) if total_view > 0 else None,
        "avg_throughput_mbps": round(downloaded * 8 / wall / 1e6, 3) if wall > 0 else None,
        "bytes_downloaded": downloaded,
        "wall_time_s": round(wall, 3),
        "completed": played >= duration,
        "aborted_deadline": aborted,
        "error": error,
    }
    return result, 200


@app.route("/ops/stream_client", methods=["POST"])
@require_api_key
def stream_client():
    payload = request.get_json(force=True, silent=True) or {}
    run_id = _begin_run("stream_client")
    if run_id is None:
        return jsonify({"status": "ERROR", "error": "agente ocupado con otra prueba"}), 409
    try:
        result, status_code = op_stream_client(payload)
        result["run_id"] = run_id
        _save_result(run_id, "stream_client", result)
        return jsonify(result), status_code
    finally:
        _end_run()


# ---------------------------------------------------------------------------
# POST /ops/net_test (iperf3)
# ---------------------------------------------------------------------------
def op_net_test(payload):
    server = payload.get("server")
    port = int(payload.get("port", 5201))
    duration = int(payload.get("duration", 10))
    protocol = payload.get("protocol", "tcp")
    bitrate = str(payload.get("bitrate", "") or "").strip().upper()   # ej. 10M (UDP: por defecto iperf3 usa 1M)

    if not server:
        return {"status": "ERROR", "error": "falta 'server'"}, 400
    if protocol not in ("tcp", "udp"):
        return {"status": "ERROR", "error": "'protocol' debe ser 'tcp' o 'udp'"}, 400
    if not _target_host_port_allowed(server, port):
        return {"status": "ERROR", "error": f"destino no autorizado: {server}:{port}"}, 403
    if bitrate:
        import re as _re
        m = _re.fullmatch(r"(\d+(?:\.\d+)?)([KMG]?)", bitrate)
        mult = {"": 1e-6, "K": 1e-3, "M": 1, "G": 1e3}
        if not m or float(m.group(1)) * mult[m.group(2)] > 1000:
            return {"status": "ERROR", "error": "'bitrate' invalido (ej. 10M; maximo 1000M)"}, 400
    if not _which("iperf3"):
        return {"status": "ERROR", "error": "iperf3 no esta instalado en este host"}, 500

    cmd = [_which("iperf3"), "-c", server, "-p", str(port), "-t", str(duration), "-J"]
    if protocol == "udp":
        cmd.append("-u")
    if bitrate:
        cmd += ["-b", bitrate]

    try:
        proc = subprocess.run(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=duration + 30
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"status": "ERROR", "error": f"fallo al ejecutar iperf3: {exc}"}, 500

    stdout = proc.stdout or ""
    stderr = proc.stderr or ""

    if not stdout or not stdout.strip():
        return {
            "status": "ERROR",
            "error": (
                f"iperf3 no genero salida en stdout (returncode={proc.returncode}). "
                "Revisar 'raw_output_tail' para ver que escribio en stderr."
            ),
            "raw_output_tail": "\n".join(stderr.splitlines()[-15:]),
        }, 500

    try:
        parsed = json.loads(stdout)
    except json.JSONDecodeError as exc:
        return {
            "status": "ERROR",
            "error": f"no se pudo interpretar la salida JSON de iperf3: {exc}",
            "raw_output_tail": "\n".join((stdout + stderr).splitlines()[-15:]),
        }, 500

    if "error" in parsed:
        return {
            "status": "ERROR",
            "error": f"iperf3 reporto error: {parsed['error']}",
            "raw_output_tail": "\n".join((stdout + stderr).splitlines()[-15:]),
        }, 500

    end = parsed.get("end", {})
    if protocol == "tcp":
        sum_recv = end.get("sum_received", {})
        sum_sent = end.get("sum_sent", {})
        result = {
            "status": "OK",
            "tool": "iperf3",
            "protocol": "tcp",
            "server": server,
            "port": port,
            "duration_s": duration,
            "throughput_mbps": round(sum_recv.get("bits_per_second", 0) / 1e6, 2),
            "retransmits": sum_sent.get("retransmits"),
        }
    else:
        sum_ = end.get("sum", {})
        result = {
            "status": "OK",
            "tool": "iperf3",
            "protocol": "udp",
            "server": server,
            "port": port,
            "duration_s": duration,
            "bitrate_target": bitrate or "1M",
            "throughput_mbps": round(sum_.get("bits_per_second", 0) / 1e6, 2),
            "jitter_ms": sum_.get("jitter_ms"),
            "packet_loss_pct": sum_.get("lost_percent"),
            "lost_packets": sum_.get("lost_packets"),
        }
    return result, 200


@app.route("/ops/net_test", methods=["POST"])
@require_api_key
def net_test():
    payload = request.get_json(force=True, silent=True) or {}
    run_id = _begin_run("net_test")
    if run_id is None:
        return jsonify({"status": "ERROR", "error": "agente ocupado con otra prueba"}), 409
    try:
        result, status_code = op_net_test(payload)
        result["run_id"] = run_id
        _save_result(run_id, "net_test", result)
        return jsonify(result), status_code
    finally:
        _end_run()


# ---------------------------------------------------------------------------
# POST /ops/abort, POST /ops/restore
# ---------------------------------------------------------------------------
@app.route("/ops/abort", methods=["POST"])
@require_api_key
def abort():
    proc = _current_run.get("process")
    if proc is not None:
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass
    was_busy = _run_lock.locked()
    _abort_event.set()
    # espera a que el generador en curso termine solo (lo hace en <1-2 s);
    # si no libera el lock a tiempo, se fuerza para no dejar el agente bloqueado
    t_end = time.time() + 6
    while _run_lock.locked() and time.time() < t_end:
        time.sleep(0.1)
    forced = False
    if _run_lock.locked():
        _end_run()
        forced = True
    return jsonify({"status": "OK", "aborted": was_busy, "forced_release": forced})


@app.route("/ops/restore", methods=["POST"])
@require_api_key
def restore():
    system = platform.system().lower()
    # ab y stress-ng ya no son procesos externos que el agente lance (Fase 4
    # y esta actualizacion los reemplazaron por generadores propios en
    # Python) -- solo iperf3 sigue siendo un binario externo real.
    for binname in ("iperf3",):
        try:
            if system == "windows":
                subprocess.run(["taskkill", "/IM", f"{binname}.exe", "/F"], capture_output=True)
            else:
                subprocess.run(["pkill", "-f", binname], capture_output=True)
        except Exception:  # noqa: BLE001
            pass
    _end_run()
    try:
        shutil.rmtree(AGENT_BASE_DIR, ignore_errors=True)
        os.makedirs(AGENT_BASE_DIR, exist_ok=True)
    except OSError:
        pass
    return jsonify({"status": "OK"})


def _self_destruct(purge):
    """Termina el proceso del agente; con purge borra la carpeta de instalacion
    (solo si la creo el instalador: marcador .orca_installed, nunca un repo)."""
    proc = _current_run.get("process")
    if proc is not None:
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass
    _abort_event.set()
    purged = False
    here = os.path.dirname(os.path.abspath(__file__))
    if purge and os.path.exists(os.path.join(here, ".orca_installed")):
        try:
            if platform.system().lower() == "windows":
                subprocess.Popen(
                    f'cmd /c cd /d %TEMP% & ping -n 5 127.0.0.1 >nul & rmdir /s /q "{here}"',
                    shell=True, close_fds=True,
                    creationflags=0x00000008 | 0x00000200,
                )
            else:
                subprocess.Popen(["sh", "-c", f'cd /; sleep 3; rm -rf "{here}"'],
                                 start_new_session=True, close_fds=True)
            purged = True
        except Exception:  # noqa: BLE001
            purged = False
    threading.Timer(0.8, lambda: os._exit(0)).start()
    return purged


@app.route("/ops/shutdown", methods=["POST"])
@require_api_key
def shutdown():
    """Termina el proceso del agente (no queda instalado como servicio)."""
    payload = request.get_json(force=True, silent=True) or {}
    purged = _self_destruct(bool(payload.get("purge")))
    return jsonify({"status": "OK", "message": "agente finalizando", "purged": purged})


# Vida maxima: pasado AGENT_TTL_MIN minutos (o AGENT_TTL_S segundos) el agente se
# apaga solo y borra su carpeta, para que nunca quede corriendo en un PC institucional.
# Si en ese momento hay una prueba en curso, espera a que termine (max. 10 min mas).
def _ttl_watch(ttl_s):
    time.sleep(ttl_s)
    t_end = time.time() + 600
    while _run_lock.locked() and time.time() < t_end:
        time.sleep(2)
    print("[ORCA] tiempo de vida agotado: el agente se apaga y borra su carpeta", flush=True)
    _self_destruct(True)


def _tls_files():
    """Certificado autofirmado propio de este agente (se crea al primer arranque y
    se borra con la carpeta al retirar el agente). Requiere el paquete cryptography."""
    here = os.path.dirname(os.path.abspath(__file__))
    cert, key = os.path.join(here, "tls_cert.pem"), os.path.join(here, "tls_key.pem")
    if os.path.exists(cert) and os.path.exists(key):
        return cert, key
    try:
        import datetime as _dt
        import ipaddress as _ip
        import socket as _so
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID
    except ImportError:
        raise SystemExit("AGENT_TLS=1 pero falta el paquete 'cryptography' (pip install cryptography)")
    k = rsa.generate_private_key(public_exponent=65537, key_size=2048)  # RSA: compatible con Windows PowerShell 5.1
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"orca-agent-{platform.node()}")])
    alt = [x509.DNSName("localhost"), x509.IPAddress(_ip.ip_address("127.0.0.1"))]
    try:
        s_ = _so.socket(_so.AF_INET, _so.SOCK_DGRAM); s_.connect(("10.255.255.255", 1))
        alt.append(x509.IPAddress(_ip.ip_address(s_.getsockname()[0]))); s_.close()
    except OSError:
        pass
    now = _dt.datetime.now(_dt.timezone.utc)
    c = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(k.public_key())
         .serial_number(x509.random_serial_number()).not_valid_before(now - _dt.timedelta(minutes=5))
         .not_valid_after(now + _dt.timedelta(days=30))
         .add_extension(x509.SubjectAlternativeName(alt), critical=False).sign(k, hashes.SHA256()))
    with open(key, "wb") as f:
        f.write(k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()))
    with open(cert, "wb") as f:
        f.write(c.public_bytes(serialization.Encoding.PEM))
    try:
        os.chmod(key, 0o600)
    except OSError:
        pass
    return cert, key


if __name__ == "__main__":
    info = _hostinfo()
    print("=" * 60)
    print("ORCA Agent")
    print(f"Host: {info['hostname']} ({info['os']}) - {info['cpu_logical']} CPUs logicos")
    print(f"Puerto: {AGENT_PORT}")
    print(f"Directorio de evidencia: {AGENT_BASE_DIR}")
    print(f"Destinos permitidos (ALLOWED_TARGETS): {sorted(ALLOWED_TARGETS) or '(ninguno)'}")
    print("=" * 60)
    _ttl = float(os.environ.get("AGENT_TTL_S", "0") or 0) or float(os.environ.get("AGENT_TTL_MIN", "0") or 0) * 60
    if _ttl > 0:
        print(f"Vida maxima del agente: {int(_ttl // 60)} min (luego se apaga y se borra)")
        threading.Thread(target=_ttl_watch, args=(_ttl,), daemon=True).start()
    ssl_ctx = None
    if AGENT_TLS:
        ssl_ctx = _tls_files()
        print(f"Canal cifrado: HTTPS (TLS) con certificado propio {ssl_ctx[0]}")
    else:
        print("Canal sin cifrar (HTTP). Para cifrar: AGENT_TLS=1 en .env")
    app.run(host="0.0.0.0", port=AGENT_PORT, ssl_context=ssl_ctx, threaded=True)
