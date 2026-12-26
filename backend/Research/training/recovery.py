"""Atomic training state for resuming from a previous, private run directory."""
import json
import os
from pathlib import Path

import torch



def _compatible(metadata):
    settings = dict(metadata["settings"])
    for key in ("output", "resume_from"):
        settings.pop(key, None)
    return dict(metadata, settings=settings)


def load_state(path, metadata):
    """Check the source run before restoring any tensors, including legacy cold starts."""
    path = Path(path).resolve(strict=True)
    previous = json.loads((path.parents[1] / "run.json").read_text())
    if _compatible(previous) != _compatible(metadata):
        raise ValueError("Resume requires identical model, datasets, parent and training settings.")
    state = torch.load(path, map_location="cpu", weights_only=True)
    if "version" not in state:
        settings = metadata["settings"]
        if settings["method"] != "cold-start" or settings["cold_epochs"] != 1:
            raise ValueError("Legacy checkpoints only identify a single cold-start epoch.")
        state.update(stage="cold-start", epoch=1, stats={"cumulative_nll": state["cumulative_nll"]})
    elif state["version"] != 1:
        raise ValueError("Unknown training checkpoint version.")
    if (state["stage"] not in {d["stage"] for d in metadata["datasets"]}
            or not 1 <= state["step"] <= state["actions"]):
        raise ValueError("Resume checkpoint has an invalid stage or cursor.")
    return state


def restore_weights(policy, state):
    names = [n for n, p in policy.model.named_parameters() if p.requires_grad]
    if state.get("names", names) != names:
        raise ValueError("Adapter parameter ordering changed.")
    with torch.no_grad():
        for param, value in zip(policy.params, state["adapters"], strict=True):
            if value.shape != param.shape or value.dtype != param.dtype or not torch.isfinite(value).all():
                raise ValueError("Invalid adapter tensor in training checkpoint.")
            param.copy_(value)


class Recovery:
    """One writer per attempt. Only publish after an entire action or group finishes."""

    def __init__(self, policy, debug, state):
        self.policy, self.debug = policy, debug
        self.state = state or {}
        self.results = self.state.get("results", [])
        if state:
            restore_weights(policy, state)
            for name in ("steps", "reward", "attempts"):
                getattr(debug, name).update(state.get(name, {}))
            if "steps" not in state:
                debug.steps["cold-start/update"] = state["step"]
                debug.steps["cold-start/timing/epoch_1"] = state["step"]
            debug.expected = state.get("expected", debug.expected)

    def begin(self, data, stage, epoch, lineage, optimizer=None, reference=None):
        checksum = data.metrics["examples_sha256"] if hasattr(data, "metrics") else data.sha256
        self.header = dict(stage=stage, epoch=epoch, actions=data.count, data=checksum)
        self.lineage, self.optimizer, self.reference = lineage, optimizer, reference
        self.offset, self.stats = 0, {}
        if self.state:
            s = self.state
            if any(s[k] != v for k, v in self.header.items()):
                raise ValueError("Resume stage, epoch, action count or data hash mismatch.")
            if optimizer is not None:
                if s["optimizer"]["param_groups"][0]["lr"] != optimizer.param_groups[0]["lr"]:
                    raise ValueError("Resume learning rate mismatch.")
                optimizer.load_state_dict(s["optimizer"])
            if "rng" in s:
                torch.set_rng_state(s["rng"])
                if s["cuda_rng"]:
                    torch.cuda.set_rng_state_all(s["cuda_rng"])
            self.offset, self.stats = s["step"], s["stats"]
            print(f"Restored {stage} epoch {epoch} at {self.offset}/{data.count}", flush=True)
            self.state = {}
        phase = f"epoch_{epoch}" if epoch else "sampling"
        self.debug.begin(stage, phase, data.count, self.offset)

    def save(self, step, stats, *, interval=1):
        debug, policy = self.debug, self.policy
        pause = (debug.path.parent / "pause").exists()
        if step != 1 and step % interval and step != self.header["actions"] and not pause:
            return
        state = dict(self.header, version=1, step=step, stats=stats, lineage=self.lineage,
                     results=self.results, steps=dict(debug.steps), expected=debug.expected,
                     reward=dict(debug.reward), attempts=dict(debug.attempts),
                     optimizer=self.optimizer.state_dict() if self.optimizer is not None else None,
                     names=[n for n,p in policy.model.named_parameters() if p.requires_grad],
                     adapters=[p.detach().cpu() for p in policy.params],
                     reference=self.reference, rng=torch.get_rng_state(),
                     cuda_rng=torch.cuda.get_rng_state_all() if policy.device.type == "cuda" else [])
        if self.header["stage"] == "bridge" and self.header["epoch"]:
            state["bridge"] = self.bridge
        tmp = debug.path / "latest.tmp"
        with tmp.open("wb") as stream:
            torch.save(state, stream)
            stream.flush()
            os.fsync(stream.fileno())
        tmp.replace(debug.path / "latest.pt")
        if pause:
            print(f"Saved step {step} before Slurm requeue", flush=True)
            raise SystemExit(75)
