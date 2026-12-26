"""Use a synthetic mechanical pump to exercise the public agent and held-out audit."""

import json
import subprocess
import sys

import pytest

from backend.Research.digital_twin_agent.equipment import INDEX, LAWS, inventory
from backend.Research.digital_twin_agent.harness import TASKS, Bundle, audit, build, run_agent
from backend.Research.digital_twin_agent.reference import index
from backend.Research.digital_twin_agent.registry import describe, equations_for
from .test_react import PLANNER, scripted

TASK = {
    "use": "equipment_replay", "family": "pump", "target": "shaft", "output_unit": "W",
    "equipment_id": "bench", "equipment_revision": "v1", "decision": "Compare power replay",
    "max_mean_batch_rmse": 0.25, "max_offset": 1.0, "horizon": "whole_batch",
    "parameters": {"eta": {"value": 0.8, "unit": "1", "source": "synthetic-rating"}},
    "train": ["R1"], "selection": ["R2"], "reserved": ["R3"], "suspected_faults": [],
}
PLAN = {"equation": "pump.power.P_shaft", "inputs": {"Q": "flow", "DeltaP": "rise"}}


def export(*indices, bias=1.0):
    observations, segments = [], []
    for n in indices:
        fields = dict(equipment_id="bench", batch_id=f"R{n}")
        segments.append(dict(**fields, method="historian_batch_id"))
        for k in range(4):
            flow = 4*n + k
            for tag, unit, value in (("flow", "L/min", flow), ("rise", "Pa", 48000),
                                     ("shaft", "W", flow + bias)):
                observations.append(dict(**fields, channel=tag, unit=unit, value=value,
                                         timestamp=f"2025-01-0{n}T00:00:0{k}Z",
                                         source=[dict(document_id="doc", line=flow, column=tag)]))
    return dict(schema="sievance.simulation_dataset.v1", ready=True, counts={"observations": len(observations)},
                synthetic=True, site_id="x", evidence_scope="test", segments=segments,
                sources=[dict(document_id="doc", sha256="c"*64)], observations=observations)


def test_inventory_and_sources():
    info = inventory()
    assert (info["models"], info["records"], info["implemented_records"], info["scalar_outputs"]) == (30, 146, 22, 26)
    for key, entries in info["entries"].items():
        for source_id, outputs in entries.items():
            assert set(INDEX["records"][source_id]["reference_ids"]) <= INDEX["sources"].keys()
            if not outputs:
                assert "expression" not in INDEX["records"][source_id]
            for output in outputs:
                data = describe(key)["equations"][output]
                assert data["source_id"] == source_id and data["source_sha256"] == info["sha256"]
                assert callable(equations_for(key)[output].function)
    assert len(LAWS) == sum(len(v) for model in info["entries"].values() for v in model.values())


def test_duplicate_ids_fail_indexing(tmp_path):
    row = dict(id="fixture.x", kind="algebraic", reference_ids=[], requires_calibration=False)
    source = tmp_path / "invalid.json"
    source.write_text(json.dumps({"models": [{"id": "fixture", "equations": [row, row]}], "sources": {}}))
    with pytest.raises(ValueError, match="duplicate"):
        index(source)


def test_fixed_values_are_locked_and_hidden_from_model():
    task = TASKS.validate_python(TASK)
    prompts = []
    fake = scripted([{"tool": "catalog"}, {"tool": "preview", "plan": PLAN}, {"tool": "submit"}], prompts)
    candidate = run_agent(export(1, 2), task, planner=PLANNER, request=fake)
    assert "DeltaP = rho*g*H" in prompts[0] and "pipe.geometry" not in prompts[0]
    assert all("synthetic-rating" not in text and "R3" not in text for text in prompts)
    assert candidate.candidate.selection.offset == pytest.approx(1)
    frozen = Bundle.model_validate_json(candidate.model_dump_json())
    assert frozen.candidate.task.parameters["eta"].source == "synthetic-rating"
    passed = audit(frozen, export(3))
    assert passed["status"] == "review_required"
    assert passed["audit"]["outside_training_range"] == ["flow"]
    assert passed["audit"]["conversions"]["flow"] == ["L/min", "m^3/s"]
    assert passed["audit"]["physics_rmse"] == pytest.approx(1)
    assert passed["audit"]["mean_batch_rmse"] == pytest.approx(0, abs=1e-10)
    failed = audit(frozen, export(3, bias=0))
    assert failed["status"] == "blocked"
    assert failed["audit"]["offset"] == pytest.approx(1)


def test_keep_physics_when_correction_fails_selection():
    dev = export(1, 2)
    for row in dev["observations"]:
        if row["batch_id"] == "R2" and row["channel"] == "shaft":
            row["value"] -= 1
    frozen = build(dev, TASKS.validate_python(TASK), PLAN, planner={})
    assert frozen.candidate.selection.offset == 0
    assert audit(frozen, export(3, bias=0))["status"] == "review_required"


def test_offset_limit_and_parameter_checks():
    task = TASKS.validate_python(TASK | {"max_offset": 0.5})
    assert build(export(1, 2), task, PLAN, planner={}).candidate.selection.offset == 0.5
    with pytest.raises(ValueError, match="once"):
        build(export(1, 2), task, PLAN | {"inputs": PLAN["inputs"] | {"eta": "other"}}, planner={})
    bad = TASK | {"parameters": {"eta": {"value": 0.8, "unit": "Pa", "source": "doc"}}}
    with pytest.raises(ValueError, match="units"):
        build(export(1, 2), TASKS.validate_python(bad), PLAN, planner={})


def test_equipment_cli(tmp_path):
    for filename, data in (("task", TASK), ("plan", PLAN), ("dev", export(1, 2)), ("later", export(3))):
        (tmp_path / filename).write_text(json.dumps(data))
    cmd = [sys.executable, "-m", "backend.Research.digital_twin_agent"]
    subprocess.run(cmd + ["build", "--task", tmp_path/"task", "--plan", tmp_path/"plan",
                          "--export", tmp_path/"dev", "--output", tmp_path/"bundle"], check=True)
    subprocess.run(cmd + ["audit", "--candidate", tmp_path/"bundle", "--export", tmp_path/"later",
                          "--output", tmp_path/"report"], check=True)
    assert json.loads((tmp_path/"report").read_text())["status"] == "review_required"
