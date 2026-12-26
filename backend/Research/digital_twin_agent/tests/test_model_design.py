"""Model design is chosen by the proposal, fitted on TRAIN, then replayed unchanged."""
from copy import deepcopy

import pytest

from sievance_calibration.engine import FrozenModel, replay
from sievance_calibration.hybrid import Design
from sievance_calibration.physics import RadiativeShelf
from backend.Research.digital_twin_agent.harness import Bundle, TASKS, Task, audit, build, run_agent
from calibration.tests.synthetic import thermal_batch
from .test_equipment_replay import PLAN as PUMP, TASK as PUMP_TASK, export as pump
from .test_harness import PLAN, TASK, export
from .test_react import PLANNER, scripted

BASE = dict(architecture="physics", correction="none", rationale="Check the two physical heat paths alone.")
SERIAL = dict(architecture="serial", correction="bounded", target="fluid_coupling", unit="1/min",
              feature="fluid_drive", learner="linear", limit=.025, rationale="Test small fluid coupling changes.")
PARALLEL = dict(architecture="parallel", correction="unbounded", unit="K/min", feature="fluid_drive",
                learner="quadratic", rationale="Test an extra heat rate varying with the fluid gap.")
RADIATIVE = ["conductance", "radiative_exchange", "thermal_storage"]


def test_agent_can_choose_an_earlier_physical_design_after_multiple_previews():
    actions = [
        {"tool": "preview", "plan": PLAN},
        {"tool": "preview", "plan": PLAN | dict(design=SERIAL, equations=RADIATIVE)},
        {"tool": "preview", "plan": PLAN | dict(design=PARALLEL)},
        {"tool": "submit", "preview_id": 9, "reason": "Unknown ID"},
        {"tool": "submit", "preview_id": 1, "reason": "Preserve zero heat flow at equilibrium."},
    ]
    prompts = []
    bundle = run_agent(export(range(5)), Task(**TASK), planner=PLANNER, request=scripted(actions, prompts))
    frozen = Bundle.model_validate_json(bundle.model_dump_json())
    candidate = frozen.candidate
    trace = candidate.planner["actions"]
    first, second = (step["observation"] for step in trace[1:3])
    assert "design" in trace[0]["observation"]["error"]
    assert "error" in trace[3]["observation"]
    assert "training_ranges" in prompts[0] and "radiative_exchange" in prompts[0]
    assert "equilibrium_rate_k_per_min" in prompts[2] and "identifiability" in prompts[2]
    assert all("B5" not in prompt for prompt in prompts)
    assert first["max_abs_delta"] <= SERIAL["limit"]
    assert first["equilibrium_rate_k_per_min"] == 0
    assert second["selection_rmse_k"]["hybrid"] < first["selection_rmse_k"]["hybrid"]
    assert candidate.plan.design.architecture == "serial"
    assert candidate.artifact.model.parameters.physics_id == RadiativeShelf.id
    assert candidate.planner["actions"][-1]["action"] == actions[-1]
    result = audit(frozen, export([5]))
    assert result["audit"]["comparison"]["hybrid"]["batches"][0]["max_abs_delta"] <= SERIAL["limit"]


@pytest.mark.parametrize("design", [
    BASE, SERIAL, {k: v for k, v in (SERIAL | {"correction": "unbounded"}).items() if k != "limit"},
    PARALLEL, PARALLEL | {"correction": "bounded", "limit": .1},
])
def test_portable_shelf_replay_respects_proposed_architecture(design):
    bundle = build(export(range(5)), Task(**TASK), PLAN | {"design": design}, planner={})
    model = FrozenModel.model_validate_json(bundle.candidate.artifact.model_dump_json())
    assert model.model.parameters.design == Design(**design)
    assert model.model.selected == ("physics" if design == BASE else "hybrid")
    assert ("ml" not in bundle.candidate.fit_report["comparison"])
    stream = thermal_batch(7).replay_input()
    assert replay(model, stream) == replay(bundle.candidate.artifact, stream)
    before = model.model_dump_json()
    report = audit(bundle, export([5]))["audit"]["comparison"]
    assert before == bundle.candidate.artifact.model_dump_json()
    if "limit" in design:
        assert report["hybrid"]["batches"][0]["max_abs_delta"] <= design["limit"]


def test_validation_changes_neither_fitted_weights_nor_architecture():
    data = export(range(5))
    changed = deepcopy(data)
    for row in changed["observations"]:
        if row["batch_id"] in TASK["selection"] and row["channel"] == "shelf":
            row["value"] += .5
    a, b = [build(x, Task(**TASK), PLAN | dict(design=PARALLEL), planner={}).candidate for x in (data, changed)]
    assert a.artifact.model.parameters == b.artifact.model.parameters
    assert a.fit_report["comparison"] != b.fit_report["comparison"]


@pytest.mark.parametrize("patch", [
    {"limit": -1}, {"limit": None}, {"unit": "K/min"}, {"target": "shelf_channel"},
    {"correction": "unbounded"}, {"architecture": "parallel"}, {"feature": "future_batch"},
    {"rationale": " "}, {"learner": "exec"}, {"target": None}, {"architecture": "physics"},
])
def test_invalid_serial_proposals_fail_closed(patch):
    with pytest.raises(ValueError):
        build(export(range(5)), Task(**TASK), PLAN | {"design": SERIAL | patch}, planner={})


@pytest.mark.parametrize("arch", ["serial", "parallel"])
def test_pump_correction_uses_frozen_weights_with_units(arch):
    design = dict(architecture=arch, feature="Q", learner="linear", rationale="Test flow-dependent bias.",
                  unit="W", correction="bounded", limit=.9)
    if arch == "serial":
        design.update(target="Q", unit="m^3/s", limit=.00003)
    bundle = build(pump(1, 2, bias=.5), TASKS.validate_python(PUMP_TASK), PUMP | {"design": design}, planner={})
    frozen = Bundle.model_validate_json(bundle.model_dump_json())
    assert frozen.candidate.training.delta == frozen.candidate.selection.delta
    scored = audit(frozen, pump(3, bias=.5))["audit"]
    assert scored["physics_rmse"] == pytest.approx(.5)
    assert scored["mean_batch_rmse"] < 1e-5
    assert scored["max_abs_delta"] <= design["limit"]
    assert audit(frozen, pump(3, bias=-1))["status"] == "blocked"


def test_cannot_rewrite_a_fixed_rating_or_override_task_limit():
    for design in (SERIAL | dict(target="eta", feature="Q", unit="1"),
                   PARALLEL | dict(feature="Q", unit="W")):
        with pytest.raises(ValueError):
            build(pump(1, 2), TASKS.validate_python(PUMP_TASK), PUMP | {"design": design}, planner={})
