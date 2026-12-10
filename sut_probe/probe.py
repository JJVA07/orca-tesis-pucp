"""
ORCA - Sonda de metricas del SUT (sut_probe/probe.py)

Corre en la MISMA maquina que el servidor bajo prueba (SUT) -- para el
setup actual, la PC principal. Mide CPU/RAM/red del servidor MIENTRAS
dura un experimento de carga, no solo de los clientes que generan la
carga (eso ya lo reportan los agentes).

No ejecuta ninguna prueba de carga ni maneja destinos externos -- solo
observa la propia maquina donde corre, asi que no necesita allow-list de
targets. Si necesita API key (misma logica que agent.py) porque igual
expone HTTP en la red del laboratorio.

Uso:
    POST /probe/start   -> arranca el muestreo en segundo plano
    POST /probe/stop    -> detiene el muestreo y devuelve el resumen
    GET  /health        -> publico

Notas de diseno:
- Un solo muestreo a la vez (lock), igual que el agente.
- psutil.cpu_percent(interval=X) BLOQUEA X segundos -- por eso corre en
  un hilo aparte con un intervalo corto (0.5s) en un loop, en vez de
  llamarlo una sola vez con un intervalo largo (eso congelaria el hilo
  del request HTTP de Flask).
- Los contadores de red (net_io_counters) son ACUMULATIVOS desde que
  arranco el sistema operativo -- por eso se guarda el valor en /start
  y se resta el valor en /stop, para obtener el delta real del periodo
  medido (no un numero acumulado sin sentido).
"""

import os
import statistics
import threading
import time

import psutil
from dotenv import load_dotenv
from flask import Flask, jsonify, request

load_dotenv()

PROBE_API_KEY = os.environ.get("PROBE_API_KEY")
if not PROBE_API_KEY:
    raise RuntimeError(
        "PROBE_API_KEY no esta configurada. Define PROBE_API_KEY en el "
        "entorno o en un archivo .env antes de arrancar la sonda."
    )

PROBE_PORT = int(os.environ.get("PROBE_PORT", "5300"))
SAMPLE_INTERVAL_S = float(os.environ.get("PROBE_SAMPLE_INTERVAL_S", "0.5"))

app = Flask(__name__)

_lock = threading.Lock()
_state = {
    "sampling": False,
    "cpu_samples": [],
    "mem_samples": [],
    "net_start": None,
    "started_at": None,
    "stop_event": None,
    "thread": None,
}


def require_api_key(fn):
    def wrapper(*args, **kwargs):
        key = request.headers.get("X-API-Key", "")
        if key != PROBE_API_KEY:
            return jsonify({"status": "ERROR", "error": "unauthorized"}), 401
        return fn(*args, **kwargs)

    wrapper.__name__ = fn.__name__
    return wrapper


def _sample_loop(stop_event):
    while not stop_event.is_set():
        cpu = psutil.cpu_percent(interval=SAMPLE_INTERVAL_S)  # bloquea SAMPLE_INTERVAL_S segundos
        mem = psutil.virtual_memory().percent
        _state["cpu_samples"].append(cpu)
        _state["mem_samples"].append(mem)


@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "OK", "sampling": _state["sampling"], "hostname": os.environ.get("COMPUTERNAME") or os.uname().nodename if hasattr(os, "uname") else "unknown"})


@app.route("/probe/start", methods=["POST"])
@require_api_key
def probe_start():
    acquired = _lock.acquire(blocking=False)
    if not acquired:
        return jsonify({"status": "ERROR", "error": "la sonda ya esta muestreando"}), 409

    _state["cpu_samples"] = []
    _state["mem_samples"] = []
    _state["net_start"] = psutil.net_io_counters()
    _state["started_at"] = time.time()
    _state["sampling"] = True

    stop_event = threading.Event()
    thread = threading.Thread(target=_sample_loop, args=(stop_event,), daemon=True)
    _state["stop_event"] = stop_event
    _state["thread"] = thread
    thread.start()

    return jsonify({"status": "OK", "message": "muestreo iniciado"})


@app.route("/probe/stop", methods=["POST"])
@require_api_key
def probe_stop():
    if not _state["sampling"]:
        return jsonify({"status": "ERROR", "error": "la sonda no estaba muestreando"}), 409

    _state["stop_event"].set()
    _state["thread"].join(timeout=SAMPLE_INTERVAL_S + 2)

    duration_s = round(time.time() - _state["started_at"], 3)
    net_end = psutil.net_io_counters()
    net_start = _state["net_start"]

    cpu_samples = _state["cpu_samples"]
    mem_samples = _state["mem_samples"]

    result = {
        "status": "OK",
        "duration_s": duration_s,
        "samples": len(cpu_samples),
        "cpu_avg_pct": round(statistics.fmean(cpu_samples), 2) if cpu_samples else None,
        "cpu_max_pct": round(max(cpu_samples), 2) if cpu_samples else None,
        "mem_avg_pct": round(statistics.fmean(mem_samples), 2) if mem_samples else None,
        "mem_max_pct": round(max(mem_samples), 2) if mem_samples else None,
        "net_bytes_sent": net_end.bytes_sent - net_start.bytes_sent,
        "net_bytes_recv": net_end.bytes_recv - net_start.bytes_recv,
    }

    _state["sampling"] = False
    _lock.release()
    return jsonify(result)


if __name__ == "__main__":
    print("=" * 60)
    print("ORCA - Sonda de metricas del SUT")
    print(f"Puerto: {PROBE_PORT}")
    print(f"Intervalo de muestreo: {SAMPLE_INTERVAL_S}s")
    print("=" * 60)
    app.run(host="0.0.0.0", port=PROBE_PORT)
