# Progress

## Milestone 1 — Project skeleton

Built the Python 3.10 environment, agent-only package, locked dependencies,
validated settings, local FastAPI health route, JSON logging and Pytest suite.
ShopKart has a separate placeholder directory.

Follow the [PowerShell setup](../README.md) and run
`.\.venv\Scripts\python -m agent.main` from the repository root.

Verified on Windows with Python 3.10.11. Editable install succeeded and
package metadata listed only agent. pip check found no broken requirements.
Pytest reported 5 passed and 2 warnings in 3.31s. The warnings concern
FastAPI's OpenTelemetry import and Starlette's HTTPX TestClient support.
A live GET to http://127.0.0.1:8000/health returned 200 and
`{"status":"healthy"}`. Application, server and access logs parsed as JSON.

Health covers API responsiveness only. No database, Docker, incident workflow,
model integration or running demo application yet.

## Milestone 2 — ShopKart

Built a separate FastAPI store, fake payment service and PostgreSQL 16
database with Alembic migrations. The local Compose project publishes only
127.0.0.1:8001. Request logs carry a UUID shared with the payment service.
Images shopkart:v1 and shopkart:v2 support release rollback.

Follow the [Windows setup and fault guide](../shopkart/README.md).
From shopkart run `.\scripts\build.ps1`, `docker compose up -d --wait`,
`.\.venv\Scripts\python -m pytest -q` and `.\scripts\verify.ps1`.
Use `.\scripts\fault.ps1 reset all` after an interrupted demonstration.

Two full Docker cycles passed. Both returned 500 for v2 product details,
503 for the offline database, 500 for invalid shipping configuration and
502 for failed payment. Search took 5.03 seconds and recovered to 0.01 seconds
in both cycles. The API became unreachable for both process faults. Docker
reported OOMKilled false for the crash and true for memory exhaustion.
Every reset returned HTTP 200 on the affected route. The cart survived the
database restart and failed checkout. All three services finished healthy on v1.

ShopKart Pytest reported 7 passed and one FastAPI telemetry warning in 5.12s.
Agent Pytest reported 5 passed and two deprecation warnings in 2.78s.
ShopKart pip check found no broken requirements. One healthy Docker sample
showed API 55.58 MiB, database 22.72 MiB and payment 41.72 MiB, excluding
Docker Desktop overhead.

Limits include Windows Docker Desktop, one fault at a time, no authentication,
and local fake transactions only. Memory testing needs cgroup v2. Database
failure took about eight seconds to surface. Tests leave demo data in the
persistent volume. No agent remediation or monitoring integration yet.

## Milestone 3 — Monitoring (complete)

### Finished

Added ShopKart metrics, Prometheus, six symptom-based rules, Alertmanager,
a log-only webhook receiver, demo traffic and a Docker verification script.
See the [monitoring guide](../monitoring/README.md) for setup and commands.
Memory uses Linux cgroup v2. Restart detection counts observed process starts
within the same container and can miss restarts between scrapes.

All seven Milestone 2 scenarios reached firing and recovery in Docker.
The verifier advanced to the separate restart scenario after the memory
reset. The fault state file was empty (`{}`) at the pause. Sixteen JSON
files captured eight firing/resolved pairs.

| Fault | Captured alert | Observation |
| --- | --- | --- |
| Bad release | HighErrorRate | Product details returned 500 then 200 |
| Configuration | HighErrorRate | Shipping returned 500 then 200 |
| Payment | HighErrorRate | Checkout returned 502 then 200 |
| Latency | HighLatency | Search took 5.05 s then 0.02 s |
| Database | DatabaseConnectionFailure | Cart returned 503 then 200 |
| Crash | ServiceDown | API exited without an out-of-memory kill and recovered |
| Memory | HighMemoryUsage and ServiceDown | Docker confirmed an out-of-memory kill after 26.27 s |

