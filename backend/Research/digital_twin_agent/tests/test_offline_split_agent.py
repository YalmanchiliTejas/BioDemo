"""Exercise the modelling process with only a previously prepared development file."""
import json
import subprocess
import sys

import pytest

from backend.Research.digital_twin_agent.data_preprocessing import prepare_splits
from backend.Research.digital_twin_agent.data_preprocessing.evaluation import evaluate_candidate
from backend.Research.digital_twin_agent.data_preprocessing.pipeline import CLEAN, FINAL
from backend.Research.digital_twin_agent.harness import get_training_validation_test_data, run_agent_from_split
from .test_data_preprocessing import prepare, snapshot
from .test_equipment_replay import PLAN, TASK
from .test_react import PLANNER, scripted


def goal(task):
    return {k: v for k, v in task.items() if k not in {"train", "selection", "reserved", "suspected_faults"}}


GET = {"tool": "get_training_validation_test_data"}


def test_reuse_split_without_sources_or_evaluator(tmp_path, monkeypatch):
    snapshot_data = snapshot()
    snapshot_data["qms"][17].update(status="confirmed_fault", fault_id="held-incident")
    manifest = prepare(tmp_path, snapshot_data)
    clean = tmp_path/"agent-only.json"
    clean.write_bytes((tmp_path/"result"/CLEAN).read_bytes())
    monkeypatch.setattr("backend.Research.digital_twin_agent.data_preprocessing.pipeline.prepare_splits",
                        lambda *a, **kw: pytest.fail("agent tried to prepare data"))
    prompts = []
    design = dict(architecture="physics", correction="none", rationale="Establish the catalog baseline.")
    actions = [{"tool": "preview", "plan": PLAN}, GET | {"path": "final_test.json"},
               GET, GET, {"tool": "preview", "plan": PLAN | {"design": design}}, {"tool": "submit"}]
    candidate = run_agent_from_split(goal(TASK), clean_file=clean, manifest_id=manifest, planner=PLANNER,
                                     request=scripted(actions, prompts))
    trace = candidate.candidate.planner["actions"]
    assert [i for i, item in enumerate(trace) if "error" in item.get("observation", {})] == [0, 1, 3]
    assert trace[2]["observation"]["manifest_id"] == candidate.candidate.planner["manifest_id"] == manifest
    assert "channels_and_units" not in prompts[0] and "channels_and_units" in prompts[3]
    for text in prompts:
        assert all(secret not in text for secret in ("held-incident", "sealed-1", "record-19", str(tmp_path)))
    loaded = get_training_validation_test_data(goal(TASK), manifest_id=manifest, clean_file=clean)
    assert loaded.task == candidate.candidate.task
    assert {row["batch_id"] for row in loaded.export["observations"]} == set(loaded.task.train + loaded.task.selection)
    report = evaluate_candidate(candidate, manifest, final_file=tmp_path/"result"/FINAL,
                                detect=lambda bundle, readings: False, detector_id="test")
    assert report["missed"] == 1


def test_wont_override_locked_assignments_or_retry_halts(tmp_path):
    manifest = prepare(tmp_path, snapshot())
    clean = tmp_path/"result"/CLEAN
    for change in ({"equipment_id": "other"}, {"equipment_revision": "other"}, {"train": ["B0"]}):
        with pytest.raises(ValueError):
            get_training_validation_test_data(goal(TASK) | change, clean_file=clean, manifest_id=manifest)
    with pytest.raises(ValueError, match="manifest"):
        get_training_validation_test_data(goal(TASK), clean_file=clean, manifest_id="0"*64)
    halted = prepare(tmp_path/"halt", snapshot(2))
    prompts = []
    with pytest.raises(ValueError, match="halted"):
        run_agent_from_split(goal(TASK), clean_file=tmp_path/"halt"/"result"/CLEAN, manifest_id=halted,
                             planner=PLANNER, request=scripted([GET], prompts))
    assert len(prompts) == 1


def test_shelf_agent_can_select_hybrid_after_split_load(tmp_path):
    from .test_harness import PLAN as shelf_plan, TASK as shelf_task, export

    history = export(range(6))
    for row in history["observations"]:
        row["quality"] = "good"
    data = dict(historian=history, qms=[], cmms=[])
    for segment in history["segments"]:
        data["qms"].append(dict(segment, source="Q", status="released"))
        data["cmms"].append(dict(segment, source="C", calibration="pass", equipment_revision="test-r1"))
    spec = dict(equipment_revision="test-r1", run_kind="empty_chamber",
                channels={tag: {"unit": "K"} for tag in ("shelf", "fluid", "room")})
    manifest = prepare_splits("SYN-SHELF-1", spec, evidence=data, output=tmp_path/"result")
    design = dict(architecture="parallel", correction="bounded", limit=0.5, unit="K/min",
                  feature="fluid_drive", learner="quadratic", rationale="Check a small nonlinear rate correction.")
    actions = [GET, {"tool": "preview", "plan": shelf_plan | {"design": design}}, {"tool": "submit"}]
    bundle = run_agent_from_split(goal(shelf_task), clean_file=tmp_path/"result"/CLEAN, manifest_id=manifest,
                                  planner=PLANNER, request=scripted(actions, []))
    assert bundle.candidate.artifact.model.selected == "hybrid"
    report = evaluate_candidate(bundle, manifest, final_file=tmp_path/"result"/FINAL,
                                detect=lambda bundle, readings: False, detector_id="test")
    assert report["replay"]["status"] == "review_required"


def test_cli_prepared_build_and_separate_audit(tmp_path):
    manifest = prepare(tmp_path, snapshot())
    for name, payload in (("task", goal(TASK)), ("plan", PLAN)):
        (tmp_path/name).write_text(json.dumps(payload))
    cmd = [sys.executable, "-m", "backend.Research.digital_twin_agent"]
    subprocess.run(cmd + ["build", "--export", tmp_path/"result"/CLEAN, "--manifest-id", manifest,
                          "--task", tmp_path/"task", "--plan", tmp_path/"plan", "--output", tmp_path/"bundle"], check=True)
    subprocess.run(cmd + ["audit", "--candidate", tmp_path/"bundle", "--export", tmp_path/"result"/FINAL,
                          "--output", tmp_path/"report"], check=True)
    report = json.loads((tmp_path/"report").read_text())
    assert report["manifest_id"] == manifest
    assert report["status"] == "review_required"
