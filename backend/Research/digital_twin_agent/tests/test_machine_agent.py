"""Agent-facing scenarios for whole-machine modeling and failures found by review."""
from copy import deepcopy
import json
import sys

import pytest

from backend.Research.digital_twin_agent import machine_example as chamber
from backend.Research.digital_twin_agent.data_preprocessing.evaluation import verified_final
from backend.Research.digital_twin_agent.data_preprocessing.pipeline import CLEAN, FINAL
from backend.Research.digital_twin_agent.harness import (
    Bundle, audit, build, get_training_validation_test_data, run_agent_from_split,
)
from backend.Research.digital_twin_agent.machine import Equipment, MachinePlan
from backend.Research.digital_twin_agent.machine_graph import Program
from backend.Research.digital_twin_agent.structure import StructureKey
from backend.Research.training.inputs import Demonstration
from backend.Research.training.machine_demo import actions, record
from .test_react import PLANNER, scripted


@pytest.mark.parametrize("runner", [None, "legacy", "workspace"])
def test_machine_build_cli_defaults_to_react(tmp_path, monkeypatch, runner):
    from backend.Research.digital_twin_agent import __main__ as cli

    _, plan, manifest = chamber.example(tmp_path)
    output = tmp_path / "built.json"
    argv = ["agent", "build", "--task", str(tmp_path / "goal.json"),
            "--export", str(tmp_path / "split" / CLEAN), "--manifest-id", manifest,
            "--revision", PLANNER["revision"], "--output", str(output)]
    if runner:
        argv.extend(["--runner", runner])
    monkeypatch.setattr(sys, "argv", argv)
    script = actions(plan)
    prompts = []

    def respond(prompt, **options):
        prompts.append(prompt)
        if runner == "workspace":
            assert prompt.startswith("workspace-v1 formulation")
            raise RuntimeError("Reached the workspace prompt")
        assert "get_training_validation_test_data" in prompt
        return json.dumps(next(script))

    monkeypatch.setattr(cli.inkling, "complete", respond)
    if runner == "workspace":
        with pytest.raises(RuntimeError, match="Reached the workspace prompt"):
            cli.main()
        return
    cli.main()
    assert 'Action {"tool": "get_training_validation_test_data"}\nObservation ' in prompts[1]
    bundle = Bundle.model_validate_json(output.read_text())
    assert bundle.candidate.planner["actions"][-1]["action"]["tool"] == "submit"


def test_training_handoff_has_real_prompts_and_only_development_data(tmp_path):
    bundle = record(tmp_path)
    candidate = bundle.candidate
    frozen = Bundle.model_validate_json((tmp_path/"candidate.json").read_text())
    assert frozen.model_dump(mode="json") == bundle.model_dump(mode="json")
    rows = [json.loads(line) for line in (tmp_path/"demonstration.jsonl").read_text().splitlines()]
    trace = candidate.planner["actions"]
    assert [json.loads(r["completion"]) for r in rows] == [item["action"] for item in trace]
    assert all(r["source"] == "synthetic_teacher" for r in rows)
    assert all(secret not in r["prompt"] for r in rows for secret in ("sealed-1", "trial-7", "final_test.json"))
    key = StructureKey.model_validate_json((tmp_path/"private/structure.json").read_text())
    assert all(Demonstration.model_validate(r) for r in rows)
    assert all('"role":' not in r["prompt"] and '"tolerance":' not in r["prompt"] for r in rows)
    assert all("role" not in c and "tolerance" not in c for c in
               json.loads((tmp_path/"agent-goal.json").read_text())["equipment"]["channels"].values())
    final = verified_final(bundle, candidate.planner["manifest_id"], final_file=tmp_path/"split"/FINAL)
    grade = audit(bundle, final["sealed_eval"], structure=key)
    assert grade["structure"]["passed"] and grade["candidate_id"] == bundle.candidate_id
    assert candidate.fitted.corrections.keys() == {"transfer"}
    assert len([item for item in trace if item["action"]["tool"] == "preview"]) == 2
    report = next(item["observation"] for item in trace if item["action"]["tool"] == "identify_gaps")
    assert report["gaps"].keys() == {"transfer"}
    assert set(report["above_tolerance"]) == {"shelf_probe", "wall_probe"}
    assert trace[-1]["action"]["preview_id"] == 2


