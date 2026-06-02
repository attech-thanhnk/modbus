<#
.SYNOPSIS
    Install/Uninstall Modbus TCP Client as a Windows Service via NSSM.

.DESCRIPTION
    Uses NSSM (Non-Sucking Service Manager) to wrap the Smart Shelter app
    as a Windows service with auto-restart and logging.

    Prerequisites:
      - NSSM (https://nssm.cc/download) — place nssm.exe in PATH or this directory
      - Python 3.10+ with pymodbus, pyyaml installed

    Usage:
      .\setup-service.ps1 install        # Install and start the service
      .\setup-service.ps1 remove         # Stop and remove the service
      .\setup-service.ps1 status         # Check service status
#>

param(
    [ValidateSet("install", "remove", "status")]
    [string]$Action = "status"
)

$ServiceName = "SmartShelterGateway"
$ProjectRoot = Resolve-Path "$PSScriptRoot\.."
$PythonExe = (Get-Command python).Source
$ScriptPath = "$ProjectRoot\src\app.py"
$ConfigPath = "$ProjectRoot\config\config.yaml"
$AppArgs = "`"$ScriptPath`" --config `"$ConfigPath`" poll"
$LogDir = "$ProjectRoot\logs"
$NssmExe = if (Test-Path "$PSScriptRoot\nssm.exe") { "$PSScriptRoot\nssm.exe" } else { "nssm.exe" }

function Test-Nssm {
    try {
        $null = Get-Command $NssmExe -ErrorAction Stop
        return $true
    } catch {
        Write-Warning "NSSM not found. Download from https://nssm.cc/release"
        Write-Warning "Place nssm.exe in PATH or in $PSScriptRoot"
        return $false
    }
}

function Invoke-NssmInstall {
    Write-Host "Installing service '$ServiceName'..." -ForegroundColor Cyan

    # Application: python Smart Shelter polling with config
    & $NssmExe install $ServiceName $PythonExe $AppArgs

    # Auto-restart on crash
    & $NssmExe set $ServiceName AppExit Default Exit
    & $NssmExe set $ServiceName AppThrottle 0

    # Working directory
    & $NssmExe set $ServiceName AppDirectory $ProjectRoot

    # Logs
    & $NssmExe set $ServiceName AppStdout "$LogDir\service-%Y-%m-%d.log"
    & $NssmExe set $ServiceName AppStderr "$LogDir\service-err-%Y-%m-%d.log"
    & $NssmExe set $ServiceName AppRotateFiles 1
    & $NssmExe set $ServiceName AppRotateOnline 1
    & $NssmExe set $ServiceName AppRotateBytes 10485760  # 10MB

    # Display name
    & $NssmExe set $ServiceName DisplayName "Smart Shelter Gateway (S7-1200)"

    # Description
    & $NssmExe set $ServiceName Description "Polls S7-1200 PLC via Modbus TCP and runs Smart Shelter edge logic."

    # Start the service
    & $NssmExe start $ServiceName

    Write-Host "Service installed and started." -ForegroundColor Green
    Write-Host "Logs: $LogDir\service-*.log"
}

function Invoke-NssmRemove {
    Write-Host "Removing service '$ServiceName'..." -ForegroundColor Yellow
    & $NssmExe stop $ServiceName
    & $NssmExe remove $ServiceName confirm
    Write-Host "Service removed." -ForegroundColor Green
}

function Invoke-NssmStatus {
    if (-not (Test-Nssm)) { return }
    $status = & $NssmExe status $ServiceName 2>$null
    if ($LASTEXITCODE -eq 0) {
        Write-Host "Service '$ServiceName' status: $status" -ForegroundColor Cyan
    } else {
        Write-Host "Service '$ServiceName' is not installed." -ForegroundColor Yellow
    }
}

switch ($Action) {
    "install" {
        if (-not (Test-Nssm)) { exit 1 }
        Invoke-NssmInstall
    }
    "remove" {
        if (-not (Test-Nssm)) { exit 1 }
        Invoke-NssmRemove
    }
    "status" {
        Invoke-NssmStatus
    }
}
