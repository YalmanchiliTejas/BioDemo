"""Run a synthetic machine-scoring smoke test with scripted JSON completions."""
import argparse
import json
from pathlib import Path

from ..digital_twin_agent.indirect_example import bench
from .grpo import summarize
from .machine_grpo import MachineGrader


def fixture(path, *, include_idle=True):
    goal, plan, inputs = bench(path, include_idle=include_idle)
    goal["equipment"]["channels"]["command"]["bounds"] = [0, 100]
    for channel in goal["equipment"]["channels"].values():
        channel.pop("role", None)
        channel.pop("tolerance", None)
    structure = dict(equipment_id="bench", equipment_revision="v1", tolerances={"meter": .25},
                     submodels={"driver": dict(controls=["command"], disturbances=[], states=[], outputs=["meter"])})
    reference = dict(plan, hybrids={}, retained={"power": "Use the rated unity response."})
    rubric = dict(goal=goal, structure=structure, reference=reference, partitions={"train": ["bench"]},
                  archetype="nonlinear_meter", rules=[
                      dict(name="rated_band", terms={"meter": 1, "command": -1}, lower=-3, upper=3),
                      dict(name="idle", terms={"meter": 1}, set_controls={"command": 0}, lower=-1, upper=1),
                  ])
    return rubric, plan, inputs


def script(plan, prompts=None):
    actions = iter([
        dict(tool="get_training_validation_test_data"),
        dict(tool="inspect_equipment"),
        dict(tool="define_machine", machine=plan["machine"]),
        dict(tool="define_modeling_tasks", tasks=plan["tasks"]),
        dict(tool="propose_equations", graph=plan["graph"]),
        dict(tool="analyze_residuals"),
        dict(tool="propose_hybrid", hybrids=plan["hybrids"], retained=plan.get("retained", {})),
        dict(tool="assemble_twin"), dict(tool="preview"),
        dict(tool="submit", preview_id=1, reason="Select the checked preview."),
    ])

    def sample(prompt):
        if prompts is not None:
            prompts.append(prompt)
        return json.dumps(next(actions, {"tool": "stop"}))

    return sample


def demo(path):
    rubric, plan, inputs = fixture(path)
    grader = MachineGrader(rubric, **inputs)
    sparse, proposal, data = fixture(path/"unseen-idle", include_idle=False)
    sparse["archetype"] = "unseen_idle"
    extrapolation = MachineGrader(sparse, **data)
    with (path/"groups.jsonl").open("x") as stream:
        groups = [
            grader.run_group([script(plan), script(rubric["reference"])], revision="scripted-demo", log=stream),
            extrapolation.run_group([script(proposal), script(sparse["reference"])],
                                    revision="scripted-demo", log=stream),
        ]
    return summarize(groups)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    print(json.dumps(demo(parser.parse_args().directory)))
