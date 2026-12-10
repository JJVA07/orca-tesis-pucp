# data/

`resultados_tesis/` guarda los resultados de las corridas del laboratorio (28 PCs) que se reportan en la tesis,
exportados de la base del orquestador con `analysis/aggregate_results.py`:

- `2026-11-07/`: escalamiento HTTP con 5, 10, 20 y 28 clientes, la corrida de 28 clientes con cola de
  256 conexiones y el streaming con 28 clientes.
- `2026-11-27/`: carga de CPU (4, 14 y 28 hilos), red TCP con 1 a 28 clientes, red UDP, y HTTP y streaming
  con 28 clientes midiendo el uso de recursos.

En cada carpeta, un CSV por escenario (una fila por repetición, con el rendimiento total) y `resumen.txt`
con la media, el coeficiente de variación y los percentiles agregados de cada escenario.

`results/` es la carpeta de trabajo para nuevas corridas y no se versiona.

La base SQLite del orquestador (`data/orca.db`) y el registro de seguridad (`orchestrator/security.log`) se crean
al usar el sistema y no se publican, porque contienen horarios de acceso y huellas de certificados del laboratorio.
