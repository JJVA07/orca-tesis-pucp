"""
panel.py - Panel web de ORCA (backend de la interfaz)
=====================================================

Agrega al orquestador todo lo necesario para operar el laboratorio desde el
navegador, sin escribir comandos:

  GET  /panel                 interfaz web (frontend/)
  GET  /pkg/<archivo>         paquete de instalacion del agente (solo lista blanca)
  GET  /config                configuracion visible para la interfaz
  GET  /sut/status            estado del servidor bajo prueba (SUT) y de la sonda
  POST /sut/start|/sut/stop   arranca / detiene el SUT y la sonda en este equipo
  POST /deploy/ubuntu         instala agentes en PCs Ubuntu por SSH
  GET  /deploy/windows_cmd    comando de una linea para PCs Windows
  POST /deploy/windows        instalacion por WinRM (opcional, si pywinrm esta)
  POST /ops/shutdown          retira agentes (termina el proceso; purge borra la carpeta)
  POST /jobs                  lanza un escenario (barrido de clientes x repeticiones)
  GET  /jobs, /jobs/<id>      progreso;  POST /jobs/<id>/abort  aborta
  GET  /scenarios             escenarios guardados en la base de datos
  GET  /summary/<scenario>    metricas agregadas + recursos del servidor y de los clientes
  GET  /export/<scenario>     CSV del resumen

Todas las rutas (salvo /panel, /pkg y /health) exigen X-API-Key del orquestador.
Las claves SSH/WinRM se usan solo en memoria durante la llamada; no se guardan.
"""

import csv
import io
import os
import shlex
import socket
import statistics
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional

import shutil

import requests
from fastapi import Header, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
PKG_FILES = {
    "agent.py": os.path.join(REPO, "agent", "agent.py"),
    "requirements.txt": os.path.join(REPO, "agent", "requirements.txt"),
    "install_agent_windows.ps1": os.path.join(REPO, "lab", "install_agent_windows.ps1"),
    "install_agent_ubuntu.sh": os.path.join(REPO, "lab", "install_agent_ubuntu.sh"),
}
SMALL_HTML = "<!doctype html><html><head><meta charset='utf-8'><title>ORCA SUT</title></head><body>" \
             "<h1>ORCA - servidor bajo prueba</h1>" + ("<p>" + "contenido de prueba " * 20 + "</p>") * 4 + \
             "</body></html>\n"


