"""Exercise label privacy and machine-wide and submodel-level structure gates."""
from copy import deepcopy
import json

import pytest

from backend.Research.digital_twin_agent.harness import MachineGoal
from backend.Research.digital_twin_agent.machine import MachinePlan
from backend.Research.digital_twin_agent.machine_example import _goal, _plan, structure_key
from backend.Research.digital_twin_agent.structure import StructureKey
from backend.Research.rl_environment.grpo_demo import fixture, script
from backend.Research.rl_environment.machine_grpo import MachineGrader


def test_correct_replay_cannot_hide_wrong_roles(tmp_path):
    rubric, plan, inputs = fixture(tmp_path)
    grader = MachineGrader(rubric, **inputs)
    wrong = deepcopy(plan)
    # The same numerical graph and input values give identical fits for either classification.
    wrong["machine"].update(controls=[], disturbances=["command"])
    good_prompts, bad_prompts = [], []
    result = grader.run_group([script(plan, good_prompts), script(wrong, bad_prompts)], revision="demo")
    good, bad = result["rollouts"]
    assert good["reward"] > 0 and all(good["structure"]["groups"].values())
    assert bad["reward"] == 0 and set(bad["failures"]) == {"structure/controls", "structure/disturbances"}
    assert good["steps"] == bad["steps"] and not bad["invalid_actions"]
    assert good_prompts[:3] == bad_prompts[:3]
    assert all("Role conflicts" not in prompt and '"role":' not in prompt and '"tolerance":' not in prompt
               for prompt in bad_prompts)
    assert result["advantages"][1] < 0


def test_changing_private_key_cannot_change_policy_observations(tmp_path):
    rubric, plan, inputs = fixture(tmp_path)
    prompts = []
    for tol in (.25, .31415927):
        rubric["structure"]["tolerances"]["meter"] = tol
        grader = MachineGrader(rubric, **inputs)
        assert all(c.role is None and c.tolerance is None for c in grader.public.task.equipment.channels.values())
        trace = []
        grader.run_group([script(plan, trace), lambda _: '{"tool":"stop"}'], revision="demo")
        prompts.append(trace)
    assert len(prompts[0]) == 10 and prompts[0] == prompts[1]


def test_component_roles_and_arbitrary_observed_state_names():
    key = StructureKey.model_validate(structure_key())
    key.checked_equipment(MachineGoal.model_validate(_goal()))
    renamed = json.loads(json.dumps(_plan()).replace('"shelf_t"', '"x_1"').replace('"shelf"', '"plate"'))
    assert key.compare(MachinePlan.model_validate(renamed))["passed"]
    # Same machine-level sets, different subsystem attribution.
    wrong = structure_key()
    wrong["submodels"]["wall"]["controls"] = ["heater"]
    report = StructureKey.model_validate(wrong).compare(MachinePlan.model_validate(_plan()))
    assert report["submodels"]["shelf"]["controls"]
    assert not report["submodels"]["wall"]["controls"] and not report["passed"]
    swapped = _plan()
    swapped["machine"]["outputs"].update(shelf_probe="wall_t", wall_probe="shelf_t")
    assert not key.compare(MachinePlan.model_validate(swapped))["groups"]["states"]


def test_hidden_states_and_unknown_disturbances_are_distinct():
    raw = structure_key()
    part = raw["submodels"]["wall"]
    part["states"].append(dict(unit="K", latent="liner_temperature"))
    part["unknown_disturbances"] = ["draft"]
    key = StructureKey.model_validate(raw)
    key.checked_equipment(MachineGoal.model_validate(_goal()))
    plan = _plan()
    assert not key.compare(MachinePlan.model_validate(plan))["groups"]["states"]
    plan["machine"]["states"]["liner_temperature"] = dict(unit="K", initial=290, source="drawing")
    plan["tasks"]["wall_balance"]["states"].append("liner_temperature")
    plan["machine"]["unknown_disturbances"] = {"draft":"Unmeasured heat loss"}
    assert not key.compare(MachinePlan.model_validate(plan))["groups"]["disturbances"]
    plan["tasks"]["wall_balance"]["unknown_disturbances"] = ["draft"]
    assert key.compare(MachinePlan.model_validate(plan))["passed"]


@pytest.mark.parametrize("bad", ["revision", "missing", "overlap", "unit", "output"])
def test_private_annotation_rejects_invalid_labels(bad):
    r = structure_key()
    if bad == "revision":
        r["equipment_revision"] = "wrong"
    elif bad == "missing":
        r["submodels"]["shelf"]["controls"] = []
    elif bad == "overlap":
        r["submodels"]["wall"]["disturbances"].append("heater")
    elif bad == "unit":
        r["submodels"]["shelf"]["states"][0]["unit"] = "W"
    else:
        r["submodels"]["wall"]["outputs"].append("shelf_probe")
    with pytest.raises(ValueError):
        StructureKey.model_validate(r).checked_equipment(MachineGoal.model_validate(_goal()))


def test_legacy_trace_with_answer_labels_cannot_be_reused_for_sft():
    from backend.Research.training.inputs import Demonstration

    row = dict(equipment_id="chamber", manifest_id="a"*64, completion='{"tool":"inspect_equipment"}',
               source="demo", prompt="Observation " + json.dumps(_goal()["equipment"]))
    with pytest.raises(ValueError, match="private channel labels"):
        Demonstration(**row)
