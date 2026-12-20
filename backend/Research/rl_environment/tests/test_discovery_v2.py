import json

import numpy as np
import pytest

from backend.Research.rl_environment.discovery.bench import Episode, evidence, recovered
from backend.Research.rl_environment.discovery.episodes import rollout
from backend.Research.rl_environment.discovery.evaluate import check, fixed
from backend.Research.rl_environment.discovery.grading import grade
from backend.Research.rl_environment.discovery.pilot import run
from backend.Research.rl_environment.discovery.splits import VERSION
from backend.Research.rl_environment.twin.curriculum_provenance import attest


def test_contribution_targets_own_balance_with_no_regressions():
    terms = [{"port": "i"}, {"port": "w"}]
    scores = {
        "full": np.array([0.01, 0.01, 0.01]),
        "physics": np.array([0.04, 0.03, 0.01]),
        "mask_0": np.array([0.02, 0.011, 0.01]),
        "refit_0": np.array([0.02, 0.01, 0.01]),
        "mask_1": np.array([0.011, 0.02, 0.01]),
        "refit_1": np.array([0.012, 0.02, 0.011]),
    }
    assert evidence(scores, terms) == []
    for name in ("mask_1", "refit_1", "physics"):
        for reduced in ([0.03, 0.014, 0.01], [0.03, 0.04, 0.009], [0.03, 0.04, np.nan]):
            assert evidence({**scores, name: np.array(reduced)}, terms) == [name]
    for name in ("mask_0", "refit_0", "physics"):
        assert evidence({**scores, name: np.array([0.014, 0.04, 0.03])}, terms) == [
            name
        ]


def test_wrong_mechanism_cannot_win_even_with_accurate_predictions(tmp_path):
    r = check(2006, fixed)
    assert r["prediction_passed"] and r["contribution_passed"]
    assert not r["exact"] and not r["passed"] and r["reward"] < 0
    env, steps = rollout(2006, split="validation", policy=fixed)
    assert all("mechanism_recovered" not in json.dumps(s) for s in steps[:-1])
    assert steps[-1]["transition"]["result"]["practice"]["failures"] == ["mechanism"]
    runner = b"r" * 32
    key = tmp_path / "key"
    key.write_bytes(b"e" * 32)
    signed = attest({"version": VERSION, "records": [env.record()]}, runner)
    report = grade(signed, runner, key)
    assert not report["trials"][0]["mechanism_recovered"]
    assert report["gates"]["mechanism_recovered"] == report["accepted"] == 0


def test_structure_is_order_independent_and_checks_input_sets():
    env, _ = rollout(7)
    terms = env.model["terms"][::-1]
    assert recovered(env.seed, terms)
    assert not recovered(env.seed, terms[:1])
    assert not recovered(env.seed, [terms[0], dict(terms[1], inputs=["i", "w"])])
    assert not recovered(env.seed, terms + [dict(terms[0], inputs=["u"])])


def test_revision_cost_follows_structure_across_recalibration():
    base, _ = rollout(1)
    env = Episode(1)
    for action in base.trace[:5]:
        env.step(action)
    learn = base.trace[5]
    term = learn["terms"][0]
    assert env.step(learn)["search_cost"] == 0
    assert (
        env.step({"tool": "learn", "terms": [dict(term, knots=[0.4, 1.2])]})[
            "search_cost"
        ]
        == 0
    )
    for action in base.trace[3:5]:
        env.step(action)
    proposal = {"tool": "learn", "terms": [dict(term, inputs=["d"])]}
    assert env.step(proposal)["search_cost"] == 0.05
    assert env.step(proposal)["search_cost"] == 0
    assert env.step(learn)["search_cost"] == 0
    assert env.step({"tool": "freeze"})["terminated"]
    assert env.metrics["structures"] == 2


def test_signed_test_omits_generator_feedback():
    env, steps = rollout(5, split="test")
    assert env.frozen
    assert "mechanism_recovered" not in json.dumps(steps)


def fixture(actions):
    def request(path, body=None):
        if path == "/server_info":
            return {"served_model_name": "fixture", "revision": "v1"}
        assert path == "/v1/completions"
        assert all(
            key not in body["prompt"]
            for key in ("mechanism_recovered", "true_terms", "cohorts", "plant/")
        )
        return {
            "choices": [{"text": next(actions)}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 1},
        }

    return request


def test_pilot_protocol_recovers_and_counts_failed_episodes():
    env, _ = rollout(6100, split="validation")
    actions = iter(["bad"] + [json.dumps(a) for a in env.trace] + ['{"tool":"stop"}'])
    report = run(
        fixture(actions), model="fixture", revision="v1", start=6100, count=2, budget=18
    )
    first, second = report["trials"]
    assert first["submitted"] and first["malformed"] == first["errors"] == 1
    assert first["output_tokens"] == len(env.trace) + 1
    assert first["input_tokens"] == first["output_tokens"] * 10
    assert second["truncated"] and not second["passed"]
    assert report["summary"]["submitted"] == 1


def test_pilot_enforces_revision_and_budget():
    options = {"model": "fixture", "start": 0, "count": 1, "budget": 1}
    with pytest.raises(ValueError, match="revision"):
        run(fixture(iter([])), revision="different", **options)
    row = run(fixture(iter(["{}"])), revision="v1", **options)["trials"][0]
    assert row["token_exhausted"] and row["truncated"] and row["reward"] < 0
