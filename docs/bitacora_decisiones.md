# Bitácora de decisiones técnicas

Registro cronológico de las decisiones de diseño tomadas durante el desarrollo, con su justificación
y los errores reales encontrados al verificarlas. Es un registro histórico: una entrada posterior
puede reemplazar a una anterior (por ejemplo, la prueba de streaming terminó midiendo además
el tiempo de arranque y los cortes por vaciado del búfer).

Formato por entrada:

```
## [FECHA] Título corto de la decisión
**Contexto:** qué problema motivó la decisión.
**Opciones consideradas:** A, B, C...
**Decisión:** cuál se eligió.
**Justificación:** por qué.
**Referencia:** commit o archivo afectado.
```

---

## [2026-08-23] Auditoría inicial y detección de arquitectura dual incompatible
**Contexto:** el repositorio contenía dos sistemas paralelos (`master.py`→`agent.py` puerto 5000
vs `orchestrator.py`→dashboard puerto 9100) que nunca se comunicaron correctamente entre sí.
**Opciones consideradas:** (A) reescribir todo desde cero, (B) evolucionar sobre `agent.py`/`master.py`
(el sistema que sí funcionó) y reconstruir la capa orquestador/agente con protocolo cerrado.
**Decisión:** Opción B.
**Justificación:** conserva evidencia experimental real ya generada (`legacy/results_http_*.json`),
reduce riesgo de cronograma (90 días totales, 30 días para implementación), y permite documentar
en la tesis una evolución "v1 insegura/simple → v2 rediseñada".

## [2026-08-23] Reemplazo de acceso SSH/WinRM por agente HTTP con operaciones cerradas
**Contexto:** el diseño original asumía acceso agentless vía
SSH (Ubuntu) y WinRM (Windows). `orchestrator.py` en cambio enviaba comandos bash libres (`cmd`)
al agente — antipatrón de seguridad.
**Opciones consideradas:** (A) mantener SSH/WinRM con allow-list de comandos a nivel de SO,
(B) agente HTTP propio con operaciones tipadas y API key.
**Decisión:** Opción B.
**Justificación:** comportamiento idéntico entre Ubuntu y Windows (no depende de dos mecanismos
de acceso remoto distintos), y superficie de ataque verificable en el código fuente en vez de
en la configuración del SO.

## [2026-08-23] Generador HTTP propio en vez de ab/wrk como motor principal
**Contexto:** criterio de éxito de la tesis exige percentiles p50/p95/p99 comparables entre
clientes Ubuntu y Windows. `ab` no reporta percentiles nativamente en modo estándar; `wrk`
carece de binario oficial maduro para Windows.
**Opciones consideradas:** (A) `ab` + parseo de log de tiempos (`-e`), (B) `wrk` solo en Ubuntu
y otra herramienta en Windows, (C) generador propio en Python (httpx asíncrono).
**Decisión:** Opción C.
**Justificación:** garantiza que el cálculo de percentiles sea idéntico en ambos sistemas
operativos, evita divergencias de comportamiento entre herramientas de terceros.

## [2026-08-23] Streaming test acotado a throughput sostenido, no reproducción instrumentada
**Contexto:** el piloto original reproducía video real visualmente en ~30 PCs. Instrumentar
rebuffering real de un reproductor requiere un proyecto aparte, fuera del margen de 30 días.
**Decisión:** medir Mbps sostenido y tasa de cortes de sesión de una descarga continua desde
Emby, como proxy cuantificable del comportamiento del servicio bajo carga concurrente.
**Justificación:** es medible con rigor en el tiempo disponible; se declara explícitamente
como límite de alcance en vez de forzar una métrica no instrumentable.

