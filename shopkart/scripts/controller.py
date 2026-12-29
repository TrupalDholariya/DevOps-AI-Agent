"""Local ShopKart fault controller. Run via fault.ps1."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import time

import httpx

ROOT = Path(__file__).resolve().parents[1]
FAULTS = json.loads((ROOT / "faults/registry.json").read_text())
STATE = ROOT / ".fault.tmp"
client = httpx.Client(base_url="http://127.0.0.1:8001", timeout=45, trust_env=False)


def docker(*args: str, settings: dict | None = None) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("SK_", "COMPOSE_"))}
    env.update(settings or {})
    return subprocess.check_output(["docker", *args], cwd=ROOT, env=env, text=True).strip()


def compose(*args: str, settings: dict | None = None) -> str:
    return docker("compose", "-p", "shopkart-local", "-f", "compose.yaml", *args, settings=settings)


def up(settings: dict | None = None) -> None:
    compose("up", "-d", "--wait", "--wait-timeout", "60", settings=settings)


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def probe(name: str, key: str, failed: bool) -> None:
    spec = FAULTS[name]
    path = spec["path"].format(cart_id=key)
    expected = spec["status"] if failed else 200
    start = time.monotonic()
    try:
        response = client.post(path, json={"cart_id": key}) if path == "/checkout" else client.get(path)
        code = response.status_code
    except httpx.TransportError:
        code = 0
    elapsed = time.monotonic() - start
    print(f"{name} {path} {code or 'unreachable'} {elapsed:.2f}s", flush=True)
    require(code == expected, f"Expected {expected}, received {code}")
    if name == "latency":
        require(elapsed >= 4.9 if failed else elapsed < 3, "Unexpected search duration")
    if not code:
        for _ in range(30):
            state = docker("inspect", "-f", "{{.State.Status}} {{.State.OOMKilled}}",
                           compose("ps", "-aq", "api"))
            if state.startswith("exited"):
                break
            time.sleep(.25)
        print(state)
        require(state == ("exited true" if name == "memory" else "exited false"), state)
    if name == "database":
        require(client.get("/health/live").status_code == 200, "API down")
        require(client.get("/health/ready").status_code == expected, "Readiness mismatch")
    if name == "payment" and failed:
        require(bool(client.get(f"/cart/{key}").json()["items"]), "Cart lost")
    if name == "bad-release":
        require(client.get("/version").json()["version"] == ("v2" if failed else "v1"), "Wrong release")


def active() -> dict:
    return json.loads(STATE.read_text()) if STATE.exists() else {}


def reset(name: str) -> None:
    current = active()
    require(name == "all" or name == current.get("name"), "Use reset all or specify active fault")
    up()
    require(client.get("/version").json()["version"] == "v1", "Rollback failed")
    if current:
        probe(current["name"], current["key"], False)
    STATE.write_text("{}")


def inject(name: str) -> None:
    require(not active(), "Reset active fault first")
    client.get("/health/ready").raise_for_status()
    spec = FAULTS[name]
    key = ""
    if name in ("database", "payment"):
        key = client.post("/cart/items", json={"product_id": 1}).raise_for_status().json()["cart_id"]
    STATE.write_text(json.dumps({"name": name, "key": key}))
    if spec.get("stop") == "api":
        compose("kill", "api")
    elif spec.get("stop") == "db":
        compose("stop", "db")
    else:
        up(spec["env"])
    probe(name, key, True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["list", "status", "inject", "reset", "verify", "cycle"])
    parser.add_argument("fault", nargs="?", default="all")
    args = parser.parse_args()
    name = args.fault or "all"
    if args.action == "list":
        print(*FAULTS, sep="\n")
        return
    endpoint = docker("context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
    require(endpoint in ("npipe:////./pipe/dockerDesktopLinuxEngine", "npipe:////./pipe/docker_engine")
            and not os.getenv("DOCKER_HOST"), "Use local Docker Desktop")
    if args.action == "status":
        print(active(), compose("ps", "-a"))
    elif args.action == "reset":
        reset(name)
    elif args.action == "cycle" and name == "all":
        require(not active(), "Reset active fault first")
        for fault in FAULTS:
            try:
                inject(fault)
            finally:
                reset("all")
    elif name not in FAULTS:
        parser.error("Specify a registered fault")
    elif args.action == "inject":
        inject(name)
    elif args.action == "verify":
        require(active().get("name") == name, "Fault inactive")
        probe(name, active()["key"], True)
    else:
        parser.error("Use cycle all")


if __name__ == "__main__":
    main()
