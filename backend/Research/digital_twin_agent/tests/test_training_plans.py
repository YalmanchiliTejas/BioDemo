import json
import subprocess
import sys

import pytest


@pytest.mark.parametrize(("command", "args", "expected"), [
    ("train", [], []),
    ("train", ["--method", "sft"], ["sft"]),
    ("train", ["--method", "grpo"], ["grpo"]),
    ("train", ["--method", "sft-grpo", "--sft-data", "demos", "--grpo-data", "tasks"], ["sft", "grpo"]),
    ("validate", ["--validation-data", "dev"], ["validation"]),
    ("test", ["--test-data", "sealed"], ["test"]),
])
def test_plan_only(command, args, expected):
    output = subprocess.check_output([sys.executable, "-m", f"backend.Research.training.{command}", *args])
    plan = json.loads(output)
    assert plan["status"] == "plan_only"
    assert [stage["stage"] for stage in plan["stages"]] == expected
    if len(expected) == 2:
        assert [stage["data_path"] for stage in plan["stages"]] == ["demos", "tasks"]
