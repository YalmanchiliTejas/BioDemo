"""Construct a replay candidate and audit it on later whole runs."""

from dataclasses import dataclass
from datetime import datetime
import json
from math import isclose, isfinite
from statistics import fmean
from typing import Annotated, Literal

from pydantic import Field, FiniteFloat, TypeAdapter, field_validator, model_validator
from sievance_calibration.data import BatchEvidence, Contract, Digest, Identifier, RunKind, digest, require_disjoint
from sievance_calibration.engine import DesignedParameters, FrozenModel, fit, validate
from sievance_calibration.hybrid import Design
from sievance_calibration.onboarding import prepare
from sievance_calibration.physics import DEFAULT_PHYSICS, RadiativeShelf, physics_model

from . import react
from .dynamics import Fitted, score_machine
from .model_selection import train_and_select
from .machine import Equipment, MachinePlan
from .structure import StructureKey
from .machine_data import collect, profile_signals
from .machine_actions import MachineActions, calibration_failures, output_scales, preview_task
from .machine_graph import Program
from .pointwise import DesignedEquation, DesignedReplay, EquationPlan, EquipmentReplay, Replay, score as score_equation
from .registry import describe, equations_for, family_key

RunIDs = Annotated[tuple[Identifier, ...], Field(min_length=1)]


class Goal(Contract):
    equipment_id: Identifier
    equipment_revision: Identifier
    decision: Identifier
    horizon: Literal["whole_batch"]


class Request(Goal):
    train: RunIDs
    selection: RunIDs
    reserved: RunIDs
    suspected_faults: tuple[Identifier, ...]

    @model_validator(mode="after")
    def check_runs(self):
        runs = self.train + self.selection + self.reserved
        if len(set(runs)) != len(runs):
            raise ValueError("Assign each batch to exactly one split.")
        if set(runs).intersection(self.suspected_faults):
            raise ValueError("Preserve suspected faults separately for investigation.")
        return self


class MachineGoal(Goal):
    use: Literal["machine_twin"]
    family: Identifier
    equipment: Equipment
    run_kind: RunKind | None = None
    decision: Identifier = "Reproduce coupled machine behavior across the documented operating modes."
    horizon: Literal["whole_batch"] = "whole_batch"

    @field_validator("family")
    @classmethod
    def resolve(cls, name):
        return family_key(name)


class MachineTask(MachineGoal, Request):
    """The offline split is fixed before the agent proposes any modeling tasks."""


class ShelfGoal(Goal):
    use: Literal["shelf_temperature_replay"]
    run_kind: RunKind
    max_mean_batch_rmse_k: Annotated[FiniteFloat, Field(gt=0)]

    @property
    def family(self):
        return "freeze_dryer"


class EquationGoal(Goal):
    use: Literal["equation_replay"]
    family: Identifier
    target: Identifier
    output_unit: Identifier
    max_mean_batch_rmse: Annotated[FiniteFloat, Field(gt=0)]

    @field_validator("family")
    @classmethod
    def resolve(cls, name):
        return family_key(name)


class Parameter(Contract):
    value: FiniteFloat = Field(strict=True)
    unit: Identifier
    source: Identifier


class EquipmentGoal(EquationGoal):
    use: Literal["equipment_replay"]
    parameters: dict[Identifier, Parameter] = Field(default_factory=dict)
    max_offset: Annotated[FiniteFloat, Field(ge=0)] = 0.0


class Task(ShelfGoal, Request):
    """Shelf replay with an assigned split."""


class EquationTask(EquationGoal, Request):
    """Equation replay with an assigned split."""


class EquipmentTask(EquipmentGoal, EquationTask):
    """Equipment replay with an assigned split."""


GOALS = TypeAdapter(Annotated[ShelfGoal | EquationGoal | EquipmentGoal | MachineGoal, Field(discriminator="use")])
TASKS = TypeAdapter(Annotated[Task | EquationTask | EquipmentTask | MachineTask, Field(discriminator="use")])


