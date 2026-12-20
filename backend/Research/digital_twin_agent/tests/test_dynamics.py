"""Analytical trajectories independent of the solver and the equation catalog."""
from dataclasses import replace
from math import tanh

import pytest

from backend.Research.digital_twin_agent.dynamics import Fitted, fit_machine, score_machine
from backend.Research.digital_twin_agent.machine import MachinePlan, Series


def plan(*, states=None, params=None, hybrids=None, outputs=None):
    return MachinePlan(
        machine=dict(boundary="test", source="drawing", subsystems={"plant": "test"},
                     controls=["u"], disturbances=["d"], states=states or {}, parameters=params or {},
                     outputs=outputs or {"position": "x"}),
        tasks={"motion": dict(purpose="test", subsystem="plant")},
        graph={"nodes": {"x": dict(task="motion", equation="toy", inputs={"u": "u"},
                                   certainty="law", source="drawing", rationale="known")}},
        hybrids=hybrids or {},
    )


def test_hidden_velocity_and_two_outputs_follow_one_trajectory():
    # Each interval uses the left command. The last recorded command must not change the rollout.
    machine = plan(
        states={"x": dict(initial="position", unit="m", source="drawing"),
                "v": dict(initial=1., unit="m/s", source="drawing")},
        params={"gain": dict(value=1., unit="1", fit_bounds=(0., 3.), source="drawing")},
        outputs={"position": "x", "distance_to_wall": "distance"})
    scales = {"position": 1, "distance_to_wall": 2}

    def motion(state, inputs, params, correct, mode):
        assert inputs.keys() == {"u", "d"}
        v = state["v"]
        acceleration = 0 if mode == "coast" else inputs["u"] * params["gain"] - inputs["d"]
        return {"x": v, "v": acceleration}, {"position": state["x"], "distance_to_wall": 20-state["x"]}

    run = Series("run", (0., 1., 2., 4.), dict(u=(1, 5, 0, 999), d=(1, 0, 1, 0),
                 position=(0, 1.5, 3.5, 5.5), distance_to_wall=(20, 18.5, 16.5, 14.5)),
                 ("active", "coast", "active", "active"))
    fitted, info = fit_machine(machine, motion, [run], scales)
    assert fitted.parameters["gain"] == pytest.approx(2.)
    assert info["observability"]["rank"] == 2
    assert info["identifiability"]["rank"] == 1
    assert info["training"]["rmse"]["position"] < 1e-7
    modified = replace(run, values=run.values | {"position": (0, 7.5, 3.5, 5.5)})
    report = score_machine(machine, motion, [modified], Fitted.model_validate_json(fitted.model_dump_json()))
    assert report["bias"]["position"] == pytest.approx(-2.)
    assert report["rmse"]["distance_to_wall"] < 1e-7
    assert report["by_mode"]["coast"]["bias"]["position"] == pytest.approx(0., abs=1e-7)
    assert report["by_mode"]["active"]["rmse"]["position"] == pytest.approx(6 / 2**0.5)


@pytest.mark.parametrize("learner", ["linear", "quadratic", "tanh"])
def test_feature_of_predicted_state_is_scaled_on_training_and_correction_is_bounded(learner):
    hybrid = dict(architecture="parallel", features=["s"], learner=learner,
                  unit="m", limit=0.5, rationale="sensor offset")
    machine = plan(states={"s": dict(initial=0, unit="m", source="drawing")}, hybrids={"x": hybrid})

    def observe(state, inputs, params, correct, mode):
        s = state["s"]
        return {"s": 1.}, {"position": s + correct("x", (s,))}

    def expected(i):
        z = (i - 3) / 2
        feature = tanh(z) if learner == "tanh" else z
        return i + 0.5 * tanh(0.1 + 0.3 * feature + (0.1*z*z if learner == "quadratic" else 0))

    def run(times):
        return Series("test", times, dict(u=times, d=times, position=tuple(map(expected, times))), ("one",)*7)

    fitted, info = fit_machine(machine, observe, [run(tuple(range(7)))], {"position": 1})
    assert fitted.corrections["x"].center[0] == pytest.approx(3.)
    assert fitted.corrections["x"].scale[0] == pytest.approx(2.)
    assert info["training"]["physics_rmse"]["position"] > 0.05
    forecast = score_machine(machine, observe, [run((0, 2, 4, 7, 9, 10, 22))], fitted)
    assert forecast["rmse"]["position"] < 1e-6
    assert abs(fitted.corrections["x"].predict(machine.hybrids["x"], (100.,))) <= 0.5