The memory alert can clear when the process dies. ServiceDown tracks the
remaining outage until reset. Prometheus and Alertmanager configuration
checks and the Prometheus rule tests passed. Agent Pytest passed 5 tests
with 2 warnings. The two new ShopKart metrics tests passed with 2 warnings.
ShopKart pip check passed. One Docker sample measured 30.35 MiB for Prometheus,
13.24 MiB for Alertmanager and 31.56 MiB for the receiver.

### Restart verification and final checks

After the initial interruption, running `.\monitoring\scripts\verify.ps1 restarts`
separately confirmed RepeatedRestarts fired after three API restarts and
resolved when the two-minute window expired. The verifier exited successfully.
All 18 fixtures now use normalized Docker names. The seven original scenarios
and the restart check completed across two runs.

Full ShopKart Pytest passed 9 tests in 2.62 s. Monitoring Pytest passed 2
tests in 1.34 s including all nine fixture pairs. Each suite reported two
deprecation warnings involving FastAPI telemetry and Starlette TestClient.
Both targets stayed healthy with no pending or firing alerts in 31 checks
over 62 seconds after traffic stopped. This was a short idle baseline.
Reviewed the changes and ran git diff --check with only line-ending warnings.
The local stacks remain running. No commit was made.

## Milestone 4 — Alert intake

Added a separate PostgreSQL 16 server and volume, restricted intake role,
SQLAlchemy models and Alembic revision 0001 for incidents, alerts, jobs
and audit events. The authenticated FastAPI endpoint validates before
writing. A PostgreSQL unique constraint on fingerprint and starts_at and
an atomic insert or update serialize concurrent deliveries. One transaction
covers the group, jobs and audit records. Resolution cancels pending work.

From the root with ShopKart and monitoring running, use PowerShell.

```powershell
.\scripts\setup.ps1
docker compose up -d --build --wait intake
docker compose -f monitoring/compose.yaml -f monitoring/intake.yaml up -d
docker compose run --rm tests
docker compose stop test-db
.\shopkart\.venv\Scripts\python -u monitoring/scripts/verify_intake.py
```

Agent 12 passed in 1.35 s including 20 concurrent requests, three serial
deliveries, rollback, authentication, malformed requests, grouped alerts,
resolution, recurrence and all 18 captured payloads. ShopKart 9 passed in
2.11 s and monitoring 2 passed. Each suite emitted two deprecation warnings
for FastAPI telemetry and Starlette TestClient. Agent pip check, Alembic
upgrade and schema comparison, Prometheus configuration and rule tests,
and Alertmanager configuration validation passed. Reviewed changes and
ran git diff --check with only Windows line-ending warnings.

The first live run exposed missing permission to return the audit timestamp.
Transactions rolled back and Alertmanager retried. Disabled fetching that
default and switched integration tests to the restricted role. After retry,
incident 64 and job 1 resolved and cancelled respectively. A fresh run
returned 502 at checkout and created exactly one additional alert, incident
65 and job 2. Two authenticated replays took 35.6 and 9.8 ms locally.
Checkout returned 200 after reset. Both targets were healthy with no alerts.
Four audit entries recorded opening, two duplicates and resolution. The
incident closed and the pending job was cancelled. Both runs remain in
the local database. Test PostgreSQL stopped. Demo and agent remain running.

The payment fault raises two distinct fingerprints. The monitoring overlay
sends payment:8000 /pay HighErrorRate only to the existing diagnostic
receiver, even if it occurs alone. The customer-facing checkout alert goes
to intake. This is a demo routing choice. Distinct occurrences reaching
intake can still create separate incidents for one underlying cause.
No worker or remediation runs. No commit or push.

### Milestone 4 correction — Group incidents by service