class Mapping(Contract):
    shelf_channel: Identifier
    fluid_channel: Identifier
    ambient_channel: Identifier


class Plan(Mapping):
    equations: tuple[Literal["conductance"], Literal["thermal_storage"]]


class DesignedPlan(Mapping):
    equations: (tuple[Literal["conductance"], Literal["thermal_storage"]]
                | tuple[Literal["conductance"], Literal["radiative_exchange"], Literal["thermal_storage"]])
    design: Design

    @property
    def physics_id(self):
        return RadiativeShelf.id if "radiative_exchange" in self.equations else DEFAULT_PHYSICS


class Candidate(Contract):
    task: Task
    plan: DesignedPlan | Plan
    planner: dict
    equations: dict
    development_end: datetime
    artifact: FrozenModel
    fit_report: dict

    @model_validator(mode="after")
    def check_design(self):
        params = self.artifact.model.parameters
        if isinstance(self.plan, DesignedPlan) != isinstance(params, DesignedParameters):
            raise ValueError("The plan and fitted design disagree.")
        if isinstance(self.plan, DesignedPlan):
            expected = "physics" if self.plan.design.architecture == "physics" else "hybrid"
            if (self.plan.design != params.design or self.plan.physics_id != params.physics_id
                    or self.artifact.model.selected != expected):
                raise ValueError("Frozen model does not implement the proposed design.")
        return self


class EquationCandidate(Contract):
    task: EquipmentTask | EquationTask
    plan: DesignedEquation | EquationPlan
    planner: dict
    equations: dict
    training: DesignedReplay | EquipmentReplay | Replay
    selection: DesignedReplay | EquipmentReplay | Replay
    synthetic: bool

    @model_validator(mode="after")
    def check_scores(self):
        if isinstance(self.plan, DesignedEquation):
            if (not isinstance(self.training, DesignedReplay) or not isinstance(self.selection, DesignedReplay)
                    or self.training.delta != self.selection.delta
                    or (self.training.delta is None) != (self.plan.design.architecture == "physics")):
                raise ValueError("Both scores must use the same training correction.")
            return self
        for replay in (self.training, self.selection):
            if isinstance(replay, DesignedReplay) or isinstance(self.task, EquipmentTask) != isinstance(replay, EquipmentReplay):
                raise ValueError("Score type must match the replay task.")
        return self


class MachineCandidate(Contract):
    task: MachineTask
    plan: MachinePlan
    planner: dict
    physics: dict
    sealed_sha256: Digest | None
    fitted: Fitted
    diagnostics: dict
    selection: dict
    evidence: tuple[BatchEvidence, ...]
    development_end: datetime
    synthetic: bool

    @model_validator(mode="after")
    def check_machine(self):
        if tuple(b.batch_id for b in self.evidence) != self.task.train + self.task.selection:
            raise ValueError("Frozen evidence differs from the machine split.")
        self.fitted.check(self.plan)
        if digest(Program(self.task.equipment, self.task.family, self.plan).report) != digest(self.physics):
            raise ValueError("The frozen equation catalog or machine design changed.")
        return self


class Bundle(Contract):
    candidate_id: Digest
    candidate: Candidate | EquationCandidate | MachineCandidate

    @classmethod
    def freeze(cls, candidate):
        return cls(candidate_id=digest(candidate.model_dump(mode="json")), candidate=candidate)

    @model_validator(mode="after")
    def intact(self):
        if digest(self.candidate.model_dump(mode="json")) != self.candidate_id:
            raise ValueError("The frozen candidate or its review context changed.")
        return self


def _check_export(export, task=None):
    if export.get("schema") != "sievance.simulation_dataset.v1" or export.get("ready") is not True:
        raise ValueError("Supply a ready simulation dataset export.")
    if export.get("counts", {}).get("observations") != len(export["observations"]):
        raise ValueError("Supply the complete export, not the preview.")
    if any(issue.get("blocking") for issue in export.get("issues", [])):
        raise ValueError("Resolve blocking evidence issues before fitting or audit.")
    if task and any(_readings(export, task, task.reserved)):
        raise ValueError("Keep reserved readings in a separate evaluator export.")


