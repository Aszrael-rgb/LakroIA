# Arranca Lakro en el PC principal (Windows / PowerShell).
# Uso:  .\iniciar.ps1            -> solo local (http://localhost:8000)
#       .\iniciar.ps1 -Tailscale -> ademas lo publica en tu red privada de Tailscale
param(
    [int]$Port = 8000,
    [switch]$Tailscale
)

$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

# 1. Ollama (el modelo de lenguaje)
try {
    Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 2 | Out-Null
    Write-Host "Ollama ya esta en marcha."
} catch {
    Write-Host "Arrancando Ollama..."
    Start-Process -FilePath "ollama" -ArgumentList "serve" -WindowStyle Hidden
    Start-Sleep -Seconds 3
}

# 2. Tailscale Serve (opcional): HTTPS privado hacia este servidor
if ($Tailscale) {
    tailscale serve --bg $Port
    tailscale serve status
}

# 3. Servidor de Lakro. Escucha SOLO en local; Tailscale hace de puente seguro.
$py = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) { $py = "python" }
Write-Host "Lakro en http://localhost:$Port  (Ctrl+C para parar)"
& $py -m uvicorn server:app --host 127.0.0.1 --port $Port
