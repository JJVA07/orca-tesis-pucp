"""Análisis de sensibilidad de la matriz multicriterio (Tabla 10 de la tesis).
Reproduce: pesos ±5 y ±10 p.p. (3^6 = 729 combinaciones) y 100 000 vectores aleatorios.
Uso: python analysis/sensibilidad_matriz.py   (semilla fija 2026)"""
import itertools, random

W = [25, 20, 20, 15, 10, 10]  # seguridad, portabilidad, reproducibilidad, escalabilidad, esfuerzo, costo
S = {"A": [2, 2, 2, 4, 4, 5], "B": [3, 3, 3, 5, 3, 4], "C": [4, 4, 5, 4, 2, 5]}


def puntajes(w):
    t = sum(w)
    return {k: sum(wi * si for wi, si in zip(w, v)) / t for k, v in S.items()}


for d in (5, 10):
    gana = empate = 0
    for delta in itertools.product((-d, 0, d), repeat=6):
        w = [max(0, a + b) for a, b in zip(W, delta)]
        p = puntajes(w)
        m = max(p.values())
        if p["C"] == m and sum(abs(v - m) < 1e-9 for v in p.values()) == 1:
            gana += 1
        elif abs(p["C"] - m) < 1e-9:
            empate += 1
            print(f"  empate con ±{d}: pesos {w} -> " + ", ".join(f"{k}={v:.3f}" for k, v in p.items()))
    print(f"±{d} p.p.: C primera en {gana} de 729; empates {empate}")

rng = random.Random(2026)
N = 100_000
gana_u = sum(1 for _ in range(N) if max(puntajes([rng.random() for _ in range(6)]).items(), key=lambda kv: kv[1])[0] == "C")
gana_d = sum(1 for _ in range(N) if max(puntajes([rng.expovariate(1.0) for _ in range(6)]).items(), key=lambda kv: kv[1])[0] == "C")
print(f"Pesos U(0,1) independientes y normalizados: C primera en {100*gana_u/N:.1f} %")
print(f"Pesos uniformes sobre el simplex (Dirichlet(1,...,1)): C primera en {100*gana_d/N:.1f} %")
print("Pesos iguales:", {k: round(v, 2) for k, v in puntajes([1] * 6).items()})
print("Pesos de diseño:", {k: round(v, 2) for k, v in puntajes(W).items()})