def _readings(export, task, runs):
    for row in export["observations"]:
        if row["equipment_id"] == task.equipment_id and row["batch_id"] in runs:
            yield row


def prompt(export: dict, task: Task | EquationTask | MachineTask) -> str:
    _check_export(export, task)
    if isinstance(task, MachineTask):
        return f"Model the complete {task.family} machine within the supplied evidence. {task.decision}"
    channels = sorted({(row["channel"], row["unit"]) for row in _readings(export, task, task.train)})
    public = task.model_dump(exclude={"train", "selection", "reserved", "suspected_faults", "equipment_id"})
    public.update(family=task.family, channels_and_units=channels)
    ranges = {}
    for row in _readings(export, task, task.train):
        value = row["value"]
        if type(value) in (int, float) and isfinite(value):
            key = (row["channel"], row["unit"])
            lo, hi = ranges.get(key, (value, value))
            ranges[key] = (min(lo, value), max(hi, value))
    public["training_ranges"] = [[*key, *ranges[key]] for key in sorted(ranges)]
    if isinstance(task, EquationTask):
        shape = 'Plan shape {"equation":"id","inputs":{"argument":"channel ID"}}. Bind all unfixed inputs.'
        if isinstance(task, EquipmentTask):
            public["parameters"] = {k: v.unit for k, v in task.parameters.items()}
            shape += " Parameters are already fixed. Do not supply values. L/min and rpm convert to m^3/s and 1/s."
            shape += " For a parallel correction use bounded with limit <= max_offset."
        shape += (" Use a measured equation argument for feature. Serial adjusts a measured input argument "
                  "named by target, in its catalog unit. Parallel adds to the output in its unit.")
    else:
        shape = ('Map three distinct K channels to "shelf_channel", "fluid_channel", '
                 '"ambient_channel". Choose "equations":["conductance","thermal_storage"] for linear room '
                 'exchange or ["conductance","radiative_exchange","thermal_storage"] for fourth-power room '
                 'exchange. Feature fluid_drive is fluid minus shelf. ambient_drive is the room driving term '
                 'of the chosen law. Serial adjusts fluid_coupling or ambient_coupling in 1/min before the '
                 'balance. Parallel adds a K/min rate to the balance.')
    shape += (' Include a design object. Use {"architecture":"physics","correction":"none","rationale":"..."} '
              'or choose architecture serial or parallel, learner linear or quadratic, feature, unit, and '
              'correction bounded or unbounded. Only serial takes target. Only bounded takes a positive '
              'numeric limit in the correction unit. Give a short rationale for the equations and design. '
              'Inspect training and validation diagnostics. Consider physical consistency, stability and '
              'extrapolation before choosing. Revise the plan or stop if evidence is weak.')
    return shape + "\nTask " + json.dumps(public, allow_nan=False)


@dataclass(frozen=True)
class PreparedDataset:
    manifest_id: str
    export: dict
    task: Task | EquationTask | MachineTask


def get_training_validation_test_data(goal, *, manifest_id, clean_file) -> PreparedDataset:
    """Load an offline split. Test IDs are aliases and only the evaluator has their readings."""
    from .data_preprocessing import development

    goal = GOALS.validate_python(goal)
    export, assignment = development(manifest_id, clean_file=clean_file)
    for field in ("equipment_id", "equipment_revision", "run_kind"):
        if assignment.get(field) != getattr(goal, field, None):
            raise ValueError(f"Prepared data does not match the requested {field}.")
    task = TASKS.validate_python(goal.model_dump() | assignment)
    return PreparedDataset(manifest_id, export, task)


