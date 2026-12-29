$ErrorActionPreference = 'Stop'
Push-Location "$PSScriptRoot/.."
try {
    if (!(Select-String '^SHOP_READ_PASSWORD=' .env -Quiet)) {
        $bytes = New-Object byte[] 32
        [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
        "SHOP_READ_PASSWORD=$([Convert]::ToBase64String($bytes))" | Add-Content .env -Encoding ascii
    }
    $password = (Select-String '^SHOP_READ_PASSWORD=' .env).Line.Substring(19)
    if ($password -notmatch '^[A-Za-z0-9+/]{43}=$') { throw 'Invalid generated password' }
    @"
SELECT 'CREATE ROLE shop_evidence LOGIN' WHERE NOT EXISTS
 (SELECT FROM pg_roles WHERE rolname='shop_evidence') \gexec
ALTER ROLE shop_evidence PASSWORD '$password';
ALTER ROLE shop_evidence SET default_transaction_read_only=on;
GRANT CONNECT ON DATABASE shop TO shop_evidence;
"@ | docker compose -f shopkart/compose.yaml exec -T db psql -X -v ON_ERROR_STOP=1 -U postgres -d shop
    if ($LASTEXITCODE) {throw 'Evidence role setup failed'}
} finally {Pop-Location}