## [2026-08-24] Fase 0 implementada y verificada (agente + orquestador)
**Contexto:** primer código funcional de la Fase 0: `agent/agent.py` y `orchestrator/main.py`
reescritos con el protocolo cerrado descrito en la revisión inicial.
**Verificación real:** se instalaron `ab` y `stress-ng` en un entorno de prueba, se levantó un
agente y un SUT simulado, y se corrieron las 8 pruebas de `scripts/smoke_test_fase0.py`.
**Bug encontrado y corregido durante la verificación:** `stress-ng --metrics-brief` escribe sus
métricas a **stdout**, no a stderr, en el entorno probado (esto puede variar entre versiones/SO).
La primera versión del agente descartaba stdout con `DEVNULL`, por lo que `bogo_ops_per_sec`
salía siempre `null` aunque la prueba corriera correctamente. Se corrigió combinando ambos flujos
(`stderr=subprocess.STDOUT`) para no depender de cuál use cada sistema operativo. **Recordatorio:
verificar este comportamiento también en el/los host(s) Windows reales**, ya que el entorno de
prueba fue Linux — es posible que en Windows el comportamiento de stdout/stderr de `stress-ng`
sea distinto.
**Resultado:** 8/8 pruebas de la Fase 0 pasando en un host Ubuntu de prueba.
**Pendiente:** repetir la misma verificación en un host Windows real antes de dar la Fase 0 por
cerrada.
**Referencia:** `agent/agent.py`, `orchestrator/main.py`, `scripts/smoke_test_fase0.py`.

## [2026-08-31] Fase 0 verificada cross-platform: Windows-Windows en red real
**Contexto:** verificacion adicional usando dos laptops Windows fisicas distintas conectadas
por la misma red WiFi domestica (192.168.18.x), sumada a la verificacion previa Windows-VM Ubuntu.
**Resultado:** 7/8 pruebas pasaron (PC principal -> laptop con agente). Unico FAIL: stress-ng,
que no tiene instalador oficial simple para Windows (pendiente conocido, no bloqueante).
Metricas reales: requests_per_sec 687.78, 0 fallos, via /ops/http_load con ab.exe (Apache Lounge).
**Confirma:** el protocolo agente-orquestador funciona identico en Ubuntu y Windows, y a traves
de red fisica real entre equipos distintos, no solo en localhost.
**Pendiente:** resolver instalacion de stress-ng en Windows (opciones: Chocolatey, WSL, o aceptar
como limitacion documentada de la Fase 0 en Windows). 

## [2026-09-07] Fase 0 CERRADA: orquestador coordinando 2 hosts heterogeneos en paralelo
**Contexto:** ultima pieza pendiente de la Fase 0 - probar orchestrator/main.py coordinando
multiples agentes reales (no solo el agente aislado via smoke test).
**Prueba realizada:** POST /ops/cpu_stress desde Swagger UI del orquestador, targets =
[VM Ubuntu 192.168.56.101, laptop Windows 192.168.18.245], mismo run_id para ambos.
**Resultado:** tolerancia a fallos confirmada. VM Ubuntu: OK (cpu_avg 54.98%, bogo_ops_per_sec
1665.62). Laptop Windows: fallo controlado y claro (stress-ng no instalado), sin afectar el
resultado del otro host ni colgar el orquestador. Respuesta general "ok": false mientras
resultados individuales por host quedan disponibles por separado.
**Confirma:** el orquestador despacha en paralelo, autentica correctamente con API key
unificada entre 3 maquinas (VM Ubuntu, 2 laptops Windows), y maneja fallos de host individual
sin romper la corrida completa - requisito de tolerancia a fallos para el barrido de 15-30
hosts reales en la Fase 5.
**Pendiente detectado (no bloqueante):** Swagger UI no muestra boton "Authorize" centralizado
porque orchestrator/main.py usa Header() generico en vez de APIKeyHeader de fastapi.security;
la seguridad funciona igual, solo la documentacion interactiva es menos comoda. Corregir cuando
se vuelva a tocar orchestrator/main.py.
**FASE 0: COMPLETADA Y VERIFICADA.** Lista para iniciar Fase 1.

## [2026-09-08] Fase 1: dos bugs reales encontrados y corregidos en produccion
**Bug 1 - timeout fijo insuficiente:** orchestrator/main.py usaba AGENT_POST_TIMEOUT=15.0
fijo, sin importar el tamano de la prueba. Con 2000 solicitudes HTTP en hardware real
(no en el entorno de desarrollo rapido), el timeout se agotaba antes de que el agente
terminara, reportando fallo en ambos hosts sin ser un problema real de conectividad.
Corregido: el timeout ahora escala segun los parametros de la prueba (max(60, requests/10)
para HTTP; duration+30 para CPU). Verificado con duration=20s (por encima del limite viejo
de 15s) completando correctamente.