def build_proposed_machine(export, task, plan, *, planner, physics_baseline=None):
    """Fit only with evidence and the policy's proposed output set, blind to role labels."""
    scoped = preview_task(task, export, plan)
    candidate = build(export, scoped, plan.model_dump(mode="json"), planner=planner,
                      physics_baseline=physics_baseline).candidate
    return candidate.model_copy(update={"task": task, "diagnostics": dict(
        candidate.diagnostics, scale_source="training_range")})


def _previewer(export, task, planner, *, require_design=False):
    if isinstance(task, MachineTask):
        def evaluate(proposal):
            candidate = build_proposed_machine(export, task, MachinePlan.model_validate(proposal), planner=planner)
            failures = calibration_failures(candidate)
            return candidate, {**candidate.diagnostics, "validation": candidate.selection,
                               "physical_constraints_passed": not failures, "calibration_failures": failures}

        return MachineActions(export, task, evaluate)
    def preview(plan):
        if (require_design or isinstance(task, Task)) and isinstance(plan, dict) and "design" not in plan:
            raise ValueError("Propose a design with architecture, correction and rationale.")
        candidate = build(export, task, plan, planner=planner).candidate
        if isinstance(candidate, EquationCandidate):
            result = {"selection_rmse": candidate.selection.mean_batch_rmse,
                      "unit": task.output_unit}
            if isinstance(candidate.selection, EquipmentReplay):
                result.update(physics_rmse=candidate.selection.physics_rmse, offset=candidate.selection.offset)
            if isinstance(candidate.selection, DesignedReplay):
                selected = candidate.selection
                result.update(design=candidate.plan.design.model_dump(exclude_none=True),
                              training_rmse=candidate.training.mean_batch_rmse,
                              physics_rmse=selected.physics_rmse, worst_batch_rmse=selected.worst_batch_rmse,
                              signed_bias=selected.signed_bias, max_abs_delta=selected.max_abs_delta,
                              outside_training_range=_outside(candidate.training, selected))
        else:
            report = candidate.fit_report
            selected = candidate.artifact.model.selected
            runs = report["comparison"][selected]["batches"]
            info = report["identifiability"]
            result = dict(selected=selected, design=report["design"],
                          training_rmse_k=report["training_comparison"][selected]["mean_batch_rmse_k"],
                          selection_rmse_k={k: v["mean_batch_rmse_k"] for k, v in report["comparison"].items()},
                          worst_batch_rmse_k=max(r["rmse_k"] for r in runs),
                          mean_signed_bias_k=fmean(r["signed_bias_k"] for r in runs),
                          outside_training_envelope=sum(r["observations_outside_training_envelope"] for r in runs),
                          max_abs_delta=max(r["max_abs_delta"] for r in runs),
                          max_local_slope_per_min=max(r["max_local_slope_per_min"] for r in runs),
                          equilibrium_rate_k_per_min=runs[0]["equilibrium_rate_k_per_min"],
                          identifiability={k: info[k] for k in ("effective_rank", "parameter_count",
                                                               "condition_number", "information_gaps")})
        return candidate, result
    return preview


def _outside(training, scored):
    return [tag for tag, (lo, hi) in scored.channel_ranges.items()
            if lo < training.channel_ranges[tag][0] or hi > training.channel_ranges[tag][1]]


def _submit(candidate, trace):
    planner = {**candidate.planner, "actions": trace}
    return Bundle.freeze(candidate.model_copy(update={"planner": planner}))


def run_agent(export, task, *, planner, runner="legacy", **options) -> Bundle:
    if runner == "ssa":
        from .ssa import run
        return _submit(*run(export, task, planner=planner, **options))
    if runner == "optimized":
        from .optimized import run
        return _submit(*run(export, task, planner=planner, **options))
    if runner == "workspace":
        from .workspace_runner import run
        return _submit(*run(export, task, planner=planner, **options))
    if runner != "legacy":
        raise ValueError("Unknown agent runner.")
    return _submit(*react.run(prompt(export, task), family=task.family, machine=isinstance(task, MachineTask),
                              preview=_previewer(export, task, planner), planner=planner, **options))


