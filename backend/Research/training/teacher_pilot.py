"""Export three scripted synthetic teacher trajectories for local replay and inspection."""

import argparse
import json
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

from ..digital_twin_agent.data_preprocessing.pipeline import CLEAN
from ..digital_twin_agent.machine import Equipment
from ..digital_twin_agent.machine_example import example, structure_key
from ..digital_twin_agent.structure import unlabeled
from ..rl_environment.grpo import EquipmentSplit
from ..rl_environment.grpo_demo import fixture
from .curriculum import _record, _teacher
from .inputs import Dataset, TeacherEpisode, sha
from .machine_demo import actions


def _chamber(path):
    goal, plan, manifest = example(path, runs=26)
    goal["equipment"] = unlabeled(Equipment.model_validate(goal["equipment"])).model_dump(
        mode="json", exclude_none=True)
    reference = dict(plan, hybrids={}, retained={"transfer": "Use nominal contact."})
    rule = dict(name="unpowered", rates={"shelf_probe": 500, "wall_probe": 750},
                lower=-150, upper=150, set_controls={"heater": 0})
    rubric = dict(goal=goal, structure=structure_key(), reference=reference,
                  archetype="thermal_coupling", rules=[rule])
    return rubric, plan, dict(manifest_id=manifest, clean_file=path/"split"/CLEAN)


def _episode(case, root, inventory):
    with TemporaryDirectory() as tmp:
        if case == "chamber":
            rubric, plan, inputs = _chamber(Path(tmp))
        else:
            rubric, plan, inputs = fixture(Path(tmp), include_idle=case == "meter")
        clean = Path(case)/CLEAN
        (root/clean).parent.mkdir(parents=True)
        copyfile(inputs["clean_file"], root/clean)  # Keep sealed evaluation data out of the export.

    rubric["partitions"] = inventory
    steps = list(actions(plan))
    reason = None
    if case == "missing-idle":
        reason = ("Zero power is inside the documented command range but absent from training. "
                  "Collect idle measurements before extrapolating to zero.")
        steps = steps[:3] + [dict(tool="halt_with_reason", reason=reason)]
    else:
        for step in steps:
            if step["tool"] == "identify_gaps":
                step["tool"] = "analyze_residuals"
            if case == "meter" and "retained" in step:
                step["retained"] = {"power": "Check the documented unity response first."}
        if case == "meter":
            steps[-1]["reason"] = ("The bounded correction reduces validation error relative to unity "
                                   "gain and accounts for the repeatable meter discrepancy.")
    return TeacherEpisode(manifest_id=inputs["manifest_id"], clean_file=clean, rubric=rubric,
                          source="synthetic_script", actions=steps, reviewed_halt=reason)


def _review(row, turns):
    # Check the stated decision against observations visible before the terminal action.
    observations = [json.loads(line.removeprefix("Observation "))
                    for line in turns[-1][0].splitlines() if line.startswith("Observation ")]
    evidence = dict(manifest_id=row.manifest_id, equipment_id=row.rubric.goal.equipment_id,
                    actions=len(turns), training_runs=observations[0]["training_runs"],
                    selection_runs=observations[0]["selection_runs"])
    if row.reviewed_halt:
        low = observations[1]["channels"]["command"]["bounds"][0]
        observed = observations[2]["command"]["min"]
        if low != 0 or observed <= 0:
            raise ValueError("The reported zero-command coverage gap is unsupported.")
        return dict(evidence, outcome="evidence_halt", reason=row.reviewed_halt,
                    documented_min_w=low, training_min_w=observed)
    previews = [o for o in observations if "preview_id" in o]
    baseline, hybrid = [o["validation"]["rmse"] for o in previews]
    policy = previews[-1]["selection_policy"]
    compared = {key: {k: learner[k] for k in ("selected", "basis", "trials")}
                for key, learner in policy["indirect"].items()}
    design = next(a["hybrids"] for a in row.actions if "hybrids" in a)
    physics = next(o for o in observations if "knowledge" in o)
    workflow = [
        {"goal": observations[0]["task"]},
        {"inputs_and_outputs": next(o["proposed_roles"] for o in observations if "proposed_roles" in o)},
        {"knowledge": physics["knowledge"]},
        {"formulation": next(o["nodes"] for o in observations if "nodes" in o)},
        {"missing_terms": physics["gaps"]},
        {"learner_proposal": design},
        {"fit": [o["training"]["rmse"] for o in previews]},
        {"validation": [baseline, hybrid], "indirect_trials": compared},
        {"submission": row.actions[-1], "deployed": False},
    ]
    lobo = next(o for o in observations if o.get("scope") == "training_physics_only")
    if (row.actions[-1]["preview_id"] != 2 or not baseline or baseline.keys() != hybrid.keys()
            or not all(hybrid[tag] < baseline[tag] for tag in baseline)):
        raise ValueError("The submitted preview must improve every validation output.")
    return dict(evidence, outcome="passed_private_gates", lobo=lobo, workflow=workflow,
                physics_validation_rmse=baseline, hybrid_validation_rmse=hybrid)


def export(directory: Path):
    """Write portable trusted episodes and the reconstructed policy-visible examples."""
    directory.mkdir(mode=0o700, parents=True, exist_ok=False)
    private = directory/"private"
    private.mkdir(mode=0o700)
    inventory = EquipmentSplit(train=["bench", "SYN-CHAMBER"])
    (directory/"partitions.json").write_text(inventory.model_dump_json(indent=2) + "\n")
    teachers = private/"teachers.jsonl"
    public = directory/"actions.jsonl"
    with teachers.open("x") as stream:
        for case in ("meter", "chamber", "missing-idle"):
            stream.write(_episode(case, private, inventory).model_dump_json() + "\n")
    results = []
    with teachers.open() as episodes, public.open("x") as examples:
        for line in episodes:
            row = TeacherEpisode.model_validate_json(line)
            row = row.model_copy(update={"clean_file": private/row.clean_file})
            turns = _teacher(row, max_steps=24)
            results.append(_review(row, turns))
            _record(examples, row, turns, row.source)
    dataset = Dataset(public, "sft", inventory)
    report = dict(scope="Scripted synthetic pilot only. The two meter cases share histories. "
                        "Keep all examples together in training. No human sign-off or policy training.",
                  episodes=len(results), submissions=sum(r["outcome"] == "passed_private_gates" for r in results),
                  evidence_halts=sum(r["outcome"] == "evidence_halt" for r in results),
                  production_cold_start_minimum=300, teachers_sha256=sha(teachers),
                  actions=dataset.receipt(), results=results)
    (directory/"report.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="New pilot directory")
    print(json.dumps(export(parser.parse_args().directory), indent=2))
