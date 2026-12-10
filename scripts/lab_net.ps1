# PC principal, PowerShell, raiz del repo, orchestrator\venv activado, $K definido.
# Requiere: iperf3 -s -p 5201 y -p 5202 corriendo en 192.168.35.160, y agentes en .158 y .159 con ALLOWED_TARGETS que incluya .160:5201/5202
if (-not $K) { throw 'Define $K (ORCH_API_KEY).' }
$py = (Get-Command python).Source
function Agg($id) { python analysis/aggregate_results.py --scenario-id $id --op-type net_test --csv "$id.csv" }
"`n##### 1 cliente #####"
python scripts/run_scenario.py --scenario scenarios/lab_net_n1_v2.yaml --orch-host localhost --orch-port 8000 --orch-api-key $K
Agg lab_net_n1_v2
"`n##### 2 clientes simultaneos #####"
$jobs = foreach ($s in 'lab_net_n2a_v2','lab_net_n2b_v2') {
  Start-Job -ArgumentList $py,$s,$K,(Get-Location).Path -ScriptBlock { param($py,$s,$K,$wd) Set-Location $wd; & $py scripts/run_scenario.py --scenario "scenarios/$s.yaml" --orch-host localhost --orch-port 8000 --orch-api-key $K 2>&1 }
}
$jobs | Wait-Job | Receive-Job
foreach ($s in 'lab_net_n2a_v2','lab_net_n2b_v2') { Agg $s }
"`nLISTO."
