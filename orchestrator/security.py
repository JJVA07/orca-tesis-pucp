"""
security.py - Seguridad del orquestador ORCA
============================================

  * Inicio de sesion del panel: usuario + contrasena guardada con hash
    (PBKDF2-SHA256, 240 000 iteraciones, sal aleatoria). Nunca en texto plano.
  * Sesiones en memoria con cookie HttpOnly + SameSite=Strict (+ Secure con HTTPS),
    cierre por inactividad y token anti-CSRF para toda accion que cambie algo.
  * Bloqueo temporal de la IP tras varios intentos fallidos de inicio de sesion
    y registro de cada intento en security.log.
  * Clave distinta por agente: se deriva de una clave maestra y de la IP del
    agente (HMAC-SHA256). El navegador nunca recibe ninguna clave de agente.
  * Token de inscripcion de corta vida para que el instalador de Windows pida
    SU clave al orquestador (un solo comando, sin escribir claves a mano).
  * Certificado TLS autofirmado para servir el panel y la API por HTTPS.

Crear o cambiar la contrasena del panel (PC principal, PowerShell, carpeta orchestrator):
    .\\venv\\Scripts\\python.exe security.py set-password
"""

import base64
import datetime
import getpass
import hashlib
import hmac
import os
import secrets
import sys
import threading
import time
from typing import Dict, Optional, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
ENV_PATH = os.path.join(HERE, ".env")
LOG_PATH = os.path.join(HERE, "security.log")
TLS_DIR = os.path.join(HERE, "tls")

PBKDF2_ITERS = 240_000
SESSION_IDLE_S = int(os.environ.get("PANEL_SESSION_IDLE_MIN", "30")) * 60
LOGIN_MAX_FAILS = 5
LOGIN_WINDOW_S = 300
LOGIN_BLOCK_S = 300
ENROLL_TTL_S = int(os.environ.get("ENROLL_TTL_MIN", "240")) * 60

_lock = threading.Lock()


# --------------------------------------------------------------------- registro
def log(msg: str) -> None:
    line = f"{datetime.datetime.now().isoformat(timespec='seconds')} {msg}"
    print("[SEGURIDAD] " + line, flush=True)
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


# ------------------------------------------------------------------ contrasenas
def hash_password(pw: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), salt, PBKDF2_ITERS)
    return f"pbkdf2_sha256${PBKDF2_ITERS}${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        algo, iters, salt_b64, dk_b64 = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), base64.b64decode(salt_b64), int(iters))
        return hmac.compare_digest(dk, base64.b64decode(dk_b64))
    except Exception:  # noqa: BLE001
        return False


# ------------------------------------------------------------------- sesiones
SESSIONS: Dict[str, Dict] = {}
_fails: Dict[str, list] = {}
_blocked: Dict[str, float] = {}


def login_blocked(ip: str) -> int:
    with _lock:
        until = _blocked.get(ip, 0)
        return int(until - time.time()) if until > time.time() else 0


def check_login(ip: str, user: str, pw: str) -> Optional[Tuple[str, str]]:
    """Devuelve (session_id, csrf) si las credenciales son correctas; registra el intento."""
    exp_user = os.environ.get("PANEL_USER", "admin").strip()
    exp_hash = os.environ.get("PANEL_PASS_HASH", "").strip()
    ok = bool(exp_hash) and hmac.compare_digest(user.encode(), exp_user.encode()) and verify_password(pw, exp_hash)
    now = time.time()
    with _lock:
        if not ok:
            f = [t for t in _fails.get(ip, []) if now - t < LOGIN_WINDOW_S] + [now]
            _fails[ip] = f
            if len(f) >= LOGIN_MAX_FAILS:
                _blocked[ip] = now + LOGIN_BLOCK_S
                _fails[ip] = []
                log(f"login: IP {ip} bloqueada {LOGIN_BLOCK_S} s tras {LOGIN_MAX_FAILS} intentos fallidos")
            else:
                log(f"login fallido desde {ip} (usuario '{user[:40]}') {len(f)}/{LOGIN_MAX_FAILS}")
            return None
        _fails.pop(ip, None)
        sid, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
        SESSIONS[sid] = {"user": user, "csrf": csrf, "last": now, "ip": ip}
    log(f"login correcto de '{user}' desde {ip}")
    return sid, csrf


