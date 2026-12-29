# ShopKart

ShopKart is a local FastAPI store with PostgreSQL and a fake payment service.
Only the API is published, at http://127.0.0.1:8001/docs. The store uses
integer cents. It has no authentication and must stay on your laptop.

## Start on Windows

Use PowerShell, Python 3.10 and Docker Desktop with Linux containers.
Run these commands from the repository root.

```powershell
Set-Location shopkart
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.lock
.\scripts\build.ps1
docker compose up -d --wait
.\.venv\Scripts\python -m pytest -q
```

The build generates random application and administrator passwords in a
new ignored .env. Leave that file in place for the existing database volume.
If supplying your own .env, fill both fields in .env.example before startup.
PostgreSQL creates the limited shop role on first initialization. The API
runs Alembic migrations at startup. Only the first migration seeds products.
Use `docker compose stop` to stop the demo without removing data.

See [monitoring](../monitoring/README.md) for metrics and fault verification.
The memory test now holds about 220 MiB for 26 seconds before exhausting the
256 MiB limit so Prometheus has time to observe pressure.

## Try checkout

```powershell
$api = 'http://127.0.0.1:8001'
Invoke-RestMethod "$api/products"
$cart = Invoke-RestMethod "$api/cart/items" -Method Post -ContentType application/json -Body '{"product_id":1,"quantity":2}'
$body = @{cart_id=$cart.cart_id} | ConvertTo-Json
Invoke-RestMethod "$api/checkout" -Method Post -ContentType application/json -Body $body
docker compose logs --tail 20 api payment
```

Match request_id in the JSON logs to the X-Request-ID response header.
Checkout forwards this ID to payment. Liveness checks the process and
readiness checks the database. Both can succeed during business errors.

## Reproduce an incident

From shopkart, run one scenario at a time. Use a second terminal for logs.
Injection immediately exercises the affected endpoint. The crash and memory
scenarios leave the API stopped until reset.

```powershell
.\scripts\fault.ps1 list
.\scripts\fault.ps1 inject bad-release
.\scripts\fault.ps1 status
.\scripts\fault.ps1 verify bad-release
docker compose logs --tail 10 api
.\scripts\fault.ps1 reset bad-release
```

Substitute any name in the table for bad-release in all three commands.

| Name | Probe | Evidence during fault | Reset |
|---|---|---|---|
| bad-release | GET /products/1 | v2 returns 500 with KeyError in logs | Deploy v1 |
| database | GET /cart/{cart_id} | 503, live 200, ready 503 | Start db |
| crash | GET /health/live | API exited, OOMKilled false | Start API |
| latency | GET /search | 200 after five seconds | Remove delay |
| memory | GET /reports/sales | API exited, OOMKilled true | Recreate API without allocation |
| configuration | GET /shipping/estimate | 500, no rates for destination | Restore default profile |
| payment | POST /checkout | 502, processor returns 503, cart remains | Restore payment and retry checkout |

Run `.\scripts\verify.ps1` for a complete sequential test with recovery
after each incident. It creates demo carts and orders. The controller records
the active scenario in .fault.tmp. Use `.\scripts\fault.ps1 reset all`
after interruption or before manual Compose changes. Run a single controller
at a time. The test suite expects healthy v1.

The controller checks the Docker Desktop pipe and uses the shopkart-local
project. The memory probe requires Docker with cgroup v2 (the Linux resource
controller) and a verified 256 MiB limit. The database outage can take several
seconds to surface while the Docker hostname is unavailable.

## Add a fault

Add an entry to faults/registry.json with a route, expected status and a
Compose environment override. Give the override a healthy default in
compose.yaml and guard simulation code with SHOPKART_LOCAL. Add any special
checks in scripts/controller.py. The controller applies overrides only for
the injection command. Reset runs Compose with defaults and probes again.
For a new process failure, add an explicit operation and check the Docker
exit state. Run the full cycle twice. Keep the controller outside the API.