def test_model_can_revise_and_submit_previous_preview_but_cannot_preview_failed_revision(tmp_path):
    goal, plan, manifest = chamber.example(tmp_path)
    setup = list(actions(plan))[:12]
    wrong = deepcopy(plan["hybrids"])
    wrong["transfer"]["unit"] = "J"
    prompts = []
    agent = scripted(setup + [
        {"tool": "propose_hybrid", "hybrids": wrong}, {"tool": "preview"},
        {"tool": "preview", "plan": plan}, {"tool": "submit"},
        {"tool": "propose_hybrid", "hybrids": plan["hybrids"]},
        {"tool": "assemble_twin"}, {"tool": "preview"},
        {"tool": "submit", "preview_id": 1, "reason": "Keep the reference model for comparison."},
    ], prompts)
    bundle = run_agent_from_split(goal, manifest_id=manifest, clean_file=tmp_path/"split"/CLEAN,
                                  planner=PLANNER, request=agent)
    trace = bundle.candidate.planner["actions"]
    assert "W/K" in trace[12]["observation"]["error"]
    assert "Assemble" in trace[13]["observation"]["error"]
    assert "error" in trace[14]["observation"] and "error" in trace[15]["observation"]
    assert trace[-2]["observation"]["preview_id"] == 2
    assert bundle.candidate.fitted.corrections == {}
    assert "sealed-1" not in prompts[-1] and str(tmp_path) not in prompts[-1]


def test_training_only_feature_can_be_unused_by_the_physics_baseline(tmp_path):
    goal = chamber._goal()
    goal["equipment"]["channels"]["load"] = dict(unit="1", role="control", description="Load")
    samples = chamber._samples

    def with_load(index):
        for sample in samples(index):
            yield sample | {"load": sample["heater"]/100}

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(chamber, "_samples", with_load)
        patch.setattr(chamber, "_goal", lambda: goal)
        _, plan, manifest = chamber.example(tmp_path)
    plan["machine"]["controls"].append("load")
    plan["hybrids"]["transfer"]["features"] = ["load"]
    script = list(actions(plan))
    script = script[:9] + script[12:-1] + [dict(tool="submit", preview_id=1, reason="Use the measured load.")]
    bundle = run_agent_from_split(goal, manifest_id=manifest, clean_file=tmp_path/"split"/CLEAN,
                                  planner=PLANNER, request=scripted(script, []))
    trace = bundle.candidate.planner["actions"]
    assert trace[7]["observation"]["unused_symbols"] == ["load"]
    assert "load" in trace[8]["observation"]["varying_inputs"]
    assert bundle.candidate.selection["rmse"]["wall_probe"] < 1e-5


def test_last_tick_does_not_count_as_a_dynamic_mode_and_audit_detects_tampering(tmp_path, monkeypatch):
    samples = chamber._samples

    def short_mode(run):
        for i, row in enumerate(samples(run)):
            yield row if run < 5 else row | {"fan": int(i == 13)}

    monkeypatch.setattr(chamber, "_samples", short_mode)
    goal, plan, manifest = chamber.example(tmp_path)
    data = get_training_validation_test_data(goal, manifest_id=manifest, clean_file=tmp_path/"split"/CLEAN)
    bundle = build(data.export, data.task, plan, planner={"manifest_id": manifest})
    assert bundle.candidate.diagnostics["missing_validation_modes"] == ["on"]
    test = verified_final(bundle, manifest, final_file=tmp_path/"split"/FINAL)["sealed_eval"]
    report = audit(bundle, test)
    assert report["missing_test_modes"] == ["on"] and report["status"] == "blocked"
    test["observations"][-1]["value"] += 0.1
    with pytest.raises(ValueError, match="sealed"):
        audit(bundle, test)


