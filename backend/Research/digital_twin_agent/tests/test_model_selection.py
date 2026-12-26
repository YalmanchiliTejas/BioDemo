"""Exercise the development ladder with known physical, linear and nonlinear responses."""

import numpy as np
import pytest

from backend.Research.digital_twin_agent.indirect_example import bench
from backend.Research.digital_twin_agent.data_preprocessing.evaluation import evaluate_candidate, verified_final
from backend.Research.digital_twin_agent.data_preprocessing.pipeline import FINAL
from backend.Research.digital_twin_agent.harness import (
    Bundle, build, get_training_validation_test_data, run_agent_from_split,
)
from backend.Research.digital_twin_agent.machine import Hybrid
from backend.Research.digital_twin_agent.machine_graph import Program
from backend.Research.digital_twin_agent.model_selection import choose
from backend.Research.digital_twin_agent.residual_analysis import Samples
from backend.Research.digital_twin_agent.residuals import ResidualModel
from .test_react import PLANNER, scripted


def _meter_alarm(bundle, readings):
    """Fixed synthetic detector. Replay the frozen meter using its declared tolerance."""
    c = bundle.candidate
    program = Program(c.task.equipment, c.task.family, c.plan)
    samples = {}
    for row in readings:
        samples.setdefault(row["timestamp"], {})[row["channel"]] = row["value"]

    def correct(key, values):
        return c.fitted.corrections[key].predict(c.plan.hybrids[key], values)

    errors = []
    for row in samples.values():
        _, outputs = program({}, {"command": row["command"]}, c.fitted.parameters, correct, "run")
        errors.append(row["meter"] - outputs["meter"])
    return bool(np.sqrt(np.mean(np.square(errors))) > c.task.equipment.channels["meter"].tolerance)


def test_agent_runs_both_tiers_freezes_and_audits_without_refit(tmp_path, monkeypatch):
    goal, plan, inputs = bench(tmp_path)
    prompts = []
    script = [dict(tool="get_training_validation_test_data"), dict(tool="define_machine", machine=plan["machine"]),
              dict(tool="define_modeling_tasks", tasks=plan["tasks"]),
              dict(tool="propose_equations", graph=plan["graph"]), dict(tool="analyze_residuals"),
              dict(tool="propose_hybrid", hybrids=plan["hybrids"]), dict(tool="assemble_twin"),
              dict(tool="preview"), dict(tool="submit", preview_id=1, reason="Choose the validated correction.")]
    result = run_agent_from_split(goal, **inputs, planner=PLANNER, request=scripted(script, prompts))
    bundle = Bundle.model_validate_json(result.model_dump_json())
    candidate = bundle.candidate
    summary = candidate.planner["actions"][4]["observation"]["residuals"]["meter"]
    assert summary["batches"] == 20 and summary["samples"] == 400 and summary["lag_one"] > .5
    assert all(s not in prompts[-1] for s in ("sealed-event", "development-event", "challenge-1", "batch-31"))
    report = candidate.diagnostics["selection_policy"]["indirect"]["power"]
    assert report["structure"]["repeated"] and report["selected"] == "gp"
    assert {trial["basis"] for trial in report["trials"]} == {"linear", "quadratic", "tanh", "matern", "rbf"}
    assert report["validation_posterior_sd"]["maximum"] > 0
    assert candidate.fitted.corrections["power"].family == candidate.plan.hybrids["power"].learner == "gp"
    assert all(trial["validation_rmse"] > candidate.selection["rmse"]["meter"]/0.9
               for trial in report["trials"] if trial["family"] == "bayesian_ridge")
    monkeypatch.setattr(ResidualModel, "fit", lambda *a, **kw: pytest.fail("audit tried to train"))
    final = verified_final(bundle, inputs["manifest_id"], final_file=tmp_path/"split"/FINAL)
    assert {s["batch_id"] for s in final["fault_library"]["segments"]} == {"batch-31"}
    result = evaluate_candidate(bundle, inputs["manifest_id"], final_file=tmp_path/"split"/FINAL,
                                detect=_meter_alarm, detector_id="synthetic-meter-rmse-v1")
    assert result["replay"]["status"] == "review_required"
    assert result["known_faults"] == result["detected"] == 1
    assert result["normal_runs"] == 6 and result["false_alarms"] == 0


@pytest.mark.parametrize("error,expected", [(lambda x: 0, "physics"), (lambda x: x/50, "bayesian_ridge")])
def test_no_complexity_when_simple_models_work(tmp_path, error, expected):
    goal, plan, inputs = bench(tmp_path, error)
    data = get_training_validation_test_data(goal, **inputs)
    c = build(data.export, data.task, plan, planner={}).candidate
    report = c.diagnostics["selection_policy"]["indirect"]["power"]
    assert report["selected"] == expected
    assert not any(t["family"] == "gp" for t in report["trials"])
    assert ("power" in c.fitted.corrections) == (expected == "bayesian_ridge")


