"""Exercise the four outputs with synthetic continuous pump readings."""
from copy import deepcopy
from datetime import UTC, datetime, timedelta
import json
import subprocess
import sys

import pytest

from backend.Research.digital_twin_agent.data_preprocessing import (
    development, evaluator, prepare_splits, run_physics_screen,
)
from backend.Research.digital_twin_agent.data_preprocessing.pipeline import CLEAN, FINAL, REVIEW, TRASH
from backend.Research.digital_twin_agent.harness import TASKS, audit, build
from .test_equipment_replay import PLAN, TASK

SPEC = {
    "equipment_revision": "v1",
    "channels": {"flow": {"unit": "m^3/s", "flatline_samples": 4},
                 "rise": {"unit": "Pa"}, "shaft": {"unit": "W", "limits": [0, 1000]}},
    "screen": dict(PLAN, family="pump", target="shaft", parameters=TASK["parameters"], tolerance=0.5),
}


def snapshot(n=20):
    rows = []
    data = dict(mes=[], qms=[], cmms=[], lims=[])
    for i in range(n):
        start = datetime(2025, 1, 1, tzinfo=UTC) + timedelta(days=i)
        key = dict(equipment_id="bench", batch_id=f"B{i}", source=f"record-{i}")
        data["mes"].append(dict(key, start=start.isoformat(), end_exclusive=(start+timedelta(seconds=4)).isoformat()))
        data["qms"].append(dict(key, status="released"))
        data["cmms"].append(dict(key, calibration="pass", equipment_revision="v1"))
        data["lims"].append(dict(key, sample_time=start.isoformat(), assay=i))
        for t in range(4):
            flow = 4*i + t + 1
            for tag, unit, value in (("flow", "L/min", flow), ("rise", "kPa", 48), ("shaft", "W", flow+1)):
                rows.append(dict(equipment_id="bench", channel=tag, value=value, unit=unit, quality="good",
                                 timestamp=(start+timedelta(seconds=t)).isoformat(),
                                 source=[dict(document_id="doc", line=flow, column=tag)]))
    data["historian"] = dict(schema="sievance.simulation_dataset.v1", ready=True, synthetic=True,
                              site_id="test", evidence_scope="offline", observations=rows,
                              sources=[dict(document_id="doc", sha256="a"*64)], counts={"observations": len(rows)})
    return data


def prepare(tmp_path, data, spec=SPEC):
    return prepare_splits("bench", spec, evidence=data, output=tmp_path/"result")


def test_continuous_to_frozen_replay(tmp_path):
    data = snapshot(21)
    data["qms"][8].update(status="confirmed_fault", fault_id="fault-1234")
    data["historian"]["observations"].reverse()
    original = deepcopy(data)
    manifest = prepare(tmp_path, data)
    root = tmp_path/"result"
    assert data == original
    assert {str(p.relative_to(root)) for p in root.rglob("*.json")} == {CLEAN, FINAL, REVIEW, TRASH}
    dev, split = development(manifest, clean_file=root/CLEAN)
    assert split["train"] == [f"B{i}" for i in range(14) if i != 8]
    assert split["selection"] == ["B14", "B15", "B16"]
    assert len(split["reserved"]) == 4
    assert not any(s in (root/CLEAN).read_text() for s in ('"B8"', '"B20"', 'fault-1234', 'record-17'))
    assert dev["observations"][0]["value"] == pytest.approx(1/60000)
    assert json.loads((root/REVIEW).read_text())["development_lineage"]["B0"]["lims"][0]["assay"] == 0
    report = run_physics_screen(manifest, PLAN["equation"], clean_file=root/CLEAN)
    assert report["status"] == "hybrid"
    assert set(report["batch_rmse"]) == set(split["train"])
    task = TASKS.validate_python(TASK | split)
    candidate = build(dev, task, PLAN, planner={"manifest_id": manifest})
    held, faults = evaluator(manifest, final_file=root/FINAL)
    assert [s["batch_id"] for s in faults["segments"]] == ["B8"]
    assert audit(candidate, held)["status"] == "review_required"


def test_quality_and_disposition_precedence(tmp_path):
    data = snapshot()
    rows = data["historian"]["observations"]
    data["qms"][0].update(status="confirmed_fault", fault_id="pump-failure")
    rows[0]["quality"] = "bad"
    rows[12]["mode"] = "MANUAL"
    rows[24]["clock_skew"] = True
    data["qms"][3]["status"] = "deviation"
    data["cmms"][4]["calibration"] = "fail"
    data["cmms"][5]["equipment_revision"] = "old"
    rows[72]["value"] = "corrupt"
    for i in range(84, 96, 3):
        rows[i]["value"] = 23
    rows[98]["value"] = 1000
    rows[108].update(batch_id="B9", timestamp="corrupt")
    data["qms"][10]["aborted"] = True
    data["lims"][11]["sample_time"] = "2020-01-01T00:00:00Z"
    rows[144].pop("quality")
    prepare(tmp_path, data, {**SPEC, "screen": None})
    trash = json.loads((tmp_path/"result"/TRASH).read_text())
    assert {r["batch_id"] for r in trash["invalid"]} == {"B0", "B2", "B6", "B7", "B9"}
    assert [r["batch_id"] for r in trash["prior_revision"]] == ["B5"]
    queue = json.loads((tmp_path/"result"/REVIEW).read_text())["queue"]
    assert {r["batch_id"] for r in queue} == {"B1", "B3", "B4", "B8", "B10", "B11", "B12"}


