"""Fixed teacher-forced cold-start validation. No optimizer or sampler access."""
from collections import Counter
import json
import math
from pathlib import Path
from shutil import copyfile
from statistics import fmean
from time import monotonic

import torch

from .inputs import Demonstration, sha
from .recovery import restore_weights


def write_json(path, payload):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2, allow_nan=False))
    tmp.replace(path)


def panel(folder, run):
    info = json.loads((folder/"panel.json").read_text())
    path = folder/"actions.jsonl"
    if sha(path) != info["sha256"]:
        raise ValueError("Validation panel changed.")
    ids = set(json.loads(Path(run["settings"]["partitions"]).read_text())["train"])
    manifests = {m for d in run["datasets"] for m in d["manifests"]}
    expected = {(e["equipment"], e["manifest"]): e["actions"] for e in info["episodes"]}
    if len(expected) != len(info["episodes"]) or not expected:
        raise ValueError("Missing or duplicate validation episodes.")
    if any(k in ids or m in manifests for k, m in expected):
        raise ValueError("Validation overlaps training.")
    rows = [Demonstration.model_validate_json(s) for s in path.read_text().splitlines()]
    if Counter((r.equipment_id,r.manifest_id) for r in rows) != expected:
        raise ValueError("Validation episode counts differ from receipt.")
    return info["sha256"], rows


def _latent_panel(policy, rows):
    """Probe the held-out submit decisions before revealing either answer token."""
    from types import SimpleNamespace
    from .checkpoint_audit import forced_choice
    from .latent_monitor import LatentMonitor

    probes = []
    for row in rows:
        action = json.loads(row.completion)
        if action.get("tool") == "submit" and action.get("preview_id") in (1, 2):
            probes.append(SimpleNamespace(kind="submit", prompt=row.prompt, case=row.equipment_id,
                                          expected=action["preview_id"]))
    if any(len({p.case for p in probes if p.expected == k}) < 2 for k in (1, 2)):
        return {}  # A leave-one-equipment-out readout needs both classes in each fold.
    with LatentMonitor(policy) as monitor:
        for probe in probes:
            forced_choice(policy, probe)
    return monitor.metrics([p.expected for p in probes], [p.case for p in probes])


@torch.no_grad()
def score(policy, rows, *, track_latent=False):
    """Same completion mask and action weighting as _sft. Perplexity is token weighted."""
    modes = [(module, module.training) for module in policy.model.modules()]
    devices = list(range(torch.cuda.device_count())) if policy.device.type == "cuda" else []
    start = monotonic()
    losses, token_losses, counts = [], [], []
    try:
        with torch.random.fork_rng(devices=devices):
            policy.model.eval()
            latent = _latent_panel(policy, rows) if track_latent else {}
            for index, row in enumerate(rows, 1):
                nll = -policy.log_probs(policy.target(row))
                loss = nll.mean().item()
                if not math.isfinite(loss):
                    raise ValueError("Nonfinite held-out loss.")
                losses.append(loss)
                counts.append(nll.numel())
                token_losses.append(loss*nll.numel())
                if index % 25 == 0:
                    print(f"Validation {index}/{len(rows)} actions", flush=True)
    finally:
        for module, training in modes:
            module.training = training
    token_nll = sum(token_losses)/sum(counts)
    return dict(latent, loss=fmean(losses), perplexity=math.exp(token_nll), token_nll=token_nll,
                actions=len(rows), tokens=sum(counts), seconds=monotonic()-start)


def train_mean(run, step):
    # Attempt directories are sorted so that retries replace repeated steps.
    losses = {}
    for log in sorted((run/"attempts").glob("*/debugging/metrics.jsonl")):
        for line in log.read_text().splitlines():
            record = json.loads(line)
            if record["series"] == "cold-start/update":
                losses[record["step"]] = record["values"]["loss"]
    first = max(1, step-199)
    return fmean(losses[i] for i in range(first, step+1))


