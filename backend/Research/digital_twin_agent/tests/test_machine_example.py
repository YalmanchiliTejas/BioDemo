"""Exercise the synthetic machine as a caller with a separate evaluator would."""
import json
import subprocess
import sys

import pytest

from backend.Research.digital_twin_agent.data_preprocessing import development
from backend.Research.digital_twin_agent.data_preprocessing.evaluation import verified_final
from backend.Research.digital_twin_agent.data_preprocessing.pipeline import CLEAN, FINAL
from backend.Research.digital_twin_agent.harness import Bundle, audit, build, get_training_validation_test_data
from backend.Research.digital_twin_agent.machine import Equipment, MachinePlan
from backend.Research.digital_twin_agent.machine_example import example
from backend.Research.digital_twin_agent.machine_graph import Program


def test_reusable_example_cli(tmp_path):
    cmd = [sys.executable, "-m", "backend.Research.digital_twin_agent.machine_example", str(tmp_path)]
    reported = subprocess.check_output(cmd, text=True).strip()
    goal, plan, manifest = example(tmp_path)
    assert reported == manifest
    assert json.loads((tmp_path/"goal.json").read_text()) == goal
    assert json.loads((tmp_path/"plan.json").read_text()) == plan
    export, split = development(manifest, clean_file=tmp_path/"split"/CLEAN)
    assert export["synthetic"] is True
    assert [len(split[name]) for name in ("train", "selection", "reserved")] == [5, 1, 2]
    assert {r["batch_id"] for r in export["observations"]} == set(split["train"] + split["selection"])


def test_corrected_contact_matches_both_independent_probes(tmp_path):
    goal, plan, manifest = example(tmp_path)
    split = get_training_validation_test_data(goal, manifest_id=manifest, clean_file=tmp_path/"split"/CLEAN)
    bundle = build(split.export, split.task, plan, planner={"manifest_id": manifest})
    frozen = Bundle.model_validate_json(bundle.model_dump_json())
    final = verified_final(frozen, manifest, final_file=tmp_path/"split"/FINAL)
    report = audit(frozen, final["sealed_eval"])
    assert report["status"] == "review_required"
    scores = report["audit"]
    assert scores["by_mode"].keys() == {"off", "on"}
    for tag in ("shelf_probe", "wall_probe"):
        assert scores["rmse"][tag] < 1e-5
        assert scores["physics_rmse"][tag] > goal["equipment"]["channels"][tag]["tolerance"]


def test_same_transfer_cannot_heat_both_parts(tmp_path):
    goal, plan, _ = example(tmp_path)
    plan["graph"]["nodes"]["net_shelf"]["equation"] = "add"
    with pytest.raises(ValueError, match="conservation"):
        Program(Equipment(**goal["equipment"]), goal["family"], MachinePlan(**plan))
