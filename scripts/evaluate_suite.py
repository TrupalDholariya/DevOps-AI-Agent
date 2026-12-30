"""Three independent diagnoses per firing checkpoint. No execution or live tools."""
import argparse
import asyncio
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import time
from typing import Literal

from pydantic import BaseModel, ConfigDict, PositiveInt

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent.diagnosis.action_policy import review
from agent.diagnosis.facts import normalize, utc
from agent.diagnosis.groq import Groq, Quota
from agent.diagnosis.provider import Fake, Options, Provider, Reply
from agent.diagnosis.service import SYSTEM, encode, fallback, investigate
from agent.workflow.preflight import bind_proposal
from scripts.evaluate_diagnosis import capture, save

ORIGINAL = tuple(range(133, 141))
REPETITIONS = 3
Suite = Literal["original", "held_out"]


class Reference(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    incident: PositiveInt


class Pause(RuntimeError):
    """A provider or quota pause is not a completed diagnosis."""


def cases(suite: Suite) -> tuple[int, ...]:
    if suite == "original":
        return ORIGINAL
    if suite != "held_out":
        raise ValueError("Unknown suite")
    ids = tuple(Reference.model_validate_json(p.read_bytes()).incident
                for p in sorted((ROOT / "evaluation" / "held_out").glob("*.json")))
    if not ids or len(set(ids)) != len(ids) or set(ids).intersection(ORIGINAL):
        raise ValueError("Require distinct non-original checkpoint references")
    return ids


def digest(value: str) -> str:
    return sha256(value.encode()).hexdigest()


def freeze() -> str:
    paths = ["agent", "scripts/evaluate_suite.py", "scripts/evaluate_diagnosis.py", "requirements.lock"]
    def git(*args: str) -> str:
        return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()
    if git("status", "--porcelain", "--", *paths):
        raise SystemExit("Commit the diagnosis code and prompt before evaluation")
    return git("log", "-1", "--format=%H", "--", *paths)


def wait_seconds(quota: Quota, reserve: int) -> float:
    remaining = quota.headers.get("x-ratelimit-remaining-requests")
    if remaining is not None and int(remaining) <= reserve:
        reset = quota.headers.get("x-ratelimit-reset-requests")
        if not reset:
            raise Pause("Request reserve reached, reset unknown")
        from agent.diagnosis.groq import seconds
        wait = quota.observed + seconds(reset) - time.time()
        if wait > 0:
            raise Pause(f"Request reserve reached. Resume in {int(wait)+1}s")
    # Conservative local pacing, even when no per-minute request header is available.
    return max(quota.delay(3000 + 768), quota.observed + 6.5 - time.time(), 0.0)


class Recorder:
    def __init__(self, provider: Provider, quota: Quota, folder: Path, reserve: int):
        self.provider, self.quota, self.folder, self.reserve = provider, quota, folder, reserve
        self.messages: list[dict] = []

    async def generate(self, system: str, observations: str, cap: int) -> Reply:
        await asyncio.sleep(wait_seconds(self.quota, self.reserve))
        self.messages.append(dict(system=system, user=observations, cap=cap))
        save(self.folder / "suite-inflight.json", {"messages": self.messages})
        try:
            reply = await self.provider.generate(system, observations, cap)
        finally:
            save(self.folder / "quota.json", vars(self.quota))
        return reply


async def trial(provider: Provider, quota: Quota, folder: Path, reserve: int,
                options: Options, snapshot: tuple, identity: dict) -> dict:
    revision, rows, start, captured = snapshot
    now = utc(captured)
    if not now or not utc(start):
        raise ValueError("Missing checkpoint timeline")
    facts = normalize(rows, revision, start)
    if not any(not f.get("unavailable") for f in facts.values()):
        raise ValueError("No usable checkpoint evidence")
    events = []
    recorder = Recorder(provider, quota, folder, reserve)

    def record(event: dict) -> None:
        item = dict(event, timestamp=time.time())
        if event["event"] == "response":
            item["headers"] = quota.headers.copy()
        events.append(item)

    result = await investigate(recorder, facts, options, record, on_rejection=record)
    decision = review(result, facts, rows, now)
    bind_proposal(decision, rows, revision, now)
    ids = set(result.evidence_for + result.evidence_against)
    visible = json.loads(recorder.messages[-1]["user"])["observations"] if recorder.messages else {}
    if not ids <= visible.keys():
        raise RuntimeError("Citation outside final model input")
    # Distinguish model abstentions from worker-generated fallback results.
    return dict(identity=identity, events=events, messages=recorder.messages,
                diagnosis=result.model_dump(), decision=decision,
                truncated=any(e.get("finish") == "truncated" for e in events),
                technical_failure=None if any(e["event"] == "validated" for e in events)
                else result.reasoning_summary)


async def run(suite: Suite, live: bool, root: Path, options: Options, version: str,
              reserve: int = 2, *, single: bool = False) -> None:
    if single and suite != "original":
        raise ValueError("Single runs require original checkpoints")
    if live and (not options.groq_api_key or not options.groq_api_key.get_secret_value().strip()):
        raise SystemExit("Set GROQ_API_KEY in the ignored root .env")
    ids = cases(suite)
    folder = root / version / suite
    if live:
        folder.mkdir(parents=True, exist_ok=True)
    quota_path = root / "quota.json"
    quota = Quota(**json.loads(quota_path.read_text())) if live and quota_path.exists() else Quota()
    for i in ids:
        snapshot = capture(i)
        revision, rows, start, _ = snapshot
        if not live:
            preview = Fake(Reply(fallback("offline").model_dump_json()))
            await investigate(preview, normalize(rows, revision, start), options, lambda _: None)
            if not preview.requests:
                raise ValueError("No preview generated")
            print(i, preview.requests[0][1])
            continue
        for repetition in range(1, 2 if single else REPETITIONS + 1):
            path = folder / f"{i}-{repetition}.json"
            identity = dict(version=version, suite=suite, incident=i, repetition=repetition,
                            prompt=digest(SYSTEM), snapshot=digest(encode(snapshot)),
                            options=options.model_dump(exclude={"groq_api_key"}))
            if path.exists():
                if json.loads(path.read_text(encoding="utf-8"))["identity"] != identity:
                    raise SystemExit("Refusing to mix different evidence, prompt or settings")
                print(path.stem, "already complete")
                continue
            delay = wait_seconds(quota, reserve)
            if delay > 180:
                raise Pause(f"Resume in {int(delay)+1}s")
            await asyncio.sleep(delay)
            report = await trial(Groq(options, quota), quota, root, reserve, options, snapshot, identity)
            failure = report["technical_failure"]
            if failure in {"rate_limit", "unavailable", "provider_error", "timeout"}:
                save(folder / f"{path.stem}.paused-{time.time_ns()}.json", report)
                raise Pause(f"{path.stem} paused: {failure}")
            save(path, report)
            decision = report["decision"]
            print(path.stem, report["diagnosis"]["status"], decision["action"], failure,
                  quota.headers.get("x-ratelimit-remaining-requests"), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--suite", choices=["original", "held_out"], default="original")
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--reserve", type=int, default=2)
    parser.add_argument("--single", action="store_true", help="One original pass on a working tree snapshot")
    args = parser.parse_args()
    if args.reserve < 0:
        parser.error("reserve must be non-negative")
    if args.single:
        if args.suite != "original":
            parser.error("--single is only for original cases")
        paths = [*sorted((ROOT / "agent").rglob("*.py")), Path(__file__),
                 ROOT / "scripts/evaluate_diagnosis.py", ROOT / "requirements.lock"]
        version = "candidate-" + digest(encode([(p.relative_to(ROOT).as_posix(),
                                                sha256(p.read_bytes()).hexdigest()) for p in paths]))
    else:
        version = freeze() if args.live or args.suite == "held_out" else "preview"
    try:
        asyncio.run(run(args.suite, args.live, ROOT / ".cache" / "evaluation",
                        Options(_env_file=ROOT / ".env") if args.live else Options(),
                        version, args.reserve, single=args.single))
    except Pause as exc:
        raise SystemExit(str(exc)) from None
