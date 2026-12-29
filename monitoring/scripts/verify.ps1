$ErrorActionPreference = 'Stop'
& "$PSScriptRoot/../../shopkart/.venv/Scripts/python.exe" -u "$PSScriptRoot/verify.py" @args
if ($LASTEXITCODE) {throw "Monitoring verification failed"}