def run_agent_from_split(goal, *, manifest_id, clean_file, planner, **options) -> Bundle:
    """Allow a single read of a caller-selected development file."""
    goal = GOALS.validate_python(goal)

    def read():
        return get_training_validation_test_data(goal, manifest_id=manifest_id, clean_file=clean_file)

    return run_agent_from_reader(goal, read, planner=planner, **options)


def run_agent_from_reader(goal, read, *, planner, runner="legacy", **options) -> Bundle:
    """The trusted caller controls which prepared development view each rollout receives."""
    if runner in ("workspace", "optimized", "ssa"):
        data = read()
        if runner in ("optimized", "ssa"):
            expected = MachineGoal.model_validate(goal)
            if not isinstance(data.task, MachineTask) or any(
                getattr(expected, name) != getattr(data.task, name) for name in MachineGoal.model_fields
            ):
                raise ValueError("Prepared data does not match the requested machine.")
        return run_agent(data.export, data.task, planner={**planner, "manifest_id": data.manifest_id},
                         runner=runner, **options)
    if runner != "legacy":
        raise ValueError("Unknown agent runner.")

    def load_split():
        data = read()
        report = data.export["physics_screen"]
        summary = dict(manifest_id=data.manifest_id, training_runs=len(data.task.train),
                       selection_runs=len(data.task.selection), screen=report["status"],
                       task=prompt(data.export, data.task))
        if "after_quarantine" in report:
            summary["after_quarantine"] = report["after_quarantine"]["status"]
        preview = _previewer(data.export, data.task, {**planner, "manifest_id": data.manifest_id}, require_design=True)
        return summary, preview

    return _submit(*react.run(f"Requested replay: {goal.use}", family=goal.family,
                              load_split=load_split, planner=planner, machine=isinstance(goal, MachineGoal), **options))


def _cohort(export, task, plan, runs):
    for segment in export["segments"]:
        if segment["equipment_id"] != task.equipment_id or segment["batch_id"] not in runs:
            continue
        for field in ("equipment_revision", "run_kind"):
            if segment.get(field) is not None and segment[field] != getattr(task, field):
                raise ValueError(f"Batch {segment['batch_id']} conflicts with the requested {field}.")
    channels = plan.model_dump(include=set(Mapping.model_fields))
    cohort = prepare(export, **channels, equipment_id=task.equipment_id,
                     run_kind=task.run_kind, batch_ids=list(runs))
    cells = {}
    times = []
    sources = {doc["document_id"]: doc["sha256"] for doc in export["sources"]}
    for row in _readings(export, task, runs):
        channel = row["channel"]
        if channel not in channels.values():
            continue
        stamp = datetime.fromisoformat(row["timestamp"])
        if row.get("available_at") and datetime.fromisoformat(row["available_at"]) > stamp:
            raise ValueError("A mapped signal arrived after its recorded time.")
        if row.get("quality", "good") != "good":
            raise ValueError("Resolve flagged readings before replay.")
        times.append(stamp)
        for source in row["source"]:
            cell = sources[source["document_id"]], source["line"], source["column"]
            if cells.setdefault(cell, channel) != channel:
                raise ValueError("Two signal roles share a source cell.")
    return cohort, min(times), max(times)


def _check_balance(plan, parameters, batches):
    """Verify the solver against the catalog using a normalized 1 J/K heat capacity."""
    library = equations_for("freeze_dryer")
    transfer, storage = library["conductance"], library["thermal_storage"]
    model = physics_model(parameters.physics_id)
    rates = parameters.physics_parameters
    for batch in batches:
        for shelf, fluid, room in zip(batch.shelf_temperature_k, batch.fluid_temperature_k,
                                      batch.ambient_temperature_k, strict=True):
            # Couplings are UA/C per minute. Catalog heat currents use seconds.
            net = transfer.evaluate(UA=rates[0] / 60, Th=fluid, Tc=shelf)
            if "radiative_exchange" in plan.equations:
                net += library["radiative_exchange"].evaluate(
                    K_rad=rates[1] / (60 * 4 * RadiativeShelf.reference_k**3), Th=room, Tc=shelf)
            else:
                net += transfer.evaluate(UA=rates[1] / 60, Th=room, Tc=shelf)
            rate = 60 * storage.evaluate(Qnet=net, C=1.0)
            if not isclose(rate, model.rate(shelf, fluid, room, rates), abs_tol=1e-12):
                raise ValueError("The fitted heat balance disagrees with the equation library.")


