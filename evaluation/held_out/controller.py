"""Host-only controller for the existing ShopKart Docker Desktop test stack."""

import argparse
from contextlib import contextmanager
import json
import msvcrt
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Iterator
from uuid import uuid4


HERE = Path(__file__).resolve().parent
SHOPKART = HERE.parents[1] / "shopkart"
LOCAL = HERE / ".local"
STATE = LOCAL / "state.json"
PROJECT = "shopkart-local"
NETWORK = "shopkart-local_default"
PIPES = {"npipe:////./pipe/dockerDesktopLinuxEngine", "npipe:////./pipe/docker_engine"}
SESSION_FILE = "/tmp/.session-control"
GATE = 726581042
LOCK_ROUNDS = 24
LOCK_SECONDS = 110


class ControlError(RuntimeError):
    pass


def command(*args: str, input_text: str | None = None) -> str:
    result = subprocess.run(
        args, input=input_text, capture_output=True, text=True, timeout=30, cwd=SHOPKART,
    )
    if result.returncode:
        raise ControlError(result.stderr.strip() or "Local Docker command failed.")
    return result.stdout.strip()


class ShopKart:
    def __init__(self) -> None:
        if os.environ.get("DOCKER_HOST"):
            raise ControlError("Use the local Docker Desktop context without DOCKER_HOST.")
        self.context = command("docker", "context", "show")
        endpoint = command("docker", "context", "inspect", self.context,
                           "--format", "{{.Endpoints.docker.Host}}")
        if endpoint not in PIPES or self.docker("info", "--format", "{{.OSType}}") != "linux":
            raise ControlError("Use local Docker Desktop with Linux containers.")

    def docker(self, *args: str, input_text: str | None = None) -> str:
        return command("docker", "--context", self.context, *args, input_text=input_text)

    def service(self, service: str) -> str:
        template = ('{{.Id}} {{index .Config.Labels "com.docker.compose.project"}} '
                    '{{index .Config.Labels "com.docker.compose.service"}} {{.State.Running}}')
        container, project, actual, running = self.docker(
            "container", "inspect", "--format", template, f"{PROJECT}-{service}-1",
        ).split()
        if (project, actual, running) != (PROJECT, service, "true"):
            raise ControlError("Expected a running ShopKart test service.")
        return container

    def sql(self, statement: str) -> str:
        return self.docker(
            "exec", "-u", "postgres", "-e", "PGAPPNAME=maintenance", "-e",
            "PGOPTIONS=-c statement_timeout=12000", self.service("db"),
            "psql", "-XqAt", "-v", "ON_ERROR_STOP=1", "-d", "shop", "-c", statement,
        )

    def marker(self, value: str) -> None:
        self.docker("exec", "-i", "-u", "postgres", self.service("db"),
                    "sh", "-c", f'umask 077; cat > "{SESSION_FILE}"', input_text=value)

    def start_session(self, session: str) -> None:
        statement = f"""
DO $body$
BEGIN
    PERFORM pg_advisory_xact_lock({GATE});
    IF clock_timestamp() < current_setting('maintenance.deadline')::timestamptz
        AND pg_read_file('{SESSION_FILE}', 0, 128, true) = current_setting('application_name') THEN
        LOCK TABLE public.orders IN ACCESS EXCLUSIVE MODE;
        PERFORM pg_sleep(4);
    END IF;
END;
$body$;
"""
        start = ("SELECT set_config('maintenance.deadline', "
                 f"(clock_timestamp() + interval '{LOCK_SECONDS} seconds')::text, false);")
        commands = ["-c", start] + ["-c", statement, "-c", "SELECT pg_sleep(0.4)"] * LOCK_ROUNDS
        self.docker(
            "exec", "-d", "-u", "postgres", "-e", f"PGAPPNAME={session}", "-e",
            "PGOPTIONS=-c statement_timeout=6000 -c lock_timeout=1000", self.service("db"),
            "psql", "-Xq", "-v", "ON_ERROR_STOP=1", "-d", "shop", *commands,
        )
        for _ in range(20):
            active = self.sql(f"""
                SELECT EXISTS (SELECT 1 FROM pg_locks AS l JOIN pg_stat_activity AS a USING (pid)
                    WHERE a.application_name = '{session}' AND l.relation = 'public.orders'::regclass
                    AND l.mode = 'AccessExclusiveLock' AND l.granted);
            """)
            if active == "t":
                return
            time.sleep(0.15)
        raise ControlError("The database session did not acquire the expected lock. Run reset.")

    def stop_session(self, session: str) -> None:
        if not re.fullmatch(r"maintenance-[0-9a-f]{32}", session):
            raise ControlError("The saved session identifier is invalid.")
        self.marker("")
        self.sql(f"SELECT pg_terminate_backend(pid, 5000) FROM pg_stat_activity "
                 f"WHERE application_name = '{session}' AND datname = current_database();")
        # A delayed exec may connect after termination. The gate and empty marker
        # ensure it cannot take the table lock, including after a partial launch.
        self.sql(f"SELECT pg_advisory_xact_lock({GATE});")

    def network(self) -> str:
        template = ('{{.Id}} {{index .Labels "com.docker.compose.project"}} '
                    '{{index .Labels "com.docker.compose.network"}} {{.Driver}}')
        network, project, alias, driver = self.docker(
            "network", "inspect", "--format", template, NETWORK,
        ).split()
        if (project, alias, driver) != (PROJECT, "default", "bridge"):
            raise ControlError("Expected the local ShopKart Compose bridge.")
        return network

    def endpoint(self, container: str) -> dict | None:
        return json.loads(self.docker(
            "container", "inspect", "--format", '{{json (index .NetworkSettings.Networks "'
            + NETWORK + '")}}', container,
        ))


