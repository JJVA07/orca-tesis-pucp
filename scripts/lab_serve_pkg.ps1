# PC principal, PowerShell, desde la raiz del repo. Sirve el paquete del agente en :8082 (sin .env ni claves).
$pkg = Join-Path $env:TEMP 'agentpkg'
New-Item -ItemType Directory -Force $pkg | Out-Null
Copy-Item agent\agent.py, agent\requirements.txt, lab\install_agent_ubuntu.sh, lab\uninstall_agent_ubuntu.sh, lab\install_agent_windows.ps1 $pkg -Force
Set-Location $pkg
python -m http.server 8082