def _covered_modes(plan, runs):
    if plan.machine.states:
        return {mode for run in runs for mode in run.modes[:-1]}
    return {mode for run in runs for mode in run.modes}


def _build_machine(export, task, proposal, planner, *, physics_baseline=None):
    plan = MachinePlan.model_validate(proposal)
    program = Program(task.equipment, task.family, plan)
    training = collect(export, task, task.train)
    selection = collect(export, task, task.selection)
    evidence = training.evidence + selection.evidence
    require_disjoint(("training", training.evidence), ("selection", selection.evidence))
    if selection.start <= training.end:
        raise ValueError("Validation must start after training ends.")
    profiles = profile_signals(export, task)
    scales = output_scales(task.equipment, plan, profiles)
    support = _covered_modes(plan, training.series)
    if support != set(task.equipment.modes):
        raise ValueError(f"Missing training intervals in modes {sorted(set(task.equipment.modes) - support)}.")
    challenge = None
    if "fault_challenge" in export:
        cases = export["fault_challenge"]
        _check_export(cases)
        ids = [s["batch_id"] for s in cases["segments"]]
        if set(ids).intersection(task.reserved) or cases["synthetic"] != export["synthetic"]:
            raise ValueError("Use only separate development fault challenges.")
        challenge = collect(cases, task, ids)
        require_disjoint(("development", evidence), ("fault challenge", challenge.evidence))
    plan, program, fitted, diagnostics, validation = train_and_select(
        plan, program, training.series, selection.series, scales, challenge.series if challenge else [], task.family,
        physics_baseline=physics_baseline)
    if challenge:
        diagnostics["challenge_digest"] = digest(export["fault_challenge"])
    diagnostics.update(output_scales=scales, units={tag: profiles[tag]["unit"] for tag in scales},
                       unknown_disturbances=plan.machine.unknown_disturbances,
                       missing_validation_modes=sorted(support - _covered_modes(plan, selection.series)))
    return Bundle.freeze(MachineCandidate(task=task, plan=plan, planner=planner, physics=program.report,
                                         fitted=fitted, diagnostics=diagnostics, selection=validation,
                                         sealed_sha256=export.get("sealed_sha256"),
                                         evidence=evidence, development_end=max(selection.end, challenge.end) if challenge else selection.end,
                                         synthetic=export["synthetic"]))


