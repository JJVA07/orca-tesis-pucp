"""
storage.py - Fase 2
=====================

Persistencia de corridas en SQLite. Cada llamada a /ops/http_load,
/ops/cpu_stress o /ops/net_test del orquestador queda guardada
automaticamente aqui. El historial sobrevive un reinicio del proceso
del orquestador, a diferencia del HOST_CACHE en memoria.

Ubicacion de la base de datos configurable via ORCA_DB_PATH (default:
<repo>/data/orca.db).
"""

import hashlib
import json
import os
import sqlite3
from typing import Any, Dict, List, Optional

_DEFAULT_DB_PATH = os.path.join(os.path.dirname(__file__), "..", "data", "orca.db")
DB_PATH = os.path.abspath(os.environ.get("ORCA_DB_PATH", _DEFAULT_DB_PATH))


def _connect() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    conn = _connect()
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS runs (
                run_id TEXT PRIMARY KEY,
                scenario_id TEXT,
                op_type TEXT NOT NULL,
                ts TEXT NOT NULL,
                params_json TEXT NOT NULL,
                ok INTEGER NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS results (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL,
                ip TEXT NOT NULL,
                ok INTEGER NOT NULL,
                status_code INTEGER,
                data_json TEXT,
                FOREIGN KEY(run_id) REFERENCES runs(run_id)
            )
        """)
        cols = [r[1] for r in conn.execute("PRAGMA table_info(runs)")]
        if "sha256" not in cols:   # huella de integridad de cada corrida
            conn.execute("ALTER TABLE runs ADD COLUMN sha256 TEXT")
        conn.commit()
    finally:
        conn.close()


def run_digest(run_id, scenario_id, op_type, ts, params, rows) -> str:
    """SHA-256 de la corrida (parametros + resultado de cada agente, en orden fijo).
    Si alguien cambia un dato en la base, la huella deja de coincidir."""
    body = {"run_id": run_id, "scenario_id": scenario_id, "op_type": op_type, "ts": ts,
            "params": params, "results": sorted(rows, key=lambda r: (r["ip"], json.dumps(r, sort_keys=True)))}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def save_run(run_id: str, scenario_id: Optional[str], op_type: str, ts: str,
             params: Dict[str, Any], ok: bool, results: List[Dict[str, Any]]) -> None:
    conn = _connect()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO runs (run_id, scenario_id, op_type, ts, params_json, ok) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (run_id, scenario_id, op_type, ts, json.dumps(params), 1 if ok else 0),
        )
        conn.execute("DELETE FROM results WHERE run_id = ?", (run_id,))
        rows = []
        for item in results:
            ip = item.get("ip")
            resp = item.get("response", {})
            row = {"ip": ip, "ok": 1 if resp.get("ok") else 0, "status_code": resp.get("status_code"),
                   "data": json.loads(json.dumps(resp.get("data", {})))}
            rows.append(row)
            conn.execute(
                "INSERT INTO results (run_id, ip, ok, status_code, data_json) VALUES (?, ?, ?, ?, ?)",
                (run_id, ip, row["ok"], row["status_code"], json.dumps(resp.get("data", {}))),
            )
        conn.execute("UPDATE runs SET sha256 = ? WHERE run_id = ?",
                     (run_digest(run_id, scenario_id, op_type, ts, json.loads(json.dumps(params)), rows), run_id))
        conn.commit()
    finally:
        conn.close()


def list_runs(limit: int = 50, scenario_id: Optional[str] = None) -> List[Dict[str, Any]]:
    conn = _connect()
    try:
        if scenario_id:
            rows = conn.execute(
                "SELECT run_id, scenario_id, op_type, ts, ok FROM runs "
                "WHERE scenario_id = ? ORDER BY ts DESC LIMIT ?",
                (scenario_id, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT run_id, scenario_id, op_type, ts, ok FROM runs ORDER BY ts DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) | {"ok": bool(r["ok"])} for r in rows]
    finally:
        conn.close()


def get_run(run_id: str) -> Optional[Dict[str, Any]]:
    conn = _connect()
    try:
        run = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        if not run:
            return None
        run_dict = dict(run)
        run_dict["params"] = json.loads(run_dict.pop("params_json"))
        run_dict["ok"] = bool(run_dict["ok"])

        rows = conn.execute(
            "SELECT ip, ok, status_code, data_json FROM results WHERE run_id = ?", (run_id,)
        ).fetchall()
        results = []
        for r in rows:
            d = dict(r)
            d["ok"] = bool(d["ok"])
            d["data"] = json.loads(d.pop("data_json") or "{}")
            results.append(d)
        run_dict["results"] = results
        return run_dict
    finally:
        conn.close()


def verify_run(run_id: str) -> Dict[str, Any]:
    """Recalcula la huella de una corrida guardada y la compara con la registrada."""
    run = get_run(run_id)
    if run is None:
        return {"ok": False, "error": "no existe"}
    rows = [{"ip": r["ip"], "ok": 1 if r["ok"] else 0, "status_code": r["status_code"], "data": r["data"]}
            for r in run.get("results", [])]
    calc = run_digest(run["run_id"], run["scenario_id"], run["op_type"], run["ts"], run["params"], rows)
    return {"ok": True, "run_id": run_id, "stored": run.get("sha256"), "computed": calc,
            "intact": run.get("sha256") == calc}