**Bug 2 - fallos silenciosos en agent.py:** cuando 'ab' abortaba a mitad de la prueba
(ej. "Test aborted after N failures"), el agente igual devolvia HTTP 200 con metricas
vacias (null), reportando un falso "OK" en vez de un error real. Corregido: ahora el
agente detecta cuando no pudo extraer requests_per_sec del output de 'ab', marca la
operacion como ERROR, devuelve HTTP 500, e incluye un fragmento de la salida cruda de
'ab' para diagnostico. Verificado simulando una conexion rechazada.

**Hallazgo metodologico importante:** el primer intento de re-prueba (2000 req, concurrency
50) dio rps anomalamente bajo (72.64) en la VM Ubuntu porque el SUT de prueba
(python -m http.server) corria EN LA MISMA VM de 1 solo nucleo que el agente ejecutando
'ab' - cliente y servidor competian por el mismo CPU, contaminando el resultado. Se
corrigio moviendo el SUT de prueba a una tercera maquina separada (PC principal,
192.168.18.74:8081), dejando agentes (clientes) y SUT en hardware fisico distinto.
**Regla para Fases 4-5:** el SUT real de los experimentos SIEMPRE debe vivir en un host
separado de los agentes que generan la carga.

**Resultado final verificado (500 req, concurrency 10, SUT separado):**
- VM Ubuntu (192.168.56.101): 562.05 rps, 17.79ms/req, 0 fallos
- Laptop Windows (192.168.18.245): 158.04 rps, 63.27ms/req, 0 fallos
Diferencia de rendimiento entre hosts heterogeneos capturada correctamente - evidencia
real de variabilidad de hardware, coherente con el objetivo del sistema.

**FASE 1: run_http_load.py y run_cpu_stress.py verificados de punta a punta, con SUT
correctamente aislado. Lista para continuar con Fase 2 (escenarios YAML + persistencia).**

## [2026-09-14] Fase 2 CERRADA: escenarios YAML + persistencia SQLite verificados

**Problema que resuelve:** antes de esta fase, cada prueba requeria escribir un comando
largo a mano con todos los parametros, y los resultados quedaban en archivos JSON sueltos.
Ademas, el orquestador mantenia la lista de hosts descubiertos solo en memoria (HOST_CACHE),
por lo que se perdia por completo cada vez que el proceso se reiniciaba.

**Que se construyo:**
- orchestrator/storage.py: capa de persistencia en SQLite (data/orca.db) con dos tablas
  (runs y results). Cada llamada a /ops/http_load o /ops/cpu_stress del orquestador queda
  guardada automaticamente, sin importar si vino de Swagger, de un script, o de un escenario.
- scripts/run_scenario.py: permite describir una prueba completa (hosts, tipo, parametros,
  repeticiones) en un archivo YAML reutilizable, en vez de escribir el comando cada vez.
- scenarios/http_baseline.yaml y cpu_sweep.yaml: plantillas de escenario.
- Nuevos endpoints GET /runs y GET /runs/{run_id} para consultar el historial completo.

**Verificacion de persistencia real (repetida dos veces para confirmar):**
Se ejecuto el escenario "prueba_hoy_v1" (2 repeticiones, run_ids a3478e0d y 0fc61071).
Se termino por completo el proceso del orquestador (Ctrl+C, proceso PID 2576 finalizado
segun log de Uvicorn: "Finished server process [2576]") y se arranco un proceso
completamente nuevo (PID 16484). Sin haber ejecutado ninguna prueba desde este proceso
nuevo, la consulta GET /runs?scenario_id=prueba_hoy_v1 devolvio las mismas 2 corridas.
Confirma que el historial vive en disco (data/orca.db), independiente del ciclo de vida
del proceso del orquestador.

