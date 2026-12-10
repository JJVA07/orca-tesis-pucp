# Orquestador ORCA

Corre UNA sola vez, en tu PC de control (no en los hosts clientes).

## Instalación

```bash
cd orchestrator
python3 -m venv venv
source venv/bin/activate          # Windows: venv\Scripts\activate
pip install -r requirements.txt
```

## Configuración

```bash
cp .env.example .env
```

Edita `.env`:
- `AGENT_API_KEY` debe ser **exactamente igual** a la que configuraste en cada agente.
- `AGENT_PORT` debe coincidir con el puerto donde escuchan tus agentes (por defecto 5000).
- `ORCH_API_KEY` es la clave que vas a usar tú (o el dashboard) para hablarle a este orquestador — puede ser distinta de `AGENT_API_KEY`.

## Arrancar el orquestador

```bash
python main.py
```

o, para desarrollo con recarga automática:
```bash
uvicorn main:app --reload --host 0.0.0.0 --port 8000
```

## Verificar que funciona

```bash
curl http://localhost:8000/health
```

Documentación interactiva de la API (generada automáticamente por FastAPI):
```
http://localhost:8000/docs
```

Ahí puedes probar `/discover`, `/hosts`, `/ops/http_load`, etc. directamente desde el navegador,
sin necesitar el dashboard todavía (recuerda incluir el header `X-API-Key` con tu `ORCH_API_KEY`).