def get_session(sid: Optional[str]) -> Optional[Dict]:
    if not sid:
        return None
    with _lock:
        s = SESSIONS.get(sid)
        if not s:
            return None
        if time.time() - s["last"] > SESSION_IDLE_S:
            SESSIONS.pop(sid, None)
            log(f"sesion de '{s['user']}' cerrada por inactividad")
            return None
        s["last"] = time.time()
        return s


def logout(sid: Optional[str]) -> None:
    with _lock:
        s = SESSIONS.pop(sid or "", None)
    if s:
        log(f"logout de '{s['user']}'")


# -------------------------------------------------------- claves por agente
def agent_key(master: str, ip: str) -> str:
    """Clave propia de cada agente: HMAC-SHA256(clave maestra, IP). Si se filtra la
    clave de una PC, no sirve para las demas."""
    return hmac.new(master.encode("utf-8"), f"orca-agent:{ip}".encode("utf-8"), hashlib.sha256).hexdigest()[:48]


# ------------------------------------------------------ token de inscripcion
_enroll = {"token": secrets.token_urlsafe(12), "exp": time.time() + ENROLL_TTL_S}


def enroll_token() -> Dict:
    with _lock:
        return {"token": _enroll["token"], "expires_in_min": max(0, int((_enroll["exp"] - time.time()) / 60))}


def rotate_enroll() -> Dict:
    with _lock:
        _enroll.update(token=secrets.token_urlsafe(12), exp=time.time() + ENROLL_TTL_S)
    log("token de inscripcion renovado")
    return enroll_token()


def enroll_ok(token: str) -> bool:
    with _lock:
        return time.time() < _enroll["exp"] and hmac.compare_digest(token.encode(), _enroll["token"].encode())


# ---------------------------------------------------------------------- TLS
def tls_files(host_ip: str) -> Optional[Tuple[str, str]]:
    cert, key = os.path.join(TLS_DIR, "orca_cert.pem"), os.path.join(TLS_DIR, "orca_key.pem")
    if os.path.exists(cert) and os.path.exists(key):
        return cert, key
    try:
        import ipaddress
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID
    except ImportError:
        print("AVISO: falta 'cryptography' (pip install cryptography); el orquestador sigue en HTTP")
        return None
    os.makedirs(TLS_DIR, exist_ok=True)
    k = rsa.generate_private_key(public_exponent=65537, key_size=2048)  # RSA: compatible con Windows PowerShell 5.1
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "orca-orquestador")])
    alt = [x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
    try:
        alt.append(x509.IPAddress(ipaddress.ip_address(host_ip)))
    except ValueError:
        pass
    now = datetime.datetime.now(datetime.timezone.utc)
    c = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(k.public_key())
         .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(minutes=5))
         .not_valid_after(now + datetime.timedelta(days=90))
         .add_extension(x509.SubjectAlternativeName(alt), critical=False).sign(k, hashes.SHA256()))
    with open(key, "wb") as f:
        f.write(k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()))
    with open(cert, "wb") as f:
        f.write(c.public_bytes(serialization.Encoding.PEM))
    fp = c.fingerprint(hashes.SHA256()).hex(":").upper()
    log(f"certificado TLS creado; huella SHA-256 {fp}")
    return cert, key


# ------------------------------------------------------------------ CLI
def _set_env(key: str, value: str) -> None:
    lines = []
    if os.path.exists(ENV_PATH):
        with open(ENV_PATH, encoding="utf-8") as f:
            lines = [ln for ln in f.read().splitlines() if not ln.startswith(key + "=")]
    lines.append(f"{key}={value}")
    with open(ENV_PATH, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "set-password":
        user = input("Usuario del panel [admin]: ").strip() or "admin"
        while True:
            p1 = getpass.getpass("Nueva contrasena (min. 10 caracteres): ")
            if len(p1) < 10:
                print("Muy corta."); continue
            if p1 != getpass.getpass("Repite la contrasena: "):
                print("No coinciden."); continue
            break
        _set_env("PANEL_USER", user)
        _set_env("PANEL_PASS_HASH", hash_password(p1))
        print(f"Listo: usuario '{user}' guardado en {ENV_PATH} (solo el hash, no la contrasena).")
    else:
        print(__doc__)
