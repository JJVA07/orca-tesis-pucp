# ORCA — Orquestador de pruebas de estrés con clientes físicos

Código fuente de la tesis *Diseño e implementación de un sistema centralizado para pruebas de estrés
automatizadas en infraestructura y servicios de telecomunicaciones mediante clientes físicos conectados
en red* (Ingeniería de las Telecomunicaciones, PUCP). Autor: Jefferson Javier Villegas Alvarado.

ORCA coordina, desde un solo equipo, pruebas de carga ejecutadas por los PCs de un laboratorio
(Windows y Ubuntu) contra un servidor de prueba (SUT), y guarda los resultados de cada corrida.

## Componentes

| Carpeta | Contenido |
|---|---|
| `orchestrator/` | Orquestador (FastAPI): API, panel web con inicio de sesión, TLS con certificado propio, clave por agente, registro de seguridad y persistencia en SQLite |
| `agent/` | Agente (Flask) que corre en cada cliente y solo acepta operaciones cerradas: `http_load`, `cpu_stress`, `net_test` (iperf3), `stream_client`, `abort` y `restore` |
| `sut_probe/` | Sonda que mide CPU, memoria y red del SUT durante cada prueba |
| `frontend/` | Interfaz del panel (pruebas, resultados, despliegue y retiro de agentes) |
| `lab/` | Instaladores de un comando para Windows y Ubuntu, y desinstalador |
| `scenarios/` | Escenarios declarativos YAML (HTTP, CPU, red y streaming) |
| `scripts/` | `run_scenario.py` (ejecutor de escenarios), despliegue por SSH y utilitarios del laboratorio |
| `analysis/` | `aggregate_results.py` (media, CV y percentiles agregados) y análisis de sensibilidad de la matriz de decisión |
| `tests/` | Pruebas unitarias del cálculo de percentiles |
| `data/` | Resultados de las corridas del laboratorio reportadas en la tesis (ver `data/README.md`) |
| `docs/` | Bitácora de decisiones de diseño |
| `legacy/` | Prototipo v1, conservado como evidencia histórica (no usar en producción: ejecutaba comandos libres) |

## Puesta en marcha (equipo del investigador)

```bash
cd orchestrator
python -m venv venv
venv\Scripts\activate            # Ubuntu: source venv/bin/activate
pip install -r requirements.txt
copy .env.example .env           # Ubuntu: cp .env.example .env  -> cambiar las claves
python security.py set-password  # usuario y contraseña del panel (se guarda solo el hash)
python main.py
```

El panel queda en `https://<IP-del-equipo>:8000/panel`. Desde allí se levanta el SUT, se muestra el comando
de instalación de una línea para cada PC cliente y se lanzan las pruebas. La sonda del SUT se instala igual
en `sut_probe/` (copiar `.env.example` a `.env` y ejecutar `python probe.py`).

Ejecutar un escenario sin el panel:

```bash
python scripts/run_scenario.py --scenario scenarios/http_baseline.yaml --orch-host localhost --orch-port 8000 --orch-api-key <ORCH_API_KEY>
python analysis/aggregate_results.py --scenario-id http_baseline_v1 --op-type http_load
```

## Seguridad

- Las claves van solo en archivos `.env`, que no se publican (`.gitignore`); cada carpeta trae un `.env.example`.
- Cada agente recibe una clave propia derivada de la clave maestra y solo acepta destinos de su lista permitida.
- La base de datos, el registro de seguridad y los certificados se generan localmente y no forman parte del repositorio.

## Licencia

MIT (ver `LICENSE`).
