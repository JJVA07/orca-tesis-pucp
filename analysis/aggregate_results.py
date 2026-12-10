"""
ORCA - Agregacion de resultados (analysis/aggregate_results.py)

Lee las corridas guardadas en la base SQLite (orchestrator/storage.py) para
un scenario_id dado, y calcula:

  1. Percentiles agregados (p50/p95/p99) sobre las latencias CRUDAS de
     TODOS los hosts y TODAS las repeticiones juntas (pooled), NO el
     promedio de los percentiles de cada host por separado. Promediar
     percentiles ya calculados es estadisticamente incorrecto: el p99 de
     un conjunto combinado no es el promedio de los p99 individuales.
  2. Variabilidad entre repeticiones (min/max/mean/stdev del throughput
     total por corrida), no solo un promedio suelto -- esto es lo que
     permite hablar de estabilidad/variabilidad en el Cap. 4 (Jain).
  3. (Si estan disponibles) las metricas del SUT reportadas en cada
     corrida por sut_probe, para poder correlacionar carga vs. uso del
     servidor.

Uso:
    python analysis/aggregate_results.py --scenario-id http_baseline_v1
    python analysis/aggregate_results.py --scenario-id http_baseline_v1 --csv salida.csv

No depende de agent.py ni requiere ninguna API key -- es un script de
analisis puro sobre la base de datos, pensado para correr offline.
"""

import argparse
import csv
import json
import os
import statistics
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "orchestrator"))
import storage  # noqa: E402


def _percentile(sorted_samples, pct):
    """Percentil por interpolacion lineal (misma formula que agent.py)."""
    if not sorted_samples:
        return None
    if len(sorted_samples) == 1:
        return sorted_samples[0]
    k = (len(sorted_samples) - 1) * (pct / 100.0)
    f = int(k)
    c = min(f + 1, len(sorted_samples) - 1)
    if f == c:
        return sorted_samples[f]
    return sorted_samples[f] * (c - k) + sorted_samples[c] * (k - f)


def pooled_latency_stats(all_latencies_ms):
    if not all_latencies_ms:
        return {"p50_ms": None, "p95_ms": None, "p99_ms": None, "mean_ms": None, "n": 0}
    s = sorted(all_latencies_ms)
    return {
        "p50_ms": round(_percentile(s, 50), 3),
        "p95_ms": round(_percentile(s, 95), 3),
        "p99_ms": round(_percentile(s, 99), 3),
        "mean_ms": round(statistics.fmean(s), 3),
        "n": len(s),
    }


def load_runs(scenario_id):
    """
    Devuelve la lista de corridas (una por repeticion) para un scenario_id,
    cada una con el detalle completo por host (ya con data_json parseado).
    """
    run_summaries = storage.list_runs(limit=1000, scenario_id=scenario_id)
    if not run_summaries:
        raise SystemExit(
            f"No se encontraron corridas para scenario_id='{scenario_id}' en {storage.DB_PATH}. "
            "Verifica el nombre exacto (sensible a mayusculas) o corre el escenario primero."
        )

    # storage.get_run() ya devuelve 'results' con el campo 'data' parseado
    # (dict, no texto JSON crudo) -- no hay que volver a parsear nada aqui.
    return [storage.get_run(summary["run_id"]) for summary in run_summaries]


# Metrica "aditiva" que representa el throughput total del cluster para
# cada tipo de prueba, y con que nombre mostrarla. Para http_load y
# net_test, sumar la metrica de cada host tiene sentido fisico directo
# (RPS y Mbps combinados). Para cpu_stress no existe un "throughput"
# combinado con sentido fisico igual de directo, pero bogo_ops_per_sec
# sumado SI representa el trabajo computacional total realizado por el
# cluster en ese instante, que es la cantidad comparable entre corridas.
_METRIC_BY_OP_TYPE = {
    "http_load": ("requests_per_sec", "RPS total (cluster)"),
    "net_test": ("throughput_mbps", "Mbps total (cluster)"),
    "cpu_stress": ("bogo_ops_per_sec", "bogo-ops/s total (cluster)"),
    "stream_client": ("avg_throughput_mbps", "Mbps total de streaming (cluster)"),
}


