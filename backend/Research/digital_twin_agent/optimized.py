"""Opt-in raw completion runner. Python owns the evidence, plans and eligible previews."""

import json
import re
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from time import perf_counter

from . import inkling
from .fit_meter import count_fits
from .optimized_engine import Engine, documented_limits
from .optimized_protocol import HEADER, TOOLS, fold, parse, schema, zone_b
from .react import EvidenceHalt
from .workspace import compact, evidence

BASE_MODEL = "thinkingmachines/Inkling-2-Mini-Base"
MAX_PREVIEWS = 8


@dataclass(frozen=True)
class Diagnostic:
    description: str
    read: Callable[[dict, dict], dict]


def _tail(engine, left, probes):
    stage = "formulate"
    legal = ["propose_physics"]
    space = MAX_PREVIEWS - len(engine.rows)
    if engine.drafts:
        stage = "revise"
        legal = ["patch_physics"]
    if engine.passing and space:
        stage = "compare"
        legal.append("preview_batch")
    if engine.previews:
        stage = "select"
        legal.append("submit")
    return {
        "stage": stage,
        "tools": legal + ["halt_with_reason", *sorted(probes)],
        "turns_left": left,
        "previews_left": space,
        "drafts": list(engine.drafts),
        "passing": list(engine.passing),
        "eligible": list(engine.previews),
    }


def _public_extension(value):
    if not isinstance(value, dict) or len(compact(value).encode()) > 4096:
        raise ValueError("Diagnostic output must be a compact public object.")
    if re.search(
        r'"(?:role|tolerance|reserved|suspected_faults|sealed_eval|practice_batches)"\s*:', compact(value)
    ):
        raise ValueError("Private fields in a diagnostic extension.")
    return json.loads(compact(value))


def run(
    export,
    task,
    *,
    planner,
    sample=None,
    request=None,
    port=30000,
    max_steps=None,
    workers=4,
    repair=True,
    constrained=False,
    stats=None,
    record=None,
    observe_action=None,
    summarize=None,
    diagnostics=None,
):
    from .harness import MachineTask, prompt

    if not isinstance(task, MachineTask):
        raise TypeError("Optimized ReAct requires a machine_twin task.")
    prompt(export, task)
    limit = 6 if max_steps is None else max_steps
    if not 1 <= limit <= 32 or not 1 <= workers <= 4:
        raise ValueError("Use 1-32 turns and 1-4 workers.")
    if sample is not None and (
        request is not None
        or constrained
        or planner.get("source") not in ("training_rollout", "checkpoint_evaluation", "hosted")
    ):
        raise ValueError("Keep local sampling separate from served decoding.")
    probes = dict(diagnostics or {})
    if any(
        not re.fullmatch(r"[a-z][a-z_0-9]{0,39}", name) or name in TOOLS or not isinstance(probe, Diagnostic)
        for name, probe in probes.items()
    ):
        raise ValueError("Use unique, named read-only diagnostics.")
    public = evidence(export, task)
    signals = public["SENSOR_DATA_SUMMARY"]
    signals["serial_limits"] = documented_limits(task.equipment)
    extra = _public_extension(summarize(deepcopy(public))) if summarize else None
    log = HEADER + zone_b(public, extra, {k: v.description for k, v in probes.items()})
    trace = []
    stats = {} if stats is None else stats
    stats.update(
        turns=0, invalid_actions=0, repairs=0, cache_hits=0, fits=0, solver_seconds=0.0, llm_seconds=0.0
    )
    can_repair = repair and not constrained
    serving = {k: planner[k] for k in ("model", "revision", "depth") if k in planner}
    serving.setdefault("model", BASE_MODEL)
    if serving.get("depth") is None:
        serving["depth"] = 3

    if sample is None:
        planner = {**planner, **serving}
        stats["completion_tokens"] = 0

    def meter(execution):
        stats["completion_tokens"] += execution.completed_tokens

    engine = Engine(export, task, planner, workers=workers, profiles=signals["training_only"])

    def remember(action, observation=None):
        entry = {"action": action}
        if observation is not None:
            entry["observation"] = observation
        trace.append(entry)
        if record:
            record(deepcopy(entry))

    for step in range(limit):
        tail = _tail(engine, limit - step, probes)
        current = log + "NEXT " + compact(tail) + "\nAction "
        stats["turns"] += 1
        start = perf_counter()
        text = None
        try:
            try:
                text = (
                    sample(current)
                    if sample
                    else inkling.complete(
                        current,
                        port=port,
                        request=request,
                        limit=4096,
                        on_execution=meter,
                        **serving,
                        action_schema=schema(tail) if constrained else None,
                    )
                )
            finally:
                stats["llm_seconds"] += perf_counter() - start
        except inkling.InvalidAction:
            text = None
        try:
            action = parse(text, current)
        except ValueError as exc:
            stats["invalid_actions"] += 1
            error = {"error": str(exc)[:240], "expected": tail["tools"]}
            remember(None, error)
            if not can_repair or step + 1 == limit:
                raise
            can_repair = False
            stats["repairs"] += 1
            log += "Rejected " + compact({"excerpt": str(text)[:250], **error}) + "\n"
            continue
        tool = action["tool"]
        if observe_action:
            observe_action(tool)
        if tool in ("halt_with_reason", "submit"):
            remember(action)
            if tool == "halt_with_reason":
                raise EvidenceHalt(action["reason"], trace)
            return engine.previews[action["preview_id"]], trace
        if tool in probes:
            view = {"public": public, "summary": extra, "drafts": engine.drafts, "previews": engine.rows}
            response = probes[tool].read(deepcopy(view), deepcopy(action.get("args", {})))
            observation = {"diagnostic": _public_extension(response)}
        else:
            start = perf_counter()
            with count_fits() as calls:
                observation = engine.execute({k: v for k, v in action.items() if k != "diagnosis"})
            stats["solver_seconds"] += perf_counter() - start
            stats["cache_hits"] = engine.cache_hits
            stats["fits"] += len(calls)
        remember(action, observation)
        log += fold(action, observation)
    raise ValueError("Optimized ReAct exhausted its turn budget.")