def test_rank_deficiency_in_hidden_state_or_parameters_blocks_candidate():
    values = dict(u=(0, 1, 2, 3), d=(1, 2, 3, 4), position=(0, 2, 4, 6))
    run = Series("run", (0, 1, 2, 3), values, ("one",)*4)
    state = dict(initial=1., unit="m", source="drawing")
    machine = plan(states={"lost": state})
    with pytest.raises(ValueError, match="observability"):
        fit_machine(machine, lambda *args: ({"lost": 0.}, {"position": 4.}), [run], {"position": 1})

    parameter = dict(value=1., unit="1", source="drawing", fit_bounds=[0., 5.])
    machine = plan(params={"a": parameter, "b": parameter})

    def aliased(state, inputs, params, correct, mode):
        return {}, {"position": inputs["u"]*(params["a"]+params["b"])}

    with pytest.raises(ValueError, match="joint fit"):
        fit_machine(machine, aliased, [run], {"position": 1})


def test_state_exceeding_bounds_is_rejected():
    machine = plan(states={"x": dict(initial=0., bounds=(-1., 1.), unit="m", source="drawing")})
    run = Series("run", (0, 1, 2, 3), dict(u=(0,)*4, d=(0,)*4, position=(0,)*4), ("one",)*4)
    with pytest.raises(ValueError, match="bounds"):
        score_machine(machine, lambda *args: ({"x": 1.}, {"position": 0.}), [run],
                      Fitted(parameters={}, corrections={}))


def test_frozen_parameters_cannot_replace_ratings_or_escape_fit_bounds():
    machine = plan(params={"rated": dict(value=5., unit="m", source="drawing"),
                           "span": dict(value=1., unit="m", source="drawing", fit_bounds=[0., 2.])})
    for changed in ({"rated": 6., "span": 1.}, {"rated": 5., "span": 3.}, {"rated": 5.}):
        with pytest.raises(ValueError, match="Frozen"):
            Fitted(parameters=changed, corrections={}).check(machine)


def test_multiple_components_fit_together_and_batches_have_equal_weight():
    def component(architecture, **kwargs):
        return dict(architecture=architecture, features=["u", "d"], learner="linear",
                    unit="m", rationale="sensor bias", **kwargs)

    machine = plan(outputs={"a": "x", "b": "y"},
                   hybrids={"x": component("serial", target="gain"), "y": component("parallel")})

    def coupled(state, inputs, params, correct, mode):
        features = inputs["u"], inputs["d"]
        a = (1+correct("x", features))*inputs["u"]
        return {}, {"a": a, "b": a+correct("y", features)}

    def data(u, d):
        a = tuple((1.1+0.2*r+0.1*s)*r for r, s in zip(u, d, strict=True))
        b = tuple(x+0.2+r-0.2*s for x, r, s in zip(a, u, d, strict=True))
        return Series("train", tuple(range(len(u))), dict(u=u, d=d, a=a, b=b), ("one",)*len(u))

    long = data((0, 1, 2, 3, 4, 7, 2), (5, 2, 2, 3, 0, 1, 4))
    short = data((0, 1, 2, 3), (0, 1, 2, 1))
    fitted, info = fit_machine(machine, coupled, [long, short], {"a": 1, "b": 2})
    assert info["identifiability"]["rank"] == 6
    assert max(info["training"]["rmse"].values()) < 1e-7
    shifted = replace(short, values=short.values | {"b": tuple(x-2 for x in short.values["b"])})
    scores = score_machine(machine, coupled, [long, shifted], fitted)
    assert scores["rmse"]["b"] == pytest.approx(1.)
    assert scores["bias"]["b"] == pytest.approx(1.)


def test_infeasible_probe_does_not_masquerade_as_parameter_sensitivity():
    machine = plan(params={"x": dict(value=0, fit_bounds=(-1, 1), source="drawing", unit="1")})
    run = Series("run", (0, 1, 2, 3), dict(u=(0,)*4, d=(0,)*4, position=(1,)*4), ("one",)*4)

    def flat(state, inputs, params, correct, mode):
        if params["x"] < 0:
            raise ValueError("Outside physical domain.")
        return {}, {"position": 1.}

    with pytest.raises(ValueError, match="joint fit"):
        fit_machine(machine, flat, [run], {"position": 1})


def test_startup_error_is_scored_when_measurement_did_not_initialize_a_state():
    machine = plan()
    readings = tuple(range(14))
    run = Series("meter", readings, dict(u=readings, d=readings, position=(50, *readings[1:])), ("on",)*14)
    _, report = fit_machine(machine, lambda state, inputs, *args: ({}, {"position": inputs["u"]}),
                            [run], {"position": 1})
    assert report["training"]["rmse"]["position"] == pytest.approx(50 / 14**0.5)
