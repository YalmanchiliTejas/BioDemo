import json
import unittest
from copy import deepcopy

import pytest

from backend.Research.rl_environment.discovery.bench import Episode, check_term
from backend.Research.rl_environment.discovery.episodes import rollout
from backend.Research.rl_environment.discovery.grading import grade
from backend.Research.rl_environment.discovery.reference import reference
from backend.Research.rl_environment.discovery.splits import VERSION, Identity
from backend.Research.rl_environment.twin.curriculum_provenance import attest


def replay(seed, actions):
    e = Episode(seed)
    history = [e.step(a) for a in actions]
    return e, history


def example(seed):
    e = Episode(seed)
    history = []

    def send(**a):
        out = e.step(a)
        history.append(out)
        return out

    reference(e.observe(), send)
    return e, history


class Check(unittest.TestCase):
    def test_synthetic_choices(self):
        for seed, count in ((0, 0), (1, 1), (4, 1), (7, 2)):
            e, h = example(seed)
            self.assertTrue(h[-1]["result"]["practice"]["accepted"])
            self.assertEqual(len(e.model["terms"]), count)
            self.assertTrue(h[-1]["done"])
            self.assertEqual(e.metrics["rows"], 324)
            self.assertLess(h[-1]["result"]["practice"]["work_j"], 1.0e-7)
            self.assertIn("effect", h[-1]["result"]["practice"]["by_case"])
            self.assertEqual(len(h[-1]["result"]["practice"]["by_case"]), 10)
            with self.assertRaises(ValueError):
                e.step({"tool": "inspect"})
            json.dumps(h, allow_nan=False)

    def test_alignment_structure_and_invalidation(self):
        base, _ = example(1)
        seq = deepcopy(base.trace[:5])
        seq[1]["lead"] = 1 - seq[1]["lead"]
        e, _ = replay(1, seq)
        self.assertEqual(e.stage, "audit")
        self.assertTrue(e.step({"tool": "freeze"})["error"])
        seq = deepcopy(base.trace[:5])
        laws = seq[2]["laws"]
        if "spring" in laws:
            laws.remove("spring")
        else:
            laws.append("spring")
        e, _ = replay(1, seq)
        self.assertEqual(e.stage, "assemble")
        e, _ = replay(1, base.trace[:-1])
        self.assertEqual(e.stage, "ready")
        e.step(base.trace[2])
        self.assertTrue(e.step({"tool": "freeze"})["error"])

    def test_rank_and_inputs(self):
        base, _ = example(1)
        e, _ = replay(1, base.trace[:5])
        term = base.trace[5]["terms"][0]
        out = e.step({"tool": "learn", "terms": [term, term]})
        self.assertIn("unidentifiable", out["error"])
        self.assertTrue(e.step({"tool": "freeze"})["error"])
        with self.assertRaises(ValueError):
            check_term(dict(term, inputs=["future"]))
        self.assertTrue(e.step({"tool": "read", "batch": "ood"})["error"])

    def test_more_data_costs_more_at_equal_action_count(self):
        base, _ = example(1)
        a, x = replay(1, [{"tool": "read", "batch": "B0"}] + base.trace)
        b, y = replay(1, [{"tool": "read", "batch": "B2"}] + base.trace)
        self.assertEqual(a.frozen, b.frozen)
        self.assertAlmostEqual(
            sum(t["base_reward"] for t in x), sum(t["base_reward"] for t in y)
        )
        self.assertGreater(sum(t["reward"] for t in x), sum(t["reward"] for t in y))

    def test_authenticated_replay_and_ekf(self):
        base, _ = example(1)
        _e, h = replay(
            1,
            base.trace[:-1]
            + [{"tool": "estimator", "method": "ekf"}, {"tool": "freeze"}],
        )
        self.assertTrue(h[-1]["result"]["practice"]["accepted"])

    def test_limits(self):
        e, h = replay(1, [{"tool": "inspect"}] * 18)
        self.assertTrue(e.done)
        self.assertAlmostEqual(sum(t["reward"] for t in h), -2.09)
        self.assertEqual(e.record()["artifact"], None)


def test_signed_replay_version_limits_campaign_and_split(tmp_path):
    key = b"R" * 32
    file = tmp_path / "evaluator"
    file.write_bytes(b"V" * 32)
    env, _steps = rollout(0, split="validation")
    short, _ = rollout(1, split="validation", max_steps=2)
    batch = {"version": VERSION, "records": [env.record(), short.record()]}
    signed = attest(batch, key)
    changed = deepcopy(signed)
    changed["records"][0]["metrics"]["cpu_s"] = 100
    with pytest.raises(ValueError, match="signature"):
        grade(changed, key, file)
    for field in ("artifact", "metrics"):
        edit = deepcopy(batch)
        if field == "artifact":
            edit["records"][0][field] = "{}"
        else:
            edit["records"][0][field]["fits"] += 1
        with pytest.raises(ValueError, match="replay"):
            grade(attest(edit, key), key, file)
    report = grade(signed, key, file)
    assert report == grade(signed, key, file)
    assert report["total"] == 2 and not report["trials"][1]["accepted"]
    assert set(report["trials"][0]["cohorts"]) == {"acceptance", "final"}
    with pytest.raises(ValueError, match="already belongs"):
        grade(attest(dict(batch, records=[short.record()]), key), key, file)
    with pytest.raises(ValueError, match="evaluation identity"):
        grade(attest(dict(batch, records=[rollout(0)[0].record()]), key), key, file)
    assert {Identity(s, 0).seed for s in ("train", "validation", "test")} == {
        0,
        1000000,
        2000000,
    }
    with pytest.raises(ValueError):
        Identity("train", 1000000)


def test_no_read_no_audit_and_no_automatic_clock_answer():
    base, _ = example(1)
    e = Episode(1)
    assert e.step(base.trace[1])["error"]
    e.step(base.trace[0])
    edited = deepcopy(base.trace[1])
    edited["sample"]["current"] += 0.01
    assert e.step(edited)["error"]
    assert e.stage == "audit"
    assert not e.step(base.trace[1])["error"]
    e.reset()
    assert e.step(base.trace[1])["error"]


def test_public_budget_and_splits():
    e, steps = rollout(1, max_steps=2)
    assert len(steps) == 2 and steps[-1]["observation"]["remaining"] == 1
    assert steps[-1]["transition"]["truncated"]
    assert sum(t["transition"]["reward"] for t in steps) < -2.0
    assert not any(
        s in json.dumps(steps)
        for s in ("acceptance", "cohorts", "truth", "plant/", "holdout")
    )
    e = Episode(1, max_fits=1)
    ref, _ = example(1)
    for a in ref.trace[:4]:
        out = e.step(a)
    assert "budget" in out["error"] and out["fits_left"] == 0
    assert e.model is None and e.step({"tool": "freeze"})["error"]
    assert e.step({"tool": "read", "start": float("nan")})["error"]


@pytest.mark.parametrize("basis", ["spline", "rbf", "sigmoid", "bernstein"])
def test_agent_can_propose_features_and_fit_real_coefficients(basis):
    base, _ = example(1)
    e, _ = replay(1, base.trace[:5])
    term = {"port": "i", "inputs": ["i"], "basis": basis, "knots": [0.5, 1.25, 2.0]}
    out = e.step({"tool": "learn", "terms": [term]})
    assert not out["error"]
    assert set(out["result"]["nrmse"]) == {"physics", "mask_0", "full"}
    assert all(f["held"] not in f["trained"] for f in out["result"]["folds"])
    assert out["result"]["peak_j"] < 1.0e-7
