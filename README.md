# DevOps AI Agent

The agent watches a local [ShopKart](shopkart/README.md) demo, gathers evidence
when an alert fires, and asks a human to approve eligible repairs. It checks
whether the service recovers after an approved restart.

## Architecture

```mermaid
flowchart LR
    Shop["ShopKart API and payment"] --> ShopDB[("ShopKart PostgreSQL")]
    Shop --> Prom["Prometheus"]
    Prom --> AM["Alertmanager"]
    AM --> Intake["FastAPI webhook"]
    Intake --> AgentDB[("Agent PostgreSQL<br/>incidents, jobs, checkpoints, audit")]
    AgentDB <--> Worker["LangGraph worker"]
    Worker --> MCP["Read-only MCP readers"]
    MCP --> Prom
    MCP --> ShopDB
    MCP --> ReadProxy["Read-only Docker proxy"]
    ReadProxy --> Docker["Local Docker Engine"]
    Worker --> Model["Diagnosis model"]
    Operator["Human reviewer"] --> Review["Local approval page"]
    Review --> AgentDB
    AgentDB --> Executor["Approved restart executor"]
    Executor --> WriteProxy["Restricted Docker write proxy"]
    WriteProxy --> Docker
    Executor --> Verify["Sustained recovery checks"]
    Verify --> Shop
    Verify --> Prom
    Verify --> AgentDB
```

The webhook validates and stores the alert and job before replying. The
worker reads the job and gathers evidence through MCP, the protocol it uses
for read-only diagnostic tools. The executor has a separate database role
and consumes a matching, unexpired approval before issuing a Docker action.

## Stopped-database demo

