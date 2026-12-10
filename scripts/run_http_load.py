"""
run_http_load.py - Fase 1
==========================

Reemplaza a legacy/master_http_load.py. En vez de hablarle directo a cada
agente (como hacia el script viejo, sin autenticacion ni protocolo cerrado),
este script le pide al ORQUESTADOR que despache la prueba HTTP a los hosts
indicados, usando las operaciones seguras de la Fase 0.

Uso:
    python scripts/run_http_load.py \
        --orch-host 192.168.18.74 --orch-port 8000 --orch-api-key TU_ORCH_API_KEY \
        --targets 192.168.56.101,192.168.18.245 \
        --url http://192.168.56.101:8081/ \
        --requests 3000 --concurrency 50

El resultado se imprime en pantalla (resumen legible) y se guarda completo
en data/results/results_http_<run_id>.json, en el mismo formato que ya
usaban los resultados de legacy/, para poder comparar directamente.
"""

import argparse
import json
import os
import sys
from datetime import datetime

import requests


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--orch-host", default="localhost")
    parser.add_argument("--orch-port", type=int, default=8000)
    parser.add_argument("--orch-api-key", required=True)
    parser.add_argument("--targets", required=True,
                         help="IPs de agentes separadas por coma, ej: 192.168.56.101,192.168.18.245")
    parser.add_argument("--url", required=True, help="URL del SUT (debe estar en ALLOWED_TARGETS de cada agente)")
    parser.add_argument("--requests", type=int, default=3000)
    parser.add_argument("--concurrency", type=int, default=50)
    parser.add_argument("--output-dir", default="data/results")
    args = parser.parse_args()

    targets = [t.strip() for t in args.targets.split(",") if t.strip()]
    base = f"http://{args.orch_host}:{args.orch_port}"
    headers = {"x-api-key": args.orch_api_key}
    payload = {
        "targets": targets,
        "url": args.url,
        "requests": args.requests,
        "concurrency": args.concurrency,
    }

    print(f"=== Prueba HTTP via orquestador ({base}) ===")
    print(f"Targets: {targets}")
    print(f"URL: {args.url}  |  requests={args.requests}  concurrency={args.concurrency}\n")

    try:
        r = requests.post(f"{base}/ops/http_load", json=payload, headers=headers, timeout=args.requests / 5 + 60)
    except Exception as e:
        print(f"ERROR: no se pudo contactar al orquestador: {e}")
        sys.exit(1)

    if r.status_code != 200:
        print(f"ERROR: el orquestador respondio {r.status_code}: {r.text}")
        sys.exit(1)

    data = r.json()
    run_id = data.get("run_id")

    print(f"run_id: {run_id}\n")
    print("Resultados por host:")
    for item in data.get("results", []):
        ip = item["ip"]
        resp = item["response"]
        agent_data = resp.get("data", {})
        if resp.get("ok") and agent_data.get("status") == "OK":
            metrics = agent_data.get("metrics", {})
            print(f"  - {ip}: OK  "
                  f"rps={metrics.get('requests_per_sec')}  "
                  f"tiempo_por_req_ms={metrics.get('time_per_request_ms')}  "
                  f"fallos={metrics.get('failed_requests')}")
        else:
            error = agent_data.get("error", resp.get("error", "desconocido"))
            print(f"  - {ip}: FALLO  ({error})")
            tail = agent_data.get("raw_output_tail")
            if tail:
                print(f"    Ultimas lineas de 'ab' en ese host:\n    " + tail.replace("\n", "\n    "))

    if not data.get("ok"):
        print("\nAtencion: al menos un host fallo. Revisa el detalle arriba antes de usar estos datos.")

    os.makedirs(args.output_dir, exist_ok=True)
    out_path = os.path.join(args.output_dir, f"results_http_{run_id}.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump({
            "run_id": run_id,
            "ts": datetime.now().isoformat(timespec="seconds"),
            "params": payload,
            "raw_response": data,
        }, f, indent=2)

    print(f"\nGuardado: {out_path}")


if __name__ == "__main__":
    main()
