"""
Smoke test - Fase 0
====================

Corre automaticamente las 8 pruebas de seguridad de la Fase 0
directamente contra UN agente
(sin pasar por el orquestador, para aislar problemas).

Uso:
    python scripts/smoke_test_fase0.py --host 192.168.56.101 --port 5000 \
        --api-key TU_AGENT_API_KEY --allowed-url http://192.168.56.101:8080/

Requiere que el agente ya este corriendo en ese host, y que
ALLOWED_TARGETS del agente incluya el host:puerto de --allowed-url.
"""

import argparse
import sys

import requests

PASS = "PASS"
FAIL = "FAIL"

results = []


def check(name, condition, detail=""):
    status = PASS if condition else FAIL
    results.append((name, status, detail))
    print(f"[{status}] {name}" + (f" - {detail}" if detail else ""))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", type=int, default=5000)
    parser.add_argument("--api-key", required=True)
    parser.add_argument("--allowed-url", required=True,
                         help="URL que SI debe estar en ALLOWED_TARGETS del agente")
    parser.add_argument("--disallowed-url", default="http://example.com/",
                         help="URL que NO debe estar en ALLOWED_TARGETS (para probar el rechazo)")
    args = parser.parse_args()

    base = f"http://{args.host}:{args.port}"
    good_headers = {"X-API-Key": args.api_key}
    bad_headers = {"X-API-Key": "clave-incorrecta-a-proposito"}

    # Test 1: /health publico, sin API key
    try:
        r = requests.get(f"{base}/health", timeout=5)
        check("1. /health responde sin API key", r.status_code == 200, f"status={r.status_code}")
    except Exception as e:
        check("1. /health responde sin API key", False, str(e))

    # Test 2: operacion real sin API key debe ser rechazada
    try:
        r = requests.post(f"{base}/ops/cpu_stress", json={"duration": 2, "workers": 1}, timeout=5)
        check("2. cpu_stress sin API key es rechazado", r.status_code in (401, 403), f"status={r.status_code}")
    except Exception as e:
        check("2. cpu_stress sin API key es rechazado", False, str(e))

    # Test 3: operacion real con API key correcta funciona
    try:
        r = requests.post(f"{base}/ops/cpu_stress", json={"duration": 2, "workers": 1},
                           headers=good_headers, timeout=15)
        ok = r.status_code == 200 and r.json().get("status") == "OK"
        check("3. cpu_stress con API key correcta funciona", ok, f"status={r.status_code} body={r.text[:150]}")
    except Exception as e:
        check("3. cpu_stress con API key correcta funciona", False, str(e))

    # Test 4: operacion con API key incorrecta es rechazada
    try:
        r = requests.post(f"{base}/ops/cpu_stress", json={"duration": 2, "workers": 1},
                           headers=bad_headers, timeout=5)
        check("4. cpu_stress con API key incorrecta es rechazado", r.status_code in (401, 403), f"status={r.status_code}")
    except Exception as e:
        check("4. cpu_stress con API key incorrecta es rechazado", False, str(e))

    # Test 5: URL fuera de la lista blanca es rechazada
    try:
        r = requests.post(f"{base}/ops/http_load",
                           json={"url": args.disallowed_url, "requests": 10, "concurrency": 1},
                           headers=good_headers, timeout=5)
        check("5. URL fuera de allow-list es rechazada", r.status_code == 403, f"status={r.status_code}")
    except Exception as e:
        check("5. URL fuera de allow-list es rechazada", False, str(e))

    # Test 6: operacion inventada no existe (404, Flask no tiene esa ruta)
    try:
        r = requests.post(f"{base}/ops/shell_exec", json={"cmd": "whoami"}, headers=good_headers, timeout=5)
        check("6. operacion inventada es rechazada", r.status_code == 404, f"status={r.status_code}")
    except Exception as e:
        check("6. operacion inventada es rechazada", False, str(e))

    # Test 7: URL permitida SI funciona (validacion positiva del allow-list)
    try:
        r = requests.post(f"{base}/ops/http_load",
                           json={"url": args.allowed_url, "requests": 20, "concurrency": 2},
                           headers=good_headers, timeout=30)
        ok = r.status_code == 200
        check("7. URL permitida en allow-list funciona", ok, f"status={r.status_code} body={r.text[:150]}")
    except Exception as e:
        check("7. URL permitida en allow-list funciona", False, str(e))

    # Test 8: restore limpia el estado del agente
    try:
        r = requests.post(f"{base}/ops/restore", json={}, headers=good_headers, timeout=15)
        check("8. restore funciona con API key correcta", r.status_code == 200, f"status={r.status_code}")
    except Exception as e:
        check("8. restore funciona con API key correcta", False, str(e))

    print("\n--- Resumen ---")
    passed = sum(1 for _, s, _ in results if s == PASS)
    total = len(results)
    print(f"{passed}/{total} pruebas pasaron")
    if passed < total:
        print("Revisa las pruebas marcadas FAIL antes de dar la Fase 0 por cerrada.")
        sys.exit(1)
    print("Fase 0 verificada correctamente en este host.")


if __name__ == "__main__":
    main()
