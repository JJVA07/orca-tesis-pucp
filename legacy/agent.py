# Prototipo v1 (historico): agente Flask que ejecutaba comandos de shell recibidos por HTTP.
# Reemplazado por agent/agent.py (operaciones cerradas, clave API y lista de destinos).
from flask import Flask, request, jsonify
import subprocess
import socket
import os
import time
import json
import uuid
import psutil

app = Flask(__name__)
BASE_DIR = "/tmp/orca-tests"
os.makedirs(BASE_DIR, exist_ok=True)

def hostinfo():
    return {
        "hostname": socket.gethostname(),
        "cpu_logical": psutil.cpu_count(logical=True),
        "cpu_physical": psutil.cpu_count(logical=False),
        "ip_hint": request.host.split(":")[0] if request.host else None
    }

@app.route("/health", methods=["GET"])
def health():
    return jsonify({
        "status": "OK",
        "host": hostinfo(),
        "time": time.time()
    })

@app.route("/run", methods=["POST"])
def run():
    data = request.json or {}
    test = data.get("test", "cpu")
    duration = int(data.get("duration", 10))
    workers = int(data.get("workers", 1))
    level = data.get("level", "na")
    run_id = data.get("run_id", str(uuid.uuid4()))

    result = {
        "run_id": run_id,
        "test": test,
        "level": level,
        "host": hostinfo()["hostname"],
        "params": data,
        "status": "OK",
        "metrics": {}
    }

    ts_start = time.time()
    t0 = time.monotonic()

    try:
        if test != "cpu":
            result["status"] = "ERROR"
            result["error"] = f"Unknown test: {test}"
        else:
            # Ejecuta stress CPU
            p = subprocess.Popen(
                ["stress", "--cpu", str(workers), "--timeout", str(duration)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL
            )

            # Muestreo liviano para no “inflar” tiempos en VMs saturadas
            samples = []
            end = t0 + duration
            while time.monotonic() < end:
                samples.append(psutil.cpu_percent(interval=0.2))

            # Espera con margen
            try:
                p.wait(timeout=duration + 5)
            except subprocess.TimeoutExpired:
                p.kill()
                result["status"] = "ERROR"
                result["error"] = "stress did not finish in expected time"

            # Si stress falló, repórtalo
            if p.returncode not in (0, None) and result["status"] == "OK":
                result["status"] = "ERROR"
                result["error"] = f"stress failed with return code {p.returncode}"

            result["metrics"]["cpu_avg"] = round(sum(samples)/len(samples), 2) if samples else None
            result["metrics"]["cpu_max"] = round(max(samples), 2) if samples else None
            result["metrics"]["samples"] = len(samples)

    except Exception as e:
        result["status"] = "ERROR"
        result["error"] = str(e)

    t1 = time.monotonic()
    ts_end = time.time()

    result["ts_start"] = ts_start
    result["ts_end"] = ts_end
    result["duration_real"] = round(t1 - t0, 3)

    # Guardado local (evidencia)
    try:
        out_path = os.path.join(BASE_DIR, f"{run_id}_{result['host']}_{test}_{level}.json")
        with open(out_path, "w") as f:
            json.dump(result, f, indent=2)
        result["saved_to"] = out_path
    except Exception as e:
        result["saved_to"] = None
        result["save_error"] = str(e)

    return jsonify(result)

@app.route("/clean", methods=["POST"])
def clean():
    subprocess.run(["pkill", "-f", "stress"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(["rm", "-rf", BASE_DIR], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    os.makedirs(BASE_DIR, exist_ok=True)
    return jsonify({"host": socket.gethostname(), "status": "CLEANED"})

@app.route("/http_load", methods=["POST"])
def http_load():
    data = request.json or {}
    url = data.get("url")
    n = int(data.get("requests", 2000))
    c = int(data.get("concurrency", 50))

    if not url:
        return jsonify({"host": socket.gethostname(), "status": "ERROR", "error": "Missing 'url'"}), 400

    t0 = time.monotonic()
    try:
        p = subprocess.run(
            ["ab", "-n", str(n), "-c", str(c), url],
            capture_output=True, text=True, timeout=300
        )
        out = (p.stdout or "") + "\n" + (p.stderr or "")

        rps = None
        tpr = None
        failed = None

        for line in out.splitlines():
            if "Requests per second" in line:
                # Requests per second:  123.45 [#/sec] (mean)
                rps = float(line.split(":")[1].split("[")[0].strip())
            if "Time per request" in line and "(mean)" in line and tpr is None:
                # Time per request:  12.345 [ms] (mean)
                tpr = float(line.split(":")[1].split("[")[0].strip())
            if "Failed requests" in line:
                failed = int(line.split(":")[1].strip())

        status = "OK" if p.returncode == 0 else "ERROR"

        res = {
            "host": socket.gethostname(),
            "status": status,
            "url": url,
            "requests": n,
            "concurrency": c,
            "metrics": {
                "requests_per_sec": rps,
                "time_per_request_ms": tpr,
                "failed_requests": failed
            },
            "duration_real": round(time.monotonic() - t0, 3)
        }
        return jsonify(res)

    except Exception as e:
        return jsonify({"host": socket.gethostname(), "status": "ERROR", "error": str(e)}), 500

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
