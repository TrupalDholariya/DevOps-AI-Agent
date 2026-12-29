param([string]$Action, [string]$Fault)
$ErrorActionPreference = 'Stop'
& "$PSScriptRoot/../.venv/Scripts/python.exe" "$PSScriptRoot/controller.py" $Action $Fault
if ($LASTEXITCODE) {throw "ShopKart $Action $Fault failed"}
