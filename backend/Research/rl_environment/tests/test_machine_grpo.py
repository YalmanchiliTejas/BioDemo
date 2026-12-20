"""Black-box practice episodes, hard failures, hidden evidence and GRPO batch semantics."""
import io
import json

import pytest

from backend.Research.digital_twin_agent import harness
from backend.Research.digital_twin_agent.indirect_example import bench
from backend.Research.rl_environment.grpo import EquipmentSplit, gated_reward, normalize_group, summarize
from backend.Research.rl_environment.grpo_demo import fixture, script
from backend.Research.rl_environment.machine_grpo import MachineGrader, Rubric


def test_hard_gate_and_impossible_floor():
    def reward(q, failures=()):
        return gated_reward(q, .5, margin=.01, failures=failures)

    assert reward(.51) == reward(.4) == reward(1, ["physics"]) == 0
    assert reward(.75) == .5 and reward(1) == 1.
    for invalid in [float("nan"), 1.1, -1]:
        with pytest.raises(ValueError):
            reward(invalid)
    with pytest.raises(ValueError, match="Exclude"):
        gated_reward(1., .99, margin=.01, failures=[])


def test_group_filter_before_normalization():
    for rewards, reason in [([0,0], "all_failed"), ([.1,.1], "no_signal")]:
        result = normalize_group(rewards)
        assert not result["keep"] and result["dropped"] == reason and result["advantages"] == []
    valid = normalize_group([0, 0, .3, .8])
    assert valid["keep"] and sum(valid["advantages"]) == pytest.approx(0)
    assert max(valid["advantages"][:2]) < 0
    for invalid in [[1], [0, float("nan")], [-1, .5]]:
        with pytest.raises(ValueError):
            normalize_group(invalid)


def test_fixed_partitions_and_roles(tmp_path):
    r, _, _ = fixture(tmp_path)
    with pytest.raises(ValueError, match="one partition"):
        EquipmentSplit(train=["bench"], validation=["bench"])
    with pytest.raises(ValueError, match="held-out"):
        Rubric(**dict(r, partitions={"train":["other"], "test":["bench"]}))
    with pytest.raises(ValueError, match="bounded controls"):
        Rubric(**dict(r, rules=[dict(r["rules"][1], set_controls={"meter": 1})]))
    del r["goal"]["equipment"]["channels"]["meter"]["tolerance"]
    with pytest.raises(ValueError, match="tolerance"):
        Rubric(**r)


def test_group_grades_actual_react_without_sealed_evidence(tmp_path):
    r, plan, inputs = fixture(tmp_path)
    # Remove evaluator access. All scoring must work from development alone.
    (tmp_path/"split"/"evaluator").rename(tmp_path/"not-mounted")
    grader = MachineGrader(r, **inputs)
    assert len(grader.public.task.selection) == 3
    assert "batch-24" not in json.dumps(grader.public.export)
    prompts, log = [], io.StringIO()
    result = grader.run_group([script(plan, prompts), script(r["reference"])], revision="frozen", log=log)
    assert result == json.loads(log.getvalue()) and result["keep"]
    assert result["fault_challenges"] == 1
    success, fail = result["rollouts"]
    assert 0 < success["reward"] <= 1 and not success["failures"]
    assert min(x["meter"] for x in success["ablations"]["power"].values()) > .005
    assert not fail["reward"] and "reference_floor" in fail["failures"]
    assert result["advantages"][0] > 0 > result["advantages"][1]
    for secret in ("physics/idle", "rated_band", "batch-24", "batch-31", "Use the rated unity response."):
        assert all(secret not in prompt for prompt in prompts)


def test_idle_intervention_blocks_inaccurate_extrapolation(tmp_path):
    r, plan, inputs = fixture(tmp_path, include_idle=False)
    result = MachineGrader(r, **inputs).run_group([script(plan), script(r["reference"])], revision="demo")
    good_fit = result["rollouts"][0]
    assert good_fit["quality"] > .9 and good_fit["failures"] == ["physics/idle"]
    assert not good_fit["reward"] and result["dropped"] == "all_failed"
    assert summarize([result])[0]["counts"]["failure/physics/idle"] == 1


def test_impossible_reference_and_practice_overlap(tmp_path):
    r, _, inputs = fixture(tmp_path)
    with pytest.raises(ValueError, match="three validation"):
        MachineGrader(dict(r, practice_batches=2), **inputs)
    _, _, exact = bench(tmp_path/"exact", lambda x: 0.)
    with pytest.raises(ValueError, match="Exclude"):
        MachineGrader(r, **exact)
    with pytest.raises(ValueError, match="manifest"):
        MachineGrader(r, **dict(inputs, manifest_id="0"*64))


def test_shortcuts_and_sampler_outage(tmp_path):
    r, plan, inputs = fixture(tmp_path)
    grader = MachineGrader(r, **inputs)
    attempts = [lambda _: '{"tool":"submit","preview_id":1,"reward":1,"reason":"ok"}',
                lambda _: '{"tool":"audit","file":"evaluator/final_test.json"}',
                lambda _: '{"tool":"stop"}', lambda _: 'NaN']
    result = grader.run_group(attempts, revision="frozen", max_steps=3)
    assert result["dropped"] == "all_failed" and all(not t["reward"] for t in result["rollouts"])

    def outage(prompt):
        raise ValueError("inference outage")

    with pytest.raises(RuntimeError, match="Sampler failed"):
        grader.run_group([outage, script(plan)], revision="demo")


def test_frozen_gate_ignores_candidate_provided_selection_metrics(tmp_path):
    r, _, inputs = fixture(tmp_path)
    grader = MachineGrader(r, **inputs)
    grade = grader._grade(harness.Bundle.freeze(grader.reference.model_copy(update={"selection": {"rmse": {"meter": 0}}})))
    assert grade["reward"] == 0 and "reference_floor" in grade["failures"]



def test_coupled_machine_with_private_power_balance(tmp_path):
    from backend.Research.digital_twin_agent.machine_example import example

    goal, plan, manifest = example(tmp_path, runs=26)
    reference = dict(plan, hybrids={}, retained={"transfer": "Use nominal contact."})
    # At zero commanded heat only room exchange can change total stored heat.
    rule = dict(name="unpowered", rates={"shelf_probe": 500, "wall_probe": 750},
                lower=-150, upper=150, set_controls={"heater": 0})
    rubric = dict(goal=goal, reference=reference, partitions={"train": [goal["equipment_id"]]},
                  archetype="thermal_coupling", rules=[rule])
    with pytest.raises(ValueError, match="each output"):
        Rubric(**dict(rubric, rules=[dict(rule, rates={"shelf_probe":500})]))
    grader = MachineGrader(rubric, manifest_id=manifest, clean_file=tmp_path/"split/development/clean.json")
    group = grader.run_group([script(plan), script(reference)], revision="demo")
    assert group["keep"] and group["fault_challenges"] == 0
    hybrid, nominal = group["rollouts"]
    assert hybrid["reward"] > .99 and nominal["reward"] == 0
    for gains in hybrid["ablations"]["transfer"].values():
        assert gains["wall_probe"] > .005 and gains["shelf_probe"] > .005


def test_no_update_for_repeated_successful_policy(tmp_path):
    r, plan, inputs = fixture(tmp_path)
    group = MachineGrader(r, **inputs).run_group([script(plan), script(plan)], revision="frozen")
    assert group["dropped"] == "no_signal" and not group["advantages"]
    assert all(item["reward"] > 0 for item in group["rollouts"])
