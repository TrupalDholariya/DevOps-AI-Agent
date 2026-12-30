$ErrorActionPreference = 'Stop'
function New-AgentSecret {
    $bytes = New-Object byte[] 32
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    [Convert]::ToBase64String($bytes)
}
$envFile = Join-Path $PSScriptRoot '../.env'
$tokenFile = Join-Path $PSScriptRoot '../.env.webhook'
foreach ($name in 'AGENT_DB_PASSWORD','AGENT_ADMIN_PASSWORD','WORKER_PASSWORD','REVIEWER_PASSWORD','REVIEWER_WEB_CREDENTIAL','EXECUTOR_PASSWORD','UNLOCK_PASSWORD') {
    if (!(Test-Path $envFile) -or !(Select-String -Path $envFile -Pattern "^$name=" -Quiet)) {
        [IO.File]::AppendAllText($envFile, "`n$name=$(New-AgentSecret)`n")
    }
}
if (!(Test-Path $tokenFile)) {
    [IO.File]::WriteAllText($tokenFile, (New-AgentSecret))
}