This supersedes the earlier diagnostics-only /pay routing. The intake
overlay delivers every ShopKart alert to the agent and diagnostic receiver.
Revision 0002_service_grouping retained resolved incidents 64 and 65 as
payment history. It permits many alerts per incident and enforces one
open incident per service. Transaction-level advisory locks serialize
changes by service. Fingerprint and start time still identify each alert.
The last resolution closes the incident and cancels pending work.

Use the Milestone 4 commands above. For an existing stack, stop intake
before upgrading with docker compose stop intake. After starting monitoring,
reload the mounted configuration with the following command.

```powershell
docker compose -f monitoring/compose.yaml -f monitoring/intake.yaml restart alertmanager
```

Verification passed 37 tests. The migration check passed in 0.51 s, agent
unit and integration tests passed 25 in 2.33 s, monitoring passed 2 in
1.27 s and ShopKart passed 9 in 2.57 s. The three application suites each
reported two existing deprecation warnings. Coverage includes isolated
/pay, both orders, concurrent arrivals and resolutions, partial recovery,
mixed notifications, distinct services, migration conflicts and downgrade
protection. Alembic schema comparison, pip check, Alertmanager route and
configuration checks, Prometheus configuration and rule tests passed.
Reviewed the changes. Git diff --check reported line-ending warnings only.

A real local payment failure returned 502 and created two HighErrorRate
alerts (/pay and /checkout) on payment incident 66 with job 3. Two grouped
replays took 43.6 and 17.5 ms and produced four duplicate audit entries.
After reset, checkout returned 200. One alert_resolved event preceded
incident_resolved. Both alerts resolved and job 3 was cancelled. The
verifier confirmed healthy targets and no active alerts. The test database
was stopped. Demo services remain running. No commit or push.

The service mapping treats checkout as payment even if the root cause is
elsewhere. Concurrent issues assigned to that service share an incident.
Downgrade to 0001 is blocked when multiple alerts share an incident.

## Before Milestone 5 — Paused before commit

**Finished.** All 37 Pytest tests passed (1 migration, 25 agent, 2 monitoring,
9 ShopKart). Four ShopKart requests timed out in the sandbox. The full
ShopKart suite passed with local Docker access. Alembic schema comparison,
Prometheus configuration and rule tests, and Alertmanager configuration
checks passed. The temporary test database was stopped.

The live intake check grouped two payment alerts under incident 67 and job 4.
Checkout recovered from HTTP 502 to 200. Both alerts resolved and the job
was cancelled under Milestone 4 rules. The monitoring verifier reported
firing and resolution for all seven faults and RepeatedRestarts.

The already-running ShopKart fault cycle finished with exit code 0.
All seven affected endpoints returned HTTP 200 after reset.

**Pre-commit review.** Git ignores both local .env files and .env.webhook.
Only the two credential-free .env.example templates are included. The 99
files in the index matched the working tree. Checking them against five
local credential values and common secret patterns found no exposed
credentials. The staged diff passed git diff --cached --check.
Changes are staged. No commit or push was made.

**Untested.** Milestone 5 is planned only. No worker, checkpoint, approval,
restart or recovery behaviour has been implemented or tested.

**Next step.** Wait for approval to commit the staged work as
`Milestones 2-4`. Milestone 5 still needs separate plan and dependency approval.

## Milestone 5 — Worker and workflow

The preceding pause ended with approved local commit 6af3e17 (Milestones 2-4).
The worker plan and compatible Python 3.10 pins were approved. Installed
LangGraph 1.2.25 and langgraph-checkpoint-postgres 3.2.1. The required
LangSmith client is installed with tracing disabled.

Added a separate worker, PostgreSQL checkpoints, migration 0003_worker,
restricted worker and reviewer roles, and a local decision command.
The graph collects alert evidence, records an unknown cause, proposes a
simulation, interrupts for review, then simulates execution and verification
or closes without action. Rejections and failures escalate. The service
label identifies a symptom. Alert changes invalidate stale proposals.
The worker checks current state before approval and execution. The last
resolution leaves pending work intact. Old cancelled jobs remain historical.