def test_only_train_can_change_screen_and_no_backfill(tmp_path):
    data = snapshot()
    rows = data["historian"]["observations"]
    rows[2]["value"] += 20
    rows[12*13+2]["value"] += 50
    rows[-1]["value"] += 50
    manifest = prepare(tmp_path, data)
    root = tmp_path/"result"
    dev, split = development(manifest, clean_file=root/CLEAN)
    assert dev["physics_screen"]["status"] == "quarantine"
    assert dev["physics_screen"]["after_quarantine"]["status"] == "hybrid"
    assert split["train"] == [f"B{i}" for i in range(1, 13)]
    assert split["selection"] == ["B13", "B14", "B15"]
    assert json.loads((root/REVIEW).read_text())["queue"][0]["batch_id"] == "B0"


def test_retry_lock_and_receipt(tmp_path):
    data = snapshot()
    manifest = prepare(tmp_path, data)
    assert prepare(tmp_path, data) == manifest
    data["historian"]["observations"][-1]["value"] += 1
    with pytest.raises(ValueError, match="locked"):
        prepare(tmp_path, data)
    with pytest.raises(ValueError, match="manifest"):
        evaluator("bad", final_file=tmp_path/"result"/FINAL)
    copy = tmp_path/"copy"
    copy.write_text((tmp_path/"result"/CLEAN).read_text().replace('"B1"', '"B99"'))
    with pytest.raises(ValueError, match="manifest"):
        development(manifest, clean_file=copy)


def test_missing_boundaries_never_invents_batches(tmp_path):
    data = snapshot(3)
    data["mes"] = []
    manifest = prepare(tmp_path, data)
    with pytest.raises(ValueError, match="insufficient"):
        development(manifest, clean_file=tmp_path/"result"/CLEAN)
    queue = json.loads((tmp_path/"result"/REVIEW).read_text())["queue"]
    assert sum(len(r["observations"]) for r in queue) == 36


def test_cli(tmp_path):
    data = snapshot()
    for name, payload in [("spec", SPEC), ("snapshot", data)]:
        (tmp_path/name).write_text(json.dumps(payload))
    mid = subprocess.check_output([sys.executable, "-m", "backend.Research.digital_twin_agent.data_preprocessing",
                                   "--asset", "bench", "--evidence", tmp_path/"snapshot",
                                   "--spec", tmp_path/"spec", "--output", tmp_path/"result"], text=True).strip()
    assert len(development(mid, clean_file=tmp_path/"result"/CLEAN)[1]["train"]) == 13


def test_repeated_values_cross_revision_and_aborts_are_quarantined(tmp_path):
    data = snapshot()
    rows = data["historian"]["observations"]
    for orig, dest in zip(rows[:12], rows[-12:]):
        dest["value"] = float(orig["value"])
    data["mes"][1]["aborted"] = True
    data["mes"][2]["status"] = "aborted"
    data["qms"][2].update(status="confirmed_fault", fault_id="real-incident")
    rows[36]["equipment_revision"] = "old"
    data["cmms"][5]["linked_incident"] = {"fault_id": "real-incident", "root_cause": "fault narrative"}
    rows[48]["value"] = float("nan")
    prepare(tmp_path, data)
    root = tmp_path/"result"
    assert "real-incident" not in (root/CLEAN).read_text()
    assert "fault narrative" not in (root/CLEAN).read_text()
    assert json.loads((root/TRASH).read_text())["invalid"][0]["batch_id"] == "B4"
    assert {r["batch_id"] for r in json.loads((root/REVIEW).read_text())["queue"]} == {
        "B0", "B19", "B1", "B2", "B3",
    }


def test_halt_blocks_both_consumers(tmp_path):
    data = snapshot()
    for row in data["historian"]["observations"][:48]:
        if row["channel"] == "shaft":
            row["value"] += 50
    manifest = prepare(tmp_path, data)
    with pytest.raises(ValueError, match="halted"):
        development(manifest, clean_file=tmp_path/"result"/CLEAN)
    with pytest.raises(ValueError, match="halted"):
        evaluator(manifest, final_file=tmp_path/"result"/FINAL)


