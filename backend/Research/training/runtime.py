"""Executable stages for local machine-twin checkpoints and external data."""
import json
from pathlib import Path

import torch
from sievance_calibration.data import digest

from ..digital_twin_agent import harness
from ..digital_twin_agent.structure import unlabeled
from ..digital_twin_agent.data_preprocessing.evaluation import verified_final
from ..rl_environment.machine_grpo import MachineGrader
from .inputs import load_inputs
from .policy import Policy, fingerprint, grpo_step, step


def _save(path, payload):
    with path.open("x", encoding="utf8") as f:
        json.dump(payload, f, allow_nan=False, indent=2)


def _sft(policy, optimizer, data):
    total = 0.
    for row in data.rows():
        loss = -policy.log_probs(policy.target(row)).mean()
        if not torch.isfinite(loss):
            raise ValueError("Non-finite SFT loss.")
        total += loss.item()
        loss.backward()
        step(policy, optimizer)
    return dict(updates=data.count, mean_action_nll=total/data.count)


def _sampler(policy, trace):
    def sample(prompt):
        text, turn = policy.generate(prompt, stochastic=True)
        trace.append(turn)
        return text
    return sample


def _grpo(policy, optimizer, data, args, log, reference, version):
    updates = kept = 0
    for row in data.rows():
        grader = MachineGrader(row.rubric, manifest_id=row.manifest_id, clean_file=row.clean_file)
        traces = [[] for _ in range(args.group_size)]
        group = grader.run_group([_sampler(policy, trace) for trace in traces],
                                 revision=f"{version}+{updates}", max_steps=args.max_steps, log=log)
        updates += grpo_step(policy, optimizer, traces, group, reference, args)
        kept += int(group["keep"])
    return dict(updates=updates, groups=data.count, kept=kept, dropped=data.count-kept)


def _train(policy, inputs, args, lineage):
    results = []
    output = Path(args.output)
    for data in inputs:
        rate = args.lr if data.stage == "sft" else args.grpo_lr
        optimizer = torch.optim.AdamW(policy.params, lr=rate, weight_decay=0.)
        reference = policy.snapshot() if data.stage == "grpo" else None
        for epoch in range(1, args.epochs+1):
            label = f"{data.stage}-{epoch}"
            if reference is None:
                metrics = _sft(policy, optimizer, data)
            else:
                with (output/f"{label}.jsonl").open("x") as log:
                    metrics = _grpo(policy, optimizer, data, args, log, reference,
                                    f"{digest(lineage)}-{label}")
            record = dict(stage=data.stage, epoch=epoch, **metrics)
            if metrics["updates"]:
                checkpoint = output/label
                policy.model.save_pretrained(checkpoint, safe_serialization=True, save_embedding_layers=False)
                lineage = dict(base=policy.base, adapter=fingerprint(checkpoint),
                               inventory=data.receipt()["inventory"],
                               manifests=sorted(set(lineage["manifests"]) | data.manifests),
                               parent=digest(lineage), stage=data.stage, epoch=epoch, data=data.sha256)
                _save(checkpoint/"receipt.json", lineage)
                record["checkpoint"] = str(checkpoint)
            results.append(record)
            print(json.dumps(record), flush=True)
    return dict(status="trained" if any(r["updates"] for r in results) else "no_updates", stages=results)


def _evaluate(policy, data, args, lineage):
    """Use disjoint evaluation assets. The sampler cannot see the sealed export."""
    revision = digest(lineage)
    def greedy(prompt):
        return policy.generate(prompt, stochastic=False)[0]

    passed = submitted = correct = 0
    with (Path(args.output)/"evaluation.jsonl").open("x") as log:
        for row in data.rows():
            goal = row.goal.model_copy(update={"equipment": unlabeled(row.goal.equipment)})
            prepared = harness.get_training_validation_test_data(goal, manifest_id=row.manifest_id,
                                                                  clean_file=row.clean_file)
            record = dict(equipment_id=row.goal.equipment_id, manifest_id=row.manifest_id,
                          revision=revision, stage=data.stage)
            try:
                bundle = harness.run_agent_from_reader(goal, lambda: prepared, sample=greedy,
                    planner=dict(source="checkpoint_evaluation", revision=revision), max_steps=args.max_steps)
            except (ValueError, ArithmeticError):
                record["status"] = "no_submission"
            else:
                submitted += 1
                structure = row.structure.compare(bundle.candidate.plan)
                record["structure"] = structure
                if not structure["passed"]:
                    record["status"] = "incorrect_structure"
                else:
                    correct += 1
                    export = verified_final(bundle, row.manifest_id, final_file=row.final_file)["sealed_eval"]
                    try:
                        report = harness.audit(bundle, export, structure=row.structure)
                    except (ValueError, ArithmeticError):
                        record["status"] = "invalid_replay"
                    else:
                        passed += int(report["meets_replay_error_limit"])
                        record.update(report)
            log.write(json.dumps(record, allow_nan=False) + "\n")
            log.flush()
    return dict(status="evaluated", stage=data.stage, tasks=data.count, submitted=submitted,
                correct_structure=correct, structure_fraction=correct/data.count,
                meets_replay_limit=passed, fraction=passed/data.count, revision=revision)


def execute(args, stages, *, training):
    inputs = load_inputs(args, stages)
    torch.manual_seed(args.seed)
    lineage = {"manifests": []}
    if args.checkpoint:
        checkpoint = Path(args.checkpoint)
        lineage = json.loads((checkpoint/"receipt.json").read_text())
        files = fingerprint(checkpoint)
        files.pop("receipt.json", None)
        if lineage["adapter"] != files or lineage["inventory"] != inputs[0].receipt()["inventory"]:
            raise ValueError("Adapter or equipment inventory differs from its receipt.")
        if any(set(lineage["manifests"]) & d.manifests for d in inputs):
            raise ValueError("Reuse of a previous stage's manifest is disallowed.")
    policy = Policy(args, training=training)
    if args.checkpoint and policy.base != lineage["base"]:
        raise ValueError("Base model differs from the adapter's training snapshot.")
    if not args.checkpoint:
        lineage["base"] = policy.base
    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=False)
    _save(output/"run.json", dict(settings=vars(args), datasets=[d.receipt() for d in inputs],
                                  base=policy.base, parent=digest(lineage)))
    result = _train(policy, inputs, args, lineage) if training else _evaluate(policy, inputs[0], args, lineage)
    _save(output/"result.json", result)
    print(json.dumps(result))
    return result
