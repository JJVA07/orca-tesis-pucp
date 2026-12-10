"""
run_cpu_stress.py - Fase 1
============================

Reemplaza a legacy/master.py. Ejecuta un barrido de niveles de carga de CPU
(bajo/medio/alto, igual que el script viejo) pero a traves del ORQUESTADOR,
usando la operacion segura /ops/cpu_stress en vez de hablarle directo a
cada agente.

Uso:
    python scripts/run_cpu_stress.py \
        --orch-host 192.168.18.74 --orch-port 8000 --orch-api-key TU_ORCH_API_KEY \
        --targets 192.168.56.101,192.168.18.245 \
        --duration 10
"""

import argparse
import json
import os
import sys
import time
import uuid
from datetime import datetime

import requests

# Mismos niveles que legacy/master.py, para poder comparar directamente.
LEVELS = [("bajo", 1), ("medio", 2), ("alto", 4)]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--orch-host", default="localhost")
    parser.add_argument("--orch-port", type=int, default=8000)
    parser.add_argument("--orch-api-key", required=True)
    parser.add_argument("--targets", required=True)
    parser.add_argument("--duration", type=int, default=10)
    parser.add_argument("--pause-between-levels", type=int, default=2)
    parser.add_argument("--output-dir", default="data/results")
    args = parser.parse_args()

    targets = [t.strip() for t in args.targets.split(",") if t.strip()]
    base = f"http://{args.orch_host}:{args.orch_port}"
    headers = {"x-api-key": args.orch_api_key}
    sweep_id = str(uuid.uuid4())[:8]
    all_results = []

    print(f"=== Barrido de niveles de CPU via orquestador ({base}) ===")
    print(f"Targets: {targets}  |  duracion por nivel: {args.duration}s\n")

    for level_name, workers in LEVELS:
        print(f"--- Nivel: {level_name} (workers={workers}) ---")
        payload = {
            "targets": targets,
            "duration": args.duration,
            "workers": workers,
            "level": level_name,
        }
        try:
            r = requests.post(f"{base}/ops/cpu_stress", json=payload, headers=headers,
                               timeout=args.duration + 30)
        except Exception as e:
            print(f"  ERROR: no se pudo contactar al orquestador: {e}")
            sys.exit(1)

        if r.status_code != 200:
            print(f"  ERROR: el orquestador respondio {r.status_code}: {r.text}")
            continue

        data = r.json()
        for item in data.get("results", []):
            ip = item["ip"]
            resp = item["response"]
            if resp.get("ok"):
                m = resp["data"].get("metrics", {})
                print(f"  {ip}: OK  cpu_avg={m.get('cpu_avg')}%  cpu_max={m.get('cpu_max')}%  "
                      f"bogo_ops_per_sec={m.get('bogo_ops_per_sec')}")
            else:
                error = resp.get("data", {}).get("error", resp.get("error", "desconocido"))
                print(f"  {ip}: FALLO  ({error})")

        all_results.append(data)
        print()
        time.sleep(args.pause_between_levels)

    os.makedirs(args.output_dir, exist_ok=True)
    out_path = os.path.join(args.output_dir, f"results_cpu_{sweep_id}.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump({
            "sweep_id": sweep_id,
            "ts": datetime.now().isoformat(timespec="seconds"),
            "targets": targets,
            "duration_per_level": args.duration,
            "levels": [lvl for lvl, _ in LEVELS],
            "raw_results": all_results,
        }, f, indent=2)

    print(f"Guardado: {out_path}")


if __name__ == "__main__":
    main()