def test_raw_snapshot_and_equipment_history(tmp_path):
    data = snapshot()
    data["historian"]["schema"] = "sievance.historian_snapshot.v1"
    del data["historian"]["ready"]
    data["overhauls"] = [dict(equipment_id="bench", timestamp=data["mes"][2]["start"], source="CM1")]
    spec = deepcopy(SPEC)
    spec["channels"]["rise"]["revision_jump"] = 10000
    for row in data["historian"]["observations"][:12*5]:
        if row["channel"] == "rise":
            row["value"] = 26
    prepare(tmp_path, data, spec)
    prior = json.loads((tmp_path/"result"/TRASH).read_text())["prior_revision"]
    assert {r["batch_id"] for r in prior} == {"B0", "B1", "B2", "B3", "B4"}
    assert "before_overhaul" in prior[0]["reasons"]
    assert "prior_change_point:rise" in prior[-1]["reasons"]


def test_frozen_detector_counts_faults_and_false_alarms(tmp_path):
    from backend.Research.digital_twin_agent.data_preprocessing.evaluation import evaluate_candidate
    data = snapshot(22)
    for i in (3, 4):
        data["qms"][i].update(status="confirmed_fault", fault_id=f"incident-{i}")
    manifest = prepare(tmp_path, data)
    root = tmp_path/"result"
    dev, split = development(manifest, clean_file=root/CLEAN)
    task = TASKS.validate_python(TASK | split)
    bundle = build(dev, task, PLAN, planner={"manifest_id": manifest})

    def test_detector(candidate, rows):
        assert candidate.candidate_id == bundle.candidate_id
        assert set(rows[0]) == {"timestamp", "channel", "value", "unit"}
        return rows[0]["timestamp"][:10] in ("2025-01-04", "2025-01-22")

    result = evaluate_candidate(bundle, manifest, final_file=root/FINAL, detect=test_detector, detector_id="fixture")
    assert (result["detected"], result["missed"], result["false_alarms"]) == (1, 1, 1)
    assert result["sensitivity"] == 0.5
    assert result["false_alarm_rate"] == 0.25
    with pytest.raises(ValueError, match="bound"):
        evaluate_candidate(build(dev | {"split_lock": "different"}, task, PLAN, planner={}), manifest,
                           final_file=root/FINAL, detect=test_detector, detector_id="fixture")


def test_existing_shelf_model_uses_only_training_runs(tmp_path):
    from sievance_calibration.physics import DEFAULT_PHYSICS
    from .test_harness import TASK as shelf_task, PLAN as shelf_plan, export

    history = export(range(7), nonlinear_fraction=0)
    for row in history["observations"]:
        row["quality"] = "good"
    data = dict(historian=history, qms=[], cmms=[])
    for segment in history["segments"]:
        data["qms"].append(dict(segment, source="Q", status="released"))
        data["cmms"].append(dict(segment, source="C", calibration="pass", equipment_revision="test-r1"))
    spec = dict(equipment_revision="test-r1", run_kind="empty_chamber",
                channels={tag: {"unit": "K"} for tag in ("shelf", "fluid", "room")},
                screen=dict(family="freeze_dryer", equation=DEFAULT_PHYSICS, target="shelf",
                            inputs={"fluid": "fluid", "ambient": "room"}, tolerance=0.2))
    root = tmp_path/"result"
    manifest = prepare_splits("SYN-SHELF-1", spec, evidence=data, output=root)
    dev, split = development(manifest, clean_file=root/CLEAN)
    report = run_physics_screen(manifest, DEFAULT_PHYSICS, clean_file=root/CLEAN)
    assert set(report["batch_rmse"]) == set(split["train"])
    assert report["parameters"]["fluid_coupling_per_min"] == pytest.approx(.16, abs=1e-3)
    bundle = build(dev, TASKS.validate_python(shelf_task | split), shelf_plan, planner={"manifest_id": manifest})
    held, _ = evaluator(manifest, final_file=root/FINAL)
    assert audit(bundle, held)["status"] == "review_required"


def test_simulated_agent_cannot_see_sealed_readings_and_can_be_evaluated(tmp_path):
    from backend.Research.digital_twin_agent.data_preprocessing.evaluation import evaluate_candidate
    from backend.Research.digital_twin_agent.harness import run_agent
    from .test_react import PLANNER, scripted

    data = snapshot()
    data["qms"][18].update(status="confirmed_fault", fault_id="seal-damage")
    manifest = prepare(tmp_path, data)
    dev, split = development(manifest, clean_file=tmp_path/"result"/CLEAN)
    prompts = []
    request = scripted([{"tool": "preview", "plan": PLAN}, {"tool": "submit"}], prompts)
    bundle = run_agent(dev, TASKS.validate_python(TASK | split), planner=PLANNER, request=request)
    assert all("seal-damage" not in p and "sealed-1" not in p and "record-19" not in p for p in prompts)
    report = evaluate_candidate(bundle, manifest, final_file=tmp_path/"result"/FINAL,
                                detect=lambda candidate, readings: False, detector_id="never-alert")
    assert report["missed"] == 1 and report["false_alarms"] == 0
