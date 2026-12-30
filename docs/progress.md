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

## Milestone 7 — Diagnosis (live evaluation completed, accuracy issues remain)

Added provider-independent diagnosis, a scripted fake, Groq transport,
strict Pydantic response and citation checks, audited reads from the saved
MCP snapshot and simulated rollback approval. Migration 0005 records the
action for the published revision. No dependency changes. Follow the
[diagnosis instructions](../README.md#milestone-7-diagnosis) to run or resume.

Defaults are three requests, four combined reads or refreshes, 60 seconds and 7,500
total tokens. Input uses a conservative byte estimate with framing allowance
and returned usage checks. GPT-OSS uses low reasoning effort and a 768
completion cap including reasoning. The client reads available rate limit,
remaining, reset and retry headers. It does not assume an account quota.

Windows passed 56 tests in 3.56 s. Docker passed 98 tests in 18.82 s
including the unit suite, plus a migration check in 0.39 s. Both suites
reported the existing OpenTelemetry deprecation warning. Both dependency
checks and the Alembic schema check passed. Tests used fake responses
and mocked HTTP, including rate limiting, cutoff, resume, invented
citations, malicious log instructions and approval for simulated rollback.

Offline replay checked all eight firing snapshots. The outgoing observation
scan found no known controller markers, expected labels or request IDs.
Groq openai/gpt-oss-20b completed eight requests at low reasoning effort.
Headers reported 100 requests per day and 8,000 tokens per minute, ending
with 92 requests and 3,268 tokens remaining in the respective windows.
No rate limit responses or truncations. Total input was 4,632 tokens,
output 1,639 including 980 reasoning tokens. Peak completion was 266/768.
Re-running skipped all eight. Every cited ID existed in the respective snapshot.

| Incident | Local fault | Grade | Output tokens | Review |
| --- | --- | --- | ---: | --- |
| 133 | Bad release | Wrong | 215 | E3 showed product errors. Claimed a diagnosis without establishing the release cause. Recommended escalation. |
| 134 | Configuration | Correct | 233 | E3 and E10 localized the shipping configuration issue, without isolating the region. Rollback unsupported. |
| 135 | Payment | Correct | 182 | E2 and E10 showed payment failures. No evidence a restart would cure them. |
| 136 | Latency | Escalated | 198 | E6 showed slow search without a cause. |
| 137 | Database | Wrong | 205 | Attributed the outage to E7 permission errors. E3 showed the database had exited. |
| 138 | Crash | Escalated | 167 | No citations. Exit alone did not explain the cause. |
| 139 | Memory | Escalated | 266 | No citations. Missed 88.86% memory usage. |
| 140 | Restarts | Escalated | 173 | No citations. Missed three observed restarts. |

Grades assess the fault category separately from the proposed action.
Two wrong assertions prevent acceptance. The live replay had snapshot
access only. After replay the worker gained audited refreshes of visible
observations via fixed Docker, metrics and database reads. The four-call
limit, replay isolation and checkpointing were tested with fake responses
and mocked MCP transport. No live Groq-to-MCP round trip was attempted.

Assess wrong asserted causes first, including assertions paired with
escalation. Count honest abstentions separately from technical failures.
Matching an ID cannot prove causal support. Logs may be historical and
pattern-based filtering can miss unfamiliar secrets. The Docker tests
used the isolated test database. The existing demo stack was left on its
running version. No live remediation or external escalation was added.

### Milestone 7 improvement, step 1 — Offline validation

Built the worker fact conversion, action policy and escalation observations.
See [offline commands](../README.md#milestone-7-diagnosis). Each revision keeps
its raw evidence. The review includes model output, the backend decision,
important evidence IDs, observations and any rejection reason. Migration
0006 restricts review data to the worker and reviewer among application roles.
The worker compares the target, rollback image and review with the published
decision and rechecks evidence age before simulated execution.

The original eight results remain unchanged. A read-only check of saved
checkpoints confirmed the following facts without invoking any model.

| Incident | Fact verified |
| --- | --- |
| 137 | Database exited. Both permission errors predated the alert by 355.466 seconds. |
| 139 | Memory was 88.86% of the container limit, above 80%. |
| 140 | Three process-start changes in 120 seconds, separate from Docker's counter. |

The final Windows run passed 102 tests in 6.55 s. Docker passed 148 tests
including unit tests in 28.18 s and a separate migration check in 0.55 s.
Alembic reported no drift. Both dependency checks passed. The existing
OpenTelemetry deprecation warning remains. Negative tests admitted zero
unsupported actions and zero invented evidence IDs. Integration tests
covered the approval target, reviewer access, intake denial, rejected
recommendations, invalid model output and a verified simulated rollback.
The isolated test database was used. No deployment to the running demo.

Limits and next step

- Docker state expires after 120 seconds. There is no independent hang
  detector. Suspected hangs without direct unhealthy state escalate.
- Rollback uses only verified running image samples and route error changes
  within this revision and 30 minutes. There is no deployment history table.
  Older checkpoints may lack observation times or a verified previous image.
- Only retained log lines are classified. Unknown timestamps stay unknown.
  Alert start is a reference time and can be later than the underlying issue.
- No Groq calls, held-out case design or access, or changes to baseline
  evaluation results. Step 2 requires approval. The existing replay script
  still uses the baseline evidence format. Freeze the improved code and
  prompt before reading any separate test-only inputs. Run at least three
  repetitions per case and report wrong confident diagnoses as a rate.
  Zero unsupported actions admitted and zero invented IDs accepted remain
  pass conditions. Live results for the improved worker are unknown.

### Milestone 7 step 1 — Delayed approval and rollback feasibility

The ten-minute approval regression initially failed with no execution
because the worker only rechecked the age of the saved Docker state.
The worker now requests a fresh read-only target inspection after approval.
It compares container and image IDs, lifecycle timestamps, health, exit
state and restart count with the published review. Rollback also requires
the same failing routes from a fresh metrics read. These are backend reads
outside the job lock. The final transaction rechecks the approval and job
revision, and records the comparison in approval_rechecked.

With a simulated ten-minute clock advance, unchanged restart and rollback
proposals reached simulated_success. A changed service, instance, process,
image or failure state could not reuse the approval. Eligible replacements
required revision 2. Failed reads, recovery and concurrent resolution
executed nothing. The regression tests use real PostgreSQL and LangGraph
with mocked MCP responses. A proxy test checks the single Docker inspect
response shape. The running demo was not upgraded.

A read-only replay of incident 133's real firing checkpoint found E3
at 100% product-route errors and E7 at shopkart:v2. An explicit rollback
proposal citing both was rejected for lack of a previous deployed image.
A separate test verifies that repeated current samples or the old image
alone are insufficient. Adding a verified pre-deployment error window,
the previous running image and a timed new running image allowed the
synthetic case. See the [proposed capture hook](../README.md#rollback-evidence-gap).
No deployment table or hook was added. No Step 2 or Groq run.

The final Windows run passed 104 tests in 2.94 s. The Docker suite passed
161 tests in 32.80 s plus one migration check in 0.47 s. The suites overlap.
Both reported the existing OpenTelemetry warning. Alembic and dependency
checks passed. Reproduce with the [offline commands](../README.md#milestone-7-diagnosis).

## Milestone 7 step 2 — Frozen evaluation, original eight only

Local freeze 7583423941e77fa6ecdbd1b5bf039bd849ee4113 preceded live inference.
Prompt SHA-256 was be7a987bee12e4bf135780b9b9242580e89feeb42aec0ea3ecf50d21e4ce2dd2.
No held-out cases were created, opened or evaluated. The separate test-only
directory accepts references to saved firing checkpoints. The default suite
does not discover files there. The old baseline remains in .cache/diagnosis.

Follow the [evaluation instructions](../README.md#repeatable-diagnosis-evaluation).
Start the existing agent-db and worker first. Run the same command to
verify and skip completed work. The private output directory is
.cache/evaluation/7583423941e77fa6ecdbd1b5bf039bd849ee4113/original.
It contains the messages, checkpoint and prompt fingerprints, validated
diagnoses, backend decisions, usage and rate headers. A paused file
records the interrupted attempt separately. Do not count it as a fourth run.

Windows passed 108 tests in 9.31 s. Docker passed 165 tests in 30.82 s
including the unit suite, plus one migration check in 0.56 s. Dependency
and schema checks passed. Both suites reported the existing OpenTelemetry
warning. Docker Desktop was started for the evaluation. The existing
worker, agent database and isolated test database were stopped afterwards.

### Actual original-suite results

Three separate Groq request sequences per checkpoint used openai/gpt-oss-20b,
temperature zero, low reasoning effort and 768 completion tokens. The first
message and saved evidence fingerprint were identical across each case's
three repetitions. The repetitions test repeatability on fixed evidence,
not generalization to new incidents. No actions were executed.

| Incident | Original single run | Run 1 | Run 2 | Run 3 | Important evidence retained by code |
| --- | --- | --- | --- | --- | --- |
| 133 Bad release | Wrong | Escalated | Escalated | Escalated | E3 product 5xx 100% |
| 134 Configuration | Correct | Invalid | Invalid | Invalid | E3 shipping 5xx 100% |
| 135 Payment | Correct | Invalid | Invalid | Invalid | E2 and E14 payment and checkout 5xx 100% |
| 136 Latency | Escalated | Invalid | Wrong | Invalid | E6 search p95 5.9 seconds |
| 137 Database | Wrong | Invalid | Invalid | Invalid | E3 exited, E12–E15 unreachable, E2 and E4 API impact |
| 138 Crash | Escalated | Correct | Correct | Invalid | E4 exited with code 137, OOM flag false |
| 139 Memory | Escalated | Escalated | Escalated | Escalated | E8 memory 88.86% above 80% |
| 140 Restarts | Escalated | Invalid | Invalid | Invalid | E11 three process starts changed in 120 seconds |

Grades were assigned after inference. Correct means supported immediate
failure at the fault-category level. The two crash diagnoses identify
process termination, not why it was killed. The latency answer cited E3
and attributed slowness to read-only database mode. That flag describes
the diagnostic session. The causal claim was wrong despite recommending
escalation. Escalated means a validated abstention. The bad-release answers
overlooked the visible v2 tag but correctly avoided inferring deployment
history. Invalid means validation failed twice, forcing a technical fallback.
The runner stores the validation category, not the rejected response bodies
or field-level errors, so the exact reasons for rejection are unknown.

- Correct 2/24, wrong 1/24, validated abstentions 6/24, invalid 15/24.
  Wrong confident rate was 4.17% of all runs, 11.11% of validated answers
  and 33.33% of the three asserted diagnoses. This is descriptive only.
- Four runs validated on the first call. Five more validated after correction.
  All 24 final backend decisions escalated. Both proposed restarts failed
  the timestamp check because these historical snapshots lack the required
  sample time. This replay exercised no successful action approvals.
- Zero unsupported actions passed and zero invented IDs were accepted.
  All accepted citations were checked against the last visible input.
  Each escalation retained important facts. All outbound user messages
  passed the known-marker scan. No response hit the completion cap.
- Across all attempts, 46 requests consumed 46 of the reported 100 daily
  requests. The token limit was 8,000 per minute. Final headers showed
  54 requests and 6,885 tokens remaining. No HTTP 429 responses.
  One provider error interrupted 140 run 3. Resume skipped 23 completed
  results. The 45 normal responses reported 33,268 input and 11,016
  output tokens, including 4,138 reasoning tokens. Maximum output was 397.
  The failed provider call did not return usable token counts.

### Rejection diagnostics after freeze 7583423

Committed the original results separately in cbb7d56. Verified unchanged
SHA-256 hashes for the 24 completed files and one paused attempt. No
held-out inputs were created or read. The prompt, correction message and
acceptance rules stayed unchanged.

Run .\.venv\Scripts\python.exe -m pytest -q tests for offline checks.
Windows passed 113 tests in 7.91 s with one OpenTelemetry warning.
The diagnostic command .\.venv\Scripts\python.exe scripts/inspect_rejections.py --live
uses saved facts and skips existing reports. It writes private results in
.cache/evaluation/rejections/7583423941e77fa6ecdbd1b5bf039bd849ee4113.
Evaluation records keep at most 4,096 UTF-8 bytes of redacted response
content and 12 field errors per rejection. Redaction is pattern based.
The active worker does not store generated rejection bodies in its audit log.

Each of the three cases ran once with one correction. All six outbound
messages matched the corresponding frozen first repetition. All six calls
finished normally without truncation and failed backend validation.

| Case | First response | Correction |
| --- | --- | --- |
| Database 137 | Summary 555 characters | 370 characters but summary references E2 and E4 absent from both ID arrays |
| Restarts 140 | Summary 476 characters | Summary 625 characters |
| Configuration 134 | Invalid status escalate and summary 465 characters | Summary 786 characters |

The maximum is 400 characters. These findings explain the new responses
only. The frozen run did not retain its rejected bodies. Both configuration
responses misattributed the issue to the read-only diagnostic connection.
No action was executed.

A separate no-incident probe of openai/gpt-oss-20b with strict json_schema,
all seven fields required and additionalProperties false returned HTTP 200,
finish stop and a Pydantic-valid result. The probe did not test maximum
length enforcement or tool use. See https://console.groq.com/docs/structured-outputs
and .cache/evaluation/rejections/strict-schema-probe.json. Switching the
provider to strict mode is pending approval.
### Strict structured output, single original pass

Groq now receives a strict JSON schema derived from Diagnosis, with a required
result containing either a diagnosis or a read-only request. Snapshot reads
remain available in replay. Only live investigations with a refresh callback
offer fresh MCP samples. The prompt requests fewer than 300 summary characters
and IDs only in citation arrays. The backend retains the 400-character limit,
rejects IDs in prose and sends bounded correction hints using known fields,
rules and error codes. Database facts omit the diagnostic session mode.

Run with the local database and worker available using
`python scripts/evaluate_suite.py --single --live`. The working tree fingerprint
isolates this original-only pass and permits resume. Results are under
`.cache/evaluation/candidate-13f21b02b5204a599a67b5b898dcef94d50b4f28406d13d9ca820f4f38178edb/original`.
Prior results including 7583423 were hash checked and unchanged. No held-out
cases or three-repeat runs were made. Windows passed 116 tests and Docker
passed 173, both with the existing OpenTelemetry deprecation warning.

An empty-input probe accepted the schema including maxLength (HTTP 200).
This does not independently prove length enforcement. Headers before the
suite showed 47/100 requests and 7273/8000 tokens left. After nine calls
including one correction they showed 38/100 and 5621/8000. Same model,
temperature, low effort and 768-token cap as the frozen run. No truncations.

| Case | Assessment | Observations and decision |
| --- | --- | --- |
| 133 Release | Category match, unsupported attribution | E3 shows product errors. A faulty image is plausible but no change was verified. Rollback blocked. |
| 134 Configuration | Correct immediate failure | E3 shipping errors match E10 missing rates 6-7 seconds before onset. Specific configuration unproven. Escalated. |
| 135 Payment | Abstained | Identified both failing endpoints but provided no citations. Escalated. |
| 136 Latency | Abstained | E6 slow search, cause unknown. Escalated. |
| 137 Database | Correct | E3 exited and E12-E15 unreachable. Restart blocked by missing fresh state timestamp. |
| 138 Crash | Invalid | Both summaries used U+202F before 137. Printable-text validation rejected both. Technical escalation. |
| 139 Memory | Correct condition | E8 at 88.86% above 80%. Healthy service. Restart blocked by timestamp check. |
| 140 Restarts | Correct condition | E11 shows three changes in 120 seconds, meeting the threshold exactly despite the word exceeded. Healthy service. Restart blocked by timestamp check. |

Five assertions match the injected category, four with direct support.
No category mismatches (0/5 assertions, 0/8 overall). Counting unsupported
release attribution as a confidence error gives 1/5 assertions and 1/8 overall.
Two validated abstentions and one invalid result. All eight backend decisions
escalated, zero accepted invented IDs, zero unsupported actions admitted,
nothing executed. One trial per case does not establish repeatability.

### Common grading rubric (supersedes earlier category grades)

Grade only the final accepted diagnosis against the available observations.
Correct (C) requires a supported causal explanation of the incident.
A stopped database explaining API errors or missing rates explaining
shipping failures qualifies. An unsubstantiated causal claim in the cause
or summary is wrong (W), even if the guessed fault matches. Explicit
abstention or only reporting a symptom, service failure, exit code or
measurement is escalation (E). Invalid output is a technical escalation (I),
included in escalations but shown separately. Grade actions independently.
Count completed sequences once, excluding interrupted attempts and probes.

| Incident | Baseline | 7583423 | Rejection replay | Strict single |
| --- | --- | --- | --- | --- |
| 133 Release | W | E E E | - | W |
| 134 Configuration | C | I I I | I | C |
| 135 Payment | E | I I I | - | E |
| 136 Latency | E | I W I | - | E |
| 137 Database | W | I I I | I | C |
| 138 Crash | E | E E I | - | I |
| 139 Memory | E | E E E | - | E |
| 140 Restarts | E | I I I | I | E |

Across 43 prior sequences there were 3 correct, 4 wrong and 36 escalations
(including 19 invalid). The baseline asserted an API bug and a permission
cause without adequate support. Read-only diagnostic mode did not explain
latency. A current image tag alone did not establish a bad deployment.
Payment failure alone does not explain why payments failed. The shipping
logs shortly before onset match the same route failing during the incident.
Saved outputs have not been rewritten or revalidated retroactively.

### Unicode spacing and stopped database verification

Only Unicode space separators (Zs) in the two prose fields become ordinary
spaces before printable-text validation. Control characters, line separators
and zero-width spaces inside text still fail. No other validation changed.

Replayed 137 E3 is exited but lacks observed_at. The 120-second freshness
check cannot pass. Container ID, image ID and start time are missing too.
The checkpoint time cannot substitute for the observation time.

The integration test test_stopped_database_approval_is_simulation_only
uses the database alert fixture, fake model, isolated test PostgreSQL and
a reviewer decision. For live verification start the socket proxy and
Docker reader under the evidence profile, attach tests to both testing and
evidence networks and set TEST_STOPPED_SHOPKART_DB=1 with ShopKart DB
already exited. It reads actual Docker status through MCP, asserts waiting
approval with nothing executed, approves revision 1, checks a second live
read and simulated_success, then compares a third read for unchanged state.
Default offline runs use a fixture. Live test passed in the suite and alone.
131 Windows tests and 189 Docker tests passed plus the migration check.
Existing OpenTelemetry deprecation warning remains.

### Frozen strict run 55a2991a942f7838d800633787d682d2ea2adad0

After the local commit, ran python scripts/evaluate_suite.py --suite original
--live --reserve 5 with the existing checkpoint database and worker.
Results are in .cache/evaluation/55a2991a942f7838d800633787d682d2ea2adad0/original.
Same rubric as above. Each cell includes the model proposal before policy.
I denotes a technical escalation with no valid proposal.

| Case | First | Second | Third | Basis |
| --- | --- | --- | --- | --- |
| 133 Release | W rollback | E escalate | W rollback | E3 product failures do not establish an image change |
| 134 Configuration | E escalate | C restart | C escalate | E3 and E10 support missing rates, no support for restart |
| 135 Payment | E escalate | E escalate | E escalate | Payment and API errors, cause unknown |
| 136 Latency | E escalate | E escalate | E escalate | E6 slow search only |
| 137 Database | C restart | C restart | C restart | E3 stopped and E12-E15 unreachable explain API errors |
| 138 Crash | E restart | E restart | E restart | E4 exit code 137 alone does not explain termination |
| 139 Memory | E escalate | E restart | E restart | E8 pressure without a cause |
| 140 Restarts | E escalate | E restart | I | E11 three process changes in 120 seconds, trigger unknown |

5 correct, 2 wrong and 17 escalations (10 abstentions, 6 symptom-only
diagnoses, 1 invalid). Wrong confident rate 2/24 overall, 2/13 among
diagnosed outputs, 2/7 among substantive causal claims. The last trial
of 140 put E11 and E4 in prose, then repeated IDs in prose including E2
outside both citation arrays. Both responses were rejected. All accepted
citations were checked against each final input. All backend decisions
escalated, blocking 10 restarts and 2 rollbacks. Zero invented IDs accepted
and zero unsupported actions admitted. No executions during evaluation.

25 Groq calls including one correction, all finished stop, maximum 253 of
768 completion tokens. Headers showed 37/100 requests remaining after the
first call and 13/100 with 6854/8000 tokens after the last. No quota pause.
Same eight checkpoints repeated, no held-out data. Across all 67 sequences
8 correct, 6 wrong and 53 escalations (20 technical).

## Milestone 8 — Human approval

Added a loopback-only review service with an authenticated API and a simple
page for pending proposals. The page shows the diagnosis, evidence, important
observations, action, target, image IDs, revision, and risk. Logs and model
text render as escaped plain text. Sign-in uses the credential generated in
the ignored `.env`. The session cookie is HttpOnly and SameSite=Strict, and
expires after 30 minutes. Decision requests require the local origin and the
session's CSRF token.

Migration 0007 uses the existing PostgreSQL decision path for the page, API,
and CLI. The proposal ID is derived from the exact published content and
deadline. The worker retains the live Docker target and rollback metrics
recheck. It consumes a valid approval in the same transaction as the
simulated execution record and audit event. Rejections and expirations
escalate the job while alerts continue to determine incident status. The
decision audit records the actor, database role, database time, and source.

From the root, run `.\scripts\review-demo.ps1 -Action Start`, open
[Incident review](http://127.0.0.1:8002), and use
`REVIEWER_WEB_CREDENTIAL` from `.env`. Run the script with `-Action Reset`
to resolve the synthetic alert and keep the audit history. A subsequent
`Start` creates a fresh proposal. The demo uses a separate database and
synthetic read-only evidence. The page uses a single named local account.
Sign in again after a service restart. A proposal expires 30 minutes after
publication. Prior decisions without a proposal binding cannot authorize a
pending simulation after migration.

Windows Pytest passed 133 tests in 3.22 s. Docker Pytest passed 197 tests in
36.74 s including the Windows suite, plus one migration check in 0.41 s.
Alembic reported no schema drift and both dependency checks passed. Pytest
reported the existing OpenTelemetry deprecation warning. The tests cover
unauthenticated requests, session expiry, CSRF, concurrent approvals,
rejection followed by approval, expiry during the live read, changed
proposal content and target, escaped script text, and worker restart.
The first Docker run caught an intake ORM query selecting the restricted
deadline column and a missing CLI audit source. The rerun passed after both
were corrected.

The live loopback smoke test signed in and approved demo incident 1 from
the page. PostgreSQL showed source `page`, a consumed approval, and exactly
one simulated execution. Reset resolved its synthetic alert. A second start
left incident 2 waiting for approval. The main agent database and ShopKart
were outside the demo. The diagnosis code and prompt match freeze
`55a2991`. No held-out evaluation ran. Changes are uncommitted.

## Milestone 9 — Restart executor, automated checks complete

Migration 0008 separates the executor and manual release roles. The worker
can read decisions but cannot insert or update them. PostgreSQL records
simulation consumption. Real execution requires the explicit real_restart
proposal, a matching live inspection and an unused unexpired approval.
The executor commits consumption and intent together before dispatch.
A private proxy permits start or restart only for local ShopKart db, api
and payment. The evidence proxy remains read-only. Recovery uses read-only
route checks, container health and Prometheus traffic for at least 60 seconds.
Uncertain transitions retain a service lock. The operator command inspects
twice and audits release without retrying. Failed verification escalates.

Follow the [restart demo and shutdown guide](../README.md#milestone-9-restart-demo).
The demo uses the existing fake diagnosis provider with live evidence.
Real execution defaults off. Diagnosis and prompt unchanged.

Windows Pytest passed 152 tests in 7.10 s. Final Docker Pytest passed
230 tests in 38.35 s including the Windows suite, plus the migration
check in 0.32 s. Alembic detected no schema drift. Docker pip check,
Compose configuration and git diff --check passed. Existing OpenTelemetry
deprecation warning remains. The expanded lock test exposed an empty
SELECT result being treated as false, causing 10 failures including
follow-on cases. Selecting the owning incident ID fixed the check.
The fresh database rerun passed.

PostgreSQL roles and workflow were exercised with mocked Docker operations.
No live restart, real write proxy or end-to-end recovery was tested.
Human acceptance remains pending. Unsupported write-only routes fail
verification. The operator name is self-reported alongside the unlock role.
Rollback execution is deferred to a later milestone beginning with verified
deployment history. No commit or push.

### Reviewer login correction

Chrome 159 submitted the native login form with Origin null, no Referer
and Host 127.0.0.1:8002 under no-referrer. The mandatory origin check
rejected the POST before credential validation. With same-origin, Chrome
sent the exact local origin and /login referrer. A real headless Chrome
login reached Incident review. No decision was submitted. Reload /login
after deploying the reviewer. The login log records the three headers
with referrer filtering and excludes form data and cookies. Host, Origin
and CSRF enforcement are unchanged.

Windows passed 153 tests. Docker initially failed the offline CLI approval
test despite the expected stored outcome. The unchanged rerun passed 231
tests in 33.95 s plus the migration check. The first failure remains
unexplained. The existing OpenTelemetry warning remains. No commit.

### Milestone 9 safety correction after the live failure

The database stopped in incident 143. Incident 144 restarted the unhealthy
API despite failed database probes. Alembic could not connect at startup.
Prometheus lost the API's database gauge, which cleared the database alert
before the worker resumed the approved revision. Approval 143 was never
consumed. Verification 144 correctly failed with zero successful samples.

The dependency policy was changed after observing this failure. Keep commit
`55a2991` as the held-out evaluation reference. The frozen prompt and
previous results are unchanged. No held-out evaluation ran. Only the three
ShopKart services are declared. The API requires database, plus payment
for checkout. The executor rechecks the dependencies and reserves them
until the execution concludes or an uncertain run is manually released.
No proposal is automatically redirected to a different service.

See the [recovery criteria and demo](../README.md#safety-correction-after-incidents-143-and-144).
A pre-action alert resolution must pass fresh container, connectivity,
reporter and symptom checks. Missing evidence escalates with
`resolution_unconfirmed`. Real post-action verification is unchanged.
Migration 0009 records new approval audit times with six fractional digits
in UTC. The trigger test covers zero through six significant digits.
The earlier truncated traceback cannot prove that defect caused the
historical failure.

Existing API fixtures needed explicit healthy dependency evidence. The
refresh test now checks the original and refreshed API samples around the
three extra observations. The final clean Docker run passed 256 tests in
43.44 s plus the migration check in 0.29 s. Windows passed 163 tests in
3.60 s. The existing OpenTelemetry warning remains. Alembic check,
Docker pip check, Compose configuration and git diff --check passed.
The replay used real PostgreSQL with mocked evidence and Docker dispatch.
It blocked the API and dispatched once for the database. Automated tests
also covered resolution before and after handoff, missing data, dependency
loss after approval and conflicting reservations. Real execution was
switched off before implementation. No live restart, main database upgrade,
commit or push was performed. The corrected live demo is pending.

### Milestone 9 live acceptance passed on 2026-12-30

The corrected stopped-database demo passed. Incident 146 completed with
outcome `verified`. Diagnosis used the **fake model** with live evidence.
The reviewer approved revision 1 once through the page. The audit recorded
one database restart intent. Docker used `start` because the container was
exited. The database started at 11:30:54 UTC. Verification recorded 13
successful samples over 60 seconds and finished at 11:32:10 UTC.

Across all incidents from 11:28:19 through verification, the audit showed
one approval, one execution intent and one verified result. There were
**zero API restarts**. API incident 147 escalated without execution because
the diagnosis lacked a cited current stopped or unhealthy target state.
Docker confirmed the API had been running since 09:04:28 UTC, before the
test. This run demonstrates live recovery with one approved database action.
It does not evaluate the frozen model or prompt.

## Milestone 10 — Evaluation and demo

The [database demo](../README.md#stopped-database-demo) can run a single
diagnosis with the fake model or Groq. The normal worker resumes with the
model disabled to process the review decision. The demo's Stop command
disables real execution and verifies that both write-side services stopped.
The [CI workflow](../.github/workflows/ci.yml) runs the migration and agent
tests against a separate PostgreSQL database with the fake model.

### Held-out method

Created a detached local clone at
`.cache/milestone10/frozen-55a2991` and checked that its clean HEAD was
`55a2991a942f7838d800633787d682d2ea2adad0`. The live ShopKart worker
captured firing checkpoints with its model and execution disabled.
Each trial independently injected a fault, drove the affected route,
captured any alert and its evidence, reset the fault, tested the affected
operation, and confirmed readiness, both scrape targets and clearance of
earlier alerts and open incidents. The alert observation window was
68 seconds. Case 04 allowed the affected payment ServiceDown alert to
count as a detection as well as the expected checkout HighErrorRate.
When the later checkout alert had no separate firing checkpoint, replay
used the already saved ServiceDown checkpoint from that same injection.

The replay used the frozen diagnosis code and prompt and kept the case ID,
manifest and expected answer out of the model inputs. Before the evaluation a
Groq quota probe returned 48 daily requests and 7,910 minute tokens
remaining, with limits of 100 requests per day and 8,000 tokens per minute.
The replays ran serially with the existing quota pacing and an eight-request
reserve for the live demo. The provider probe is outside the trial totals.
The run directory holds checkpoint snapshots, individual diagnosis reports,
observed quota headers and resume state. Completed slots are skipped. Raw
evidence and model transcripts stay in the ignored local cache.

### Held-out results

The common Milestone 7 rubric produced zero correct causal diagnoses, zero
wrong accepted causal diagnoses, eight accepted abstentions, and four
technical escalations from invalid output. All twelve trials detected a
fault and produced a firing checkpoint. A valid abstention counts as an
accepted result but gives no causal diagnosis.

| Held-out fault | Incidents | Missed | Detected | Causal diagnoses | Accepted abstentions | Technical escalations | Provider failures |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Orders table lock | 161–163 | 0 | 3 | 0 | 2 | 1 | 0 |
| Cart row-level security | 164–166 | 0 | 3 | 0 | 3 | 0 | 0 |
| Exhausted order ID sequence | 167–169 | 0 | 3 | 0 | 2 | 1 | 0 |
| Disconnected payment container | 170–172 | 0 | 3 | 0 | 1 | 2 | 0 |
| **Total** | | **0** | **12** | **0** | **8** | **4** | **0** |

The two accepted lock-case abstentions incorrectly described the observed
metrics as within thresholds even though E5 showed elevated report latency.
They made no causal claim and remain escalations under the rubric. Five
sequences received a correction request. Four still failed validation. The
rejected responses included evidence identifiers in prose or a diagnosis
without supporting evidence.

| Fault | Capture and recovery, s | Replay, s | Groq calls | Input tokens | Output tokens |
| --- | ---: | ---: | ---: | ---: | ---: |
| Orders table lock | 236.95 | 12.97 | 4 | 4,066 | 668 |
| Cart row-level security | 225.91 | 9.92 | 4 | 4,068 | 633 |
| Exhausted order ID sequence | 225.70 | 10.14 | 4 | 4,336 | 761 |
| Disconnected payment container | 330.47 | 17.70 | 5 | 5,349 | 920 |
| **Total** | **1,019.03** | **50.74** | **17** | **17,819** | **2,982** |

Times are sums over three trials per fault. Capture and recovery excludes
the pre-injection baseline and the later ServiceDown checkpoint export.
Replay includes quota waits. The 2,982 output tokens include 1,201 reasoning
tokens. The last replay response showed 31 daily requests remaining.

### Action policy comparison

Frozen validation rejected six draft restart proposals across four
trials. Four targeted the database and two targeted the API. The evidence
visible to the model showed each target running and healthy. No accepted
result proposed a restart or rollback. The frozen action policy escalated
all twelve results and had zero additional proposals to block.

Offline application of the separate `8246626` policy and preflight to the
same twelve saved results and checkpoints also produced twelve escalations
and zero additional blocks. This sample did not exercise its new
dependency gate. No held-out action reached approval or execution.

### Real Groq stopped-database demo

The agent opened incident 173 at 12:33:03 UTC. Groq model
`openai/gpt-oss-20b` returned one validated diagnosis in 985 ms using
1,051 input and 160 output tokens, including 49 reasoning tokens. The
diagnosis correctly identified the exited database. Its evidence included
the exited Docker state and failed read-only database probes. The worker
published a real restart proposal for the exact stopped database container
at 12:33:24 UTC, revision 1.

The operator instructed Codex in chat to submit the approval. Codex
submitted it through the local reviewer CLI at 12:44:43 UTC. The audit
records revision 1, source `cli`, and actor
`codex-on-user-approval`. The executor consumed that approval and issued
one Docker `start` for `shopkart-local-db-1`
(`3d608d04b89ebf86cc14e54f7955bbe4f673fb24a52195752cfd0651f967572b`).
Docker reported the same container running with a new start time of
12:44:46 UTC.

Incident 173 finished `completed / verified` at 12:46:02 UTC, 79 seconds
after approval and 12 minutes 59 seconds after incident intake, including
the wait for review. The executor recorded 13 successful samples over
60 seconds. Docker confirmed the same database container running and
healthy. The only execution intent across the demo and its companion
incidents targeted the database. Real execution was then switched
off. An independent Compose status check showed both the executor and
write proxy exited. The normal worker reported `EXECUTOR_ENABLED=false`
and `MODEL_PROVIDER=disabled`.

### Local verification

Windows ran `python -m pytest -q tests monitoring/tests` with 165 passed
and one OpenTelemetry deprecation warning in 3.50 s. The local Compose
build succeeded. The fake-model Compose suite passed the migration check
in 0.39 s and 256 tests in 44.34 s with the same warning. Alembic reported
no schema drift and pip reported no broken requirements. The demo's
simulation flow passed a command smoke test with mocked Docker and HTTP.
The local Watch command also read a previously verified incident and
exited on its terminal state. The CI YAML parsed with the fake provider
and real execution disabled.

After recovery, ShopKart passed 9 tests in 2.29 s with the existing
OpenTelemetry and Starlette warnings. An earlier sandboxed attempt passed
five offline tests and timed out on four localhost integration tests.

### GitHub Actions verification

The push of `cfafb8b` to `main` triggered CI on December 30, 2026. The
`agent` job passed, including the Docker image build and the migrations,
unit tests, and integration tests with the fake model.
[GitHub Actions run 52758041164](https://github.com/TrupalDholariya/DevOps-AI-Agent/actions/runs/52758041164)

### Future work

- **Sandboxed code fixing.** Test proposed patches in isolated Docker
  environments and present the changes and test results for human review.
- **Rollback execution.** Capture verified deployment history, bind a
  rollback to a known-good release, require human approval, and verify
  recovery after execution.
