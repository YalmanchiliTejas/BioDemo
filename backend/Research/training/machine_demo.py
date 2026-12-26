"""Record a synthetic teacher episode through the actual machine tools, without a model server."""
import argparse
import json
from pathlib import Path

from ..digital_twin_agent.data_preprocessing.pipeline import CLEAN
from ..digital_twin_agent.harness import run_agent_from_split
from ..digital_twin_agent.machine_example import example, structure_key
from ..digital_twin_agent.machine import Equipment
from ..digital_twin_agent.structure import StructureKey, unlabeled


def actions(plan):
    yield {"tool": "get_training_validation_test_data"}
    yield {"tool": "inspect_equipment"}
    yield {"tool": "profile_signals"}
    yield {"tool": "define_machine", "machine": plan["machine"]}
    yield {"tool": "define_modeling_tasks", "tasks": plan["tasks"]}
    yield {"tool": "catalog"}
    yield {"tool": "propose_equations", "graph": plan["graph"]}
    yield {"tool": "check_physics"}
    yield {"tool": "identify_gaps"}
    yield {"tool": "propose_hybrid", "retained": {"transfer": "Measure the fixed contact baseline first."}}
    yield {"tool": "assemble_twin"}
    yield {"tool": "preview"}
    yield {"tool": "lobo_summary"}
    yield {"tool": "propose_hybrid", "hybrids": plan["hybrids"]}
    yield {"tool": "assemble_twin"}
    yield {"tool": "preview"}
    yield {"tool": "submit", "preview_id": 2,
           "reason": "Bounded contact improves both probes on validation and preserves signed energy exchange."}


def record(directory: Path):
    goal, plan, manifest = example(directory)
    labels = StructureKey.model_validate(structure_key())
    public_goal = dict(goal, equipment=unlabeled(Equipment.model_validate(goal["equipment"])).model_dump(
        mode="json", exclude_none=True))
    rows = []
    teacher = actions(plan)

    def demonstrate(prompt):
        action = next(teacher)
        rows.append(dict(prompt=prompt, completion=json.dumps(action, separators=(",", ":")),
                         source="synthetic_teacher", equipment_id=goal["equipment_id"], manifest_id=manifest))
        return action

    bundle = run_agent_from_split(goal, manifest_id=manifest, clean_file=directory/"split"/CLEAN,
                                  planner={"source": "demonstration"}, demonstration=demonstrate)
    if not labels.compare(bundle.candidate.plan)["passed"]:
        raise ValueError("Reject a teacher demonstration with the wrong machine structure.")
    trace = bundle.candidate.planner["actions"]
    for item in trace:
        if "error" in item.get("observation", {}):
            raise ValueError(f"Teacher action failed: {item}")
    a, b = [item["observation"]["validation"]["rmse"] for item in trace if item["action"]["tool"] == "preview"]
    if not all(b[tag] < a[tag] and b[tag] <= goal["equipment"]["channels"][tag]["tolerance"] for tag in b):
        raise ValueError("Validation does not support the proposed demonstration.")
    with (directory/"agent-goal.json").open("x") as stream:
        json.dump(public_goal, stream, indent=2)
    private = directory/"private"
    private.mkdir(exist_ok=True)
    with (private/"structure.json").open("x") as stream:
        stream.write(labels.model_dump_json(indent=2) + "\n")
    with (directory/"demonstration.jsonl").open("x") as stream:
        for row in rows:
            stream.write(json.dumps(row, allow_nan=False) + "\n")
    with (directory/"candidate.json").open("x") as stream:
        stream.write(bundle.model_dump_json(indent=2) + "\n")
    return bundle


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    result = record(args.directory)
    print(json.dumps(dict(candidate_id=result.candidate_id, steps=len(result.candidate.planner["actions"]),
                          manifest_id=result.candidate.planner["manifest_id"], status="synthetic_demonstration")))
