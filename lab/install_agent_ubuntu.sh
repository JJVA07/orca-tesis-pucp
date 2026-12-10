#!/usr/bin/env bash
# Instala y arranca el agente ORCA en un PC Ubuntu del laboratorio (idempotente).
# Uso:  bash install_agent_ubuntu.sh <CLAVE_DE_ESTE_PC> <SUT_IPS_separadas_por_coma> <URL_BASE_DEL_PAQUETE> [MINUTOS_DE_VIDA=180] [TLS=1]
# Normalmente lo lanza el panel por SSH, con la clave propia de cada PC (derivada de su IP).
# El agente se apaga solo y borra ~/orca al cumplirse los minutos de vida (no queda nada instalado).
# Ej.:  bash install_agent_ubuntu.sh CLAVE 192.168.35.79,192.168.35.160 http://192.168.35.79:8082
# Opcional: SUDO_PASS=... en el entorno para no escribir la clave de sudo a mano (no se guarda en disco).
set -euo pipefail
KEY="${1:?falta AGENT_API_KEY}"; SUTS="${2:?falta lista de SUT}"; PKG="${3:?falta URL base}"; TTL="${4:-180}"; TLS="${5:-1}"
DIR="$HOME/orca"; mkdir -p "$DIR"; cd "$DIR"; touch .orca_installed

SUDO() { if [ -n "${SUDO_PASS:-}" ]; then echo "$SUDO_PASS" | sudo -S -p '' "$@"; else sudo "$@"; fi; }
fetch() { python3 - "$PKG/$1" "$1" <<'PY'
import ssl, sys, urllib.request
# el orquestador usa un certificado propio (autofirmado): se acepta para esta descarga
data = urllib.request.urlopen(sys.argv[1], context=ssl._create_unverified_context(), timeout=30).read()
open(sys.argv[2], "wb").write(data)
PY
}

echo "[1/5] paquetes del sistema"
need=""
for p in python3-venv python3-pip iperf3; do dpkg -s "$p" >/dev/null 2>&1 || need="$need $p"; done
if [ -n "$need" ]; then
  # sin preguntas: iperf3 NO se instala como servicio (no debe quedar corriendo en el PC)
  SUDO sh -c 'echo "iperf3 iperf3/start_daemon boolean false" | debconf-set-selections'
  SUDO env DEBIAN_FRONTEND=noninteractive apt-get update --allow-releaseinfo-change || true
  SUDO env DEBIAN_FRONTEND=noninteractive apt-get install -y -q $need < /dev/null
fi

echo "[2/5] descargando agente"
fetch agent.py; fetch requirements.txt

echo "[3/5] entorno virtual"
[ -d venv ] || python3 -m venv venv
./venv/bin/pip install -q -r requirements.txt

echo "[4/5] .env"
T=""
IFS=',' read -ra IPS <<< "$SUTS"
for ip in "${IPS[@]}"; do
  T="$T,${ip}:8081"
  for p in $(seq 5201 5230); do T="$T,${ip}:${p}"; done
done
umask 077
printf 'AGENT_API_KEY=%s\nAGENT_PORT=5000\nAGENT_TTL_MIN=%s\nAGENT_TLS=%s\nALLOWED_TARGETS=%s\n' "$KEY" "$TTL" "$TLS" "${T#,}" > .env
chmod 600 .env

echo "[5/5] arrancando agente"
# detiene cualquier agente de este usuario, lanzado a mano o por este script
pkill -u "$(id -u)" -f "agent.py" 2>/dev/null || true
sleep 2
if ss -ltn 2>/dev/null | grep -q ":5000 "; then echo "AVISO: el puerto 5000 sigue ocupado (otro usuario/proceso)"; fi
if command -v ufw >/dev/null 2>&1 && SUDO env LC_ALL=C ufw status 2>/dev/null | grep -q "Status: active"; then SUDO ufw allow 5000/tcp || true; fi
nohup "$DIR/venv/bin/python" agent.py > agent.log 2>&1 < /dev/null &
sleep 5
IP=$(hostname -I | awk '{print $1}')
SCHEME=http; [ "$TLS" = "1" ] && SCHEME=https
python3 - "$IP" "$SCHEME" <<'PY'
import ssl, sys, urllib.request
try:
    print("OK", urllib.request.urlopen(f"{sys.argv[2]}://{sys.argv[1]}:5000/health", timeout=6,
                                       context=ssl._create_unverified_context()).read().decode())
except Exception as e:
    print("FALLO health:", e)
PY
echo "Agente en $IP:5000  (log: $DIR/agent.log)"
