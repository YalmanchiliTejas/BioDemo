"""Executable stages for local machine-twin checkpoints and external data."""
import json
from itertools import islice
from pathlib import Path

import torch
from sievance_calibration.data import digest

from ..digital_twin_agent import harness
from ..digital_twin_agent.structure import unlabeled
from ..digital_twin_agent.data_preprocessing.evaluation import verified_final
from ..rl_environment.machine_grpo import MachineGrader
from .debugging import DebugLog, Sampling
from .inputs import load_inputs
from .curriculum import RecordedActions, cold_start, completed_action, rejection_sample
from .recovery import Recovery, load_state
from .policy import Policy, fingerprint, grpo_step, step


def _save(path, payload):
    with path.open("x", encoding="utf8") as f:
        json.dump(payload, f, allow_nan=False, indent=2)


def _sft(policy, optimizer, data, debug, stage, recovery):
    total = recovery.stats.get("cumulative_nll", 0.)
    devices = range(torch.cuda.device_count()) if policy.device.type == "cuda" else ()
    for i, row in enumerate(islice(data.rows(), recovery.offset, None), recovery.offset + 1):
        turn = policy.target(row)
        for device in devices:
            torch.cuda.reset_peak_memory_stats(device)
        loss = -policy.log_probs(turn).mean()
        if not torch.isfinite(loss):
            raise ValueError("Non-finite SFT loss.")
        total += loss.item()
        loss.backward()
        norm = step(policy, optimizer)
        peaks = {f"gpu_{d}/peak_allocated_gib": torch.cuda.max_memory_allocated(d) / 2**30 for d in devices}
        debug.log(stage, "update", dict(loss=loss.item(), gradient_norm=norm, sequence_tokens=sum(map(len, turn)),
                                        target_tokens=len(turn[1]), learning_rate=optimizer.param_groups[0]["lr"],
                                        **peaks))
        debug.progress(i)
        recovery.save(i, dict(cumulative_nll=total), interval=20)
    return dict(updates=data.count, mean_action_nll=total/data.count)


def _sampler(policy, trace, sampling):
    def sample(prompt):
        text, turn = sampling.generate(policy, prompt)
        trace.append(turn)
        return completed_action(text, turn[1], policy.eos)
    return sample


def _grpo(policy, optimizer, data, args, log, reference, version, debug, recovery):
    updates = recovery.stats.get("updates", 0)
    kept = recovery.stats.get("kept", 0)
    window = []
    for i, row in enumerate(islice(data.rows(), recovery.offset, None), recovery.offset + 1):
        grader = MachineGrader(row.rubric, manifest_id=row.manifest_id, clean_file=row.clean_file)
        traces = [[] for _ in range(args.group_size)]
        sampling = Sampling()
        group = grader.run_group([_sampler(policy, trace, sampling) for trace in traces],
                                 revision=f"{version}+{updates}", max_steps=args.max_steps, log=log)
        debug.group("grpo", group, traces, sampling)
        updates += grpo_step(policy, optimizer, traces, group, reference, args, debug)
        kept += int(group["keep"])
        debug.progress(i)
        log.flush()
        recovery.save(i, dict(updates=updates, kept=kept))
        if policy.inkling:
            window.append(group)
            if i % 200 == 0 or i == data.count:
                from .checkpoint_audit import monitor_grpo
                monitor_grpo(policy, data, window, args.max_steps, f"{version}+{updates}", debug)
                window.clear()
    return dict(updates=updates, groups=data.count, kept=kept, dropped=data.count-kept)


def _train(policy, inputs, args, lineage, state=None):
    with DebugLog(args.output, getattr(args, "expected_steps", None)) as debug:
        return _stages(policy, inputs, args, lineage, debug, Recovery(policy, debug, state))


