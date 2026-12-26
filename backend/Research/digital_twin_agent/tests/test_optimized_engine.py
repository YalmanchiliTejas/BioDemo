"""ReAct draft checks and batch fitting against real synthetic mechanical splits."""

from copy import deepcopy
from threading import Barrier

import pytest

from backend.Research.digital_twin_agent import machine_actions, model_selection
from backend.Research.digital_twin_agent import optimized_engine as opt
from backend.Research.digital_twin_agent.harness import (
    build_proposed_machine,
    get_training_validation_test_data,
)
from backend.Research.digital_twin_agent.indirect_example import bench
from backend.Research.rl_environment.machine_grpo import MachineGrader
from backend.Research.training.corrective_release import teacher


def proposal(plan):
    return dict(tool="propose_physics", **{k: plan[k] for k in ("machine", "tasks", "graph")})


def batch(base, *options):
    return {"tool": "preview_batch", "base": base, "candidates": list(options)}


def meter(path):
    goal, plan, inputs = bench(path)
    data = get_training_validation_test_data(goal, **inputs)
    return opt.Engine(data.export, data.task, {}), plan


def pump(path, route):
    row = teacher(path, "pump_power", 1000001, route)
    public = MachineGrader(row.rubric, manifest_id=row.manifest_id, clean_file=row.clean_file).public
    plan = row.rubric.reference.model_dump(mode="json")
    learned = next(
        item["hybrids"] for item in row.actions if item["tool"] == "propose_hybrid" and item["hybrids"]
    )
    return public, proposal(plan), {"hybrids": learned}


def test_failed_draft_repair_and_delete_never_rewrite_previous_versions(tmp_path):
    engine, plan = meter(tmp_path)
    first = proposal(plan)
    first["graph"]["nodes"]["power"]["inputs"]["value"] = "meter"
    failed = engine.execute(first)
    assert failed["physics"] == "FAIL" and "Never read" in failed["violations"][0]
    with pytest.raises(ValueError, match="passing physics"):
        engine.execute(batch("D0", {}))
    patch = {
        "tool": "patch_physics",
        "base": "D0",
        "patch": {"graph": {"nodes": {"power": {"inputs": {"value": "command"}, "gap": None}}}},
    }
    repaired = engine.execute(patch)
    assert repaired["physics"] == "PASS"
    assert repaired["draft_id"] == "D1" and set(engine.passing) == {"D1"}
    assert "gap" not in engine.drafts["D1"]["graph"]["nodes"]["power"]
    assert engine.drafts["D0"]["graph"] == first["graph"]
    first["graph"].clear()
    assert engine.drafts["D0"]["graph"]
    assert repaired["lobo_summary"]["folds"] == len(engine.task.train)
    assert repaired["residuals"]["meter"]["lag1"] > 0.5
    assert "val_rmse" not in repaired
    assert engine.execute(patch)["cache_hits"] == 1


def test_folds_are_training_only_and_unique_plans_execute_concurrently_once(tmp_path, monkeypatch):
    engine, plan = meter(tmp_path)
    fits, complements = [], []

    def tracked(original, calls):
        def fit(spec, program, train, scales):
            calls.append(tuple(r.batch_id for r in train))
            return original(spec, program, train, scales)

        return fit

    monkeypatch.setattr(machine_actions, "fit_machine", tracked(machine_actions.fit_machine, complements))
    monkeypatch.setattr(model_selection, "fit_machine", tracked(model_selection.fit_machine, fits))
    first = engine.execute(proposal(plan))
    train = engine.task.train
    assert fits == [train]
    assert complements == [train[:i] + train[i + 1 :] for i in range(len(train))]
    assert first["gaps"] == ["power"]

    # A sequential fit would time out at the barrier. Duplicate requests
    # should share a single in-flight evaluation even within the first batch.
    gate = Barrier(2, timeout=10)
    original = opt.build_proposed_machine
    calls = []

    def simultaneous(*args, **kwargs):
        calls.append(1)
        gate.wait()
        return original(*args, **kwargs)

    monkeypatch.setattr(opt, "build_proposed_machine", simultaneous)
    hybrid = {"hybrids": plan["hybrids"]}
    compared = engine.execute(batch("D0", {}, hybrid, {"hybrids": {}}, hybrid))
    assert compared["cache_hits"] == 2
    assert [r["preview_id"] for r in compared["candidates"]] == [1, 2, 3, 4]
    assert engine.rows[1]["selected"] == {}
    assert engine.rows[2]["selected"]["power"]["learner"] == "gp"
    assert engine.rows[2]["val_rmse"]["meter"] < engine.rows[1]["val_rmse"]["meter"]
    assert engine.previews[2].diagnostics["selection_policy"]["indirect"]
    assert not engine.previews[1].diagnostics["selection_policy"]["indirect"]
    assert engine.execute(batch("D0", hybrid, {}))["cache_hits"] == 2
    assert len(calls) == 2 and fits == [train]
    compared["candidates"][0]["physics"] = "FAIL"
    assert engine.rows[1]["physics"] == "PASS"
    assert engine.cache_hits == 4
    for size in (0, 5):
        with pytest.raises(ValueError, match="one to four"):
            engine.execute(batch("D0", *([{}] * size)))


