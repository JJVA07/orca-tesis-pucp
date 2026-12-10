"""
Prueba unitaria del calculo de percentiles:
"armar una lista de prueba conocida ... calcular a mano cual deberia ser
el p50/p95/p99; correr esos mismos datos por tu funcion de calculo".

No requiere red ni hosts fisicos: prueba pura sobre la funcion
compute_latency_stats() de agent/agent.py.
"""

import os
import sys

os.environ.setdefault("AGENT_API_KEY", "clave-de-prueba")  # el agente exige una clave al importarse
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "agent"))

from agent import compute_latency_stats  # noqa: E402


def test_known_dataset_1_to_100():
    # Latencias de 1 a 100 ms (dataset "a mano" del plan de verificacion).
    # Con el metodo de interpolacion lineal (igual al numpy.percentile
    # por defecto / tipo 7 de R):
    #   p50 -> posicion (100-1)*0.50 = 49.5 -> interpola entre 50 y 51 -> 50.5
    #   p95 -> posicion (100-1)*0.95 = 94.05 -> interpola entre 95 y 96 -> 95.05
    #   p99 -> posicion (100-1)*0.99 = 98.01 -> interpola entre 99 y 100 -> 99.01
    data = [float(i) for i in range(1, 101)]
    stats = compute_latency_stats(data)

    assert stats["min_ms"] == 1.0
    assert stats["max_ms"] == 100.0
    assert stats["mean_ms"] == 50.5
    assert abs(stats["p50_ms"] - 50.5) < 1e-6
    assert abs(stats["p95_ms"] - 95.05) < 1e-6
    assert abs(stats["p99_ms"] - 99.01) < 1e-6


def test_single_value():
    stats = compute_latency_stats([42.0])
    assert stats["p50_ms"] == 42.0
    assert stats["p95_ms"] == 42.0
    assert stats["p99_ms"] == 42.0
    assert stats["mean_ms"] == 42.0


def test_empty_list():
    stats = compute_latency_stats([])
    assert stats["p50_ms"] is None
    assert stats["mean_ms"] is None


def test_small_known_dataset():
    # Dataset pequeno para verificar a mano sin ambiguedad:
    # [10, 20, 30, 40, 50] (5 valores, indices 0..4)
    #   p50 -> posicion (5-1)*0.50 = 2.0 -> exacto -> valor[2] = 30
    #   p95 -> posicion (5-1)*0.95 = 3.8 -> interpola entre valor[3]=40 y valor[4]=50
    #          -> 40*(4-3.8) + 50*(3.8-3) = 40*0.2 + 50*0.8 = 8 + 40 = 48
    #   p99 -> posicion (5-1)*0.99 = 3.96 -> 40*0.04 + 50*0.96 = 1.6 + 48 = 49.6
    data = [10.0, 20.0, 30.0, 40.0, 50.0]
    stats = compute_latency_stats(data)
    assert stats["p50_ms"] == 30.0
    assert abs(stats["p95_ms"] - 48.0) < 1e-6
    assert abs(stats["p99_ms"] - 49.6) < 1e-6
    assert stats["mean_ms"] == 30.0


if __name__ == "__main__":
    test_known_dataset_1_to_100()
    test_single_value()
    test_empty_list()
    test_small_known_dataset()
    print("Todas las pruebas de percentiles pasaron correctamente.")
