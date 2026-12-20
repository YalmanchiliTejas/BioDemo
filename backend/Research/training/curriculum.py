"""Replay trusted cold-start decisions and collect on-policy rejection samples."""
import json
from itertools import islice
from pathlib import Path

from ..digital_twin_agent import harness
from ..digital_twin_agent.react import EvidenceHalt
from ..rl_environment.machine_grpo import MachineGrader
from .debugging import Sampling
from .inputs import Demonstration, sha


class RecordedActions:
    """A replayable training stream containing public prompts and actions only."""

    def __init__(self, path, counts):
        self.path = Path(path)
        self.count = counts["actions"]
        self.metrics = dict(counts, examples_sha256=sha(self.path))

    def rows(self):
        if sha(self.path) != self.metrics["examples_sha256"]:
            raise ValueError("Training trajectories changed after review.")
        with self.path.open(encoding="utf8") as stream:
            for line in stream:
                yield Demonstration.model_validate_json(line)


def _record(f, row, turns, source):
    for prompt, text in turns:
        item = Demonstration(equipment_id=row.rubric.goal.equipment_id, manifest_id=row.manifest_id,
                             prompt=prompt, completion=text, source=source)
        f.write(item.model_dump_json() + "\n")


def _teacher(row, max_steps):
    grader = MachineGrader(row.rubric, manifest_id=row.manifest_id, clean_file=row.clean_file)
    turns = []

    def sample(prompt):
        if len(turns) >= len(row.actions):
            raise ValueError("Teacher exhausted its actions.")
        text = json.dumps(row.actions[len(turns)], separators=(",", ":"), allow_nan=False)
        turns.append((prompt, text))
        return text

    try:
        bundle = harness.run_agent_from_reader(
            grader.public.task, lambda: grader.public, sample=sample,
            planner={"source": "training_rollout", "revision": "teacher-replay"}, max_steps=max_steps)
    except EvidenceHalt as halt:
        if halt.reason != row.reviewed_halt or len(halt.trace) < 2:
            raise ValueError("Require reviewed evidence before a teacher halt.") from halt
        trace = halt.trace
    else:
        trace = bundle.candidate.planner["actions"]
        grade = grader._grade(bundle)
        if grade["failures"] or grade["reward"] <= 0:
            raise ValueError(f"Rejected teacher submission: {grade['failures']}")
    if len(turns) != len(row.actions) or any("error" in step.get("observation", {}) for step in trace):
        raise ValueError("A cold-start trajectory must be complete and legal.")
    return turns


def cold_start(data, args, debug=None):
    if getattr(args, "cold_cache", None):
        folder = Path(args.cold_cache)
        check = json.loads((folder/"verified.json").read_text())
        actions = folder/"actions.jsonl"
        if (check["source"] != data.receipt() or sha(actions) != check["examples_sha256"]
                or args.max_steps != 24):
            raise ValueError("Cached teacher release mismatch.")
        rows = iter(RecordedActions(actions, check).rows())
        count = halts = 0
        for episode in data.rows():
            halts += int(episode.reviewed_halt is not None)
            for action in episode.actions:
                row = next(rows, None)
                if (not row or row.manifest_id != episode.manifest_id or
                        row.equipment_id != episode.rubric.goal.equipment_id or json.loads(row.completion) != action):
                    raise ValueError("Cached teacher action mismatch.")
                count += 1
        if next(rows, None) or count != check["actions"] or halts != check["reviewed_halts"]:
            raise ValueError("Cached teacher count mismatch.")
        return RecordedActions(actions, dict(actions=count, episodes=data.count, reviewed_halts=halts))
    if debug:
        debug.begin("cold-start", "replay", data.count)
    path = Path(args.output)/"cold-start-actions.jsonl"
    counts = dict(episodes=0, actions=0, reviewed_halts=0)
    with path.open("x", encoding="utf8") as f:
        for row in data.rows():
            turns = _teacher(row, args.max_steps)
            _record(f, row, turns, row.source)
            counts["episodes"] += 1
            counts["actions"] += len(turns)
            counts["reviewed_halts"] += int(row.reviewed_halt is not None)
            if debug:
                debug.progress(counts["episodes"])
    return RecordedActions(path, counts)


def completed_action(text, tokens, eos):
    """Treat truncation, missing EOS and multiline replies as invalid tool actions."""
    line = text.rstrip("\r\n")
    if not tokens or tokens[-1] != eos or "\n" in line or "\r" in line:
        return ""
    return line


def _sample(policy, trace, sampling):
    def sample(prompt):
        text, (_, tokens) = sampling.generate(policy, prompt)
        text = completed_action(text, tokens, policy.eos)
        trace.append((prompt, text))
        return text
    return sample


def choose(group, threshold):
    """Apply absolute gates before ranking, independent of within-group variance."""
    eligible = []
    for i, grade in enumerate(group["rollouts"]):
        if (grade["failures"] or grade.get("invalid_actions") or
                not threshold <= grade["reward"] <= 1 or
                not group["floor"] + group["margin"] < grade.get("quality", 0) <= 1):
            continue
        eligible.append(i)
    return max(eligible, key=lambda i: group["rollouts"][i]["reward"], default=None)


def rejection_sample(policy, data, args, revision, debug=None, recovery=None):
    # Complete the entire sampling pass before constructing an optimizer for this stage.
    path = Path(args.output)/"bridge-actions.jsonl"
    counts = dict(episodes=0, actions=0, sampled=0, first_passes=0, skipped_tasks=0)
    with path.open("x", encoding="utf8") as f, (path.parent/"bridge-grades.jsonl").open("x") as log:
        offset = recovery.offset if recovery else 0
        if offset:
            counts.update(recovery.stats["counts"])
            source = Path(recovery.stats["output"])
            for stream, n in ((f, counts["actions"]), (log, offset)):
                with (source / Path(stream.name).name).open(encoding="utf8") as previous:
                    for _ in range(n):
                        line = previous.readline()
                        if not line.endswith("\n"):
                            raise ValueError("Incomplete bridge sampling checkpoint.")
                        stream.write(line)
        if debug and not recovery:
            debug.begin("bridge", "sampling", data.count)
        for i, row in enumerate(islice(data.rows(), offset, None), offset + 1):
            grader = MachineGrader(row.rubric, manifest_id=row.manifest_id, clean_file=row.clean_file)
            traces = [[] for _ in range(args.bridge_rollouts)]
            sampling = Sampling()
            group = grader.run_group([_sample(policy, t, sampling) for t in traces], revision=revision,
                                     max_steps=args.max_steps)
            best = choose(group, args.bridge_min_reward)
            if debug:
                debug.group("bridge", group, traces, sampling, selected=best)
                debug.progress(i)
            counts["sampled"] += len(traces)
            counts["first_passes"] += int(group["rollouts"][0]["reward"] > 0)
            log.write(json.dumps(dict(group, selected=best), allow_nan=False) + "\n")
            log.flush()
            if best is None:
                counts["skipped_tasks"] += 1
            else:
                _record(f, row, traces[best], "rejection_sampled")
                counts["episodes"] += 1
                counts["actions"] += len(traces[best])
            if recovery:
                f.flush()
                recovery.save(i, dict(counts=counts, output=str(path.parent.resolve())))
    counts["first_sample_pass_rate"] = counts["first_passes"]/data.count
    return RecordedActions(path, counts)
