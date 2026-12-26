import json
from math import exp

import pytest

from backend.Research.digital_twin_agent.harness import Bundle, EquationTask, audit, build, run_agent
from backend.Research.digital_twin_agent.inkling import DEFAULT_MODEL

TASK = EquationTask(
    use="equation_replay", family="tablet press", target="density", output_unit="fraction",
    equipment_id="SYN-1", equipment_revision="r1", decision="Check synthetic density replay",
    max_mean_batch_rmse=0.01, horizon="whole_batch", train=["run1"], selection=["run2"],
    reserved=["run3"], suspected_faults=[],
)
PLAN = {"equation": "heckel", "inputs": {"P": "pressure", "K": "slope", "A": "intercept"}}
PLANNER = {"model": DEFAULT_MODEL, "revision": "a"*40}


def export(*indices):
    observations, segments = [], []
    for index in indices:
        ids = {"batch_id": f"run{index}", "equipment_id": "SYN-1"}
        segments.append(dict(**ids, method="historian_batch_id"))
        for tick in range(4):
            pressure = 4*index + tick
            for tag, unit, value in (("pressure", "Pa", pressure), ("slope", "1/Pa", 0.1),
                                     ("intercept", "1", 0.2), ("density", "fraction", 1-exp(-0.1*pressure-0.2))):
                observations.append(dict(**ids, channel=tag, unit=unit, value=value,
                                         timestamp=f"2025-01-0{index}T00:00:0{tick}Z",
                                         source=[dict(document_id="d", line=pressure, column=tag)]))
    return dict(schema="sievance.simulation_dataset.v1", ready=True, counts={"observations": len(observations)},
                synthetic=True, site_id="x", evidence_scope="test", segments=segments,
                sources=[dict(document_id="d", sha256="c"*64)], observations=observations)


def scripted(actions, prompts):
    stream = iter(actions)

    def request(path, body=None):
        if path == "/server_info":
            return {"model_path": DEFAULT_MODEL, "revision": PLANNER["revision"]}
        prompts.append(body["prompt"])
        return {"choices": [{"text": json.dumps(next(stream))}], "usage": {"completion_tokens": 32}}

    return request


def test_agent_revises_and_audits_nonthermal_candidate():
    prompts = []
    server = scripted([
        "bad action",
        {"tool": "catalog"},
        {"tool": "calculate", "equation": "heckel", "values": {"P": 2, "K": 0.1, "A": 0.2},
         "units": {"P": "Pa", "K": "1/Pa", "A": "1"}},
        {"tool": "preview", "plan": PLAN | {"equation": "unknown"}},
        {"tool": "preview", "plan": PLAN},
        {"tool": "submit"},
    ], prompts)
    bundle = run_agent(export(1, 2), TASK, planner=PLANNER, request=server)
    assert "JSON object" in prompts[1]
    assert "kawakita" in prompts[2] and "0.3296" in prompts[3]
    assert "callable equation" in prompts[4] and "selection_rmse" in prompts[5]
    assert all("run3" not in text for text in prompts)
    frozen = Bundle.model_validate_json(bundle.model_dump_json())
    assert len(frozen.candidate.planner["actions"]) == 6
    assert audit(frozen, export(3))["status"] == "review_required"
    faulty = export(3)
    faulty["observations"][-1]["value"] = 0
    assert audit(frozen, faulty)["status"] == "blocked"


def test_failed_revision_invalidates_prior_preview():
    actions = [{"tool": "preview", "plan": PLAN}, {"tool": "preview", "plan": {}}, {"tool": "submit"}]
    with pytest.raises(ValueError, match="step budget"):
        run_agent(export(1, 2), TASK, planner=PLANNER, max_steps=3, request=scripted(actions, []))


def test_stop_and_split_checks():
    with pytest.raises(ValueError, match="Agent stopped"):
        run_agent(export(1, 2), TASK, planner=PLANNER, request=scripted([{"tool": "stop"}], []))
    with pytest.raises(ValueError, match="reserved"):
        run_agent(export(1, 2, 3), TASK, planner=PLANNER, request=scripted([], []))
    with pytest.raises(ValueError, match="distinct"):
        build(export(1, 2), TASK, PLAN | {"inputs": PLAN["inputs"] | {"A": "density"}}, planner={})
    bad = export(1, 2)
    bad["observations"][0]["unit"] = "kPa"
    with pytest.raises(ValueError, match="Pa"):
        build(bad, TASK, PLAN, planner={})