def aggregate(runs, op_type):
    """
    Agrega sobre todas las repeticiones:
      - pooled_stats: percentiles sobre TODAS las latencias crudas juntas
        (solo aplica a http_load, que reporta raw_latencies_ms)
      - per_repetition_totals: metrica "aditiva" total (suma de todos los
        hosts) por repeticion, para poder medir variabilidad entre
        repeticiones. Ver _METRIC_BY_OP_TYPE para que metrica se usa
        segun el tipo de prueba.
      - cpu_stress ademas reporta cpu_avg_pct promedio entre hosts, por
        separado (no es aditivo, promediarlo si tiene sentido fisico).
    """
    metric_key, metric_label = _METRIC_BY_OP_TYPE[op_type]

    pooled_latencies = []
    per_repetition_totals = []
    per_repetition_cpu_avg = []  # solo se llena para cpu_stress
    host_failures = []
    qoe = {"startup": [], "stalls": [], "stall_time": [], "rebuf_ratio": [], "clients": 0, "clients_with_stall": 0}

    for run in runs:
        rep_total = 0.0
        rep_has_data = False
        rep_cpu_values = []
        for r in run["results"]:
            data = r.get("data", {})
            if not r["ok"] or data.get("status") != "OK":
                host_failures.append({"run_id": run["run_id"], "ip": r["ip"], "error": data.get("error")})
                continue

            if op_type == "http_load":
                pooled_latencies.extend(data.get("raw_latencies_ms", []))

            value = data.get(metric_key)
            if value is not None:
                rep_total += value
                rep_has_data = True

            if op_type == "cpu_stress" and data.get("cpu_avg") is not None:
                rep_cpu_values.append(data.get("cpu_avg"))

            if op_type == "stream_client":
                qoe["clients"] += 1
                if data.get("startup_time_s") is not None:
                    qoe["startup"].append(data["startup_time_s"])
                qoe["stalls"].append(data.get("stall_count", 0))
                qoe["stall_time"].append(data.get("stall_time_s", 0.0))
                if data.get("rebuffer_ratio") is not None:
                    qoe["rebuf_ratio"].append(data["rebuffer_ratio"])
                if data.get("stall_count"):
                    qoe["clients_with_stall"] += 1

        if rep_has_data:
            per_repetition_totals.append(rep_total)
        if rep_cpu_values:
            per_repetition_cpu_avg.append(statistics.fmean(rep_cpu_values))

    result = {
        "n_repetitions": len(runs),
        "n_host_failures": len(host_failures),
        "host_failures": host_failures,
        "per_repetition_totals": per_repetition_totals,
        "metric_label": metric_label,
    }

    if op_type == "cpu_stress" and per_repetition_cpu_avg:
        result["cpu_avg_mean_across_reps"] = round(statistics.fmean(per_repetition_cpu_avg), 2)
        result["cpu_avg_min_across_reps"] = round(min(per_repetition_cpu_avg), 2)
        result["cpu_avg_max_across_reps"] = round(max(per_repetition_cpu_avg), 2)

    if per_repetition_totals:
        result["throughput_mean"] = round(statistics.fmean(per_repetition_totals), 2)
        result["throughput_min"] = round(min(per_repetition_totals), 2)
        result["throughput_max"] = round(max(per_repetition_totals), 2)
        result["throughput_stdev"] = (
            round(statistics.stdev(per_repetition_totals), 2) if len(per_repetition_totals) > 1 else 0.0
        )
        # coeficiente de variacion: mide cuanto varian las repeticiones
        # entre si en relacion a su propia magnitud (util para comparar
        # estabilidad entre escenarios con throughput muy distinto)
        result["throughput_cv_pct"] = (
            round(100 * result["throughput_stdev"] / result["throughput_mean"], 2)
            if result["throughput_mean"]
            else None
        )
    else:
        result.update(
            {"throughput_mean": None, "throughput_min": None, "throughput_max": None, "throughput_stdev": None, "throughput_cv_pct": None}
        )

    if op_type == "http_load":
        result["pooled_latency_stats"] = pooled_latency_stats(pooled_latencies)

    if op_type == "stream_client" and qoe["clients"]:
        result["qoe"] = {
            "client_sessions": qoe["clients"],
            "sessions_with_stall": qoe["clients_with_stall"],
            "startup_mean_s": round(statistics.fmean(qoe["startup"]), 3) if qoe["startup"] else None,
            "startup_max_s": round(max(qoe["startup"]), 3) if qoe["startup"] else None,
            "stalls_total": int(sum(qoe["stalls"])),
            "stall_time_total_s": round(sum(qoe["stall_time"]), 3),
            "rebuffer_ratio_mean": round(statistics.fmean(qoe["rebuf_ratio"]), 4) if qoe["rebuf_ratio"] else None,
        }

    return result


