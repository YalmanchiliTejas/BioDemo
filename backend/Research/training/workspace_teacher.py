"""Collect, privately grade and replay independent single-turn workspace traces."""

import argparse
import fcntl
import json
import math
import os
import time
from collections import Counter
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path
from threading import Event, Lock

from sievance_calibration.data import digest
from threadpoolctl import threadpool_limits

from ..digital_twin_agent import workspace as ws
from . import mistral_client as api
from .episode_grader import rollout
from .inputs import sha
from .mistral_cases import COUNT, DEFAULT, inventory, load_case, write

DEFAULT_OUT = DEFAULT.parent / "workspace-flash-v3"
SYSTEM = """You are a mechanical engineering teacher. Follow the supplied workspace format exactly.
Your response must start with [DIAGNOSIS] and end with [/ACTION]. No markdown.
Evaluate hypotheses against evidence. Reconsider assumptions when a fit is contradicted.
This is an interactive simulator, one operation per turn. NEVER invent measurements.
In formulation, output build_physics with the machine, tasks and graph. Do not select a winner yet.
Python has the raw measurements. You get scores automatically after submitting build_physics.
Halt early if an explicitly required endpoint is not covered. All reason strings must be <=240 characters.
In refinement compare alternatives, then submit with the exact validation RMSE copied into the diagnosis.
Correlations are [linear, squared]. Batch mean shift compares late with early training batches.
Keep a physics baseline. For a plausible gap compare two flat corrections in one batch using node.
Copy absolute units and limits from the spec. Use two short diagnosis lines and put a measured number on both.
Choose with submit once there is a defensible comparison. Every reply is exactly two delimited blocks.
A good nominal fit alone is not evidence for a correction. Respect calibration points even if error increases."""


# Retain the pilot instructions so already completed decisions replay against the
# exact request that generated them. No previous response is included on retry.
GUIDANCE = """
Every name and bound in DOCS_EXCERPT.ratings is immutable. Use the exact symbol as an input.
Do not invent parameters in place of ratings. A nominal value with possible variability is
a fixed baseline plus a node gap. Test bounded serial deltas via fit_hybrids in refinement.
Only introduce fit_bounds for additional unknowns with an explicit instruction to calibrate.
If the sheet requests an additive comparison to the initial estimate, keep that reference
fixed in one formulation and revise to a fitted constant in another. Compare the two.
Keep the physical baseline as a candidate. Evaluate corrections in one fit_hybrids call using
a flat candidates array of two objects with node, architecture, features, learner, unit,
rationale and optional limit and serial target. Never copy serial_limits into machine.
Use exactly two diagnosis lines. Use compact JSON. Make a decision as soon as evidence suffices."""


DECISION_GUIDE = """
Keep this call short. Only decide the NEXT operation. The simulator handles optimization and scores.
Do not derive the optimizer or estimate its results. Aim for under 500 tokens in refinement.
A calibration point is a check the simulator can run even outside the sampled operating range.
When the sheet requests comparing constant calibration and an additive correction, first build
the fixed initial estimate, note the comparison and permitted range in the node gap, and test
the additive model there. Then use revise_physics on C0, copying machine, tasks and graph and
adding the documented fit_bounds for the constant. Always compare both calibration point checks.
For a readout bias, compare parallel alternatives on the output. Use measured control features.
If all outputs favor one valid candidate, submit it unless a constraint rules it out.
When uncertain about a mechanism, request the catalog once. Do not debate every alternative."""


def request(prompt, version=3):
    if version not in (1, 2, 3):
        raise ValueError("Unknown request version")
    instructions = SYSTEM
    if version >= 2:
        instructions += GUIDANCE
    if version >= 3:
        instructions += DECISION_GUIDE
    return {
        "model": api.MODEL,
        "reasoning_effort": "high",
        "max_tokens": 8192,
        "messages": [
            {"role": "system", "content": instructions},
            {"role": "user", "content": prompt},
        ],
    }


def original_prompt(prompt):
    if "\n[BUDGET]\n" not in prompt:
        return prompt
    prefix, tail = prompt.split("\n[BUDGET]\n", 1)
    return prefix + "\n[ALLOWED_ACTIONS]\n" + tail.split("\n[ALLOWED_ACTIONS]\n", 1)[1]