def test_sealed_data_does_not_affect_fit(tmp_path):
    candidates = []
    for change in (0, 500):
        goal, plan, inputs = bench(tmp_path/str(change), sealed_shift=change)
        data = get_training_validation_test_data(goal, **inputs)
        candidates.append(build(data.export, data.task, plan, planner={}).candidate)
    a,b = candidates
    assert a.fitted == b.fitted and a.selection == b.selection
    assert a.sealed_sha256 != b.sealed_sha256


def test_gp_that_hides_fault_is_rejected(tmp_path):
    goal, plan, inputs = bench(tmp_path, fault_offset=.05)
    data = get_training_validation_test_data(goal, **inputs)
    c = build(data.export, data.task, plan, planner={}).candidate
    report = c.diagnostics["selection_policy"]["indirect"]["power"]
    assert report["selected"] != "gp"
    assert any("masked_fault" in t["rejected"] for t in report["trials"])


def points(n, *, shift=0., noise=False, repeated=False):
    x = np.tile(np.linspace(-1, 1, 20), n) + shift
    err = np.random.default_rng(32+n).normal(size=len(x)) if noise else np.sin(5*x)
    return Samples(np.column_stack((x,x)) if repeated else x[:,None], err,
                   np.repeat([str(i) for i in range(n)], 20), np.repeat("run", len(x)))


@pytest.mark.parametrize("case,reason", [
    ("few", "gp_batch_support"), ("small_dev", "insufficient_whole_batches"),
    ("shift", "insufficient_validation_coverage"), ("alias", "insufficient_independent_variation"),
    ("noise", "no_repeatable_residual_pattern"), ("no_challenge", "gp_needs_development_faults_and_tolerance"),
])
def test_data_gates_run_before_gp(case, reason, monkeypatch):
    original = ResidualModel.fit
    def guard(*args, **kwargs):
        assert kwargs["family"] != "gp"
        return original(*args, **kwargs)
    monkeypatch.setattr(ResidualModel, "fit", guard)
    spec = Hybrid(architecture="parallel", features=["x","z"] if case=="alias" else ["x"], learner="gp",
                  unit="K", rationale="Investigate a nonlinear sensor offset.")
    options = dict(noise=case=="noise", repeated=case=="alias")
    train = points(14 if case=="few" else 20, **options)
    dev = points(2 if case=="small_dev" else 4, shift=5 if case=="shift" else 0, **options)
    _, report = choose(spec, train, dev, None if case=="no_challenge" else points(1, **options), .1)
    assert reason in report["blocked"]


@pytest.mark.parametrize("learner", ["gp","bayesian_ridge","auto","mlp","gbdt"])
def test_no_indirect_serial_or_high_capacity_backdoor(learner):
    with pytest.raises(ValueError):
        Hybrid(architecture="serial", target="UA", features=["x"], learner=learner, unit="W/K", rationale="test")


@pytest.mark.parametrize("route", ["linear", "auto"])
def test_unneeded_feature_is_safe_when_learner_is_removed(route):
    from backend.Research.digital_twin_agent.machine import MachinePlan, Equipment, Series
    from backend.Research.digital_twin_agent.model_selection import train_and_select

    equipment = Equipment(process="control response", documents={"ref":"nominal"}, modes=["on"],
                          channels={tag: dict(unit="K", description=tag, tolerance=.5 if tag=="probe" else None)
                                    for tag in ("command","probe","load")})
    plan = MachinePlan(
        machine=dict(boundary="test", source="ref", subsystems={"box":"box"}, controls=["command","load"],
                     outputs={"probe":"x"}),
        tasks={"response":dict(purpose="check", subsystem="box", outputs=["probe"])},
        graph={"nodes":{"x":dict(task="response", equation="identity", inputs={"value":"command"},
                                  certainty="empirical", source="ref", rationale="Check driver loss.")}},
        hybrids={"x":dict(architecture="parallel", features=["load"], learner=route, unit="K",
                          rationale="Check load dependence.")})

    def run(k, corrected):
        values = tuple(k + i*.1 for i in range(4))
        y = tuple(v+.1*(v-300) if corrected else v for v in values)
        return Series(str(k), (0,1,2,3), dict(command=values, load=values, probe=y), ("on",)*4)

    train = [run(k, True) for k in (300,302,308,331,310,320)]
    dev = [run(k, k==330) for k in (301,303,304,330)]
    out, graph, fitted, info, _ = train_and_select(plan, Program(equipment,"heat",plan),
                                                   train, dev, {"probe":.5}, [], "heat")
    assert not out.hybrids and not fitted.corrections
    assert graph.report["unused_symbols"] == ["load"]
    if route == "linear":
        result = info["selection_policy"]["direct"]
        assert result["improvement"] > .1 and result["improved_batches"] == 1
        assert "insufficient_paired_wins" in result["rejected"]


