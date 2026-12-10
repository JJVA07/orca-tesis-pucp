# PC principal, PowerShell, raiz del repo, orchestrator\venv activado, $K y $P definidos.
# Requiere: media\demo_20mbps.mp4 copiado a $env:TEMP\sut (SUT en :8081) y agentes actualizados (con /ops/stream_client).
if (-not $K -or -not $P) { throw 'Define $K (ORCH_API_KEY) y $P (PROBE_API_KEY).' }
foreach ($n in 1,3,4,5) {
  $id = "lab_stream_n${n}_v1"
  "`n########## $id (clientes: $n, 20 Mbps c/u) ##########"
  python scripts/run_scenario.py --scenario "scenarios/$id.yaml" --orch-host localhost --orch-port 8000 --orch-api-key $K --sut-probe-host 192.168.35.79 --sut-probe-port 5300 --sut-probe-api-key $P
  python analysis/aggregate_results.py --scenario-id $id --op-type stream_client --csv "$id.csv"
}
"`nLISTO."
