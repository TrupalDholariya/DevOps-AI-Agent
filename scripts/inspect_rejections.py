"""Replay one model sequence per selected incident without modifying frozen results."""
import argparse
import asyncio
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent.diagnosis.groq import Groq, Quota
from agent.diagnosis.provider import Options, Reply
from agent.diagnosis.service import SYSTEM, investigate
from scripts.evaluate_suite import Recorder, digest, save, wait_seconds

FROZEN = "7583423941e77fa6ecdbd1b5bf039bd849ee4113"
IDS = (137, 140, 134)


class Replay(Recorder):
    expected: dict

    async def generate(self, system: str, observations: str, cap: int) -> Reply:
        if not self.messages and self.expected != dict(system=system, user=observations, cap=cap):
            raise RuntimeError("Initial message differs from frozen request")
        return await super().generate(system, observations, cap)


async def run(root: Path, options: Options) -> None:
    destination = root / "rejections" / FROZEN
    destination.mkdir(parents=True, exist_ok=True)
    quota_path = root / "quota.json"
    quota = Quota(**json.loads(quota_path.read_text()))
    for incident in IDS:
        path = destination / f"{incident}.json"
        if path.exists():
            print(incident, "already recorded")
            continue
        old = json.loads((root / FROZEN / "original" / f"{incident}-1.json").read_text(encoding="utf-8"))
        identity = old["identity"]
        if (identity["version"] != FROZEN or identity["incident"] != incident
                or identity["prompt"] != digest(SYSTEM)
                or identity["options"] != options.model_dump(exclude={"groq_api_key"})):
            raise RuntimeError("Frozen run identity or model settings changed")
        facts = old["decision"]["observations"]
        facts = dict(sorted(facts.items(), key=lambda pair: int(pair[0][1:])))
        provider = Replay(Groq(options, quota), quota, root, 2)
        provider.expected = old["messages"][0]
        events = []

        def record(event: dict) -> None:
            events.append(event)
            if event["event"] == "rejected":
                save(destination / f"{incident}-attempt-{event['number']}.json", event)

        await asyncio.sleep(wait_seconds(quota, 2))
        result = await investigate(provider, facts, options, record, on_rejection=record)
        save(path, dict(source=identity, events=events, messages=provider.messages,
                        result=result.model_dump(), headers=quota.headers))
        print(incident, len(provider.messages), "requests", result.status, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", required=True)
    parser.parse_args()
    config = Options(_env_file=ROOT / ".env")
    if not config.groq_api_key:
        raise SystemExit("Missing Groq key")
    asyncio.run(run(ROOT / ".cache" / "evaluation", config))