def print_report(scenario_id, op_type, result):
    print(f"=== Agregacion: {scenario_id} ({op_type}) ===")
    print(f"Repeticiones encontradas: {result['n_repetitions']}")
    if result["n_host_failures"]:
        print(f"Fallos de host detectados: {result['n_host_failures']}")
        for f in result["host_failures"]:
            print(f"  - run_id={f['run_id']} host={f['ip']}: {f['error']}")
    print()
    print(f"{result['metric_label']} por repeticion:")
    print(f"  Valores: {result['per_repetition_totals']}")
    print(f"  Media:   {result['throughput_mean']}")
    print(f"  Min/Max: {result['throughput_min']} / {result['throughput_max']}")
    print(f"  Desv.est: {result['throughput_stdev']}  (CV: {result['throughput_cv_pct']}%)")
    if result["throughput_cv_pct"] is not None and result["throughput_cv_pct"] > 15:
        print("  [!] Variabilidad alta entre repeticiones (CV > 15%) -- documentar en Cap. 4, no promediar sin mas.")

    if op_type == "cpu_stress" and "cpu_avg_mean_across_reps" in result:
        print()
        print("CPU promedio de los hosts, por repeticion (no aditivo, informativo):")
        print(
            f"  Media entre repeticiones: {result['cpu_avg_mean_across_reps']}%  "
            f"Min/Max: {result['cpu_avg_min_across_reps']}% / {result['cpu_avg_max_across_reps']}%"
        )

    if op_type == "stream_client" and "qoe" in result:
        q = result["qoe"]
        print()
        print("Calidad de experiencia (QoE) de streaming:")
        print(f"  Sesiones de cliente: {q['client_sessions']}  con al menos un stall: {q['sessions_with_stall']}")
        print(f"  Inicio de reproduccion: media={q['startup_mean_s']}s  max={q['startup_max_s']}s")
        print(f"  Stalls totales: {q['stalls_total']}  tiempo total en stall: {q['stall_time_total_s']}s  rebuffer ratio medio: {q['rebuffer_ratio_mean']}")

    if op_type == "http_load":
        stats = result["pooled_latency_stats"]
        print()
        print(f"Percentiles agregados sobre {stats['n']} solicitudes (todos los hosts, todas las repeticiones):")
        print(f"  p50={stats['p50_ms']}ms  p95={stats['p95_ms']}ms  p99={stats['p99_ms']}ms  mean={stats['mean_ms']}ms")


def write_csv(path, scenario_id, op_type, result):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["scenario_id", "op_type", "repeticion", "throughput_total"])
        for i, val in enumerate(result["per_repetition_totals"], start=1):
            writer.writerow([scenario_id, op_type, i, val])
    print(f"\nCSV escrito en: {path}")


def main():
    parser = argparse.ArgumentParser(description="Agrega resultados de un escenario ORCA desde la base SQLite.")
    parser.add_argument("--scenario-id", required=True)
    parser.add_argument("--op-type", default="http_load", choices=["http_load", "cpu_stress", "net_test", "stream_client"])
    parser.add_argument("--csv", default=None, help="Ruta opcional para exportar el detalle por repeticion.")
    args = parser.parse_args()

    runs = load_runs(args.scenario_id)
    result = aggregate(runs, args.op_type)
    print_report(args.scenario_id, args.op_type, result)

    if args.csv:
        write_csv(args.csv, args.scenario_id, args.op_type, result)


if __name__ == "__main__":
    main()
