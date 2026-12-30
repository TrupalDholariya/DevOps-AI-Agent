"""Replay local firing checkpoints. Model input never includes the case manifest."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent.diagnosis.evidence import registry
from agent.diagnosis.groq import Groq, Quota
from agent.diagnosis.provider import Fake, Options, Reply
from agent.diagnosis.service import fallback, investigate

EXPORT = """
import json, sys
from langgraph.checkpoint.postgres import PostgresSaver
from agent.core.config import Settings
from agent.worker.db import connect
with connect(Settings()) as db:
    config = {"configurable": {"thread_id": "incident-" + str(int(sys.argv[1]))}}
    for row in PostgresSaver(db).list(config):
        s = row.checkpoint["channel_values"]
        if s.get("evidence") and any(a["status"]=="firing" for a in s.get("alerts", [])):
            start = db.execute("SELECT min(starts_at) AS t FROM alerts WHERE incident_id=%s",
                               (int(sys.argv[1]),)).fetchone()["t"]
            print(json.dumps([s["revision"], s["evidence"], start.isoformat(), row.checkpoint["ts"]]))
            break
    else:
        raise SystemExit("Missing firing checkpoint")
"""


def capture(incident: int) -> tuple[int, list[dict], str, str]:
    out = subprocess.check_output(["docker", "compose", "exec", "-T", "worker", "python", "-",
                                   str(incident)], cwd=ROOT, input=EXPORT.encode(), timeout=30)
    return tuple(json.loads(out))


def snapshot(incident: int) -> dict:
    revision, rows, _, _ = capture(incident)
    return registry(rows, revision)


def save(path: Path, data: dict) -> None:
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(temp, path)


async def evaluate(ids: list[int], live: bool, folder: Path) -> None:
    options = Options(_env_file=ROOT / ".env") if live else Options()
    if live and (not options.groq_api_key or not options.groq_api_key.get_secret_value().strip()):
        raise SystemExit("Set GROQ_API_KEY in the ignored root .env")
    quota_file = folder / "quota.json"
    if live:
        folder.mkdir(parents=True, exist_ok=True)
    quota = Quota(**json.loads(quota_file.read_text())) if live and quota_file.exists() else Quota()
    for incident in ids:
        path = folder / f"{incident}.json"
        if live and path.exists():
            previous = json.loads(path.read_text(encoding="utf-8"))
            if previous["model"] != options.model_name:
                raise SystemExit("Choose a separate --folder for a different model")
            print(incident, "already complete")
            continue
        evidence = snapshot(incident)
        if not evidence:
            raise SystemExit(f"No usable observations for {incident}")
        if not live:
            fake = Fake(Reply(fallback("offline").model_dump_json()))
            await investigate(fake, evidence, options, lambda _: None)
            print(incident, fake.requests[0][1])
            continue
        delay = quota.delay(3000 + 768)
        if delay > 180:
            raise SystemExit(f"Resume in {delay:.0f}s when quota resets")
        await asyncio.sleep(delay)
        events = []

        def record(event: dict) -> None:
            events.append(dict(event, timestamp=time.time()))
            if event["event"] == "response":
                save(quota_file, vars(quota))
                events[-1]["headers"] = quota.headers.copy()
                print(incident, events[-1], flush=True)

        result = await investigate(Groq(options, quota), evidence, options, record, on_rejection=record)
        data = dict(incident=incident, model=options.model_name, events=events,
                    truncated=any(e.get("finish") == "truncated" for e in events),
                    diagnosis=result.model_dump(), observations=evidence)
        if result.status == "not_enough_evidence" and result.reasoning_summary in {
                "rate_limit", "unavailable", "provider_error", "timeout"}:
            save(folder / f"{incident}.paused.json", data)
            raise SystemExit(f"{incident} paused: {result.reasoning_summary}")
        save(path, data)
        print(incident, result.model_dump(), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("ids", nargs="*", type=int, default=list(range(133, 141)))
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--folder", type=Path, default=ROOT / ".cache" / "diagnosis")
    args = parser.parse_args()
    asyncio.run(evaluate(args.ids, args.live, args.folder))