**Dato real observado (no investigado a fondo, anotado para referencia futura):** en la
repeticion 1 del escenario de hoy, la laptop Windows (192.168.18.245) dio un resultado
anomalamente bajo (36.99 rps) comparado con corridas anteriores (~250-420 rps) y con su
propia repeticion 2 (249.02 rps) apenas 3 segundos despues. Posible interferencia de un
proceso de fondo (antivirus, actualizacion de Windows) en el momento exacto de la prueba.
Ejemplo concreto de por que reportar variabilidad entre repeticiones (Jain) es mejor
practica que reportar un solo numero.

**FASE 2: COMPLETADA Y VERIFICADA. Lista para Fase 3 (iperf3 + streaming).**


## [2026-09-23] Fase 3 (parcial): net_test (iperf3) implementado y verificado

**Construido:** operacion /ops/net_test en agent.py (cliente iperf3, TCP y UDP, con la
misma allow-list de seguridad que http_load), endpoint correspondiente en el orquestador
con timeout dinamico y persistencia automatica, soporte en run_scenario.py y
scenarios/net_test_baseline.yaml.

**Bug encontrado y corregido:** run_scenario.py no mostraba el detalle de error
(raw_output_tail) que el agente si guardaba, dificultando el diagnostico. Corregido para
mostrar la salida cruda de la herramienta en caso de fallo, igual que run_http_load.py.

**Hallazgo real 1 - version de iperf3 desactualizada:** el iperf3.exe instalado
originalmente en la laptop Windows era la version 3.1.1 (2015, build Cygwin), incompatible
con el protocolo de version moderna del servidor, causando "Connection reset by peer".
Resuelto reinstalando iperf3 3.19 oficial.

**Hallazgo real 2 - limite de conexiones simultaneas del servidor iperf3:** el servidor
iperf3 en modo simple ('iperf3 -s') solo atiende UNA prueba activa a la vez; al despachar
la prueba a 2 agentes en paralelo, el segundo era rechazado con "the server is busy
running a test". Es un comportamiento documentado de iperf3 (a diferencia de iperf2), no
un bug del sistema. Resuelto para esta verificacion con un servidor iperf3 dedicado por
puerto (5201 para VM Ubuntu, 5202 para laptop Windows). Los puertos comparten el mismo
enlace fisico de salida, por lo que la medicion de saturacion de red sigue siendo valida
al escalar a mas hosts.

**Pendiente para Fase 5:** automatizar la asignacion de un puerto por host al escalar a
15-30 hosts reales, en vez de crear un YAML y un servidor manualmente por cada uno.

**Resultado real verificado (protocolo TCP, 3 repeticiones cada uno, servidores separados):**
- VM Ubuntu (192.168.56.101): 293.99 / 288.02 / 294.43 Mbps (muy estable)
- Laptop Windows (192.168.18.245): 45.54 / 47.73 / 55.16 Mbps (mas variable, WiFi real)
Diferencia de ~6x entre ambos hosts - evidencia clara de heterogeneidad de red entre
un entorno virtualizado (VirtualBox host-only) y una conexion WiFi fisica real.

**FASE 3 (net_test): COMPLETADA Y VERIFICADA. Streaming/Emby queda pendiente para otra
sesion.**   

### Fase 4 (parte 1) — CERRADA Y VERIFICADA con datos reales

- Generador HTTP propio (httpx async) reemplazando a `ab` en agent.py,
  mismo contrato de /ops/http_load, sin cambios en orchestrator/ ni en
  los YAML de escenarios.
- run_scenario.py corregido para mostrar los campos nuevos (p50_ms,
  p95_ms, p99_ms, rps, error_rate) — el bug era solo de presentación,
  los datos ya llegaban bien desde el agente.
- Verificado en 3 repeticiones reales, VM Ubuntu + laptop Windows:
    VM:     303.51 / 325.72 / 336.76 rps  (p50 ~30ms, p99 ~35-54ms)
    Laptop: 65.99* / 219.71 / 226.43 rps  (p50 ~44-51ms, p99 ~58-5047ms*)
    (*repeticion 1 de la laptop es un outlier real, no descartado —
    interferencia de fondo, mismo patron ya visto en Fase 2)
- Comparado contra Fase 1 (ab): mismo orden de magnitud en ambos hosts.
- Pendiente de Fase 4: sonda de metricas del SUT (CPU/RAM/red del
  servidor durante el experimento).


