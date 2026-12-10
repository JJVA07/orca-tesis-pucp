# Agente ORCA

Corre en cada host físico (Ubuntu o Windows) que va a generar carga.

## Instalación

```bash
cd agent
pip install -r requirements.txt --break-system-packages   # Linux, si usas el pip del sistema
# o, mejor, en un entorno virtual:
python3 -m venv venv
source venv/bin/activate          # Windows: venv\Scripts\activate
pip install -r requirements.txt
```

Herramientas externas que debe tener instaladas el sistema operativo (no son paquetes de Python):

- **Ubuntu:** `sudo apt install apache2-utils stress-ng`
- **Windows:** instala `stress-ng` (build oficial o via Chocolatey: `choco install stress-ng`) y Apache Benchmark
  (`ab`, viene con binarios de Apache HTTP Server para Windows, o usa el que trae Git for Windows en `usr/bin`).

## Configuración

```bash
cp .env.example .env
```

Edita `.env` y define:
- `AGENT_API_KEY`: genera una clave propia con `python -c "import secrets; print(secrets.token_hex(24))"`
- `ALLOWED_TARGETS`: la IP:puerto del servicio bajo prueba (SUT) autorizado. Sin esto, **todas** las pruebas HTTP se rechazan a propósito.

## Arrancar el agente

```bash
python agent.py
```

Deberías ver algo como:
```
[ORCA Agent] host=mi-pc os=linux puerto=5000
[ORCA Agent] destinos permitidos para http_load: ['192.168.x.x:8080']
```

## Verificar que funciona

Desde otra terminal (puede ser el mismo host o el orquestador):
```bash
curl http://localhost:5000/health
```

Para la batería completa de pruebas de seguridad, usa `scripts/smoke_test_fase0.py`
desde la raíz del repo.
