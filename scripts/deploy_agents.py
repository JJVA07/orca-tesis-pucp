#!/usr/bin/env python3
"""
Despliegue de agentes ORCA desde UNA sola maquina (la del orquestador), por SSH.
Solo PCs Ubuntu con servidor SSH activo. NO requiere ir PC por PC.

  # 1) ver que PCs del rango tienen SSH abierto
  python scripts/deploy_agents.py scan --cidr 192.168.35.0/24

  # 2) instalar/actualizar agentes (usa el instalador servido en --pkg-url)
  $env:LAB_SSH_PASS='...'; $env:SUDO_PASS='...'      (PowerShell; no se guardan en disco)
  python scripts/deploy_agents.py install --hosts 192.168.35.158,192.168.35.159 --user labtel \
      --agent-key <AGENT_API_KEY> --suts 192.168.35.79 --pkg-url http://192.168.35.79:8082

  # 3) estado / desinstalar
  python scripts/deploy_agents.py status    --hosts ... --user labtel
  python scripts/deploy_agents.py uninstall --hosts ... --user labtel

Requiere: pip install paramiko   (en el venv del orquestador)
ESTADO: escrito y compilado, SIN probar contra equipos reales todavia.
"""
import argparse
import concurrent.futures as cf
import ipaddress
import os
import socket
import sys

try:
    import paramiko
except ImportError:
    paramiko = None


def _need_paramiko():
    if paramiko is None:
        sys.exit("Falta paramiko: pip install paramiko")


def port_open(ip, port=22, timeout=0.6):
    try:
        with socket.create_connection((str(ip), port), timeout=timeout):
            return True
    except OSError:
        return False


def cmd_scan(args):
    net = ipaddress.ip_network(args.cidr, strict=False)
    with cf.ThreadPoolExecutor(64) as ex:
        res = list(ex.map(lambda ip: (str(ip), port_open(ip)), net.hosts()))
    found = [ip for ip, ok in res if ok]
    print(f"Hosts con SSH (22) abierto en {args.cidr}: {len(found)}")
    for ip in found:
        print("  ", ip)


def run_remote(host, user, password, command, timeout=600):
    c = paramiko.SSHClient()
    c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        c.connect(host, username=user, password=password, timeout=8, banner_timeout=8, auth_timeout=8)
        _, out, err = c.exec_command(command, timeout=timeout, get_pty=False)
        text = out.read().decode(errors="replace") + err.read().decode(errors="replace")
        return host, out.channel.recv_exit_status(), text.strip()
    except Exception as exc:  # noqa: BLE001
        return host, 255, f"fallo SSH: {exc}"
    finally:
        c.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scan"); s.add_argument("--cidr", required=True)
    for name in ("install", "status", "uninstall"):
        p = sub.add_parser(name)
        p.add_argument("--hosts", required=True, help="IPs separadas por coma")
        p.add_argument("--user", default="labtel")
        if name == "install":
            p.add_argument("--agent-key", required=True)
            p.add_argument("--suts", required=True, help="IPs de SUT separadas por coma")
            p.add_argument("--pkg-url", required=True)
    args = ap.parse_args()

    if args.cmd == "scan":
        return cmd_scan(args)

    _need_paramiko()
    pw = os.environ.get("LAB_SSH_PASS")
    if not pw:
        sys.exit("Define la variable de entorno LAB_SSH_PASS (clave SSH del usuario).")
    sudo = os.environ.get("SUDO_PASS", pw)
    hosts = [h.strip() for h in args.hosts.split(",") if h.strip()]

    if args.cmd == "install":
        fetch = ("python3 -c \"import urllib.request as u;open('/tmp/orca_i.sh','wb')"
                 f".write(u.urlopen('{args.pkg_url}/install_agent_ubuntu.sh').read())\"")
        command = (f"{fetch} && SUDO_PASS='{sudo}' bash /tmp/orca_i.sh {args.agent_key} {args.suts} {args.pkg_url}")
    elif args.cmd == "status":
        command = ("python3 -c \"import urllib.request as u;print(u.urlopen('http://127.0.0.1:5000/health',timeout=4).read().decode())\" "
                   "|| echo 'agente no responde'")
    else:
        # "[a]gent.py": el corchete evita que pkill coincida con la propia linea de este comando
        command = ("pkill -u $(id -u) -f '[a]gent.py'; pkill iperf3; rm -rf ~/orca ~/sut; echo desinstalado; true")

    with cf.ThreadPoolExecutor(min(16, len(hosts))) as ex:
        for host, code, text in ex.map(lambda h: run_remote(h, args.user, pw, command), hosts):
            last = text.splitlines()[-1] if text else ""
            print(f"[{'OK ' if code == 0 else 'ERR'}] {host}: {last}")
            if code != 0 and text:
                print("      ", text[-400:].replace("\n", "\n       "))


if __name__ == "__main__":
    main()