class Provider:
    """Each saved call contains one public prompt and the provider's raw returned message.
    Never forward a previous message or the private grading record to another call.
    """

    def __init__(self, dest, budget, key, *, build_request=request, request_version=3):
        self.request_version = request_version
        self.dest, self.budget, self.key = dest, budget, key
        self.build_request = build_request
        self.lock, self.stop = Lock(), Event()
        self.spent = sum(
            json.loads(p.read_text())["charge"]
            for p in dest.glob("raw/*/*/[0-9][0-9].json")
        )

    def __call__(self, folder, step, prompt):
        path = folder / f"{step:02}.json"
        cached = json.loads(path.read_text()) if path.exists() else None
        version = (
            cached.get("request_version", 1) if cached and "reply" in cached else self.request_version
        )
        body = self.build_request(prompt, version)
        signature = digest(body)
        if cached:
            if self.build_request is request and "reply" in cached and cached["prompt"] == original_prompt(prompt):
                # Reuse exact pre-budget calls that were in flight at migration.
                signature = digest(request(cached["prompt"], version))
            if (cached["charge"] or "reply" in cached) and cached[
                "signature"
            ] != signature:
                raise api.ServiceError(
                    "Snapshot or provider settings changed during resume"
                )
            if "reply" in cached:
                return dict(cached["reply"], recorded_prompt=cached["prompt"])
            if cached["charge"]:
                raise api.ServiceError(
                    f"Uncertain delivery at {path}. Reconcile provider usage before retry."
                )
        wire = ws.compact(body).encode()
        ceiling = api.usd(len(wire) + 512, body["max_tokens"])
        for retry in range(5):
            with self.lock:
                if (self.dest / "pause").exists():
                    raise api.ServiceError(
                        "Paused by operator. Remove pause to resume."
                    )
                if self.stop.is_set() or self.spent + ceiling > self.budget:
                    raise api.ServiceError(
                        "Collection paused or estimated budget exhausted"
                    )
                record = {
                    "signature": signature,
                    "request_version": version,
                    "prompt": prompt,
                    "charge": ceiling,
                    "started": time.time(),
                }
                write(path, record)
                self.spent += ceiling
            try:
                data = api.post(wire, self.key)
            except (api.RateLimited, api.RequestDenied) as error:
                with self.lock:
                    write(path, {**record, "charge": 0, "error": str(error)})
                    self.spent -= ceiling
                if isinstance(error, api.RequestDenied):
                    raise
                delay = int(error.delay) if (error.delay or "").isdigit() else 2**retry
                if retry == 4 or delay > 120 or self.stop.wait(delay):
                    raise api.ServiceError(
                        "Provider rate limit. Resume with fewer workers."
                    ) from None
                continue
            # Archive only API-returned content, including any separate thinking chunks.
            # Neither those chunks nor the private grader are part of a student target.
            record.update(response=data, finished=time.time())
            write(path, record)
            reply = api.unpack(data)
            charge = api.usd(reply["input_tokens"], reply["output_tokens"])
            with self.lock:
                write(path, {**record, "charge": charge, "reply": reply})
                self.spent += charge - ceiling
            return reply


def collect_one(dest, item, task, attempt, provider):
    folder = dest / "raw" / f"{item['index']:04}" / f"{attempt:03}"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = folder / "result.json"
    if path.exists():
        saved = json.loads(path.read_text())
        if saved["manifest_id"] != task.manifest_id or saved["version"] != ws.VERSION:
            raise api.ServiceError("Incompatible prior attempt")
        return saved["outcome"]
    result = rollout(task, lambda step, prompt: provider(folder, step, prompt))
    write(path, result)
    return result["outcome"]