def build(export: dict, task: Task | EquationTask | MachineTask, proposal: dict, *, planner: dict,
          physics_baseline=None) -> Bundle:
    _check_export(export, task)
    if not isinstance(proposal, dict):
        raise ValueError("Expected one JSON proposal object.")
    if "stop" in proposal:
        raise ValueError(f"Review the signal mapping: {proposal['stop']}")
    if isinstance(task, MachineTask):
        return _build_machine(export, task, proposal, planner, physics_baseline=physics_baseline)
    library = describe(task.family)["equations"]
    if isinstance(task, EquationTask):
        plan = (DesignedEquation if "design" in proposal else EquationPlan).model_validate(proposal)
        training = score_equation(export, task, plan, stage="training")
        selection = score_equation(export, task, plan, stage="selection",
                                   delta=training.delta if isinstance(training, DesignedReplay) else None,
                                   offset=training.offset if isinstance(training, EquipmentReplay) else 0.0)
        require_disjoint(("training", training.evidence), ("selection", selection.evidence))
        return Bundle.freeze(EquationCandidate(
            task=task, plan=plan, planner=planner, equations={plan.equation: library[plan.equation]},
            training=training, selection=selection, synthetic=export["synthetic"],
        ))
    plan = (DesignedPlan if "design" in proposal else Plan).model_validate(proposal)
    equations = {name: library[name] for name in plan.equations}
    training, _, train_end = _cohort(export, task, plan, task.train)
    selection, _, selection_end = _cohort(export, task, plan, task.selection)
    if isinstance(plan, DesignedPlan):
        result = fit(training, selection, physics_id=plan.physics_id, design=plan.design)
    else:
        result = fit(training, selection, physics_id=DEFAULT_PHYSICS)
    info = result.report["identifiability"]
    if info["effective_rank"] < info["parameter_count"] or any(p["at_bound"] for p in info["parameters"]):
        raise ValueError("Weakly identified heat balance. Review the input variation and bounds.")
    _check_balance(plan, result.artifact.model.parameters, training.batches)
    report = result.report
    if isinstance(plan, DesignedPlan):
        return Bundle.freeze(Candidate(task=task, plan=plan, planner=planner, equations=equations,
                                       development_end=max(train_end, selection_end), artifact=result.artifact,
                                       fit_report=report))
    selected = "hybrid" if report["hybrid_gain_over_physics_k"] > report["practical_gain_k"] else "physics"
    artifact = FrozenModel.freeze(result.artifact.model.model_copy(update={"selected": selected}))
    candidate = Candidate(
        task=task, plan=plan, planner=planner, equations=equations,
        development_end=max(train_end, selection_end), artifact=artifact,
        fit_report={**report, "unrestricted_selection": report["selected"],
                    "selected": selected, "model_id": artifact.model_id},
    )
    return Bundle.freeze(candidate)