def measure(policy, rows, run, step, output, panel_hash, weights, best=None):
    from torch.utils.tensorboard import SummaryWriter
    print(f"Evaluating held-out actions at step {step}", flush=True)
    values = score(policy, rows)
    values["train_loss"] = train_mean(run, step)
    values["gap"] = values["loss"] - values["train_loss"]
    if best is not None:
        values["increase"] = values["loss"] - best["loss"]
    row = dict(step=step, panel=panel_hash, checkpoint=weights, metrics=values)
    with SummaryWriter(str(output/"tensorboard")) as writer:
        for name, value in values.items():
            writer.add_scalar("cold-start/validation/"+name, value, step)
    write_json(output/f"{step}.json", row)
    print(json.dumps(row), flush=True)
    return row


class EarlyStop:
    """Opt in by placing a verified development panel under RUN/validation."""
    def __init__(self, root, policy, run, data_hash):
        self.root, self.policy, self.data_hash = root, policy, data_hash
        self.out = root/"validation"
        self.panel_hash, self.rows = panel(self.out, run)
        self.state = self.out/"selection.json"
        self.best = None
        self.last = 0
        self.stopped = False
        if self.state.exists():
            state = json.loads(self.state.read_text())
            if state["panel"] != self.panel_hash or state["data"] != data_hash:
                raise ValueError("Changed early-stop inputs.")
            self.best, self.last, self.stopped = state["best"], state["last"], state["stopped"]
            if sha(self.best_path) != self.best["sha256"]:
                raise ValueError("Best checkpoint changed.")

    @property
    def best_path(self):
        return self.out/f'checkpoint-{self.best["step"]}.pt'

    def check(self, step, path):
        if step < self.last:
            raise ValueError("Validation history ahead of training.")
        if step == self.last:
            return self.stopped
        state = torch.load(path, map_location="cpu", weights_only=True)
        if (state["stage"] != "cold-start" or state["data"] != self.data_hash
                or state["epoch"] != 1 or state["step"] != step):
            raise ValueError("Validation checkpoint mismatch.")
        checksum = sha(path)
        # Evaluate a saved checkpoint even when it predates the active training process.
        with self.policy.using(state["adapters"]):
            restore_weights(self.policy, state)
            row = measure(self.policy, self.rows, self.root, step, self.out, self.panel_hash, checksum, self.best)
        loss = row["metrics"]["loss"]
        self.stopped = self.best is not None and loss > self.best["loss"]
        if self.best is None or loss < self.best["loss"]:
            self.best = dict(step=step, loss=loss, sha256=checksum)
            tmp = self.out/"best.tmp"
            tmp.write_bytes(path.read_bytes())
            if sha(tmp) != checksum:
                raise ValueError("Checkpoint changed while saving.")
            tmp.replace(self.best_path)
        self.last = step
        write_json(self.state, dict(panel=self.panel_hash, data=self.data_hash, best=self.best,
                                    last=step, stopped=self.stopped))
        return self.stopped

    def restore_best(self):
        restore_weights(self.policy, torch.load(self.best_path, map_location="cpu", weights_only=True))
        return dict(best_step=self.best["step"], best_loss=self.best["loss"], panel=self.panel_hash,
                    stopped_early=self.stopped, evaluated_step=self.last)


def start(policy, debug, recovery, data):
    attempt = debug.path.parent
    root = attempt.parent.parent
    if attempt.parent.name != "attempts" or not (root/"validation/panel.json").exists():
        return None
    run = json.loads((attempt/"run.json").read_text())
    if run["settings"]["method"] != "cold-start" or run["settings"]["cold_epochs"] != 1:
        raise ValueError("Cold-start monitoring requires a standalone single epoch.")
    monitor = EarlyStop(root, policy, run, data.metrics["examples_sha256"])
    if recovery.offset:
        if not monitor.last and (monitor.out/"baseline.pt").is_file():
            baseline = monitor.out/"baseline.pt"
            step = torch.load(baseline, map_location="cpu", weights_only=True)["step"]
            if step >= recovery.offset:
                raise ValueError("Baseline must precede the resume step.")
            monitor.check(step, baseline)
        if not monitor.last or recovery.offset // 200 > monitor.last // 200 or recovery.offset == data.count:
            monitor.check(recovery.offset, Path(run["settings"]["resume_from"]))
    return monitor