def test_invalid_physics_beats_rmse_but_is_never_eligible(tmp_path):
    public, draft, correction = pump(tmp_path, "physics")
    engine = opt.Engine(public.export, public.task, {})
    engine.execute(draft)
    wrong = deepcopy(correction)
    wrong["hybrids"]["prediction"]["unit"] = "K"
    rows = engine.execute(batch("D0", {}, correction, wrong))["candidates"]
    assert [row["physics"] for row in rows] == ["PASS", "FAIL", "FAIL"]
    assert set(engine.previews) == {1}
    tag = next(iter(rows[0]["val_rmse"]))
    assert rows[1]["val_rmse"][tag] < rows[0]["val_rmse"][tag]
    assert rows[1]["violations"][0]["tag"] == tag
    assert "requires" in rows[2]["violations"][0]


@pytest.mark.parametrize("spelling", ["ten percent", "10%"])
def test_documented_serial_limit_and_baseline_identity(tmp_path, spelling):
    public, draft, correction = pump(tmp_path, "quadratic")
    equipment = public.task.equipment
    docs = {k: v.replace("ten percent", spelling) for k, v in equipment.documents.items()}
    task = public.task.model_copy(update={"equipment": equipment.model_copy(update={"documents": docs})})
    engine = opt.Engine(public.export, task, {})
    draft["machine"]["parameters"] = {}
    engine.execute(draft)
    over = deepcopy(correction)
    over["hybrids"]["prediction"]["limit"] *= 2
    unknown = {"hybrids": {"unknown": correction["hybrids"]["prediction"]}}
    good, bad, invalid = engine.execute(batch("D0", correction, over, unknown))["candidates"]
    assert good["selected"]["prediction"]["architecture"] == "serial"
    assert bad["physics"] == "FAIL" and "max_abs_delta" in bad["violations"][0]
    assert invalid["physics"] == "FAIL" and "knowledge gap" in invalid["violations"][0]
    assert set(engine.previews) == {1}
    candidate = engine.previews[1]
    fresh = build_proposed_machine(public.export, task, candidate.plan, planner={})
    assert candidate.selection == fresh.selection
    assert candidate.fitted == fresh.fitted
    base = engine.passing["D0"]
    with pytest.raises(ValueError, match="Baseline does not match"):
        base.reuse(base.plan, base.program.equipment, task.family, base.train[:-1], base.scales)
    with pytest.raises(ValueError, match="Baseline does not match"):
        base.reuse(base.plan, equipment, task.family, base.train, base.scales)
    rating, bound = next(iter(engine.limits.items()))
    altered = equipment.ratings[rating].model_dump(mode="json")
    altered["value"] += bound["max_abs_delta"]
    patch = {"machine": {"parameters": {rating: altered}}}
    failed = engine.execute({"tool": "patch_physics", "base": "D0", "patch": patch})
    assert failed["physics"] == "FAIL"
    assert "documented parameter" in failed["violations"][0]


def test_limit_survives_identity_alias(tmp_path):
    public, draft, correction = pump(tmp_path, "quadratic")
    engine = opt.Engine(public.export, public.task, {})
    nodes = draft["graph"]["nodes"]
    nodes["alias"] = {
        "task": "replay",
        "equation": "identity",
        "inputs": {"value": "eta"},
        "source": "sheet",
        "certainty": "law",
        "rationale": "Rating alias",
    }
    nodes["prediction"]["inputs"]["eta"] = "alias"
    correction["hybrids"]["prediction"]["limit"] *= 2
    assert engine.execute(draft)["physics"] == "PASS"
    row = engine.execute(batch("D0", correction))["candidates"][0]
    assert row["physics"] == "FAIL" and "eta max_abs_delta" in row["violations"][0]
    assert not engine.previews