def audit(bundle: Bundle, export: dict, *, previous: Bundle | None = None,
          structure: StructureKey | None = None) -> dict:
    """Only the evaluator receives the reserved-run export. This function never fits."""
    _check_export(export)
    candidate = bundle.intact().candidate
    task = candidate.task
    structural = {}
    if structure is not None:
        if not isinstance(candidate, MachineCandidate):
            raise ValueError("Structure keys only apply to machine designs.")
        equipment = structure.checked_equipment(task)
        checks = structure.compare(candidate.plan)
        structural = dict(structure=checks, structure_digest=digest(structure.model_dump(mode="json")))
        if not checks["passed"]:
            return dict(candidate_id=bundle.candidate_id, status="incorrect_structure",
                        meets_replay_error_limit=False, **structural)
        task = task.model_copy(update={"equipment": equipment})
    if isinstance(candidate, MachineCandidate):
        if previous or export["synthetic"] != candidate.synthetic:
            raise ValueError("Use a matching machine audit export without a shadow candidate.")
        program = Program(task.equipment, task.family, candidate.plan)
        if candidate.sealed_sha256 and digest(export) != candidate.sealed_sha256:
            raise ValueError("Test readings differ from the sealed offline split.")
        unseen = collect(export, task, task.reserved)
        if unseen.start <= candidate.development_end:
            raise ValueError("Machine test runs must follow development.")
        require_disjoint(("development", candidate.evidence), ("test", unseen.evidence))
        report = score_machine(candidate.plan, program, unseen.series, candidate.fitted)
        limits = {k: task.equipment.channels[k].tolerance for k in report["rmse"]}
        missing = sorted(set(task.equipment.modes) - _covered_modes(candidate.plan, unseen.series))
        passed = not missing and not candidate.diagnostics["missing_validation_modes"] and all(
            limit is not None and report["rmse"][k] <= limit
            and all(mode["rmse"].get(k, float("inf")) <= limit for mode in report["by_mode"].values())
            for k, limit in limits.items())
        return dict(candidate_id=bundle.candidate_id, requested_use=task.use, audit=report, **structural,
                    output_limits=limits, missing_test_modes=missing, meets_replay_error_limit=passed,
                    selection_review=candidate.diagnostics.get("selection_policy", {}).get("review_flags", []),
                    status="review_required" if passed else "blocked",
                    reviewer_checks=["scope and sources", "uncertainty", "unmeasured disturbances",
                                     "mode coverage", "physical assumptions"])
    if isinstance(candidate, EquationCandidate):
        if previous:
            raise ValueError("Shadow comparison requires two shelf replay candidates.")
        if export["synthetic"] != candidate.synthetic:
            raise ValueError("The evaluator export has a different synthetic status.")
        name = candidate.plan.equation
        current = describe(task.family)["equations"][name]
        if digest(current) != digest(candidate.equations[name]):
            raise ValueError("Equation definition changed after submission.")
        test = score_equation(export, task, candidate.plan, stage="test",
                              delta=candidate.training.delta if isinstance(candidate.training, DesignedReplay) else None,
                              offset=candidate.selection.offset if isinstance(candidate.selection, EquipmentReplay) else 0.0)
        if test.start <= max(candidate.training.end, candidate.selection.end):
            raise ValueError("Reserved runs must start after development ends.")
        require_disjoint(("training", candidate.training.evidence),
                         ("selection", candidate.selection.evidence), ("test", test.evidence))
        passed = test.mean_batch_rmse <= task.max_mean_batch_rmse
        report = test.model_dump(mode="json")
        if isinstance(test, (EquipmentReplay, DesignedReplay)):
            report["outside_training_range"] = _outside(candidate.training, test)
            if isinstance(task, EquipmentTask):
                report["source_status"] = current["source_status"]
                report["requires_calibration"] = current["requires_calibration"]
        return {"candidate_id": bundle.candidate_id, "requested_use": task.use,
                "audit": report, "unit": task.output_unit,
                "meets_replay_error_limit": passed, "status": "review_required" if passed else "blocked",
                "reviewer_checks": ["mapping", "equation assumptions", "equipment revision", "whole runs"]}
    library = describe(task.family)["equations"]
    if digest({key: library[key] for key in candidate.plan.equations}) != digest(candidate.equations):
        raise ValueError("Equation definition changed after submission.")
    unseen, start, _ = _cohort(export, task, candidate.plan, task.reserved)
    if start <= candidate.development_end:
        raise ValueError("Reserved runs must start after development ends.")
    report = validate(candidate.artifact, unseen)
    score = report["comparison"][report["selected"]]["mean_batch_rmse_k"]
    passed = score <= task.max_mean_batch_rmse_k
    shadow = None
    if previous:
        prior = previous.intact().candidate
        if (not isinstance(prior, Candidate)
                or prior.plan.model_dump(include=set(Mapping.model_fields)) != candidate.plan.model_dump(include=set(Mapping.model_fields))
                or prior.task.equipment_revision != task.equipment_revision
                or prior.development_end >= start):
            raise ValueError("Compare compatible frozen versions on later runs with the same signal map.")
        comparison = validate(prior.artifact, unseen)
        prior_score = comparison["comparison"][comparison["selected"]]["mean_batch_rmse_k"]
        shadow = {"previous_id": previous.candidate_id, "previous_rmse_k": prior_score,
                  "change_k": score - prior_score}
    return {
        "candidate_id": bundle.candidate_id, "audit": report, "shadow": shadow,
        "meets_replay_error_limit": passed, "requested_use": task.use,
        "reviewer_checks": {"equipment_revision": task.equipment_revision, "run_kind": task.run_kind,
                            "signal_roles": candidate.plan.model_dump(include=set(Mapping.model_fields)),
                            "reserved_whole_runs": list(task.reserved)},
        "status": "review_required" if passed else "blocked",
        "pending_checks": ["predictive uncertainty", "regime shifts", "fault visibility",
                           "false alerts", "missing readings", "human approval"],
        "unsupported_uses": ["live forecast", "causal inference", "what-if", "control"],
    }