class CorrectiveMonitor:
    """Stop on sustained EMA stagnation. Export the lowest measured loss, including step zero."""

    interval = 100
    warmup = 600
    alpha = .3
    patience = 3
    min_delta = .005

    def __init__(self, folder, policy, debug, recovery):
        run = json.loads((debug.path.parent / "run.json").read_text())
        parent = recovery.lineage
        self.policy, self.debug = policy, debug
        run = dict(run, datasets=[*run["datasets"], parent])
        self.checksum, self.rows = panel(Path(folder), run)
        if self.checksum != parent.get("validation", {}).get("panel"):
            raise ValueError("Corrective validation must use the original cold-start panel.")
        self.decisions = []
        self.decision_hash = None
        extra = run["settings"].get("sft_decision_panel")
        if extra:
            inputs = dict(manifests=[r.manifest_id for r in self.rows])
            self.decision_hash, self.decisions = panel(Path(extra), dict(run, datasets=[*run["datasets"], inputs]))
            if {r.equipment_id for r in self.rows} & {r.equipment_id for r in self.decisions}:
                raise ValueError("Decision and retention equipment overlap.")
        self.rule = dict(check_every=self.interval, warmup_updates=self.warmup, ema_alpha=self.alpha,
                         patience=self.patience, min_relative_improvement=self.min_delta)
        self.state = recovery.stats.get("selection")
        debug.writer.add_custom_scalars({"Corrective SFT": {
            "Validation and stop": ["Multiline", ["^sft/validation/(loss|ema_loss|stop_loss|selected_loss)$"]],
            "Training and validation": ["Multiline", ["^sft/update/loss_mean_20$", "^sft/validation/(loss|ema_loss)$"]],
            "Patience": ["Multiline", ["^sft/validation/(misses|patience)$"]],
        }})
        if recovery.offset:
            if (not self.state or self.state["panel"] != self.checksum
                    or self.state.get("rule") != self.rule or self.state.get("decision_panel") != self.decision_hash):
                raise ValueError("Corrective validation state mismatch.")
        else:
            self.check(0)

    def check(self, completed):
        values = score(self.policy, self.rows, track_latent=getattr(self.policy, "inkling", False))
        loss = values["loss"]
        if not math.isfinite(loss):
            raise ValueError("Invalid validation loss.")
        if self.decisions:
            decision = score(self.policy, self.decisions)
            self.debug.log("sft", "decisions", decision, update=completed)
        state = self.state
        if state is None:
            state = self.state = dict(panel=self.checksum, decision_panel=self.decision_hash, rule=self.rule,
                                      ema_loss=loss, reference_ema=loss, misses=0)
        elif completed <= state["evaluated_step"]:
            raise ValueError("Repeated corrective evaluation.")
        else:
            state["ema_loss"] += self.alpha * (loss - state["ema_loss"])
            if state["ema_loss"] < state["reference_ema"] and (
                    state["ema_loss"] <= state["reference_ema"] * (1 - self.min_delta)):
                state.update(reference_ema=state["ema_loss"], misses=0)
            elif completed > self.warmup:
                state["misses"] += 1
        if "best_loss" not in state or loss < state["best_loss"]:
            state.update(best_step=completed, best_loss=loss,
                         adapters=[p.detach().cpu().clone() for p in self.policy.params])
        stop = state["misses"] >= self.patience
        state.update(evaluated_step=completed, stopped_early=stop)
        metrics = dict(values, **self.rule, update=completed, ema_loss=state["ema_loss"],
                       best_loss=state["best_loss"], best_step=state["best_step"],
                       reference_ema=state["reference_ema"], misses=state["misses"], stopped_early=stop)
        if stop:
            metrics.update(stop_loss=loss, stop_step=completed)
        self.debug.log("sft", "validation", metrics, update=completed)
        self.debug.writer.flush()
        print(f"Validation at {completed}: loss {loss:.6f}, EMA {state['ema_loss']:.6f}, "
              f"best step {state['best_step']}, patience {state['misses']}/{self.patience}, stop={stop}", flush=True)

    def archive(self, completed):
        folder = self.debug.path / "checkpoints"
        folder.mkdir(exist_ok=True)
        tmp = folder / "snapshot.tmp"
        copyfile(self.debug.path / "latest.pt", tmp)
        tmp.replace(folder / f"step-{completed}.pt")

    def restore_best(self):
        restore_weights(self.policy, self.state)
        self.debug.writer.add_scalar("sft/validation/selected_loss", self.state["best_loss"], self.state["best_step"])
        return {k: v for k, v in self.state.items() if k != "adapters"}
