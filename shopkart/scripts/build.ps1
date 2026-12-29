$ErrorActionPreference = 'Stop'
Push-Location "$PSScriptRoot/.."
try {
    foreach ($target in 'v1','v2','payment') {
        $tag = if ($target -eq 'payment') {'shopkart-payment:v1'} else {"shopkart:$target"}
        docker build --target $target -t $tag .
        if ($LASTEXITCODE) {throw "Build failed for $tag"}
    }
    if (!(Test-Path .env)) {
        $bytes = New-Object byte[] 32
        [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
        "DB_PASSWORD=$([Convert]::ToBase64String($bytes))" | Set-Content .env -Encoding ascii
    }
    if (!(Select-String '^ADMIN_PASSWORD=' .env -Quiet)) {
        $bytes = New-Object byte[] 32
        [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
        "ADMIN_PASSWORD=$([Convert]::ToBase64String($bytes))" | Add-Content .env -Encoding ascii
    }
} finally {Pop-Location}
