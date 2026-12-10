# Verificaciones de seguridad/funcionales. PC principal, PowerShell:
#   $K='<ORCH_API_KEY>'; $AK='<AGENT_API_KEY>'; .\scripts\lab_checks.ps1
if (-not $K -or -not $AK) { throw 'Define $K (ORCH_API_KEY) y $AK (AGENT_API_KEY).' }
$agent = '192.168.35.158'
$body = '{\"url\":\"http://192.168.35.79:8081/small.html\",\"requests\":5,\"concurrency\":1}'
$bad  = '{\"url\":\"http://8.8.8.8/\",\"requests\":5,\"concurrency\":1}'
"1) Agente /health sin clave (esperado 200):"
curl.exe -s -o NUL -w "   HTTP %{http_code}`n" http://${agent}:5000/health
"2) Agente /ops/http_load SIN clave (esperado 401):"
curl.exe -s -o NUL -w "   HTTP %{http_code}`n" -X POST http://${agent}:5000/ops/http_load -H "Content-Type: application/json" -d $body
"3) Agente con clave INCORRECTA (esperado 401/403):"
curl.exe -s -o NUL -w "   HTTP %{http_code}`n" -X POST http://${agent}:5000/ops/http_load -H "X-API-Key: clave_incorrecta" -H "Content-Type: application/json" -d $body
"4) Destino NO autorizado 8.8.8.8 con clave valida (esperado 403):"
curl.exe -s -w "`n   HTTP %{http_code}`n" -X POST http://${agent}:5000/ops/http_load -H "X-API-Key: $AK" -H "Content-Type: application/json" -d $bad
"5) Destino autorizado con clave valida (esperado 200):"
curl.exe -s -o NUL -w "   HTTP %{http_code}`n" -X POST http://${agent}:5000/ops/http_load -H "X-API-Key: $AK" -H "Content-Type: application/json" -d $body
"6) Orquestador /hosts sin clave (esperado 401/403):"
curl.exe -s -o NUL -w "   HTTP %{http_code}`n" http://localhost:8000/hosts
"7) Orquestador /hosts con clave (esperado 200):"
curl.exe -s -o NUL -w "   HTTP %{http_code}`n" http://localhost:8000/hosts -H "X-API-Key: $K"