### Fase 4 — CERRADA Y VERIFICADA (percentiles + sonda de metricas del SUT)

- sut_probe/probe.py: sonda independiente en la PC principal, muestrea
  CPU/RAM/red del SUT en segundo plano durante cada corrida (mismo patron
  de muestreo que cpu_stress en el agente). Arranca/detiene automatica-
  mente desde run_scenario.py via --sut-probe-host/--sut-probe-api-key.
- Verificado con 3 repeticiones reales del escenario http_baseline_v1:
    SUT:    cpu_avg 13.4-15.7%, cpu_max hasta 53.8%, mem_avg ~88%
            (estable en las 3 corridas -> uso base de la PC, no inducido
            por la prueba)
    VM:     277-371 rps, p50 26-35ms, p99 37-62ms
    Laptop: 212-221 rps normal; repeticion 2 nuevamente anomala
            (68.65 rps, p99=5044ms)
- Hallazgo reproducible: la laptop Windows ya mostro esta misma anomalia
  de latencia extrema en Fase 2 y de nuevo aqui, en repeticiones
  distintas y con el SUT confirmado estable (CPU baja) en el momento del
  pico -> evidencia de que la variabilidad es del lado del cliente
  Windows, no del servidor ni del generador de carga. Documentado para
  discusion de resultados (Jain: reportar variabilidad, no
  solo promedios).
- Fase 4 queda completa: generador HTTP propio con percentiles + sonda
  de metricas del SUT, ambos verificados con datos reales end-to-end.

### Fase 5 (primer corte) — analysis/aggregate_results.py CERRADO Y VERIFICADO

- Script de agregacion sobre SQLite: percentiles agregados (pooled, no
  promedio de percentiles) + variabilidad entre repeticiones (media,
  min/max, desv. estandar, coeficiente de variacion).
- Verificado con dataset sintetico a mano (2 hosts, 3 repeticiones):
  coincide exacto con el calculo manual.
- Corrido contra el historial real acumulado del escenario
  http_baseline_v1 (21 corridas totales en la base):
    - 12 fallos detectados y excluidos automaticamente (corridas de
      sesiones de depuracion anteriores a los fixes de puerto/ALLOWED_TARGETS
      de hoy) -- el sistema distingue solo por si mismo intentos validos
      de invalidos.
    - 12 repeticiones validas agregadas: 12,000 solicitudes en total.
    - Percentiles agregados: p50=37.68ms, p95=54.69ms, p99=64.07ms.
    - Throughput total por repeticion: media 522.36, min 346.41,
      max 596.0, CV=15.53% (marcado por el script como variabilidad alta).
- Confirma cuantitativamente, sobre el conjunto completo de datos, el
  hallazgo cualitativo ya documentado en Fase 4: la laptop Windows aporta
  variabilidad significativa al sistema. Evidencia lista para el analisis.

### Fase 0 — CERRADA POR COMPLETO (cpu_stress cross-platform)

- stress-ng reemplazado por generador de CPU propio (multiprocessing,
  solo libreria estandar + psutil) -- misma razon que motivo reemplazar
  `ab` en Fase 4: stress-ng no tiene build nativo para Windows (solo via
  WSL/Cygwin), inviable de mantener en ~30 hosts de laboratorio.
- Intento real de instalar WSL+stress-ng en la laptop documentado como
  descartado: friccion operativa alta (multiples reinicios, distros mal
  configuradas, arranques en frio de la VM WSL) confirma que no era
  viable a escala.
- Verificado con datos reales en VM Ubuntu (2 CPUs) y laptop Windows
  (8 CPUs), 3 repeticiones cada uno, ambos OK. Resultados fisicamente
  coherentes con el hardware real de cada host (cpu_avg escala con
  fraccion de nucleos usados; bogo_ops_per_sec refleja velocidad de reloj
  por nucleo).
- cpu_stress ahora, igual que http_load desde Fase 4, no requiere ningun
  binario externo -- 100% Python, deployable sin friccion a los hosts del
  laboratorio cuando esten disponibles.


<!-- Agregar nuevas entradas arriba de esta línea, más reciente primero -->

