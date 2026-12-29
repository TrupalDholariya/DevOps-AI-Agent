# ShopKart monitoring

Use Windows PowerShell from the repository root with Docker Desktop in Linux
container mode. Follow [ShopKart setup](../shopkart/README.md) first. For an
existing Milestone 2 setup, refresh the lock file installation and both releases.

```powershell
.\shopkart\.venv\Scripts\python -m pip install -r shopkart/requirements.lock
.\shopkart\scripts\build.ps1
docker compose -f shopkart/compose.yaml up -d --wait
docker compose -f monitoring/compose.yaml up -d
docker compose -f monitoring/compose.yaml logs -f receiver
```

The receiver reuses the Python environment in the payment image with a
different entry point. It logs JSON objects on an internal network and
returns 204. Only Prometheus joins both networks. No Docker socket is
mounted. Stop monitoring with `docker compose -f monitoring/compose.yaml stop`.
Stop the demo separately. The external ShopKart network must exist at startup.

- [Metrics](http://127.0.0.1:8001/metrics)
- [Targets](http://127.0.0.1:9090/targets) and [alerts](http://127.0.0.1:9090/alerts)
- [Alertmanager](http://127.0.0.1:9093)

## Verify

Wait for both targets to be up and alerts clear. In another terminal run

```powershell
.\monitoring\scripts\verify.ps1
```

This takes several minutes. It creates fake carts and orders in the local
database, takes services offline and triggers a real memory-limit kill inside
the API container. Use one fault at a time. To run a subset, pass names
such as ` .\monitoring\scripts\verify.ps1 payment latency`. After interruption,
run `.\shopkart\scripts\fault.ps1 reset all` and wait for alerts to clear.

The verifier runs traffic automatically, checks actual receiver logs after
each scenario starts, matches firing and resolution by fingerprint and start
time, and checks Prometheus for healthy targets and no remaining alerts.
It refreshes [fixture pairs](tests/fixtures/alertmanager) with normalized
Docker names. The memory alert can resolve when the process dies before
reset. ServiceDown then tracks the outage until the API returns.

For a manual demo run `.\shopkart\.venv\Scripts\python shopkart/scripts/traffic.py`
and use [fault commands](../shopkart/README.md) in another terminal. Stop
traffic with Ctrl+C. One isolated failed request is insufficient for rate alerts.

## Rules

Prometheus scrapes and evaluates every two seconds with six hours of retention.

| Alert | Condition | Hold |
| --- | --- | --- |
| ServiceDown | API or payment metrics scrape fails | 15 s |
| DatabaseConnectionFailure | Latest API readiness database query failed | 15 s |
| HighMemoryUsage | Linux cgroup v2 memory.current exceeds 80% of memory.max | 15 s |
| RepeatedRestarts | Three observed process start changes in one container over two minutes | Immediate |
| HighErrorRate | Over 10% HTTP 5xx by service and route | 30 s |
| HighLatency | Estimated 95th percentile above two seconds by service and route | 30 s |

Both traffic rules require an estimated four requests in the last 30 seconds.
Health and metrics are excluded. HTTP paths use route templates. Docker
health checks refresh the database gauge independently of scrapes. Missing
limits or a database check that has never run give an unknown value.
A replacement container gets a new identity. Restarts between scrapes may
be missed. The restart test waits for the two-minute window to expire.
Monitoring covers API and payment processes and API database connectivity.
It does not measure PostgreSQL memory or monitor the monitoring stack itself.

## Checks

```powershell
docker compose -f monitoring/compose.yaml exec -T prometheus promtool check config /etc/prometheus/prometheus.yml
docker compose -f monitoring/compose.yaml exec -T prometheus promtool test rules /etc/prometheus/alerts.test.yml
docker compose -f monitoring/compose.yaml exec -T alertmanager amtool check-config /etc/alertmanager/alertmanager.yml
.\shopkart\.venv\Scripts\python -m pytest monitoring/tests -q
```

## Agent integration

The optional intake.yaml overlay keeps the diagnostic receiver and adds
authenticated delivery to the agent. See the [root setup](../README.md#milestone-4-alert-intake).
The payment fault raises HighErrorRate on both payment:8000 /pay and
api:8000 /checkout. The overlay sends all firing and resolved notifications
to both destinations. Either alert alone opens a payment incident. When
both fire, intake keeps both alert records on one incident with one job.
Restart Alertmanager after changing the mounted configuration.
The original receiver still logs the full demo payload for fixture capture.
Use only synthetic data.
