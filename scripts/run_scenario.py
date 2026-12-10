"""
ORCA - Ejecutor de escenarios declarativos (scripts/run_scenario.py)

Carga un escenario YAML (ver scenarios/*.yaml), lo valida, y lo ejecuta contra
el orquestador tantas veces como diga `repetitions`, mostrando un resumen
legible de cada corrida (adaptado al tipo de prueba: http_load / cpu_stress /
net_test).

Uso:
    python scripts/run_scenario.py --scenario scenarios/http_baseline.yaml \\
        --orch-host localhost --orch-port 8000 --orch-api-key <key>
"""

import argparse
import time

import os
import requests
import yaml

REQUIRED_FIELDS = ["scenario_id", "test_type", "targets", "params"]
VALID_TEST_TYPES = {"http_load", "cpu_stress", "net_test", "stream_client"}


def load_scenario(path):
    with open(path, "r", encoding="utf-8") as f:
        scenario = yaml.safe_load(f)

    if not isinstance(scenario, dict):
        raise ValueError(f"El escenario '{path}' no es un mapeo YAML valido.")

    missing = [field for field in REQUIRED_FIELDS if field not in scenario]
    if missing:
        raise ValueError(
            f"Al escenario '{path}' le faltan campos obligatorios: {missing}. "
            f"Campos requeridos: {REQUIRED_FIELDS}."
        )

    if scenario["test_type"] not in VALID_TEST_TYPES:
        raise ValueError(
            f"'test_type' invalido: '{scenario['test_type']}'. "
            f"Debe ser uno de: {sorted(VALID_TEST_TYPES)}."
        )

    if not isinstance(scenario["targets"], list) or not scenario["targets"]:
        raise ValueError("'targets' debe ser una lista no vacia de IPs de agentes.")

    scenario.setdefault("repetitions", 1)
    scenario.setdefault("pause_between_repetitions", 2)
    return scenario


def _summarize_ok(test_type, data):
    """
    Construye un resumen corto y legible por tipo de prueba, tolerante a
    campos ausentes (usa .get en vez de indexado directo) para no romper
    si el agente agrega/renombra campos en el futuro.
    """
    if test_type == "http_load":
        return {
            "rps": data.get("requests_per_sec"),
            "p50_ms": data.get("p50_ms"),
            "p95_ms": data.get("p95_ms"),
            "p99_ms": data.get("p99_ms"),
            "error_rate": data.get("error_rate"),
        }
    if test_type == "cpu_stress":
        return {
            "cpu_avg": data.get("cpu_avg"),
            "cpu_max": data.get("cpu_max"),
            "bogo_ops_per_sec": data.get("bogo_ops_per_sec"),
        }
    if test_type == "stream_client":
        return {
            "startup_s": data.get("startup_time_s"),
            "stalls": data.get("stall_count"),
            "stall_s": data.get("stall_time_s"),
            "rebuffer_ratio": data.get("rebuffer_ratio"),
            "mbps": data.get("avg_throughput_mbps"),
            "completed": data.get("completed"),
        }
    if test_type == "net_test":
        summary = {
            "throughput_mbps": data.get("throughput_mbps"),
        }
        if "jitter_ms" in data:
            summary["jitter_ms"] = data.get("jitter_ms")
            summary["packet_loss_pct"] = data.get("packet_loss_pct")
        else:
            summary["retransmits"] = data.get("retransmits")
        return summary
    return data


def _sut_probe_start(probe_base, probe_headers):
    try:
        resp = requests.post(f"{probe_base}/probe/start", headers=probe_headers, timeout=10)
        if resp.status_code != 200:
            print(f"      [aviso] no se pudo iniciar la sonda del SUT: {resp.text}")
            return False
        return True
    except requests.RequestException as exc:
        print(f"      [aviso] no se pudo contactar la sonda del SUT: {exc}")
        return False


def _sut_probe_stop(probe_base, probe_headers):
    try:
        resp = requests.post(f"{probe_base}/probe/stop", headers=probe_headers, timeout=10)
        if resp.status_code != 200:
            print(f"      [aviso] no se pudo detener la sonda del SUT: {resp.text}")
            return None
        return resp.json()
    except requests.RequestException as exc:
        print(f"      [aviso] no se pudo contactar la sonda del SUT al detener: {exc}")
        return None


