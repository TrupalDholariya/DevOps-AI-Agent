param(
    [ValidateSet('Start', 'Watch', 'Stop')]
    [string]$Action = 'Start',
    [ValidateSet('fake', 'groq')]
    [string]$Provider = 'fake',
    [switch]$RealExecution,
    [ValidateRange(0, 2147483647)]
    [int]$Incident
)

$ErrorActionPreference = 'Stop'
$project = @('compose', '--profile', 'evidence', '--profile', 'review', '--profile', 'execution')
$shop = @('compose', '-f', 'shopkart/compose.yaml')

function Invoke-Docker {
    & docker @args
    if ($LASTEXITCODE -ne 0) { throw "Docker command failed with exit code $LASTEXITCODE." }
}

function Read-AgentDb([string]$Query) {
    Invoke-Docker @project exec -T agent-db psql -XAt -v ON_ERROR_STOP=1 -U postgres -d agent -c $Query
}

function Stop-Execution {
    $env:EXECUTOR_ENABLED = 'false'
    $env:MODEL_PROVIDER = 'disabled'
    Invoke-Docker @project stop executor write-proxy
    Invoke-Docker @project up -d --no-deps worker
    if (Invoke-Docker @project ps --status running -q executor write-proxy) {
        throw 'The executor and write proxy must both be stopped.'
    }
    $workerMode = Invoke-Docker @project exec -T worker printenv EXECUTOR_ENABLED
    if ($workerMode -cne 'false') { throw 'Real execution is still enabled on the worker.' }
    Write-Host 'Real execution is off. Executor and write proxy are stopped.'
}

function Send-ReadinessProbe([string]$Path) {
    try {
        Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:8001$Path" -TimeoutSec 3 | Out-Null
    } catch {
        # The stopped database is expected to make this request fail.
        Write-Verbose "ShopKart did not respond successfully to GET $Path."
    }
}