@pytest.mark.parametrize("case", ["invalid_bounds","mode_masking"])
def test_challenge_must_replay_within_bounds_and_preserve_each_mode(tmp_path, monkeypatch, case):
    from sievance_calibration.data import digest
    from backend.Research.digital_twin_agent import indirect_example
    prepare = indirect_example.prepare_splits

    def altered_snapshot(asset, spec, *, evidence, output):
        history = evidence["historian"]
        rows = history["observations"]
        for i in range(0, len(rows), 2):
            command, meter = rows[i:i+2]
            challenge = meter["batch_id"] == "batch-2"
            if case == "invalid_bounds":
                if challenge:
                    command["value"], meter["value"] = 99., 99.5
            else:
                spec["channels"]["phase"] = {"unit":"1"}
                high = int(command["value"] >= 50)
                rows.append(command | dict(channel="phase", value=high, unit="1",
                                           source=[command["source"][0] | {"column":"phase"}]))
                if challenge:
                    meter["value"] = command["value"] * (1.02 if high else 1.)
        history["counts"]["observations"] = len(rows)
        history["sources"][0]["sha256"] = digest(rows)
        return prepare(asset, spec, evidence=evidence, output=output)

    monkeypatch.setattr(indirect_example, "prepare_splits", altered_snapshot)
    goal, plan, inputs = bench(tmp_path, lambda value: value/50)
    equipment = goal["equipment"]
    if case == "invalid_bounds":
        equipment["channels"]["meter"]["bounds"] = [0,100]
    else:
        equipment["channels"]["phase"] = dict(unit="1", role="mode", description="Driver mode")
        equipment.update(modes=["low","high"], mode_channel="phase", mode_codes={"low":0, "high":1})
    data = get_training_validation_test_data(goal, **inputs)
    candidate = build(data.export, data.task, plan, planner={}).candidate
    report = candidate.diagnostics["selection_policy"]["indirect"]["power"]
    assert report["selected"] == "physics"
    expected = "outside physical bounds" if case == "invalid_bounds" else "masked_fault"
    assert any(expected in reason for trial in report["trials"] for reason in trial["rejected"])


def test_indirect_cannot_feed_state_rate():
    from backend.Research.digital_twin_agent.machine_example import _goal, _plan
    from backend.Research.digital_twin_agent.machine import MachinePlan, Equipment

    plan = _plan()
    correction = plan["hybrids"]["transfer"]
    del correction["target"]
    correction.update(architecture="parallel", learner="gp", unit="W")
    with pytest.raises(ValueError, match="terminal"):
        Program(Equipment(**_goal()["equipment"]), "freeze_dryer", MachinePlan(**plan))


def test_indirect_measurement_correction_does_not_feed_back_into_state():
    from backend.Research.digital_twin_agent.machine import MachinePlan, Equipment, Series
    from backend.Research.digital_twin_agent.model_selection import train_and_select

    equipment = Equipment(process="Heated block", documents={"ref":"Known capacity"}, modes=["on"],
                          channels={"heater":dict(unit="W", description="heater power"),
                                    "probe":dict(unit="K", description="reading", tolerance=.01)})
    plan = MachinePlan(
        machine=dict(boundary="test", source="ref", subsystems={"box":"box"}, controls=["heater"],
                     outputs={"probe":"measurement"}, states={"x":dict(unit="K",initial="probe",source="ref")},
                     parameters={"capacity":dict(value=10.,unit="J/K", source="ref")}),
        tasks={"response":dict(purpose="temperature", subsystem="box", states=["x"],outputs=["probe"])},
        graph={"nodes":{
            "rate":dict(task="response", equation="thermal_storage", inputs={"Qnet":"heater","C":"capacity"},
                        certainty="law", source="ref", rationale="Storage"),
            "measurement":dict(task="response", equation="identity", inputs={"value":"x"},
                               certainty="empirical", source="ref", rationale="Check probe bias.")},
               "rates":{"x":"rate"}},
        hybrids={"measurement":dict(architecture="parallel", features=["heater"], learner="bayesian_ridge",
                                    unit="K", rationale="Probe offset changes with heater power.")})
    def run(i):
        u = (0,1,2,3,4,5)
        observed = tuple(300+i+sum(u[:k])/10 + .3*value for k,value in enumerate(u))
        return Series(str(i), u, dict(heater=u, probe=observed), ("on",)*len(u))

    train, dev = [run(i) for i in range(6)], [run(i) for i in range(6,9)]
    out, _, _, diagnostics, validation = train_and_select(plan, Program(equipment,"freeze_dryer",plan),
                                                         train,dev,{"probe":.01},[],"freeze_dryer")
    assert diagnostics["selection_policy"]["indirect"]["measurement"]["training_profile"]["samples"] == 30
    assert out.hybrids["measurement"].learner == "bayesian_ridge"
    assert validation["rmse"]["probe"] < 1e-5
    assert validation["physics_rmse"]["probe"] > .9


def test_direct_regression_includes_unconsumed_initial_sample():
    from backend.Research.digital_twin_agent.machine import Series
    from backend.Research.digital_twin_agent.dynamics import fit_machine
    from .test_dynamics import plan

    task = plan(params={"b":dict(value=0, unit="m", fit_bounds=[-10,10],source="ref")})
    series = Series("train", (0,1,2,3), dict(u=(0,)*4, d=(0,)*4,position=(8,0,0,0)), ("on",)*4)
    fitted, _ = fit_machine(task, lambda state, inputs, params, *args: ({},{"position":params["b"]}),
                            [series], {"position":1})
    assert fitted.parameters["b"] == pytest.approx(2)
