# DevOps AI Agent

Milestone 1 provides a local FastAPI health endpoint. The agent lives in
`agent/`. The separate ShopKart demo is reserved under `shopkart/`.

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