function Start-DatabaseDemo {
    $alerts = (Invoke-RestMethod -Uri 'http://127.0.0.1:9090/api/v1/alerts' -TimeoutSec 5).data.alerts
    if ($alerts) { throw 'Wait for the existing Prometheus alerts to clear.' }
    Invoke-WebRequest -UseBasicParsing -Uri 'http://127.0.0.1:8001/health/ready' -TimeoutSec 5 | Out-Null
    $context = Invoke-Docker context show
    $endpoint = Invoke-Docker context inspect $context --format '{{.Endpoints.docker.Host}}'
    if ($env:DOCKER_HOST -or $endpoint -notin @(
        'npipe:////./pipe/dockerDesktopLinuxEngine', 'npipe:////./pipe/docker_engine'
    )) { throw 'Select the local Docker Desktop context and unset DOCKER_HOST.' }
    $target = Invoke-Docker @shop ps -q db
    if (!$target) { throw 'The local ShopKart database must be running.' }
    $labels = Invoke-Docker inspect --format '{{json .Config.Labels}}' $target | ConvertFrom-Json
    $health = Invoke-Docker inspect --format '{{.State.Health.Status}}' $target
    if ($labels.'com.docker.compose.project' -cne 'shopkart-local' -or
        $labels.'com.docker.compose.service' -cne 'db' -or $health -cne 'healthy') {
        throw 'Expected the healthy local ShopKart database.'
    }
    $targetId = Invoke-Docker inspect --format '{{.Id}}' $target
    $active = 'SELECT count(*) FROM jobs WHERE status IN (''pending'',''running'',''waiting_approval'',''awaiting_executor'');'
    if ((Read-AgentDb $active) -ne '0') { throw 'Finish or resolve existing active agent jobs first.' }
    $cutoff = [int](Read-AgentDb 'SELECT coalesce(max(id),0) FROM incidents;')

    $key = [Environment]::GetEnvironmentVariable('GROQ_API_KEY', 'Process')
    if ($Provider -eq 'groq' -and !$key) {
        $entry = Invoke-Docker @project config --environment |
            Where-Object { $_.StartsWith('GROQ_API_KEY=') } | Select-Object -First 1
        if (!$entry -or !$entry.Substring(13).Trim()) { throw 'Set GROQ_API_KEY in the ignored .env first.' }
        $env:GROQ_API_KEY = $entry.Substring(13)
    }
    $started = $false
    try {
        $env:MODEL_PROVIDER = 'disabled'
        $env:EXECUTOR_ENABLED = $RealExecution.IsPresent.ToString().ToLowerInvariant()
        if ($RealExecution) {
            Invoke-Docker @project up -d --wait executor write-proxy
        } else {
            Invoke-Docker @project stop executor write-proxy
        }
        Invoke-Docker @project stop worker
        Invoke-Docker @shop stop db

        $deadline = [DateTime]::UtcNow.AddSeconds(90)
        $pending = @()
        while ([DateTime]::UtcNow -lt $deadline) {
            Send-ReadinessProbe '/health/ready'
            $pending = @(Read-AgentDb @"
SELECT i.id || '|' || i.service || '|' || EXISTS (
  SELECT FROM alerts a WHERE a.incident_id=i.id AND a.status='firing'
    AND a.raw_payload->'labels'->>'alertname'='DatabaseConnectionFailure'
)
FROM jobs j JOIN incidents i ON i.id=j.incident_id
WHERE j.status='pending' AND i.id>$cutoff ORDER BY j.id;
"@)
            if ($pending.Count) { break }
            Start-Sleep -Seconds 1
        }
        if ($pending.Count -ne 1 -or $pending[0] -notmatch '^(\d+)\|database\|true$') {
            throw 'Expected exactly one pending stopped-database job.'
        }
        $demoIncident = [int]$Matches[1]
        Write-Host "Database incident $demoIncident targets container $targetId."
        $run = @('run', '--rm', '--no-deps', '-T', '-e', "MODEL_PROVIDER=$Provider")
        if ($Provider -eq 'groq') { $run += @('-e', 'GROQ_API_KEY') }
        Invoke-Docker @project @run worker python -m agent.worker.main --once
        Invoke-Docker @project up -d --no-deps worker
        $record = Read-AgentDb "SELECT status || '|' || coalesce(proposal_action,'') || '|' || coalesce(outcome,'') FROM jobs WHERE incident_id=$demoIncident;"
        Write-Host "Incident $demoIncident job state $record."
        $expected = if ($RealExecution) { 'real_restart' } else { 'simulate_restart' }
        $boundTarget = Read-AgentDb "SELECT coalesce(diagnosis_review->>'target','') || '|' || coalesce(diagnosis_review->'expected'->>'container_id','') FROM jobs WHERE incident_id=$demoIncident;"
        if ($record -eq "waiting_approval|$expected|" -and $boundTarget -ceq "database|$targetId") {
            Write-Host 'Review the database proposal at http://127.0.0.1:8002.'
            Write-Host "Generate traffic during review and recovery with .\scripts\database-demo.ps1 -Action Watch -Incident $demoIncident"
            $started = $true
        } else {
            Write-Host 'The incident reached a state without a reviewable proposal.'
        }
    } finally {
        [Environment]::SetEnvironmentVariable('GROQ_API_KEY', $key, 'Process')
        if (!$started) { Stop-Execution }
    }
}

Push-Location (Join-Path $PSScriptRoot '..')
$originalExecution = [Environment]::GetEnvironmentVariable('EXECUTOR_ENABLED', 'Process')
$originalProvider = [Environment]::GetEnvironmentVariable('MODEL_PROVIDER', 'Process')
try {
    switch ($Action) {
        'Start' { Start-DatabaseDemo }
        'Stop' { Stop-Execution }
        'Watch' {
            if ($Incident -lt 1) { throw 'Supply the incident number with -Incident.' }
            $deadline = [DateTime]::UtcNow.AddMinutes(31)
            do {
                $job = Read-AgentDb "SELECT status || '|' || coalesce(outcome,'') FROM jobs WHERE incident_id=$Incident;"
                if (!$job) { throw "Incident $Incident does not exist." }
                if ($job -match '^(completed|escalated|cancelled)\|') {
                    Write-Host "Incident $Incident finished with state $job."
                    return
                }
                Send-ReadinessProbe '/products'
                Start-Sleep -Seconds 1
            } while ([DateTime]::UtcNow -lt $deadline)
            throw "Incident $Incident did not finish within the review and recovery window."
        }
    }
} finally {
    [Environment]::SetEnvironmentVariable('EXECUTOR_ENABLED', $originalExecution, 'Process')
    [Environment]::SetEnvironmentVariable('MODEL_PROVIDER', $originalProvider, 'Process')
    Pop-Location
}