def run_once(base, headers, scenario, repetition, probe_base=None, probe_headers=None):
    test_type = scenario["test_type"]
    payload = {
        "targets": scenario["targets"],
        "run_id": None,  # el orquestador genera uno propio por corrida
        "scenario_id": scenario["scenario_id"],
        **scenario["params"],
    }
    payload.pop("run_id", None)

    probe_active = False
    if probe_base:
        probe_active = _sut_probe_start(probe_base, probe_headers)

    resp = requests.post(f"{base}/ops/{test_type}", json=payload, headers=headers, timeout=600,
                         verify=False)  # certificado propio del orquestador

    sut_metrics = None
    if probe_active:
        sut_metrics = _sut_probe_stop(probe_base, probe_headers)

    resp.raise_for_status()
    body = resp.json()
    run_id = body.get("run_id", "desconocido")
    print(f"  [repeticion {repetition}] run_id={run_id}")

    for item in body.get("results", []):
        ip = item.get("ip", "?")
        response = item.get("response", {})
        ok = response.get("ok")
        data = response.get("data") or {}

        if ok and data.get("status") == "OK":
            summary = _summarize_ok(test_type, data)
            print(f"    - {ip}: OK  {summary}")
        else:
            error_msg = data.get("error") or response.get("error") or "error desconocido"
            print(f"    - {ip}: FALLO  ({error_msg})")
            tail = data.get("raw_output_tail")
            if tail:
                print(f"      Ultimas lineas de la herramienta en ese host:\n      {tail}")

    if sut_metrics:
        print(
            f"    [SUT] cpu_avg={sut_metrics.get('cpu_avg_pct')}%  "
            f"cpu_max={sut_metrics.get('cpu_max_pct')}%  "
            f"mem_avg={sut_metrics.get('mem_avg_pct')}%  "
            f"net_recv={sut_metrics.get('net_bytes_recv')}B  "
            f"net_sent={sut_metrics.get('net_bytes_sent')}B"
        )


def main():
    parser = argparse.ArgumentParser(description="Ejecuta un escenario ORCA contra el orquestador.")
    parser.add_argument("--scenario", required=True, help="Ruta al archivo YAML del escenario.")
    parser.add_argument("--orch-host", default="localhost")
    parser.add_argument("--orch-port", type=int, default=8000)
    parser.add_argument("--orch-api-key", required=True)
    parser.add_argument(
        "--sut-probe-host", default=None, help="IP/host de la sonda de metricas del SUT (opcional)."
    )
    parser.add_argument("--sut-probe-port", type=int, default=5300)
    parser.add_argument("--sut-probe-api-key", default=None)
    args = parser.parse_args()

    scenario = load_scenario(args.scenario)
    base = f"{os.environ.get('ORCH_SCHEME', 'https')}://{args.orch_host}:{args.orch_port}"
    try:
        import urllib3
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    except ImportError:
        pass
    headers = {"X-API-Key": args.orch_api_key}

    probe_base = None
    probe_headers = None
    if args.sut_probe_host:
        if not args.sut_probe_api_key:
            raise SystemExit("--sut-probe-api-key es obligatorio si usas --sut-probe-host")
        probe_base = f"http://{args.sut_probe_host}:{args.sut_probe_port}"
        probe_headers = {"X-API-Key": args.sut_probe_api_key}

    print(f"=== Escenario: {scenario['scenario_id']} ({scenario['test_type']}) ===")
    print(f"Targets: {scenario['targets']}")
    print(f"Repeticiones: {scenario['repetitions']}")
    if probe_base:
        print(f"Sonda del SUT: {probe_base}")
    print()

    for rep in range(1, scenario["repetitions"] + 1):
        run_once(base, headers, scenario, rep, probe_base=probe_base, probe_headers=probe_headers)
        if rep < scenario["repetitions"]:
            time.sleep(scenario["pause_between_repetitions"])

    print("\nListo. Consulta el historial completo con:")
    print(f"  GET {base}/runs?scenario_id={scenario['scenario_id']}")


if __name__ == "__main__":
    main()