def _stages(policy, inputs, args, lineage, debug, recovery):
    results = recovery.results
    lineage = recovery.state.get("lineage", lineage)
    output = Path(args.output)
    for data in inputs:
        if recovery.state and recovery.state["stage"] != data.stage:
            continue
        if policy.inkling and data.stage in ("bridge", "grpo") and not recovery.state:
            from .checkpoint_audit import gate
            gate(policy, inputs, lineage, output / f"audit-before-{data.stage}", args.max_steps)
        examples, epochs, extra = data, args.epochs, {}
        if data.stage == "cold-start":
            examples = cold_start(data, args, debug)
            epochs, extra = args.cold_epochs, examples.metrics
            if debug.expected is None:
                debug.expected = extra["actions"] / extra["episodes"]
        elif data.stage == "bridge":
            if lineage.get("stage") != "cold-start":
                raise ValueError("The bridge requires a cold-start adapter.")
            if recovery.state.get("epoch"):
                cached = recovery.state["bridge"]
                examples = RecordedActions(Path(cached["path"]), cached["metrics"])
            else:
                recovery.begin(data, "bridge", 0, lineage)
                examples = rejection_sample(policy, data, args, digest(lineage), debug, recovery)
            recovery.bridge = dict(path=str(examples.path.resolve()), metrics=examples.metrics)
            epochs, extra = 1, examples.metrics
            if not examples.count:
                record = dict(stage="bridge", updates=0, status="no_accepted_trajectories", **extra)
                debug.snapshot("bridge-1", record)
                results.append(record)
                print(json.dumps(record), flush=True)
                continue
        rate = args.grpo_lr if data.stage == "grpo" else args.lr
        optimizer = torch.optim.AdamW(policy.params, lr=rate, weight_decay=0.)
        reference = None
        if data.stage == "grpo":
            reference = recovery.state["reference"] if recovery.state else policy.snapshot()
        first = recovery.state.get("epoch", 1)
        if not 1 <= first <= epochs:
            raise ValueError("Resume epoch outside configured range.")
        for epoch in range(first, epochs+1):
            label = f"{data.stage}-{epoch}"
            recovery.begin(examples, data.stage, epoch, lineage, optimizer, reference)
            if reference is None:
                metrics = _sft(policy, optimizer, examples, debug, data.stage, recovery)
            else:
                with (output/f"{label}.jsonl").open("x") as log:
                    metrics = _grpo(policy, optimizer, data, args, log, reference,
                                    f"{digest(lineage)}-{label}", debug, recovery)
            record = dict(stage=data.stage, epoch=epoch, **metrics, **extra)
            if metrics["updates"]:
                checkpoint = output/label
                policy.model.save_pretrained(checkpoint, safe_serialization=True, save_embedding_layers=False)
                lineage = dict(base=policy.base, adapter=fingerprint(checkpoint),
                               inventory=data.receipt()["inventory"],
                               manifests=sorted(set(lineage["manifests"]) | data.manifests),
                               parent=digest(lineage), stage=data.stage, epoch=epoch, data=data.sha256, **extra)
                _save(checkpoint/"receipt.json", lineage)
                record["checkpoint"] = str(checkpoint)
            debug.snapshot(label, record)
            results.append(record)
            print(json.dumps(record), flush=True)
    return dict(status="trained" if any(r["updates"] for r in results) else "no_updates", stages=results)


def _evaluate(policy, data, args, lineage):
    """Use disjoint evaluation assets. The sampler cannot see the sealed export."""
    revision = digest(lineage)

    def greedy(prompt):
        nonlocal steps
        steps += 1
        return policy.generate(prompt, stochastic=False)[0]

    passed = submitted = correct = 0
    with DebugLog(args.output) as debug, (Path(args.output)/"evaluation.jsonl").open("x") as log:
        debug.begin(data.stage, "replay", data.count)
        for i, row in enumerate(data.rows(), 1):
            steps = 0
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
            debug.progress(i)
            debug.log(data.stage, "task", dict(steps=steps, submission_fraction=submitted/i,
                                               structure_fraction=correct/i, pass_fraction=passed/i))
        result = dict(status="evaluated", stage=data.stage, tasks=data.count, submitted=submitted,
                      correct_structure=correct, structure_fraction=correct/data.count,
                      meets_replay_limit=passed, fraction=passed/data.count, revision=revision)
        debug.snapshot(data.stage, dict(result, checkpoint=str(args.checkpoint)))
        return result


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
    metadata = dict(settings=vars(args), datasets=[d.receipt() for d in inputs],
                    base=policy.base, parent=digest(lineage))
    _save(output/"run.json", metadata)
    resume = getattr(args, "resume_from", None)
    state = load_state(resume, metadata) if resume else None
    result = _train(policy, inputs, args, lineage, state) if training else _evaluate(policy, inputs[0], args, lineage)
    _save(output/"result.tmp", result)
    (output/"result.tmp").replace(output/"result.json")
    print(json.dumps(result))
    return result
