param(
    [ValidateSet('Start', 'Reset')]
    [string]$Action = 'Start'
)

$ErrorActionPreference = 'Stop'
Push-Location (Join-Path $PSScriptRoot '..')
try {
    $demo = @('compose', '-p', 'devops-agent-review-demo', '-f', 'compose.yaml',
        '-f', 'compose.review-demo.yaml', '--profile', 'approval-demo')
    if ($Action -eq 'Start') {
        & (Join-Path $PSScriptRoot 'setup.ps1')
        docker @demo up -d --build --wait reviewer approval-demo-worker
        if ($LASTEXITCODE -ne 0) { throw 'Could not start the isolated review demo.' }
    }
    docker @demo run --rm --no-deps -T approval-demo-seed ($Action.ToLowerInvariant())
    if ($LASTEXITCODE -ne 0) { throw "Review demo $Action failed." }
    if ($Action -eq 'Start') {
        Write-Host 'Review the proposal at http://127.0.0.1:8002 using REVIEWER_WEB_CREDENTIAL from .env.'
    }
}
finally {
    Pop-Location
}
