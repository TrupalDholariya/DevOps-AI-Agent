# DevOps AI Agent

Milestone 1 provides a local FastAPI health endpoint. The agent lives in
`agent/`. See [ShopKart](shopkart/README.md) for the separate Milestone 2
demo, its local database and seven repeatable fault scenarios.

## PowerShell setup

From the repository root, use Python 3.10. The commands use the virtual
environment directly so you do not need to activate it.

```powershell
python --version
python -m venv .venv
.\.venv\Scripts\python -m pip install -c requirements.lock -e ".[dev]"
.\.venv\Scripts\python -m pip check
.\.venv\Scripts\python -m pytest -q
.\.venv\Scripts\python -m agent.main
```

For a runtime-only install, replace `".[dev]"` with `.`. The lock file
pins direct and indirect dependencies for Windows Python 3.10.
To refresh after an approved dependency change, use a clean dev environment
and run `.\.venv\Scripts\python -m pip freeze --exclude-editable | Set-Content requirements.lock -Encoding ascii`.

## Check the running server

In a second PowerShell window run

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health
```

Expect HTTP 200 with `{"status":"healthy"}`. Stop the server with Ctrl+C.
This checks only that the API responds.

## Settings

Optionally run `Copy-Item .env.example .env` if you have no local file.
Environment variables override values in the working directory's `.env`.
Use `AGENT_PORT` (1–65535, default 8000) and `AGENT_LOG_LEVEL`
(DEBUG, INFO, WARNING, ERROR or CRITICAL, default INFO).
Adjust the health URL if you change the port. The host stays at 127.0.0.1.
Use the module command above to apply validation and shared JSON logging.
Tests use isolated settings and never need your local file.

See [ShopKart monitoring](monitoring/README.md) for local Prometheus,
Alertmanager and webhook verification.

## Milestone 4 alert intake

Start ShopKart and [monitoring](monitoring/README.md) first. Stop any host
agent on port 8000. From the repository root in PowerShell run

```powershell
.\scripts\setup.ps1
docker compose stop worker intake
docker compose up -d --build --wait intake
docker compose -f monitoring/compose.yaml -f monitoring/intake.yaml up -d
docker compose -f monitoring/compose.yaml -f monitoring/intake.yaml restart alertmanager
docker compose run --rm tests
docker compose stop test-db
.\shopkart\.venv\Scripts\python -u monitoring/scripts/verify_intake.py
```

Setup generates separate local database passwords in the ignored .env
file and a random bearer token in .env.webhook. Keep these files private.
The database initializes credentials on first volume creation only.
The migration container applies Alembic before starting intake. Only the
API is published on loopback. The API uses the restricted intake role.
The local HTTP endpoint is intended for this Docker demo only.

The Docker test command runs the unit and integration suites against a
temporary PostgreSQL server. Rebuild after code changes. Host pytest runs
the unit suite. The verifier requires healthy targets and no active alerts.
It creates demo traffic, injects payment failure, checks two distinct alerts
on one new incident with one job, replays both alerts twice, resets payment
and checks resolution.
It retains the audit records. Run one fault at a time.

POST /webhooks/alertmanager accepts Alertmanager v4 JSON with bearer
authentication, up to 100 alerts and 1 MiB per request. Responses are
200 after commit, 401 for bad credentials, 413 for size, 422 for invalid
payloads and 503 for unavailable intake. A fingerprint and start time
identify an occurrence. A resolution received first prevents delayed
firing from creating work. A new start time creates a separate occurrence.
The API stores the latest state-changing alert payload and records each
accepted delivery in audit_events. Keep the worker stopped for this intake-only check.

Migration 0002_service_grouping assigns existing incidents a service from
their stored labels. Stop the old intake before upgrading an existing stack.
If multiple open incidents map to one service, migration stops for review.
Downgrading is blocked once an incident has multiple alerts.

The agent groups payment:8000 and api:8000 /checkout under payment.
DatabaseConnectionFailure maps to database and other API alerts map to api.
Unknown instances stay separate, with fingerprint as fallback if missing.
This grouping assumes checkout affects payment even when the underlying
cause is elsewhere. PostgreSQL serializes changes per service and enforces
one open incident per service. The last firing alert to clear closes the
incident and leaves its job available for investigation. A later occurrence
can open a new one. The service identifies where symptoms appeared. Root
cause remains unknown until supported by evidence.

Use both monitoring Compose files together to enable intake. To return to
receiver-only mode, run the base monitoring up command before stopping
the agent with docker compose stop. This preserves the database volume.

## Milestone 5 worker and approval

Use the root directory and PowerShell. Setup adds missing worker and reviewer
passwords to the ignored .env. Stop older processes before upgrading. Migration
0003 preserves existing cancelled jobs and refuses a destructive downgrade.
The migration owner initializes LangGraph tables in the workflow schema.
The worker and reviewer use separate database roles.

```powershell
.\scripts\setup.ps1
docker compose stop intake worker
docker compose up -d --build --wait intake worker
docker compose run --rm tests
docker compose stop test-db
.\.venv\Scripts\python scripts/verify_workflow.py
```

The last command sends a synthetic local alert, stops the worker after it
pauses, records a test approval, starts the worker again, checks for exactly
one simulated execution and resolves the alert. It temporarily interrupts
all local worker processing. It leaves the incident and audit history in
PostgreSQL. It needs neither monitoring nor a ShopKart fault.

For manual testing, use the incident ID from worker logs and the revision
from status. Review only the current proposal. Choose approve or reject once.

```powershell
docker compose logs --tail 20 worker
$incident = 123  # replace with your waiting incident
docker compose run --rm review status $incident
docker compose run --rm review approve $incident --revision 1
# Alternative decision for an undecided proposal
# docker compose run --rm review reject $incident --revision 1
```

The local test CLI records an immutable decision, even while the worker is
offline. Migration 0004 allows review as soon as the worker publishes a
proposal, including the interval before the interrupt finishes saving.
Decisions require the current incident ID and proposal revision. The CLI
cannot execute actions. Restart with `docker compose start worker`.
The worker uses one checkpoint thread per incident and reads the current
decision from PostgreSQL on resume. New or resolved alerts invalidate old
proposals and wake waiting investigations. Duplicate deliveries do neither.
When all alerts clear before execution, the job closes as self_resolved.
After simulated execution, changed evidence with ongoing symptoms escalates.
The job outcome is separate from the alert-driven incident status.

Claims use PostgreSQL row locks with SKIP LOCKED. The checkpoint connection
owns a session lock so another worker cannot write to the same thread.
After a crash, recovery requires both expiration of the lease and release
of that connection. A stalled live connection can delay that job.
Execution and its audit event commit together. Replaying the step reads
the execution record and continues verification. Failed verification,
rejection and exhausted limits escalate without a second action.

Worker environment defaults are AGENT_POLL_SECONDS=2, AGENT_LEASE_SECONDS=60,
AGENT_HEARTBEAT_SECONDS=15, AGENT_MAX_RECOVERIES=3, AGENT_STEP_LIMIT=20
per invocation and AGENT_TOTAL_STEPS=40 per job. Set overrides in the
worker service environment. Keep heartbeat shorter than the lease.

Evidence consists of stored alert labels and status. Diagnosis, proposed
restart, execution and verification are placeholders. Success does not
prove actual service recovery. No Docker actions, model calls, MCP tools
or tracing are enabled. The reviewer uses a shared local test role.
