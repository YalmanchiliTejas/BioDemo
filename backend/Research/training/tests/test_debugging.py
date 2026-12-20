"""Check reward evidence and the exact Slurm argument vectors without scheduling."""
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

import pytest

from backend.Research.rl_environment.grpo import normalize_group
from backend.Research.training import train, validate, test as heldout
from backend.Research.training.debugging import DebugLog, Sampling


@pytest.mark.parametrize("launch,method,expected", [
    ("train", "curriculum", ["cold-start", "bridge", "grpo"]),
    ("train", "cold-bridge", ["cold-start", "bridge"]),
    ("train", "bridge", ["bridge"]),
    ("train", "grpo", ["grpo"]),
    ("validate", "", ["validation"]), ("test", "", ["test"])
])
def test_job_plan(launch, method, expected, monkeypatch, capsys):
    root = Path(__file__).resolve().parents[4]
    env = dict(os.environ, SLURM_SUBMIT_DIR=str(root), METHOD=method,
               BASE="/local model", DATA="/release", ADAPTER="/frozen")
    line = subprocess.check_output(["bash", str(root / "backend/Research/training" / (launch+".sh")),
                                    "--dry-run"], text=True, env=env)
    argv = shlex.split(line)
    assert argv[:4] == ["python", "-u", "-m", "backend.Research.training."+launch]
    assert "--output" not in argv
    monkeypatch.setattr(sys, "argv", argv[3:])
    {"train": train, "validate": validate, "test": heldout}[launch].main()
    plan = json.loads(capsys.readouterr().out)
    assert [s["stage"] for s in plan["stages"]] == expected
    assert plan["model_id"] == "/local model"


def test_inconsistent_reward_fails_before_update(tmp_path):
    pytest.importorskip("torch")
    sample = Sampling()
    sample.actions = 5
    group = dict(floor=.2, margin=.01, max_steps=3, rollouts=[
        dict(quality=.7, failures=["physics/private_name"], reward=.9),
        dict(failures=["no_submission"], reward=0.)], **normalize_group([.9, 0.]))
    with DebugLog(tmp_path, 2) as debug, pytest.raises(ValueError, match="Inconsistent"):
        debug.group("grpo", group, [[1, 2], [1, 2, 3]], sample)
    raw = (tmp_path/"debugging/metrics.jsonl").read_text()
    assert "private_name" not in raw
    values = json.loads(raw)["values"]
    assert values["steps/std"] == .5
    assert values["steps/mean_minus_expected"] == .5
    assert values["integrity/reward_mismatch"] == 1
    assert values["failures/physics"] == .5