def collect(source, dest, items, args, *, build_request=request, attempt=None, minimum=2, request_version=3):
    provider = Provider(dest, args.budget_usd, api.api_key(), build_request=build_request,
                        request_version=request_version)
    run_attempt = attempt or collect_one

    def worker(item):
        task = load_case(source, item)
        outcomes = []
        for n in range(args.attempts):
            outcomes.append(run_attempt(dest, item, task, n, provider))
            if outcomes[-1] == "uncertain" or (len(outcomes) >= minimum and "winner" in outcomes):
                break
        return outcomes

    winners = 0
    completed = 0
    consecutive_uncertain = 0
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        try:
            pending = {}
            remaining = iter(items)
            while completed < len(items):
                # Dispatch only the pilot until both pass. Then refill individual slots.
                end = min(2, len(items)) if completed < 2 else len(items)
                capacity = min(args.workers, end - completed)
                while len(pending) < capacity:
                    item = next(remaining)
                    pending[pool.submit(worker, item)] = item["index"]
                ready, _ = wait(pending, return_when=FIRST_COMPLETED)
                for future in ready:
                    case = pending.pop(future)
                    outcomes = future.result()
                    completed += 1
                    consecutive_uncertain = consecutive_uncertain + 1 if outcomes[-1] in ("uncertain", "unavailable") else 0
                    if consecutive_uncertain >= args.workers:
                        raise api.ServiceError("Consecutive uncertain deliveries. Check provider connectivity.")
                    winners += int("winner" in outcomes)
                    print(
                        f"{completed}/{len(items)} cases, case {case:04}, {winners} winners, {outcomes}, estimated ${provider.spent:.4f}",
                        flush=True,
                    )
                write(
                    dest / "progress.json",
                    {
                        "processed": completed,
                        "target": len(items),
                        "winners": winners,
                        "estimated_usd": provider.spent,
                        "updated": time.time(),
                    },
                )
                if completed == 2 and winners < 2 and len(items) > 2:
                    raise api.ServiceError(
                        "Two-case pilot incomplete. Inspect raw records before continuing."
                    )
        finally:
            provider.stop.set()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("generate", "export", "status"))
    parser.add_argument(
        "--publish",
        action="store_true",
        help="Replay and export when every case has a winner",
    )
    parser.add_argument("--source", type=Path, default=DEFAULT)
    parser.add_argument("--directory", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--limit", type=int, default=COUNT)
    parser.add_argument("--attempts", type=int, default=3)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--budget-usd", type=float, default=35)
    args = parser.parse_args()
    if args.publish and args.operation != "generate":
        parser.error("Use --publish with generate only.")
    if not (
        1 <= args.limit <= COUNT
        and 1 <= args.workers <= 8
        and 2 <= args.attempts <= 16
        and 0 < args.budget_usd < math.inf
    ):
        parser.error("Invalid release size, attempt count, workers or budget")
    os.umask(0o077)
    dest = args.directory
    dest.mkdir(parents=True, exist_ok=True)
    if args.operation == "status":
        outcomes = {"winner": set(), "loser": set(), "invalid": set()}
        attempts = 0
        for p in dest.glob("raw/*/*/result.json"):
            row = json.loads(p.read_text())
            outcomes[row["outcome"]].add(row["manifest_id"])
            attempts += 1
        cost = 0.0
        errors = Counter()
        calls = 0
        for path in dest.glob("raw/*/*/[0-9][0-9].json"):
            entry = json.loads(path.read_text())
            cost += entry["charge"]
            calls += int("reply" in entry)
            if entry.get("error"):
                errors[entry["error"]] += 1
        print(
            f"{calls} completed calls, estimated USD including reservations {cost:.4f}"
        )
        if errors:
            print("Provider errors", dict(errors))
        winners, losers = outcomes["winner"], outcomes["loser"]
        print(
            f"{attempts} attempts, {len(winners)} successful cases, {len(winners & losers)} potential REDI pairs"
        )
        return
    with (dest / "writer.lock").open("a") as lock, threadpool_limits(limits=1):
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            items = inventory(args.source)[: args.limit]
            config = {
                "version": ws.VERSION,
                "source": sha(args.source / "cases.json"),
                "model": api.MODEL,
                "system": digest(SYSTEM),
            }
            run = dest / "config.json"
            if run.exists() and json.loads(run.read_text()) != config:
                parser.error(
                    "Use a fresh directory for different cases or provider settings"
                )
            write(run, config)
            if (dest / "release").exists():
                raise api.ServiceError(
                    "This directory already contains a published release"
                )
            if args.operation == "generate":
                collect(args.source, dest, items, args)
            if args.operation == "export" or args.publish:
                from .workspace_distill import export

                export(args.source, dest, items)
        except (BlockingIOError, api.ServiceError) as error:
            parser.exit(2, f"{error}\n")


if __name__ == "__main__":
    main()