@contextmanager
def exclusive() -> Iterator[None]:
    LOCAL.mkdir(exist_ok=True)
    with (LOCAL / "controller.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise ControlError("Another controller operation is in progress.") from exc
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def save(state: dict) -> None:
    temporary = STATE.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(state, stream)
        stream.flush()
        os.fsync(stream.fileno())
    # Windows sync and indexing services can briefly hold the destination open.
    for attempt in range(20):
        try:
            temporary.replace(STATE)
            return
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(0.15)


def capture(shop: ShopKart, case: str) -> dict:
    if case == "01":
        return {"session": f"maintenance-{uuid4().hex}"}
    if case == "02":
        flags = shop.sql("""
            SELECT relrowsecurity, relforcerowsecurity FROM pg_class
            WHERE oid = 'public.cart_items'::regclass
              AND pg_get_userbyid(relowner) = 'shop'
              AND NOT EXISTS (SELECT 1 FROM pg_policy WHERE polrelid = pg_class.oid)
              AND EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'shop'
                          AND NOT rolsuper AND NOT rolbypassrls);
        """)
        if flags != "f|f":
            raise ControlError("Expected the baseline cart_items access settings.")
        return {"row_security": False, "force_row_security": False}
    if case == "03":
        settings = shop.sql("""
            SELECT s.seqmin, s.seqmax, q.last_value, q.is_called FROM pg_sequence AS s
            CROSS JOIN public.orders_id_seq AS q
            WHERE s.seqrelid = 'public.orders_id_seq'::regclass
              AND s.seqincrement = 1 AND s.seqcache = 1 AND NOT s.seqcycle;
        """).split("|")
        if len(settings) != 4 or settings[3] != "t":
            raise ControlError("Initialize the order sequence with two successful local checkouts.")
        minimum, maximum, current = map(int, settings[:3])
        if not minimum < current < maximum:
            raise ControlError("Expected an order sequence value between its minimum and maximum.")
        return {"maximum": maximum, "current": current}
    container = shop.service("payment")
    network = shop.network()
    endpoint = shop.endpoint(container)
    if not endpoint or endpoint["NetworkID"] != network or "payment" not in endpoint["Aliases"]:
        raise ControlError("Expected the baseline payment network membership.")
    return {"container": container, "network": network, "aliases": endpoint["Aliases"],
            "ipam": endpoint["IPAMConfig"] or {}}


def apply(shop: ShopKart, case: str, before: dict) -> None:
    if case == "01":
        shop.marker(before["session"])
        shop.start_session(before["session"])
    elif case == "02":
        shop.sql("ALTER TABLE public.cart_items ENABLE ROW LEVEL SECURITY; "
                 "ALTER TABLE public.cart_items FORCE ROW LEVEL SECURITY;")
    elif case == "03":
        # ALTER does not rewind the sequence. PostgreSQL refuses the change if a
        # concurrent checkout has advanced the counter past the saved current value.
        shop.sql(f"ALTER SEQUENCE public.orders_id_seq MAXVALUE {before['current']};")
    else:
        shop.docker("network", "disconnect", before["network"], before["container"])


def restore(shop: ShopKart, case: str, before: dict) -> None:
    if case == "01":
        shop.stop_session(before["session"])
    elif case == "02":
        enabled = "ENABLE" if before["row_security"] else "DISABLE"
        forced = "FORCE" if before["force_row_security"] else "NO FORCE"
        shop.sql(f"ALTER TABLE public.cart_items {enabled} ROW LEVEL SECURITY; "
                 f"ALTER TABLE public.cart_items {forced} ROW LEVEL SECURITY;")
    elif case == "03":
        shop.sql(f"ALTER SEQUENCE public.orders_id_seq MAXVALUE {int(before['maximum'])};")
    else:
        if shop.network() != before["network"] or shop.service("payment") != before["container"]:
            raise ControlError("The saved payment container or network changed. State was retained.")
        endpoint = shop.endpoint(before["container"])
        if not endpoint or not endpoint["EndpointID"]:
            args = [item for alias in before["aliases"] for item in ("--alias", alias)]
            for option, key in (("--ip", "IPv4Address"), ("--ip6", "IPv6Address")):
                if before["ipam"].get(key):
                    args.extend((option, before["ipam"][key]))
            for address in before["ipam"].get("LinkLocalIPs") or []:
                args.extend(("--link-local-ip", address))
            shop.docker("network", "connect", *args, before["network"], before["container"])
            endpoint = shop.endpoint(before["container"])
        if (not endpoint or endpoint["NetworkID"] != before["network"]
                or not set(before["aliases"]).issubset(endpoint["Aliases"] or [])):
            raise ControlError("Payment network membership did not match the saved settings.")


def main(*, inject: bool) -> int:
    parser = argparse.ArgumentParser(description="Change the local ShopKart test stack.")
    if inject:
        parser.add_argument("case", choices=("01", "02", "03", "04"))
    args = parser.parse_args()
    try:
        with exclusive():
            state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
            if inject:
                if state:
                    raise ControlError("Run reset before another injection.")
                original = SHOPKART / ".fault.tmp"
                if original.exists() and json.loads(original.read_text(encoding="utf-8")):
                    raise ControlError("Reset the active ShopKart test using its own controller first.")
                shop = ShopKart()
                shop.service("api")
                before = capture(shop, args.case)
                save({"case": args.case, "before": before})
                apply(shop, args.case, before)
                print("Injection applied.")
            elif state:
                restore(ShopKart(), state["case"], state["before"])
                save({})
                print("Saved settings restored.")
            else:
                print("No reset pending.")
    except (ControlError, OSError, ValueError, subprocess.TimeoutExpired) as exc:
        print(f"Operation failed. {exc}", file=sys.stderr)
        return 1
    return 0
