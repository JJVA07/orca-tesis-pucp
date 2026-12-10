# Instala y arranca el agente ORCA en un PC Windows del laboratorio. Windows PowerShell 5.1 (no CMD).
# Se lanza con el comando de una linea que muestra el panel; no hay que escribir claves:
# el instalador pide la clave PROPIA de este PC al orquestador con un token de inscripcion de corta vida.
# El agente se apaga solo y borra %USERPROFILE%\orca a los -Ttl minutos (180 por defecto).
# Uso manual: powershell -ExecutionPolicy Bypass -File install_agent_windows.ps1 -Token <TOKEN> -Suts 192.168.35.79 -Pkg https://192.168.35.79:8000/pkg
param([string]$Token = '', [string]$Key = '', [Parameter(Mandatory)][string]$Suts,
      [Parameter(Mandatory)][string]$Pkg, [int]$Ttl = 180, [int]$Tls = 1)
$ErrorActionPreference = 'Stop'
# el orquestador usa un certificado propio (autofirmado): se acepta para estas descargas
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
[Net.ServicePointManager]::ServerCertificateValidationCallback = { $true }
# Descargas con curl.exe (incluido en Windows 10/11): en algunos PCs el cliente .NET de
# Windows PowerShell 5.1 no completa TLS 1.2 con el orquestador, curl.exe si.
$curl = Get-Command curl.exe -ErrorAction SilentlyContinue
function Get-Url([string]$u, [string]$out = '') {
  if ($curl) {
    if ($out) { & curl.exe -sSfk -o $out $u; if ($LASTEXITCODE -ne 0) { throw "descarga fallida: $u" } }
    else { $r = & curl.exe -sSfk $u; if ($LASTEXITCODE -ne 0) { throw "descarga fallida: $u" }; ($r -join "`n") }
  } elseif ($PSVersionTable.PSVersion.Major -ge 6) {
    if ($out) { Invoke-WebRequest $u -OutFile $out -SkipCertificateCheck } else { (Invoke-WebRequest $u -SkipCertificateCheck).Content }
  } else {
    if ($out) { Invoke-WebRequest $u -OutFile $out -UseBasicParsing } else { (Invoke-WebRequest $u -UseBasicParsing).Content }
  }
}

$orch = $Pkg -replace '/pkg/?$', ''
if (-not $Key) {
  if (-not $Token) { throw 'Falta -Token (o -Key)' }
  Write-Host '[1/5] pidiendo la clave de este PC al orquestador'
  $Key = ([string](Get-Url "$orch/enroll?t=$Token")).Trim()
  if ($Key.Length -lt 32) { throw "Clave recibida no valida" }
}

$dir = "$HOME\orca"; New-Item -ItemType Directory -Force $dir | Out-Null; Set-Location $dir
New-Item -ItemType File -Force .orca_installed | Out-Null
Write-Host '[2/5] descargando agente'
Get-Url "$Pkg/agent.py" "$dir\agent.py"
Get-Url "$Pkg/requirements.txt" "$dir\requirements.txt"

Write-Host '[3/5] Python y entorno virtual'
$ErrorActionPreference = 'Continue'
$have = Get-Command python -ErrorAction SilentlyContinue
if (-not $have -or (python --version 2>&1) -match 'not found|no se encontr') {
  winget install -e --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements
  $env:Path = [Environment]::GetEnvironmentVariable('Path','User') + ';' + [Environment]::GetEnvironmentVariable('Path','Machine')
}
python --version
if (-not (Test-Path venv)) { python -m venv venv }
& .\venv\Scripts\python.exe -m pip install -q -r requirements.txt

if (-not (Get-Command iperf3 -ErrorAction SilentlyContinue)) {
  Write-Host '      iperf3 (prueba de red): se copia desde el orquestador'
  try {
    New-Item -ItemType Directory -Force "$dir\iperf3" | Out-Null
    $files = ([string](Get-Url "$orch/pkgbin/list")) -split "`r?`n" | Where-Object { $_.Trim() }
    foreach ($f in $files) { Get-Url "$orch/pkgbin/$($f.Trim())" "$dir\iperf3\$($f.Trim())" }
    $env:Path = "$dir\iperf3;" + $env:Path
    & "$dir\iperf3\iperf3.exe" --version | Select-Object -First 1
  } catch { Write-Host "      AVISO: no se pudo copiar iperf3: $_" }
}

Write-Host '[4/5] configuracion (.env)'
$t = @()
foreach ($ip in $Suts.Split(',')) { $t += "${ip}:8081"; 5201..5230 | ForEach-Object { $t += "${ip}:$_" } }
# en una reinstalacion el .env anterior esta protegido (solo lectura/escritura): se borra y se crea de nuevo
if (Test-Path .env) { icacls .env /grant "${env:USERNAME}:F" | Out-Null; Remove-Item .env -Force -ErrorAction SilentlyContinue }
@("AGENT_API_KEY=$Key", 'AGENT_PORT=5000', "AGENT_TTL_MIN=$Ttl", "AGENT_TLS=$Tls",
  ("ALLOWED_TARGETS=" + ($t -join ','))) | Set-Content -Encoding ascii .env
# solo el usuario actual puede leer la clave
icacls .env /inheritance:r /grant:r "${env:USERNAME}:(R,W)" | Out-Null

Write-Host '[5/5] arrancando agente'
# el python del venv lanza un segundo proceso (python base) cuya linea no contiene 'orca':
# se detienen todos los python que ejecutan agent.py
Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'python*' -and $_.CommandLine -like '*agent.py*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep 2
Start-Process -FilePath "$dir\venv\Scripts\python.exe" -ArgumentList 'agent.py' -WorkingDirectory $dir -WindowStyle Minimized
Start-Sleep 6
$scheme = if ($Tls -eq 1) { 'https' } else { 'http' }
try { Write-Host ("OK " + (Get-Url "${scheme}://localhost:5000/health")) } catch { Write-Host "FALLO health: $_" }