Follow the [worker setup and test commands](../README.md#milestone-5-worker-and-approval).
From the root use PowerShell.

```powershell
.\scripts\setup.ps1
docker compose up -d --build --wait intake worker
docker compose run --rm tests
docker compose stop test-db
.\.venv\Scripts\python scripts/verify_workflow.py
```

**Verified.** 53 Pytest tests passed across migration (1), agent (41 in
13.77 s), ShopKart (9) and monitoring (2). The 12 agent unit tests also
passed separately on Windows. Deprecation warnings remain in FastAPI
telemetry and the ShopKart and monitoring TestClient integrations.
Alembic schema comparison, pip check, Compose validation, Prometheus rule
tests and Alertmanager configuration checks passed. Reviewed changes and
ran git diff --check with only Windows line-ending warnings.

Tests covered competing claims, expired ownership, heartbeat renewal,
recovery limits, step budgets, changing alerts, stale and duplicate decisions,
role permissions, interrupted queue updates and resolution before and during
investigation, approval and execution checks. A subprocess exited immediately
after the simulated execution transaction committed. Recovery continued
from PostgreSQL and the audit showed one execution. The first regression
run exposed ORM inserts into worker-only fields. Intake now omits them.

The existing local database upgraded with 14 cancelled jobs preserved.
Synthetic incident 110 paused at step 4. With the Compose worker stopped,
the reviewer recorded approval for revision 1. Restart completed step 8
with one approval request, one decision and one simulated execution.
The ShopKart payment test returned 502 then 200. Both alerts on incident
111 resolved while job 48 remained pending. After restart the worker
completed five steps, recorded self_resolved and executed nothing.

**Limits.** Recovery means all linked alerts cleared. Diagnosis and
verification are placeholders. No model, MCP, real remediation or external
escalation runs. The reviewer is a shared local test role. A stalled
checkpoint connection may delay reclaim until PostgreSQL releases its lock.
Downgrade is blocked to preserve history. The test database is stopped.
ShopKart, monitoring, intake and the worker remain running locally.

### Milestone 5 pre-commit review

The review found a window where a decision could be rejected between
interrupt and queue release. The worker now publishes the proposal under
the job lock before interrupting. Migration 0004_review_window accepts a
decision only for that published revision while running or waiting.
Worker startup requires the agent_worker role.

The following tests are in [test_workflow.py](../integration_tests/test_workflow.py).

| Guarantee | Test |
| --- | --- |
| Approval cannot cross into a newer incident on the same service | test_old_approval_cannot_target_recurrence |
| Approval, rejection or resolution during the transition wakes the job | test_event_between_interrupt_and_wait |
| Webhook never starts or resumes LangGraph | test_webhook_never_runs_graph |
| Decisions require the exact proposal revision | test_exact_proposal_revision |
| Claim and heartbeat use PostgreSQL time | test_leases_use_database_time |
| Restricted worker identity and privileges | test_worker_role and test_permissions |

Final automated run passed 62 tests. Agent 50 in 14.84 s, migration 1,
ShopKart 9 and monitoring 2. The same 12 agent unit tests also passed on
Windows. Alembic schema comparison, dependency checks, Prometheus rules
and both monitoring configuration checks passed. The local restart
demo completed incident 113 with one request, decision and execution.
Incident 114 resolved while the worker was offline and closed without
execution on restart. All eight monitoring scenarios and the seven-fault
ShopKart cycle passed. The final database check showed 11 self-resolved
jobs after incident 113 with zero executions. All three ShopKart services
were healthy. The original monitoring fixtures were preserved.

## Milestone 6 — Read-only MCP evidence

Built on Milestone 5 commit `82d3c49`. The worker collects evidence outside
the job lock and saves each revision in its existing PostgreSQL LangGraph
checkpoint. A firing checkpoint remains available after resolution. Existing
audit_events hold per-call starts and outcomes. Approval and execution
remain simulated. No additional migration was needed.

Four isolated MCP servers expose Docker status, image and bounded logs,
GitHub commits and diffs, fixed PostgreSQL health queries and four fixed
Prometheus queries. The restricted proxy alone mounts the Docker socket.
The ShopKart reader has a separate generated password. Checked compatibility
with Python 3.10, mcp 1.30.0 and httpx 0.29.0. Both pip checks passed.

### Reproduce locally

With healthy ShopKart and agent intake, run from the repository root.

```powershell
.\shopkart\scripts\build.ps1
docker compose -f shopkart/compose.yaml up -d --wait
.\scripts\evidence.ps1
docker compose --profile evidence up -d --build
docker compose -f monitoring/compose.yaml -f monitoring/intake.yaml up -d
.\.venv\Scripts\python.exe -m pytest -q
docker compose --profile test run --rm tests
.\.venv\Scripts\python.exe monitoring/scripts/verify_evidence.py
```

The fault driver disrupts only the local demo and preserves monitoring
fixtures. The restart alert takes up to two minutes to clear. To inspect
saved evidence checks again, use the incident IDs from the run.

```powershell
Get-Content monitoring/scripts/check_checkpoint.py -Raw | docker compose exec -T worker python - bad-release=133 configuration=134 payment=135 latency=136 database=137 crash=138 memory=139 restarts=140
```

### Results

Windows passed 36 agent tests. Docker passed 75 tests including the agent
unit tests, plus one migration check. ShopKart passed 9 tests and the
monitoring receiver passed 2. Alembic found no drift. Dependency checks,
Prometheus configuration and rule tests and Alertmanager validation passed.
Warnings concerned OpenTelemetry and Starlette's HTTP test client.

### Security and evidence checks

- `tests/test_evidence.py` checks that restart and delete fail at the
  proxy before transport and are refused by the Docker MCP server.
- `monitoring/scripts/check_reader.py` verified SQLSTATE 25006 for a
  read-only DELETE and 42501 for UPDATE, DELETE, INSERT and CREATE
  with transaction read-only mode disabled. All probes force rollback.
- `integration_tests/test_workflow.py` injected five random markers into
  simulated evidence and errors. Neither the saved checkpoints nor the
  audit rows contained them. The test requires safe log content, redaction
  markers and matching start and finish counts.
- ShopKart uses numeric runtime profiles instead of named injection
  flags. The shipping log describes the symptom. The proxy omits all
  environment settings. The verifier checks container settings, the last
  100 log entries per container and recent Prometheus names and labels
  for known markers. Fault names remain in the local test controller.

| Incident | Fault | Evidence verified in the firing checkpoint |
| --- | --- | --- |
| 133 | Bad release | v2 image and 100% product route errors |
| 134 | Configuration | v1 image and 100% shipping route errors |
| 135 | Payment | 100% errors on /pay and /checkout |
| 136 | Latency | 5.9 s search p95 |
| 137 | Database | Exited database container and failed connection |
| 138 | Crash | Exited API container |
| 139 | Memory | 88.9% memory usage before the API exited |
| 140 | Restarts | Three start-time changes in two minutes |

All eight jobs closed as self_resolved with zero executions. The audit
table contained 231 starts and 231 finishes. All three demo services
were healthy at the end. The temporary test database was stopped.

The combined verifier ran against rebuilt agent and ShopKart images.
It checked each firing checkpoint before resetting the demo, and the
known-marker scans passed at baseline and during all eight cases.

### Limits

Live GitHub access remains **untested** pending the repository URL.
Mocked tests cover path restrictions and redaction. GitHub is recorded
as unconfigured in the local run. Pattern matching can miss unfamiliar
secrets. A failed connection alone cannot distinguish an outage from
bad credentials. Evidence is diagnostic and cannot authorize an action.