def register(app, d: Dict[str, Any]):
    """d = globals() de main.py (helpers y configuracion del orquestador)."""
    storage = d["storage"]
    require = d["_require_orch_key"]
    dispatch = d["_dispatch"]
    ORCH_PORT = d["ORCH_PORT"]
    key_for_agent = d["key_for_agent"]
    AGENT_TLS = d["AGENT_TLS"]
    security = d["security"]

    PROBE_API_KEY = os.environ.get("PROBE_API_KEY", "").strip()
    if not PROBE_API_KEY:  # misma clave que usa la sonda: se toma de sut_probe/.env
        try:
            with open(os.path.join(REPO, "sut_probe", ".env"), encoding="utf-8") as f:
                for line in f:
                    if line.strip().startswith("PROBE_API_KEY="):
                        PROBE_API_KEY = line.split("=", 1)[1].strip().strip("'\"")
        except OSError:
            pass
    PROBE_PORT = int(os.environ.get("PROBE_PORT", "5300"))
    SUT_PORT = int(os.environ.get("SUT_PORT", "8081"))
    SUT_DIR = os.path.abspath(os.environ.get("SUT_DIR", os.path.join(REPO, "media")))

    def sut_host() -> str:
        h = os.environ.get("SUT_HOST", "").strip()
        if h:
            return h
        c = d["get_local_ipv4_candidates"]()
        return c[0] if c else "127.0.0.1"

    def pkg_url() -> str:
        scheme = os.environ.get("ORCH_SCHEME") or ("https" if d["ORCH_TLS"] else "http")
        return os.environ.get("PKG_URL", f"{scheme}://{sut_host()}:{ORCH_PORT}/pkg").rstrip("/")

    # ------------------------------------------------------------------ estatico
    front = os.path.join(REPO, "frontend")
    if os.path.isdir(front):
        app.mount("/panel/static", StaticFiles(directory=front), name="panel_static")

    @app.get("/panel", include_in_schema=False)
    def panel_index():
        return FileResponse(os.path.join(front, "index.html"))

    @app.get("/pkg/{name}", include_in_schema=False)
    def pkg(name: str):
        path = PKG_FILES.get(name)
        if not path or not os.path.exists(path):
            raise HTTPException(404, "no existe")
        return FileResponse(path, media_type="text/plain; charset=utf-8")

    @app.get("/config")
    def config(x_api_key: Optional[str] = Header(None)):
        require(x_api_key)
        return {"ok": True, "sut_host": sut_host(), "sut_port": SUT_PORT, "probe_port": PROBE_PORT,
                "pkg_url": pkg_url(), "orch_port": ORCH_PORT, "probe_configured": bool(PROBE_API_KEY),
                "http_url": f"http://{sut_host()}:{SUT_PORT}/small.html",
                "stream_url": f"http://{sut_host()}:{SUT_PORT}/demo_20mbps.mp4",
                "cidr_default": os.environ.get("LAB_CIDR", "192.168.35.128/26"),
                "security": {"panel_https": (os.environ.get("ORCH_SCHEME") or ("https" if d["ORCH_TLS"] else "http")) == "https",
                             "agent_tls": AGENT_TLS, "agent_key_mode": d["AGENT_KEY_MODE"]}}

    # ------------------------------------------------------------------ SUT + sonda
    PROCS: Dict[str, subprocess.Popen] = {}

    def tcp_open(host: str, port: int, t: float = 0.7) -> bool:
        try:
            with socket.create_connection((host, port), timeout=t):
                return True
        except OSError:
            return False

    def probe_call(path: str, timeout: float = 10.0) -> Dict[str, Any]:
        try:
            r = requests.post(f"http://{sut_host()}:{PROBE_PORT}{path}", headers={"X-API-Key": PROBE_API_KEY},
                              timeout=timeout)
            return {"ok": r.ok, "status_code": r.status_code, "data": r.json() if r.text else {}}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}

    @app.get("/sut/status")
    def sut_status(x_api_key: Optional[str] = Header(None)):
        require(x_api_key)
        h = sut_host()
        return {"ok": True, "host": h,
                "sut": {"port": SUT_PORT, "up": tcp_open(h, SUT_PORT),
                        "managed": "sut" in PROCS and PROCS["sut"].poll() is None, "dir": SUT_DIR,
                        "has_small": os.path.exists(os.path.join(SUT_DIR, "small.html")),
                        "has_video": os.path.exists(os.path.join(SUT_DIR, "demo_20mbps.mp4"))},
                "probe": {"port": PROBE_PORT, "up": tcp_open(h, PROBE_PORT),
                          "managed": "probe" in PROCS and PROCS["probe"].poll() is None,
                          "configured": bool(PROBE_API_KEY)},
                "iperf": {"up": iperf_up(), "wanted": IPERF_N, "first_port": IPERF_BASE,
                          "installed": bool(iperf_bin())}}

    IPERF_BASE = 5201
    IPERF_N = int(os.environ.get("IPERF_SERVERS", "28"))

    def iperf_bin() -> Optional[str]:
        return os.environ.get("IPERF3_PATH") or shutil.which("iperf3")

    def iperf_up() -> int:
        return sum(1 for p in PROCS.get("iperf", []) if p.poll() is None)

    class SutReq(BaseModel):
        what: str = Field("all", pattern="^(all|sut|probe|iperf)$")

    def _venv_python(folder: str) -> str:
        for rel in (("venv", "Scripts", "python.exe"), ("venv", "bin", "python")):
            p = os.path.join(REPO, folder, *rel)
            if os.path.exists(p):
                return p
        return sys.executable

    @app.post("/sut/start")
    def sut_start(req: SutReq, x_api_key: Optional[str] = Header(None)):
        require(x_api_key)
        out = {}
        if req.what in ("all", "sut"):
            if tcp_open(sut_host(), SUT_PORT):
                out["sut"] = "ya estaba activo"
            else:
                os.makedirs(SUT_DIR, exist_ok=True)
                sm = os.path.join(SUT_DIR, "small.html")
                if not os.path.exists(sm):
                    with open(sm, "w", encoding="utf-8") as f:
                        f.write(SMALL_HTML)
                PROCS["sut"] = subprocess.Popen(
                    [sys.executable, "-m", "http.server", str(SUT_PORT), "--directory", SUT_DIR],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                out["sut"] = "iniciado"
        if req.what in ("all", "probe"):
            if not PROBE_API_KEY:
                out["probe"] = "falta PROBE_API_KEY en el .env del orquestador"
            elif tcp_open(sut_host(), PROBE_PORT):
                out["probe"] = "ya estaba activa"
            else:
                env = dict(os.environ, PROBE_API_KEY=PROBE_API_KEY, PROBE_PORT=str(PROBE_PORT))
                PROCS["probe"] = subprocess.Popen(
                    [_venv_python("sut_probe"), os.path.join(REPO, "sut_probe", "probe.py")],
                    env=env, cwd=os.path.join(REPO, "sut_probe"),
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                out["probe"] = "iniciada"
        if req.what in ("all", "iperf"):
            b = iperf_bin()
            if not b:
                out["iperf"] = "iperf3 no encontrado (instalalo o define IPERF3_PATH en .env)"
            elif iperf_up() >= IPERF_N:
                out["iperf"] = f"ya activos ({iperf_up()})"
            else:
                PROCS["iperf"] = [p for p in PROCS.get("iperf", []) if p.poll() is None]
                busy = {p.args[3] for p in PROCS["iperf"]}
                for i in range(IPERF_N):
                    port = str(IPERF_BASE + i)
                    if port not in busy:
                        PROCS["iperf"].append(subprocess.Popen([b, "-s", "-p", port], stdout=subprocess.DEVNULL,
                                                               stderr=subprocess.DEVNULL))
                out["iperf"] = f"{IPERF_N} servidores iperf3 (puertos {IPERF_BASE}-{IPERF_BASE + IPERF_N - 1})"
        time.sleep(1.5)
        return {"ok": True, "result": out}

    @app.post("/sut/stop")
    def sut_stop(req: SutReq, x_api_key: Optional[str] = Header(None)):
        require(x_api_key)
        out = {}
        if req.what in ("all", "iperf"):
            ps = PROCS.pop("iperf", [])
            for p in ps:
                if p.poll() is None:
                    p.terminate()
            out["iperf"] = f"{len(ps)} detenidos"
        for k in ("sut", "probe"):
            if req.what in ("all", k):
                p = PROCS.pop(k, None)
                if p and p.poll() is None:
                    p.terminate()
                    out[k] = "detenido"
                else:
                    out[k] = "no lo habia iniciado este panel"
        return {"ok": True, "result": out}

    # ------------------------------------------------------------------ despliegue
    class UbuntuDeploy(BaseModel):
        hosts: List[str]
        user: str = "labtel"
        password: str
        sudo_password: Optional[str] = None
        ttl_min: int = Field(180, ge=10, le=720)

    def _ssh(host: str, user: str, pw: str, cmd: str) -> Dict[str, Any]:
        try:
            import paramiko
        except ImportError:
            return {"ip": host, "ok": False, "out": "falta paramiko (pip install paramiko)"}
        c = paramiko.SSHClient()
        c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            c.connect(host, username=user, password=pw, timeout=8, banner_timeout=8, auth_timeout=8)
            _, so, se = c.exec_command(cmd, timeout=900)
            text = so.read().decode(errors="replace") + se.read().decode(errors="replace")
            code = so.channel.recv_exit_status()
            return {"ip": host, "ok": code == 0, "out": text.strip()[-600:]}
        except Exception as e:  # noqa: BLE001
            return {"ip": host, "ok": False, "out": f"fallo SSH: {e}"}
        finally:
            c.close()

    @app.post("/deploy/ubuntu")
    def deploy_ubuntu(req: UbuntuDeploy, x_api_key: Optional[str] = Header(None)):
        require(x_api_key)
        pk = pkg_url()
        sp = req.sudo_password or req.password
        tls = "1" if AGENT_TLS else "0"

        def cmd_for(h: str) -> str:   # cada PC recibe SU clave (derivada de su IP)
            return (f"python3 -c \"import ssl,urllib.request;open('/tmp/orca_inst.sh','wb').write("
                    f"urllib.request.urlopen('{pk}/install_agent_ubuntu.sh',context=ssl._create_unverified_context()).read())\" && "
                    f"SUDO_PASS={shlex.quote(sp)} bash /tmp/orca_inst.sh {shlex.quote(key_for_agent(h))} "
                    f"{shlex.quote(sut_host())} {shlex.quote(pk)} {req.ttl_min} {tls}; rc=$?; rm -f /tmp/orca_inst.sh; exit $rc")
        with ThreadPoolExecutor(max_workers=8) as ex:
            res = list(ex.map(lambda h: _ssh(h, req.user, req.password, cmd_for(h)), req.hosts))
        security.log(f"despliegue Ubuntu por SSH en {len(req.hosts)} PC: "
                     f"{sum(1 for r in res if r['ok'])} correctas")
        return {"ok": all(r["ok"] for r in res), "results": res}

    def _win_cmd(ttl: int = 180) -> str:
        """Comando de una linea para pegar en PowerShell de cada PC Windows. No lleva
        ninguna clave: el instalador pide la suya al orquestador con un token de
        inscripcion de corta vida."""
        pk = pkg_url()
        tok = security.enroll_token()["token"]
        tls = "1" if AGENT_TLS else "0"
        return (f"curl.exe -sSfk -o $env:TEMP\\orca_i.ps1 {pk}/install_agent_windows.ps1; "
                f"powershell -NoProfile -ExecutionPolicy Bypass -File $env:TEMP\\orca_i.ps1 -Token '{tok}' "
                f"-Suts '{sut_host()}' -Pkg '{pk}' -Ttl {ttl} -Tls {tls}; Remove-Item $env:TEMP\\orca_i.ps1 -Force")

    # ------- comandos cortos para escribir en cada PC (sin entrar al panel) -------
    # Solo funcionan mientras el codigo de inscripcion este vigente; cada uso queda
    # registrado y «Generar codigo nuevo» los invalida al instante.
    def _short_ok(request) -> bool:
        ip = request.client.host if request.client else "?"
        ok = security.enroll_token()["expires_in_min"] > 0
        security.log(f"comando corto pedido desde {ip}: {'entregado' if ok else 'rechazado (codigo vencido)'}")
        return ok

    # ------- iperf3 para los PCs Windows (no trae iperf3): se sirve el mismo
    # ejecutable que usa esta laptop para los servidores (solo iperf3.exe y sus DLL cygwin)
    def _iperf_files() -> Dict[str, str]:
        b = iperf_bin()
        if not b or not b.lower().endswith(".exe"):
            return {}
        folder = os.path.dirname(b)
        out = {"iperf3.exe": b}
        for f in os.listdir(folder):
            fl = f.lower()
            if fl.endswith(".dll") and (fl.startswith("cyg") or "iperf" in fl or fl.startswith("libiperf")):
                out[f] = os.path.join(folder, f)
        return out

    @app.get("/pkgbin/list", include_in_schema=False)
    def pkgbin_list():
        return PlainTextResponse("\n".join(sorted(_iperf_files())) + "\n")

    @app.get("/pkgbin/{name}", include_in_schema=False)
    def pkgbin(name: str):
        path = _iperf_files().get(name)
        if not path:
            raise HTTPException(404, "no existe")
        return FileResponse(path, media_type="application/octet-stream")

    @app.get("/w", include_in_schema=False)
    def short_windows(request: Request):
        if not _short_ok(request):
            raise HTTPException(403, "codigo de inscripcion vencido: genere uno nuevo en el panel")
        return PlainTextResponse(_win_cmd() + "\n")

    @app.get("/u", include_in_schema=False)
    def short_ubuntu(request: Request):
        if not _short_ok(request):
            raise HTTPException(403, "codigo de inscripcion vencido: genere uno nuevo en el panel")
        pk, tok = pkg_url(), security.enroll_token()["token"]
        orch = pk[:-4] if pk.endswith("/pkg") else pk
        tls = "1" if AGENT_TLS else "0"
        return PlainTextResponse(
            "set -e\n"
            f"KEY=$(wget -qO- --no-check-certificate '{orch}/enroll?t={tok}')\n"
            f"wget -qO /tmp/orca_inst.sh --no-check-certificate '{pk}/install_agent_ubuntu.sh'\n"
            f"bash /tmp/orca_inst.sh \"$KEY\" '{sut_host()}' '{pk}' 180 {tls}; rm -f /tmp/orca_inst.sh\n")

    @app.get("/deploy/windows_cmd")
    def windows_cmd(x_api_key: Optional[str] = Header(None)):
        require(x_api_key)
        h = f"{sut_host()}:{ORCH_PORT}"
        return {"ok": True, "command": _win_cmd(), "short_win": f"iex (curl.exe -sk https://{h}/w)",
                "short_ubuntu": f"bash <(wget -qO- --no-check-certificate https://{h}/u)", **security.enroll_token()}

    @app.post("/deploy/enroll_rotate")
    def enroll_rotate(x_api_key: Optional[str] = Header(None)):
        require(x_api_key)
        security.rotate_enroll()
        return windows_cmd(x_api_key)

    class WinDeploy(BaseModel):
        hosts: List[str]
        user: str
        password: str

    @app.post("/deploy/windows")
    def deploy_windows(req: WinDeploy, x_api_key: Optional[str] = Header(None)):
        require(x_api_key)
        try:
            import winrm
        except ImportError:
            raise HTTPException(501, "falta pywinrm (pip install pywinrm); use el comando de una linea")

        def one(h):
            try:
                s = winrm.Session(h, auth=(req.user, req.password), transport="ntlm",
                                  read_timeout_sec=900, operation_timeout_sec=890)
                r = s.run_ps(_win_cmd())
                return {"ip": h, "ok": r.status_code == 0, "out": (r.std_out + r.std_err).decode(errors="replace")[-600:]}
            except Exception as e:  # noqa: BLE001
                return {"ip": h, "ok": False, "out": f"fallo WinRM: {e}"}
        with ThreadPoolExecutor(max_workers=6) as ex:
            res = list(ex.map(one, req.hosts))
        return {"ok": all(r["ok"] for r in res), "results": res}

    class ShutdownReq(BaseModel):
        targets: List[str]
        purge: bool = False

    @app.post("/ops/shutdown")
    def ops_shutdown(req: ShutdownReq, x_api_key: Optional[str] = Header(None)):
        require(x_api_key)
        res = dispatch("/ops/shutdown", req.targets, {"purge": req.purge}, str(uuid.uuid4()), agent_timeout=10.0)
        time.sleep(2)
        still = [t for t in req.targets if d["safe_get"](t, "/health", 1.0).get("ok")]
        res["still_online"] = still
        return res

    # ------------------------------------------------------------------ trabajos
    JOBS: Dict[str, Dict[str, Any]] = {}
    JOB_LOCK = threading.Lock()

    class JobReq(BaseModel):
        kind: str = Field(..., pattern="^(http_load|stream_client|cpu_stress|net_test)$")
        scenario_id: str = Field(..., min_length=3, max_length=80, pattern="^[A-Za-z0-9_.-]+$")
        targets: List[str]
        stages: List[int] = Field(..., description="cantidades de clientes a recorrer (p. ej. 5,10,20,28)")
        reps: int = Field(3, ge=1, le=10)
        pause_s: int = Field(5, ge=0, le=120)
        use_probe: bool = True
        params: Dict[str, Any] = {}

    def _timeout(kind, p):
        if kind == "http_load":
            return max(60.0, float(p.get("requests", 1000)) / 10)
        if kind == "stream_client":
            return float(p.get("duration", 30)) * 3 + 60
        return float(p.get("duration", 10)) + 30

    def _log(job, msg):
        job["log"].append(f"{time.strftime('%H:%M:%S')}  {msg}")

    def dispatch_net(targets: List[str], params: Dict[str, Any], run_id: str) -> Dict[str, Any]:
        """iperf3 atiende una prueba a la vez por puerto: cada cliente usa su propio
        servidor (puerto base + posicion del cliente)."""
        base = int(params.get("port", IPERF_BASE))
        to = _timeout("net_test", params)

        def one(i_ip):
            i, ip = i_ip
            pl = dict(params, port=base + i, run_id=run_id)
            return {"ip": ip, "response": d["safe_post"](ip, "/ops/net_test", pl, to)}
        with ThreadPoolExecutor(max_workers=max(1, len(targets))) as ex:
            results = list(ex.map(one, enumerate(targets)))
        return {"ok": all(r["response"].get("ok") for r in results), "run_id": run_id,
                "ts": d["now_iso"](), "results": results}

    def run_job(job, req: JobReq):
        try:
            total = len(req.stages) * req.reps
            job["progress"] = {"done": 0, "total": total}
            probe_ok = req.use_probe and bool(PROBE_API_KEY)
            if req.use_probe and not probe_ok:
                _log(job, "AVISO: sonda sin PROBE_API_KEY; se ejecuta sin sonda")
            for n in req.stages:
                tg = req.targets[:n]
                sid = f"{req.scenario_id}_n{n}"
                job["current"] = f"{n} clientes"
                for rep in range(1, req.reps + 1):
                    if job["abort"]:
                        raise InterruptedError
                    _log(job, f"{n} clientes - repeticion {rep}/{req.reps}: iniciando")
                    if probe_ok:
                        r = probe_call("/probe/start")
                        if not r.get("ok"):
                            _log(job, f"  sonda no arranco: {r.get('error') or r.get('data')}")
                            probe_ok_rep = False
                        else:
                            probe_ok_rep = True
                    else:
                        probe_ok_rep = False
                    run_id = str(uuid.uuid4())
                    if req.kind == "net_test":
                        res = dispatch_net(tg, dict(req.params), run_id)
                    else:
                        res = dispatch(f"/ops/{req.kind}", tg, dict(req.params), run_id,
                                       agent_timeout=_timeout(req.kind, req.params))
                    if job["abort"]:
                        raise InterruptedError  # no se guarda una corrida abortada
                    probe_res = probe_call("/probe/stop") if probe_ok_rep else None
                    storage.save_run(run_id, sid, req.kind, res["ts"], dict(req.params), res["ok"], res["results"])
                    if probe_res and probe_res.get("ok"):
                        pdata = probe_res["data"]
                        storage.save_run(str(uuid.uuid4()), sid + "__sonda", "sut_probe", res["ts"],
                                         {"run_id_carga": run_id, "clientes": n}, True,
                                         [{"ip": sut_host(), "response": {"ok": True, "status_code": 200, "data": pdata}}])
                        _log(job, f"  sonda: CPU {pdata.get('cpu_avg_pct')}% (max {pdata.get('cpu_max_pct')}%), "
                                  f"RAM {pdata.get('mem_avg_pct')}%")
                    okc = sum(1 for x in res["results"] if x["response"].get("ok") and
                              x["response"].get("data", {}).get("status") == "OK")
                    _log(job, f"  {okc}/{len(tg)} clientes OK" + ("" if res["ok"] else "  (hubo fallos)"))
                    job["progress"]["done"] += 1
                    if job["abort"]:
                        raise InterruptedError
                    if rep < req.reps or n != req.stages[-1]:
                        for _ in range(req.pause_s):
                            if job["abort"]:
                                raise InterruptedError
                            time.sleep(1)
            job["state"] = "done"
            _log(job, "escenario terminado")
        except InterruptedError:
            job["state"] = "aborted"
            _log(job, "abortado por el usuario")
        except Exception as e:  # noqa: BLE001
            job["state"] = "error"
            _log(job, f"ERROR: {e}")
        finally:
            job["finished"] = time.time()

    @app.post("/jobs")
    def jobs_create(req: JobReq, x_api_key: Optional[str] = Header(None)):
        require(x_api_key)
        if len(req.targets) < max(req.stages):
            raise HTTPException(400, f"se piden {max(req.stages)} clientes pero hay {len(req.targets)} seleccionados")
        with JOB_LOCK:
            if any(j["state"] == "running" for j in JOBS.values()):
                raise HTTPException(409, "ya hay un escenario en ejecucion")
            jid = uuid.uuid4().hex[:8]
            job = {"id": jid, "kind": req.kind, "scenario_id": req.scenario_id, "state": "running",
                   "created": time.time(), "log": [], "abort": False, "current": "", "targets": list(req.targets),
                   "progress": {"done": 0, "total": len(req.stages) * req.reps}}
            JOBS[jid] = job
        threading.Thread(target=run_job, args=(job, req), daemon=True).start()
        return {"ok": True, "job_id": jid}

    @app.get("/jobs")
    def jobs_list(x_api_key: Optional[str] = Header(None)):
        require(x_api_key)
        return {"ok": True, "jobs": [{k: v for k, v in j.items() if k not in ("log", "targets")}
                                      for j in sorted(JOBS.values(), key=lambda j: -j["created"])]}

    @app.get("/jobs/{jid}")
    def jobs_get(jid: str, x_api_key: Optional[str] = Header(None)):
        require(x_api_key)
        j = JOBS.get(jid)
        if not j:
            raise HTTPException(404, "no existe")
        return {"ok": True, "job": {k: v for k, v in j.items() if k != "targets"}}

    @app.post("/jobs/{jid}/abort")
    def jobs_abort(jid: str, x_api_key: Optional[str] = Header(None)):
        require(x_api_key)
        j = JOBS.get(jid)
        if not j:
            raise HTTPException(404, "no existe")
        j["abort"] = True
        res = dispatch("/ops/abort", j["targets"], {}, str(uuid.uuid4()), agent_timeout=15.0)
        if PROBE_API_KEY:
            probe_call("/probe/stop", 5.0)
        return {"ok": True, "abort": res["ok"]}

    # ------------------------------------------------------------------ resultados
    sys.path.insert(0, os.path.join(REPO, "analysis"))

    @app.get("/scenarios")
    def scenarios(x_api_key: Optional[str] = Header(None)):
        require(x_api_key)
        runs = storage.list_runs(limit=5000)
        agg: Dict[str, Dict[str, Any]] = {}
        for r in runs:
            sid = r.get("scenario_id")
            if not sid or sid.endswith("__sonda"):
                continue
            a = agg.setdefault(sid, {"scenario_id": sid, "op_type": r["op_type"], "runs": 0, "ts": r["ts"], "ok": 0})
            a["runs"] += 1
            a["ok"] += 1 if r.get("ok") else 0
            a["ts"] = max(a["ts"], r["ts"])
        return {"ok": True, "scenarios": sorted(agg.values(), key=lambda a: a["ts"], reverse=True),
                "db": os.path.basename(storage.DB_PATH)}

    def _mean(v):
        v = [x for x in v if x is not None]
        return round(statistics.fmean(v), 2) if v else None

    def build_summary(sid: str, op: str) -> Dict[str, Any]:
        import aggregate_results as ag
        try:
            runs = ag.load_runs(sid)
        except SystemExit:
            raise HTTPException(404, "sin corridas para ese escenario")
        res = ag.aggregate(runs, op)
        res.pop("host_failures", None)
        # recursos de los clientes (solo http_load los reporta)
        cc, cm, cx = [], [], []
        for run in runs:
            for r in run["results"]:
                dd = r.get("data", {}) or {}
                cc.append(dd.get("client_cpu_avg_pct")); cx.append(dd.get("client_cpu_max_pct"))
                cm.append(dd.get("client_mem_avg_pct"))
        res["clients_resources"] = {"cpu_avg_pct": _mean(cc), "cpu_max_pct": max([x for x in cx if x is not None], default=None),
                                    "mem_avg_pct": _mean(cm)}
        # recursos del servidor (sonda)
        res["server_probe"] = None
        try:
            pr = [storage.get_run(s["run_id"]) for s in storage.list_runs(limit=1000, scenario_id=sid + "__sonda")]
        except Exception:  # noqa: BLE001
            pr = []
        pd = [r["results"][0].get("data", {}) for r in pr if r and r.get("results")]
        if pd:
            mbps = [(x["net_bytes_sent"] * 8 / x["duration_s"] / 1e6) for x in pd if x.get("duration_s")]
            mbr = [(x["net_bytes_recv"] * 8 / x["duration_s"] / 1e6) for x in pd if x.get("duration_s")]
            res["server_probe"] = {"n": len(pd), "cpu_avg_pct": _mean([x.get("cpu_avg_pct") for x in pd]),
                                   "cpu_max_pct": max(x.get("cpu_max_pct") or 0 for x in pd),
                                   "mem_avg_pct": _mean([x.get("mem_avg_pct") for x in pd]),
                                   "mem_max_pct": max(x.get("mem_max_pct") or 0 for x in pd),
                                   "net_tx_mbps": _mean(mbps), "net_rx_mbps": _mean(mbr)}
        return {"ok": True, "scenario_id": sid, "op_type": op, "summary": res}

    @app.get("/summary/{sid}")
    def summary(sid: str, op: Optional[str] = None, x_api_key: Optional[str] = Header(None)):
        require(x_api_key)
        if not op:
            ru = storage.list_runs(limit=1, scenario_id=sid)
            if not ru:
                raise HTTPException(404, "sin corridas para ese escenario")
            op = ru[0]["op_type"]
        return build_summary(sid, op)

    @app.get("/export/{sid}")
    def export(sid: str, op: Optional[str] = None, x_api_key: Optional[str] = Header(None)):
        require(x_api_key)
        s = summary(sid, op, x_api_key)["summary"]
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["metrica", "valor"])
        for k, v in s.items():
            if isinstance(v, dict):
                for k2, v2 in v.items():
                    w.writerow([f"{k}.{k2}", v2])
            elif isinstance(v, list):
                w.writerow([k, " | ".join(str(x) for x in v)])
            else:
                w.writerow([k, v])
        return PlainTextResponse(buf.getvalue(), media_type="text/csv; charset=utf-8",
                                 headers={"Content-Disposition": f'attachment; filename="{sid}.csv"'})
