# Uso (PC principal, PowerShell, con orchestrator\venv activado, desde la raiz del repo):
#   $K='<ORCH_API_KEY>'; $P='<PROBE_API_KEY>'; .\scripts\lab_batch.ps1
param([string]$Orch='localhost',[string]$Sut='192.168.35.79')
if (-not $K -or -not $P) { throw 'Define $K (ORCH_API_KEY) y $P (PROBE_API_KEY) antes de correr.' }
$probe = @('--sut-probe-host',$Sut,'--sut-probe-port','5300','--sut-probe-api-key',$P)
function Run($yaml, $withProbe, $op) {
  $id = (Select-String -Path $yaml -Pattern '^scenario_id:\s*(\S+)').Matches[0].Groups[1].Value
  Write-Host "`n########## $id ##########" -ForegroundColor Cyan
  $a = @('scripts/run_scenario.py','--scenario',$yaml,'--orch-host',$Orch,'--orch-port','8000','--orch-api-key',$K)
  if ($withProbe) { $a += $probe }
  python @a
  python analysis/aggregate_results.py --scenario-id $id --op-type $op --csv "$id.csv"
}
foreach ($l in 'bajo','medio','alto') { Run "scenarios/lab_cpu_${l}_v1.yaml" $false 'cpu_stress' }
foreach ($n in 1,2) { Run "scenarios/lab_scale_n${n}_v1.yaml" $true 'http_load' }
foreach ($c in 1,2,10,40) { Run "scenarios/lab_http_sweep_c${c}_v1.yaml" $true 'http_load' }
Write-Host "`nLISTO. Copia los CSV y data\orca.db." -ForegroundColor Green
