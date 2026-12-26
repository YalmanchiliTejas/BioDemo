"""Opt-in SSA ReAct runner. Compiles flat SSA actions to MachinePlan JSON and renders verified reports."""

from __future__ import annotations

from copy import deepcopy
from time import perf_counter

from .fit_meter import count_fits
from .optimized_engine import Engine, documented_limits
from .optimized_protocol import zone_b
from .react import EvidenceHalt
from .ssa_protocol import (
    HEADER,
    compile_preview_candidates,
    compile_ssa_to_plan_dict,
    fold,
    merge_ssa_ast,
    parse,
    render_report,
)
from .workspace import compact, evidence

MAX_PREVIEWS = 8


def _tail(engine: Engine, left: int) -> dict:
    stage = "formulate"
    legal = ["propose"]
    space = MAX_PREVIEWS - len(engine.rows)
    if engine.drafts:
        stage = "revise"
        legal = ["patch"]
    if engine.passing and space:
        stage = "compare"
        legal.append("preview")
    if engine.previews:
        stage = "select"
        legal.append("submit")
    return {
        "stage": stage,
        "tools": legal + ["halt"],
        "turns_left": left,
        "previews_left": space,
        "drafts": list(engine.drafts),
        "passing": list(engine.passing),
        "eligible": list(engine.previews),
    }


def run(
    export,
    task,
    *,
    planner,
    sample,
    max_steps: int | None = None,
    workers: int = 4,
    repair: bool = True,
    stats: dict | None = None,
    record=None,
    observe_action=None,
):
    from .harness import MachineTask, prompt

    if not isinstance(task, MachineTask):
        raise TypeError("SSA ReAct requires a machine_twin task.")
    prompt(export, task)
    limit = 6 if max_steps is None else max_steps
    if not 1 <= limit <= 32 or not 1 <= workers <= 4:
        raise ValueError("Use 1-32 turns and 1-4 workers.")

    public = evidence(export, task)
    brief = public["DOCS_EXCERPT"]
    signals = public["SENSOR_DATA_SUMMARY"]
    signals["serial_limits"] = documented_limits(task.equipment)
    log = HEADER + zone_b(public)
    trace: list[dict] = []
    stats = {} if stats is None else stats
    stats.update(
        turns=0,
        invalid_actions=0,
        repairs=0,
        cache_hits=0,
        fits=0,
        solver_seconds=0.0,
        llm_seconds=0.0,
    )
    can_repair = repair
    engine = Engine(export, task, planner, workers=workers, profiles=signals["training_only"])
    ssa_drafts: dict[str, dict] = {}

    def remember(action, observation=None, report=None):
        entry: dict = {"action": action}
        if observation is not None:
            entry["observation"] = observation
        if report is not None:
            entry["report"] = report
        trace.append(entry)
        if record:
            record(deepcopy(entry))

    for step in range(limit):
        tail = _tail(engine, limit - step)
        current = log + "NEXT " + compact(tail) + "\nResponse\n"
        stats["turns"] += 1
        start = perf_counter()
        try:
            text = sample(current)
        finally:
            stats["llm_seconds"] += perf_counter() - start
        try:
            action = parse(text, current)
            tool = action["tool"]
            compiled_exec: dict | None = None
            new_ast: dict | None = None
            if tool == "propose":
                new_ast = action["ast"]
                plan_dict = compile_ssa_to_plan_dict(new_ast, brief)
                compiled_exec = {"tool": "propose_physics", **plan_dict}
            elif tool == "patch":
                base_id = action["base"]
                new_ast = merge_ssa_ast(ssa_drafts[base_id], action["ast"])
                plan_dict = compile_ssa_to_plan_dict(new_ast, brief)
                compiled_exec = {"tool": "propose_physics", **plan_dict}
            elif tool == "preview":
                base_id = action["base"]
                baseline = engine.passing[base_id]
                compiled_cands = compile_preview_candidates(
                    action["candidates"],
                    baseline.plan,
                    engine.public.equipment,
                    task.family,
                    engine.limits,
                )
                compiled_exec = {
                    "tool": "preview_batch",
                    "base": base_id,
                    "candidates": compiled_cands,
                }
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

        if observe_action:
            observe_action(tool)

        if tool == "halt":
            report = render_report(action, engine)
            remember(action, report=report)
            raise EvidenceHalt(report["reason"], trace)

        if tool == "submit":
            report = render_report(action, engine)
            remember(action, report=report)
            return engine.previews[action["preview_id"]], trace

        start = perf_counter()
        with count_fits() as calls:
            observation = engine.execute(compiled_exec)
        stats["solver_seconds"] += perf_counter() - start
        stats["cache_hits"] = engine.cache_hits
        stats["fits"] += len(calls)

        if tool in ("propose", "patch") and new_ast is not None:
            ssa_drafts[observation["draft_id"]] = new_ast

        remember(action, observation)
        log += fold(action, observation)

    raise ValueError("SSA ReAct exhausted its turn budget.")