@pytest.mark.parametrize("case,reason", [
    ("rating", "documented parameter"), ("omitted", "every recorded"), ("wrong_role", "Role conflicts"), ("invented_source", "reference"),
    ("orphan_task", "exactly one"), ("dependency", "dependencies"), ("coupling", "connections"),
    ("loop", "Algebraic loop"), ("target", "Unavailable"), ("unmeasured", "Unavailable"),
    ("unit", "exact arguments"), ("unknown_law", "catalog"), ("gap", "gap"), ("feature", "Unavailable"),
    ("wrapped_rate", "conservation"), ("wrapped_exchange", "conservation"), ("double", "conservation"),
    ("unbounded_rate", "conservation"), ("missing_rate", "derivative"), ("unknown_mode", "mode"),
])
def test_invalid_machine_designs(case, reason):
    plan = chamber._plan()
    machine, tasks, graph = plan["machine"], plan["tasks"], plan["graph"]
    nodes = graph["nodes"]
    transfer = nodes["transfer"]
    if case == "rating":
        machine["parameters"]["contact"]["value"] = 5
    elif case == "omitted":
        machine["outputs"].pop("wall_probe")
    elif case == "wrong_role":
        machine["controls"].append("wall_probe")
    elif case == "invented_source":
        transfer["source"] = "imaginary"
    elif case == "orphan_task":
        tasks["wall_balance"]["outputs"] = []
    elif case == "dependency":
        tasks["wall_balance"]["depends_on"] = []
    elif case == "coupling":
        machine["connections"] = []
    elif case == "loop":
        nodes["net_shelf"]["inputs"]["left"] = "net_shelf"
    elif case == "target":
        transfer["inputs"]["Th"] = "shelf_probe"
    elif case == "unmeasured":
        machine["unknown_disturbances"] = {"leak": "Unmeasured"}
        transfer["inputs"]["Th"] = "leak"
    elif case == "unit":
        transfer["inputs"]["UA"] = "heater"
    elif case == "unknown_law":
        transfer["equation"] = "not_in_catalog"
    elif case == "gap":
        plan["hybrids"] = {}
    elif case == "feature":
        plan["hybrids"]["transfer"]["features"] = ["wall_probe"]
    elif case == "missing_rate":
        del graph["rates"]["shelf_t"]
    elif case == "unknown_mode":
        transfer["modes"] = {"unknown": dict(equation="identity", inputs={"value": "heater"})}
    else:
        alias = dict(task="shelf_balance", equation="identity", inputs={"value": "shelf_rate"},
                     certainty="law", source="drawing", rationale="Test wrapper")
        nodes["alias"] = alias
        if case == "double":
            alias.update(equation="add", inputs={"left": "heater", "right": "heater"})
            nodes["net_shelf"]["inputs"]["left"] = "alias"
        elif case == "wrapped_exchange":
            alias["inputs"]["value"] = "shelf_t"
            transfer["inputs"]["Th"] = "alias"
        else:
            graph["rates"]["shelf_t"] = "alias"
            if case == "unbounded_rate":
                alias["gap"] = "unknown flux"
                plan["hybrids"]["alias"] = dict(architecture="parallel", unit="K/s", features=["heater"],
                                                 learner="linear", rationale="Unaccounted energy")
    with pytest.raises(ValueError, match=reason):
        Program(Equipment(**chamber._goal()["equipment"]), "freeze_dryer", MachinePlan(**plan))



def test_algebraic_component_catalog_and_parallel_output_correction(tmp_path):
    from .test_data_preprocessing import prepare, snapshot
    manifest = prepare(tmp_path, snapshot())
    goal = dict(equipment_id="bench", equipment_revision="v1", family="heat", use="machine_twin",
                equipment=dict(process="Hydraulic bench", documents={"sheet": "Rating and tag list"},
                               component_families=["pump"], modes=["steady"], channels={
                                   "flow": dict(unit="m^3/s", description="Measured flow"),
                                   "rise": dict(unit="Pa", description="Pressure difference"),
                                   "shaft": dict(unit="W", description="Power meter", tolerance=0.001)}))
    machine = dict(source="sheet", boundary="Pump", subsystems={"pump": "Hydraulics"},
                   controls=["flow"], disturbances=["rise"], outputs={"shaft": "power"},
                   parameters={"eta": dict(value=0.8, unit="1", source="sheet")})
    tasks = {"motor": dict(purpose="Replay shaft power", outputs=["shaft"], subsystem="pump")}
    graph = {"nodes": {"power": dict(equation="pump.power.P_shaft", inputs=dict(Q="flow", DeltaP="rise", eta="eta"),
                                     source="sheet", task="motor", certainty="empirical",
                                     rationale="Check parasitic power losses.")}}
    hybrid = dict(architecture="parallel", features=["flow"], unit="W", learner="linear",
                  rationale="Check an additive offset at the meter.")
    script = [dict(tool="get_training_validation_test_data"), dict(tool="inspect_equipment"),
              dict(tool="catalog", family="pump"), dict(tool="define_machine", machine=machine),
              dict(tool="define_modeling_tasks", tasks=tasks), dict(tool="propose_equations", graph=graph),
              dict(tool="propose_hybrid", hybrids={"power": hybrid}), dict(tool="assemble_twin"),
              dict(tool="preview"), dict(tool="submit", preview_id=1, reason="Recovers meter offset.")]
    bundle = run_agent_from_split(goal, manifest_id=manifest, clean_file=tmp_path/"result"/CLEAN,
                                  planner=PLANNER, request=scripted(script, []))
    assert "pump.power.P_shaft" in bundle.candidate.planner["actions"][2]["observation"]["equations"]
    assert bundle.candidate.selection["rmse"]["shaft"] < 1e-5
    assert bundle.candidate.selection["physics_rmse"]["shaft"] == pytest.approx(1.)
    sealed = verified_final(bundle, manifest, final_file=tmp_path/"result"/FINAL)["sealed_eval"]
    assert audit(bundle, sealed)["status"] == "review_required"