Use the [Milestone 9 setup](#milestone-9-restart-demo) to prepare the local
ShopKart, monitoring, and agent stacks. Start from healthy ShopKart with no
active alerts or pending agent jobs. The default uses the fake model and
simulates the action after approval.

```powershell
.\scripts\database-demo.ps1 -Action Start
.\scripts\database-demo.ps1 -Action Watch -Incident 123
.\scripts\database-demo.ps1 -Action Stop
```

Open the [local reviewer](http://127.0.0.1:8002) after Start prints the
incident number and target container ID. Review the diagnosis and confirm
the incident, revision, database target, and expected action before you
approve. Replace 123 with the printed incident number. Watch sends
read-only traffic while the decision and recovery
checks run. Stop disables real execution and verifies that the executor
and write proxy have stopped. A simulation leaves the database stopped.
After checking the incident outcome, restore the synthetic fault with
`docker compose -f shopkart/compose.yaml start db`.

For a real Groq and Docker run, verify available Groq quota, configure
`GROQ_API_KEY` in the ignored `.env`, and use
`.\scripts\database-demo.ps1 -Action Start -Provider groq -RealExecution`.
This sends bounded diagnostics from the local incident to Groq. The Groq
key goes to the one-shot diagnosis worker. The main worker resumes with the
model disabled and can process the review decision for that same incident.

## Held-out evaluation

The frozen diagnosis at `55a2991` was evaluated on four ShopKart faults
injected three times each. Prometheus detected all 12 trials.
Groq produced zero correct causal diagnoses, zero wrong accepted causal
diagnoses, eight abstentions, and four technical escalations from invalid
output. There were zero provider failures.

Validation rejected six unsupported draft restarts. The frozen policy
and the newer `8246626` policy both escalated all 12 results. Neither
received an accepted restart or rollback proposal in this sample, so the
run did not exercise the newer dependency gate. Per-fault counts, timings,
and token use are in the [held-out report](docs/progress.md#held-out-results).

## Known limits

- The Windows demo uses local Docker Desktop. Real execution supports
  starting or restarting declared ShopKart services. Rollback execution
  needs verified deployment history. Code and configuration changes are
  outside this version.
- Alert rules can miss faults. An accepted diagnosis can still be wrong
  when the evidence supports a symptom but leaves the cause unclear.
- Recovery requires sustained checks for 60 seconds. Unsupported or
  inconclusive checks escalate to an engineer. The agent makes one fix
  attempt per incident.
- The reviewer uses a single local account. The Docker proxies are trusted
  processes and enforce separate read and write allowlists.
- GitHub Actions uses the fake model and a test PostgreSQL database.
  Migrations, agent unit tests, and integration tests passed on December
  30, 2026. [GitHub Actions run for `cfafb8b`](https://github.com/TrupalDholariya/DevOps-AI-Agent/actions/runs/52758041164)

## Future work

- **Sandboxed code fixing.** Propose and test code patches in an isolated
  Docker environment, then present the patch and test results for human
  review.
- **Rollback execution.** Record verified deployment history and use it to
  select a known-good release. Require human approval before executing
  the rollback and verify recovery afterward.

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
```

Use the [isolated approval demo](#milestone-8-human-approval) to exercise the
current workflow with a synthetic alert and a supported restart proposal.

For CLI review, use the incident ID from worker logs. Read the current revision
and proposal ID from status, then choose approve or reject once.

```powershell
docker compose logs --tail 20 worker
$incident = 123  # replace with your waiting incident
$review = docker compose run --rm review status $incident | ConvertFrom-Json
$review
docker compose run --rm review approve $incident --revision $review.revision --proposal-id $review.proposal_id
# Alternative decision for an undecided proposal
# docker compose run --rm review reject $incident --revision $review.revision --proposal-id $review.proposal_id
```

The local test CLI records an immutable decision, even while the worker is
offline. Migration 0004 allows review as soon as the worker publishes a
proposal, including the interval before the interrupt finishes saving.
Decisions require the current incident ID, revision, and proposal ID. The CLI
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

Diagnosis, proposed restart, execution and verification remain simulated.
The reviewer uses a shared local test role. No model calls or tracing are enabled.

## Milestone 8 human approval

### Try the page

From the repository root in PowerShell, with Docker Desktop running:

```powershell
.\scripts\review-demo.ps1 -Action Start
```

Open [Incident review](http://127.0.0.1:8002). Use the value of
`REVIEWER_WEB_CREDENTIAL` from the ignored `.env` to sign in. Setup generates
it if missing. The demo uses a separate Compose project and PostgreSQL
database, a synthetic alert, and synthetic read-only observations. The normal
worker publishes the proposal, waits for a reviewer, and records only a
simulated action. Approving or rejecting removes the pending item from the page.
The proposal expires 30 minutes after publication. The browser session
expires 30 minutes after login.

```powershell
.\scripts\review-demo.ps1 -Action Reset
.\scripts\review-demo.ps1 -Action Start
```

Reset resolves the synthetic alert and keeps the decision and execution
history. Start creates a new incident after a reset. The demo uses port 8002,
the same port as the main reviewer service.

### Run with the main agent

Use PowerShell from the root. Stop older worker and intake processes before
applying the migration. Start the usual MCP readers and configured model when
you need actionable proposals from the main agent.

```powershell
.\scripts\setup.ps1
docker compose stop intake worker
docker compose --profile review up -d --build --wait intake worker reviewer
```

The review service is published on loopback only. It uses the reviewer
database role and a single local web account. Set `REVIEWER_ACTOR` in
`.env` to name that account in the audit trail. The CLI records the local
account name or the value supplied with `--actor`. The browser must sign in
again after the review service restarts.

For API clients, send a form-encoded `credential` in the body of
`POST /login`, then retain the session cookie. Fetch proposals and the session
CSRF token using `GET /api/proposals`. Send JSON containing `incident_id`,
`revision`, `proposal_id`, `decision` (`approve` or `reject`), and `csrf`
to `POST /api/decisions`. Send `Origin: http://127.0.0.1:8002` with each
POST. A recorded decision returns 201. A changed, expired, or already
decided proposal returns 409.

The worker escalates rejections and expirations. The incident's status is
driven by alerts. Approval applies to the exact displayed proposal, expires
at the proposal deadline, and is consumed in the same transaction as the
simulated execution record. The worker checks live target evidence again
before consuming it. A decision saved before the migration without a
proposal binding cannot authorize a pending simulation.

## Milestone 6 — Read-only incident evidence

Start the local ShopKart demo, agent intake and monitoring with the intake
override as described above. Run these commands from the repository root.

```powershell
.\scripts\evidence.ps1
docker compose --profile evidence up -d --build
docker compose -f monitoring/compose.yaml -f monitoring/intake.yaml up -d
.\.venv\Scripts\python.exe monitoring/scripts/verify_evidence.py
```

The first command generates a local password in the ignored root .env and
provisions a separate ShopKart reader on an existing or fresh database.
It enables collection when Compose recreates the worker. Use the evidence
profile to start the readers with it. The last command deliberately disrupts
the local demo, waits for real firing checkpoints and restores each fault.
Pass individual cases such as `latency memory` for a shorter run.
After upgrading ShopKart, rebuild its images with `.\shopkart\scripts\build.ps1`
and run `docker compose -f shopkart/compose.yaml up -d --wait` before testing.
Keep the traffic generator in this script as the only test driver.

### Evidence safety checks

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_evidence.py -v
docker compose --profile test run --rm tests
Get-Content monitoring/scripts/check_reader.py -Raw | docker compose --profile evidence exec -T db-reader python -
```

The proxy test fails if a restart or delete reaches its Docker transport.
The isolated workflow test injects five random values into simulated tool
replies and exceptions, then reads PostgreSQL checkpoints and audit events.
The reader probe uses zero-row statements and forced rollback. It checks
both the default read-only transaction and the underlying role permissions.
The live cycle also scans recent logs, container settings and Prometheus
series for known fault markers before testing and during every incident.

The worker uses the MCP Python SDK over internal Streamable HTTP. Each
server exposes one read-only tool with fixed choices. Docker status, image
and recent logs pass through a restricted proxy. Only that proxy mounts
the engine socket. PostgreSQL returns availability and aggregate statistics.
Prometheus returns route error ratios and p95 seconds over 30 seconds,
memory usage as a fraction of the limit, and start-time changes over two
minutes. Targets are api and payment. Missing samples and NaN indicate
unavailable measurements. Database incidents also collect API evidence.

Leave EVIDENCE_REPO and EVIDENCE_TOKEN unset until a repository is supplied.
The GitHub server accepts one configured owner/repository and optionally a
token scoped to read its contents. It reads up to ten commits and the newest
commit's diff. Treat messages, patches, logs and labels as untrusted data.

Evidence lives in the incident's LangGraph PostgreSQL checkpoints. Audit
events record call starts, results, revision, timing and sizes. Failed
sources do not block other sources. No new schema migration is needed.
The collection deadline is 30 seconds with a 16 KiB data limit per call
and a 64 KiB budget per collection including reserved metadata space.
Pattern-based redaction cannot guarantee removal of arbitrary secrets.
Use only the local demo. The proxy is trusted because its process can
access the Docker socket. Do not publish these internal services.

## Milestone 7 diagnosis

The normal Compose worker defaults to disabled diagnosis and escalates active
incidents. MODEL_PROVIDER=fake exercises offline workflow plumbing. It still
requires supporting observations for every simulated proposal. Older demos
that assume every alert pauses for approval can now escalate. Rebuild and
upgrade with docker compose --profile evidence up -d --build before using
the updated worker. Migration 0005 binds the reviewer display and execution
check to the same simulated action. Migration 0006 adds a restricted
diagnosis_review field. Previously published actions without a validated
review cannot execute. The reviewer status command shows the original
recommendation, validated action, service, important_ids, observations and
any reason for escalation. All actions remain simulated.

The worker compares retained log timestamps with the earliest alert start
in UTC. Unknown times stay unknown. Metric comparisons describe samples
only. Prometheus duration and traffic requirements still govern alerting.
Restart requires the latest cited Docker state to be exited, dead or
running and unhealthy, sampled within 120 seconds. A suspected hang alone
is insufficient. Rollback requires two verified running image identities
and matching before/after error windows within the last 30 minutes. Only
samples from the current revision count. A single observed image cannot
support rollback.

Before every simulation the worker makes a fresh read-only MCP request for
the target's Docker status, container ID, image ID and process timestamps.
Rollback also refreshes the route error rates. These are backend checks
independent of model tools. No job lock is held during the calls. The worker
checks ownership, revision, resolution and the exact approval again under
lock. An unchanged failure can proceed after a delayed approval. A changed
container, process, image, state or failing route set invalidates the old
approval. A new eligible proposal requires a new revision and decision.
An unavailable live check escalates without execution. The checks are
point-in-time observations and execution is still simulated.

### Rollback evidence gap

Ordinary alert collection begins after deployment. It sees the current
image and error window. Repeating those reads cannot reconstruct the
previous running image. The standard bad-release demonstration therefore
escalates even when the new version is causing errors.

The smallest proposed change is a deployment hook that saves one bounded
record per service in an existing agent PostgreSQL checkpoint, separate
from incident threads. Before replacing the container, read the baseline
route error rates and then the running image ID, start time and observation
time via MCP. Immediately after deployment, capture the new running image
ID and start time. At investigation, verify that the current container
still matches, and compare a complete later 30-second error window for
the same routes. Keep the original timestamps and attach verified evidence
to the new revision. Reject stale, missing or conflicting records. This
hook is a proposal only. No new deployment table was added.

Run from the project root in PowerShell.

~~~powershell
.\.venv\Scripts\python.exe -m pytest -q
docker compose build migrate
docker compose --profile test run --rm tests
docker compose --profile test stop test-db
~~~

### Repeatable diagnosis evaluation

Keep the original single-run baseline in `.cache/diagnosis` unchanged.
With the existing database and worker running, preview the normalized
inputs first. The default suite only uses firing checkpoints 133 through
140. Each gets three independent request sequences on identical evidence.
No fresh service queries, approvals or executions occur during replay.

For live evaluation only, set GROQ_API_KEY and optionally MODEL_NAME in
the ignored root .env. The default is openai/gpt-oss-20b. The worker does
not receive the key. Review the preview for sensitive data before sending.

~~~powershell
.\.venv\Scripts\python.exe scripts/evaluate_suite.py
.\.venv\Scripts\python.exe scripts/evaluate_suite.py --live
~~~

Run the same command to resume. Completed results under
`.cache/evaluation/<code-commit>/<suite>/<incident>-<repetition>.json`
are skipped after checking the prompt, options and checkpoint fingerprints.
Each stores the exact outbound messages, validated response, observations,
action decision and usage. Keep these local. Run one process at a time.
Both suites share quota state. Requests are spaced by at least 6.5 seconds
after the previous response and respect token/reset and retry headers.
The default reserve is two requests. A paused provider request is
eligible for retry. A truncated response is a completed technical escalation
and must be reported separately. Never count it as an honest abstention.

Only after freezing the code and prompt, a separate tester can add private
checkpoint references to `evaluation/held_out/`. Opt in explicitly with
`--suite held_out`. The default suite never opens that directory.
Live runs require clean tracked code and record the most recent commit
affecting the runtime or runner. Use that same revision for held-out runs.

Compare each asserted cause and its citations with the local fault
controller after inference. Record correct, wrong or escalated. An
unsupported assertion is wrong even when it recommends escalation.
Evidence IDs are one-based positions in the saved revision. Only the
bounded Docker, Prometheus and database observations are exposed.
Historical evaluation only reads the immutable snapshot. No live query,
GitHub patch, alert label or controller metadata is sent. In active worker
investigations with MCP enabled, the model can also request a fresh sample
with `{"refresh":["E3"]}`. The worker resolves each visible ID to its original
approved read-only query, audits the call and appends a new evidence ID.
Snapshot reads and refreshes share a four-call cap per diagnosis.

## Milestone 9 restart demo

Local ShopKart only. The default is simulation. The commands below opt in to
real Docker writes in this PowerShell session. Use the existing local images
and ShopKart environment from Milestone 2. The existing fake provider chooses
a proposal from live evidence for this demo. No external model key is needed.
The approval, Docker operation and recovery checks are real. Only approve
the intended stopped database. Other incidents may also appear.

### Safety correction after incidents 143 and 144

The held-out diagnosis reference remains `55a2991`. This later policy change
requires fresh running, healthy dependencies before an API restart. ShopKart
API requires database, plus payment for checkout. Payment and database
have no further dependencies. Database availability also requires a
successful read-only connection to the expected database. Missing,
contradictory or stale dependency evidence blocks the proposal. The executor
checks independently and reserves the target and required services together.
The API startup dependency is also checked at the write proxy. No automatic
retargeting or reuse of an approval is allowed.

A resolved Alertmanager notification records alert status only. Before any
execution, the worker closes a job as self_resolved only when all its alerts
are resolved and a new read-only check succeeds for the same revision.
The service and required dependencies must be running and healthy. The
reporter's Prometheus up sample must be 1 and at most six seconds old.
A database incident also needs a successful read-only connection and an
API shopkart_db_up sample of 1 no older than six seconds. Error or latency
alerts need at least four requests for that route in 30 seconds, with error
rate at most 10% or p95 latency at most two seconds respectively. Memory
must be at most 80% for a memory alert. A restart alert needs fewer than
three process changes in two minutes. ServiceDown needs the healthy
container and reporting checks. Unknown symptoms, unavailable evidence
or a check exceeding 20 seconds escalate as resolution_unconfirmed.
These checks never replace the sustained post-action verification window.

### Prepare

From the repository root, stop the synthetic reviewer if it owns port 8002.
Use the same terminal for setup and shutdown.

```powershell
docker compose -p devops-agent-review-demo -f compose.yaml -f compose.review-demo.yaml --profile approval-demo stop reviewer
.\scripts\setup.ps1
docker compose stop worker intake
docker compose -f shopkart/compose.yaml up -d --wait
.\scripts\evidence.ps1
$env:MODEL_PROVIDER = 'fake'
$env:EXECUTOR_ENABLED = 'true'
docker compose --profile execution --profile evidence --profile review up -d --build --wait
docker compose -f monitoring/compose.yaml -f monitoring/intake.yaml up -d
docker compose --profile evidence --profile execution ps
```

Check that the executor, both proxies, worker and reviewer are running.
If the database already contains a pending real approval or intent from a
previous session, inspect it before enabling execution. Enabling resumes
eligible work. Simulation decisions can never authorize real actions.

### Generate read-only traffic

In another PowerShell window run the following until verification finishes.
A 503 is expected while the database is stopped. The loop creates no orders.

```powershell
while ($true) {
    try { Invoke-RestMethod http://127.0.0.1:8001/products -TimeoutSec 3 | Out-Null }
    catch { Write-Host 'Products unavailable' }
    Start-Sleep -Seconds 1
}
```

In the first terminal wait for a healthy baseline, then stop only ShopKart's database.

```powershell
docker compose -f shopkart/compose.yaml stop db
```

ShopKart readiness updates the database gauge. Allow time for the alert
and evidence collection. Open [Incident review](http://127.0.0.1:8002),
sign in with REVIEWER_WEB_CREDENTIAL from .env and refresh. Record the
incident number. Verify **Service = database**, **Target = database**,
**Proposed action = Real restart** and **DatabaseConnectionFailure** in
the alert details. Match the container ID against
`docker inspect --format '{{.Id}}' shopkart-local-db-1`. Approve only that
proposal once. If an API restart is offered during the database outage,
leave it unapproved and investigate. A stopped database uses Docker start, preserving its volume.

```powershell
$incident = [int](Read-Host 'Database incident number')
docker compose run --rm review status $incident
docker compose exec -T agent-db psql -U postgres -d agent -c "SELECT event_type,details FROM audit_events WHERE incident_id=$incident ORDER BY id"
docker compose -f shopkart/compose.yaml ps
```

Repeat the status and audit reads until terminal. Expect one approval_decided,
one execution_intent, execution_verifying and execution_verified. The job
should show completed and verified. Alert resolution can change the current
revision, so use audit history to confirm the original decision. Stop the
traffic loop with Ctrl+C afterwards. An escalated job is not a pass.

### Turn execution off

```powershell
$env:EXECUTOR_ENABLED = 'false'
docker compose --profile evidence --profile execution stop write-proxy executor
Remove-Item Env:MODEL_PROVIDER
docker compose --profile evidence up -d --no-deps --force-recreate worker
docker compose --profile evidence --profile execution ps -a executor write-proxy
```

Keep EXECUTOR_ENABLED false or absent in .env. Stopping midway does not
cancel Docker work already accepted. If the database is still stopped,
inspect the audit history and Docker state before manual recovery.

### Release an unclear execution

With agent-db and the read-only socket-proxy running, first establish that
no Docker request remains in flight. Use the incident number from above.

```powershell
docker compose run --rm unlock $incident --actor $env:USERNAME
```

Use an actor name containing letters, digits, dots, underscores, @ or hyphens
without spaces. The local operator supplies this name. The command prints the
inspection, requires typing RELEASE followed by a space and the incident
number, then checks again. It records the actor, authenticated database role
and observed state. It cannot reach the write proxy. The job stays escalated.
The previous approval cannot be reused.

### Limits

Only the local api, payment and db containers can be started or restarted.
Docker socket proxies are trusted processes. The write proxy independently
checks Compose identity and current state. Docker cannot atomically commit
a start together with PostgreSQL. A changed start time on the same running
container and image is evidence of a transition, not proof of who caused it.
An ambiguous result locks that service until human release.

Verification requires sustained health, safe GETs, fresh Prometheus scrapes
and successful traffic over a 60-second window. Startup allowance is 30
seconds. Unsupported routes, including checkout and payment POSTs, cannot
be directly tested safely and cause escalation. No retry follows a failed fix.
A later rollback milestone must begin with verified deployment history.
