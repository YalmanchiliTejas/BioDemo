"""Scalar-only training telemetry. Keep private traces outside TensorBoard."""
from collections import Counter
from contextlib import ExitStack
import json
import math
from pathlib import Path
from statistics import fmean, pstdev
from time import perf_counter

from ...rl_environment.grpo import gated_reward, normalize_group


class Sampling:
    def __init__(self):
        self.seconds = 0.
        self.tokens = self.truncated = self.actions = 0
        self.start = perf_counter()

    def generate(self, policy, prompt):
        start = perf_counter()
        text, turn = policy.generate(prompt, stochastic=True)
        self.seconds += perf_counter() - start
        self.tokens += len(turn[1])
        self.truncated += int(not turn[1] or turn[1][-1] != policy.eos)
        self.actions += 1
        return text, turn


def rollout_metrics(group, steps, sample, expected):
    rows = group["rollouts"]
    rewards = [r["reward"] for r in rows]
    if len(rows) != len(steps) or sum(steps) != sample.actions:
        raise ValueError("Rollout and sampler counts disagree.")
    floor, margin = group["floor"], group["margin"]
    checks = normalize_group(rewards)
    inconsistent = any(group[k] != checks[k] for k in ("advantages", "keep", "dropped"))
    gates = [{reason.split("/")[0] for reason in r["failures"]} for r in rows]
    for row in rows:
        score = gated_reward(row.get("quality", 0.), floor, margin=margin, failures=row["failures"])
        inconsistent |= score != row["reward"] or bool(score and row.get("invalid_actions"))
    metrics = {
        "reward/mean": fmean(rewards), "reward/std": pstdev(rewards),
        "reward/positive_fraction": fmean(r > 0 for r in rewards),
        "reward/reference_floor": floor, "reward/first_pass": int(rewards[0] > 0),
        "integrity/reward_mismatch": int(inconsistent),
        "steps/mean": fmean(steps), "steps/std": pstdev(steps),
        "steps/at_budget_fraction": fmean(n >= group["max_steps"] for n in steps),
        "sampling/tokens_per_second": sample.tokens / max(sample.seconds, 1e-9),
        "sampling/rollouts_per_second": len(rows) / max(perf_counter() - sample.start, 1e-9),
        "sampling/generated_tokens": sample.tokens,
        "sampling/truncated_fraction": sample.truncated / max(1, sample.actions),
        "sampling/rollouts": len(rows),
        "sampling/unique_candidate_fraction": len({r["candidate_id"] for r in rows if r.get("candidate_id")}) / len(rows),
    }
    if expected is not None:
        metrics.update({"steps/expected": expected, "steps/mean_minus_expected": fmean(steps) - expected,
                        "steps/mean_absolute_deviation": fmean(abs(n - expected) for n in steps)})
    quality = [r["quality"] for r in rows if "quality" in r]
    if quality:
        metrics["quality/mean_above_floor"] = fmean(quality) - floor
    for key in ("invalid_action", "invalid_replay", "halt_with_reason", "no_submission",
                "physics", "structure", "regression", "tolerance", "masked_reference_fault",
                "unproven_correction", "reference_floor", "hybrid_required"):
        metrics["failures/" + key] = fmean(key in failures for failures in gates)
    return metrics


class DebugLog(ExitStack):
    """Each stage has separate group, optimizer update, and epoch counters."""
    def __init__(self, output, expected=None):
        from torch.utils.tensorboard import SummaryWriter

        super().__init__()
        self.path = Path(output) / "debugging"
        self.path.mkdir(mode=0o700)
        self.writer = self.enter_context(SummaryWriter(str(self.path / "tensorboard"), flush_secs=5))
        self.stream = self.enter_context((self.path / "metrics.jsonl").open("x", buffering=1))
        self.expected = expected
        self.steps = Counter()
        self.reward = Counter()
        self.attempts = Counter()
        self.latest = {}
        self.started = perf_counter()

    def begin(self, stage, phase, total, offset=0):
        self.offset = offset
        self.phase = (stage, phase, total, perf_counter())

    def progress(self, completed):
        stage, phase, total, start = self.phase
        now = perf_counter()
        seconds = (now - start) / (completed - self.offset)
        remaining = seconds * (total - completed)
        self.log(stage, "timing/" + phase, dict(completed=completed, total=total, seconds_per_item=seconds,
                                              remaining_seconds=remaining, run_seconds=now-self.started))
        if completed in (self.offset + 1, total) or completed % 10 == 0:
            print(f"{stage} {phase} {completed}/{total}, {seconds:.2f}s per item, "
                  f"estimated {remaining/60:.1f} min left in this phase", flush=True)

    def log(self, stage, axis, metrics, *, update=None):
        key = f"{stage}/{axis}"
        self.steps[key] += 1
        step = self.steps[key] if update is None else update
        values = {k: float(v) for k, v in metrics.items()}
        if not all(map(math.isfinite, values.values())):
            raise ValueError("Nonfinite training metric.")
        row = dict(series=key, step=step, values=values)
        self.stream.write(json.dumps(row, allow_nan=False) + "\n")
        self.latest[key] = row
        for name, value in values.items():
            self.writer.add_scalar(f"{key}/{name}", value, step)

    def group(self, stage, group, traces, sample, *, selected=None):
        metrics = rollout_metrics(group, list(map(len, traces)), sample, self.expected)
        self.reward[stage] += sum(r["reward"] for r in group["rollouts"])
        self.attempts[stage] += len(traces)
        metrics["reward/running_mean"] = self.reward[stage] / self.attempts[stage]
        if stage == "bridge":
            metrics["accepted"] = int(selected is not None)
        else:
            metrics["groups/kept"] = int(group["keep"])
            metrics["groups/all_failed"] = int(group["dropped"] == "all_failed")
            metrics["groups/tied_positive"] = int(group["dropped"] == "no_signal")
        self.log(stage, "group", metrics)
        if metrics["integrity/reward_mismatch"]:
            raise ValueError("Inconsistent gated reward or advantage. Refusing policy update.")

    def snapshot(self, label, record):
        stage = record["stage"]
        self.log(stage, "summary", {k: v for k, v in record.items() if isinstance(v, (int, float))})
        self.writer.flush()
        with (self.path / f"{label}.json").open("x") as stream:
            json.dump(dict(label=label, checkpoint=record.get("checkpoint"), latest=self.latest),
                      stream, allow_nan=False, indent=2)
