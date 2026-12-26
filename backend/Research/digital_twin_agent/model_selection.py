"""Fit physics first. Let independent development evidence determine allowable corrections."""
from copy import deepcopy
from math import ceil
from statistics import fmean

import numpy as np

from .dynamics import Fitted, fit_machine, score_machine
from .machine_graph import Program
from .residual_analysis import characterize, repeatable, sample_outputs, support
from .residuals import GP_KERNELS, MAX_SUPPORT, RIDGE_BASES, ResidualModel

MIN_RIDGE_BATCHES = 5
MIN_GP_BATCHES = 15
MIN_VALIDATION = 3
MIN_GAIN = .10


def _rmse(errors, groups):
    return np.array([np.sqrt(np.mean(errors[g]**2)) for g in groups])


def _mode_scores(data, errors):
    scores = {}
    for mode in np.unique(data.modes):
        groups = [idx[data.modes[idx] == mode] for idx in data.groups()]
        scores[str(mode)] = float(_rmse(errors, [g for g in groups if len(g)]).mean())
    return scores


def _gain(before, after):
    return float(1 - after/before) if before > 1e-12 else 0.


def _trial(model, train, dev, challenge, reference, tolerance):
    previous, current = dev.errors(reference), dev.errors(model)
    groups = dev.groups()
    before, after = _rmse(previous, groups), _rmse(current, groups)
    gain = _gain(before.mean(), after.mean())
    wins = int((after < before).sum())
    reasons = []
    if gain < MIN_GAIN or wins < ceil(.75 * len(groups)):
        reasons.append("insufficient_paired_gain")
    modes, prior = _mode_scores(dev, current), _mode_scores(dev, previous)
    if any(error > prior[mode] + 1e-10 for mode, error in modes.items()):
        reasons.append("mode_regression")
    if model.family == "gp" and (tolerance is None or np.any(after > tolerance)
                                  or any(e > tolerance for e in modes.values())):
        reasons.append("healthy_validation_outside_tolerance")
    if challenge is not None:
        if tolerance is None:
            reasons.append("missing_fault_threshold")
        else:
            events = challenge.groups()
            faults = events + [idx[challenge.modes[idx] == mode] for idx in events
                               for mode in np.unique(challenge.modes[idx])]
            previously_visible = ((_rmse(challenge.errors(reference), faults) > tolerance)
                                  | (_rmse(challenge.residual, faults) > tolerance))
            hidden = _rmse(challenge.errors(model), faults) <= tolerance
            if np.any(previously_visible & hidden):
                reasons.append("masked_fault")
            if model.family == "gp" and not previously_visible.any():
                reasons.append("unverified_fault_visibility")
    return dict(family=model.family, basis=model.basis, validation_rmse=float(after.mean()),
                training_rmse=float(_rmse(train.errors(model), train.groups()).mean()),
                improvement=gain, improved_batches=wins, by_mode=modes, rejected=reasons)


def choose(spec, train, dev, challenge, tolerance, *, verify=None):
    """Compare models on one terminal sensor so a gain cannot hide loss at another sensor."""
    profile = characterize(train, spec.features)
    report = dict(requested=spec.learner, selected="physics", training_profile=profile,
                  validation_batches=len(dev.groups()), coverage=support(train, dev), trials=[],
                  challenge_batches=len(challenge.groups()) if challenge else 0,
                  physics_review=spec.rationale, tier3="disabled")
    blocked = report["blocked"] = []
    if profile["batches"] < MIN_RIDGE_BATCHES or len(dev.groups()) < MIN_VALIDATION:
        blocked.append("insufficient_whole_batches")
    if profile["feature_rank"] < profile["dimensions"] or profile["distinct_inputs"] < profile["dimensions"] + 2:
        blocked.append("insufficient_independent_variation")
    if set(profile["modes"]) != set(dev.modes) or report["coverage"] < .8:
        blocked.append("insufficient_validation_coverage")
    if np.max(np.abs(train.residual)) <= 1e-10:
        blocked.append("no_material_discrepancy")
    if blocked:
        return None, report

    def best(family, bases, reference):
        winner, best_error = reference, float("inf")
        for basis in bases:
            try:
                candidate = ResidualModel.fit(train.x, train.residual, train.batches,
                                              family=family, basis=basis, limit=spec.limit, unit=spec.unit)
                result = _trial(candidate, train, dev, challenge, reference, tolerance)
                if not result["rejected"] and verify is not None:
                    verify(candidate)
            except (ValueError, np.linalg.LinAlgError) as exc:
                report["trials"].append(dict(family=family, basis=basis, rejected=[str(exc)]))
                continue
            report["trials"].append(result)
            if not result["rejected"] and result["validation_rmse"] < best_error:
                winner, best_error = candidate, result["validation_rmse"]
        return winner

    ridge = best("bayesian_ridge", RIDGE_BASES, None)
    model = ridge
    if spec.learner != "bayesian_ridge":
        if not MIN_GP_BATCHES <= profile["batches"] <= MAX_SUPPORT:
            blocked.append("gp_batch_support")
        if profile["distinct_inputs"] < max(12, 3 * profile["dimensions"]):
            blocked.append("gp_input_diversity")
        if challenge is None or tolerance is None:
            blocked.append("gp_needs_development_faults_and_tolerance")
        if tolerance is not None and np.all(_rmse(dev.errors(ridge), dev.groups()) <= tolerance):
            blocked.append("simpler_fit_meets_tolerance")
        if not blocked:
            report["structure"] = repeatable(train, dev, ridge)
            if not report["structure"]["repeated"]:
                blocked.append("no_repeatable_residual_pattern")
        if not blocked:
            model = best("gp", GP_KERNELS, ridge)
    if model is not None:
        sampled = dev.x[np.linspace(0, len(dev.x)-1, min(len(dev.x), 256), dtype=int)]
        std = [model.predict_with_uncertainty(row)[1] for row in sampled]
        report.update(selected=model.family, basis=model.basis, bounds=model.serialize_bounds(),
                      validation_posterior_sd=dict(mean=fmean(std), maximum=max(std), samples=len(std)))
    return model, report


def _subset(plan, keep):
    retained = dict(plan.retained)
    for key in plan.hybrids.keys() - keep.keys():
        retained[key] = "Retain the physical relationship pending stronger development evidence."
    return plan.model_copy(update={"hybrids": keep, "retained": retained})


def _restricted(program, plan):
    """Disable withheld terms without changing the graph or borrowing validation measurements."""
    def evaluate(state, inputs, params, correct, mode):
        def active(key, values):
            return correct(key, values) if key in plan.hybrids else 0.
        return program(state, inputs, params, active, mode)
    return evaluate


def _direct_check(physics, candidate, scales, physics_faults, candidate_faults, limits):
    prior = fmean(error/scales[k] for k, error in physics["rmse"].items())
    current = fmean(error/scales[k] for k, error in candidate["rmse"].items())
    def losses(scores):
        return np.mean([np.asarray(scores["batch_rmse"][k])/scale for k, scale in scales.items()], axis=0)
    reasons = []
    if _gain(prior, current) < MIN_GAIN:
        reasons.append("insufficient_validation_gain")
    paired = losses(candidate) < losses(physics)
    wins = int(paired.sum())
    if wins < ceil(.75 * len(paired)):
        reasons.append("insufficient_paired_wins")
    for mode, scores in candidate["by_mode"].items():
        for tag, error in scores["rmse"].items():
            if error > physics["by_mode"][mode]["rmse"][tag] + 1e-8 * scales[tag]:
                reasons.append(f"mode_regression/{mode}/{tag}")
    for before, after in zip(physics_faults, candidate_faults, strict=True):
        for group, errors in before.items():
            for tag, error in errors.items():
                limit = limits[tag]
                if limit is None or error > limit >= after[group][tag]:
                    reasons.append(f"unverified_or_masked_fault/{tag}")
    return dict(improvement=_gain(prior, current), improved_batches=wins, rejected=sorted(set(reasons)))


class PhysicsBaseline:
    """A single draft's training fit, reused only for its fully checked previews."""

    def __init__(self, plan, equipment, family, train, scales):
        if plan.hybrids:
            raise ValueError("A baseline must be physics only.")
        self.plan = plan
        self.family = family
        self.program = Program(equipment, family, plan, draft=True)
        self.train = train
        self.scales = scales
        self.fitted, self.diagnostics = fit_machine(plan, self.program, train, scales)

    def reuse(self, nominal, equipment, family, train, scales):
        # Retention text explains why a gap stays physical. It cannot affect a fit.
        if (self.family != family or self.program.equipment != equipment or self.train != train
                or self.scales != scales or self.plan != nominal.model_copy(update={"retained": {}})):
            raise ValueError("Baseline does not match the proposed physics or training evidence.")
        # The selection policy appends its own trial and score records to diagnostics.
        return self.fitted, deepcopy(self.diagnostics)


def train_and_select(plan, program, train, dev, scales, faults, family, *, physics_baseline=None):
    """All optimizer inputs are training runs. Only scoring and promotion see held-out groups."""
    equipment = program.equipment
    limits = {tag: equipment.channels[tag].tolerance for tag in plan.machine.outputs}
    direct = {key: h for key, h in plan.hybrids.items() if not h.indirect}
    targets = {tag: key for tag, key in plan.machine.outputs.items()
               if key in plan.hybrids and plan.hybrids[key].indirect}
    nominal = _subset(plan, {})
    physical_program = _restricted(program, nominal)
    if physics_baseline is None:
        baseline, diagnostics = fit_machine(nominal, physical_program, train, scales)
    else:
        baseline, diagnostics = physics_baseline.reuse(nominal, equipment, family, train, scales)
    physical_score = score_machine(nominal, physical_program, dev, baseline)
    report = dict(physics_validation=physical_score, fault_challenges=len(faults), indirect={},
                  validation_batches=len(dev), min_gain=MIN_GAIN, tier3="disabled",
                  physics_review={k: dict(source=node.source, certainty=node.certainty, gap=node.gap,
                                          assumption=node.rationale, justification=plan.hybrids[k].rationale)
                                  for k, node in plan.graph.nodes.items() if k in plan.hybrids})
    active, fitted = nominal, baseline
    if direct:
        if len(train) < MIN_RIDGE_BATCHES:
            raise ValueError("Require five whole training batches for a learned machine correction.")
        proposal = _subset(plan, direct)
        restricted = _restricted(program, proposal)
        joint, info = fit_machine(proposal, restricted, train, scales)

        def fault_scores(spec, fn, params):
            scores = []
            for run in faults:
                metrics = score_machine(spec, fn, [run], params)
                scores.append({None: metrics["rmse"], **{m: v["rmse"] for m, v in metrics["by_mode"].items()}})
            return scores

        comparison = _direct_check(physical_score, score_machine(proposal, restricted, dev, joint),
                                   scales, fault_scores(nominal, physical_program, baseline),
                                   fault_scores(proposal, restricted, joint), limits)
        if info["identifiability"].get("at_bound"):
            comparison["rejected"].append("parameter_at_bound")
        comparison["method"] = "constrained_nonlinear_least_squares"
        comparison["limited_validation"] = len(dev) < MIN_VALIDATION
        report["direct"] = comparison
        if not comparison["rejected"]:
            active, fitted, diagnostics = proposal, joint, info

    selected, corrections = dict(active.hybrids), dict(fitted.corrections)
    if targets:
        training = sample_outputs(plan, program, train, fitted, targets)
        validation = sample_outputs(plan, program, dev, fitted, targets)
        challenges = sample_outputs(plan, program, faults, fitted, targets) if faults else {}
        for tag, key in targets.items():
            spec = plan.hybrids[key]

            def verify(model):
                trial = _subset(plan, selected | {key: spec.model_copy(update={"learner": model.family})})
                new_fit = Fitted(parameters=fitted.parameters, corrections=corrections | {key: model})
                fn = _restricted(program, trial)
                for runs in (faults, train, dev):
                    if runs:
                        score_machine(trial, fn, runs, new_fit)

            model, details = choose(spec, training[tag], validation[tag], challenges.get(tag), limits[tag],
                                    verify=verify)
            report["indirect"][key] = details
            if model is not None:
                selected[key] = spec.model_copy(update={"learner": model.family})
                corrections[key] = model

    final = _subset(plan, selected)
    compiled = Program(equipment, family, final)
    frozen = Fitted(parameters=fitted.parameters, corrections=corrections)
    if targets:
        diagnostics["training"] = score_machine(final, compiled, train, frozen)
    report["selected"] = {k: dict(learner=h.learner, route="indirect" if h.indirect else "direct",
                                  bounds=frozen.corrections[k].serialize_bounds(h)) for k,h in selected.items()}
    report["review_flags"] = []
    if selected and not faults:
        report["review_flags"].append("no_development_fault_challenge")
    if len(dev) < MIN_VALIDATION:
        report["review_flags"].append("insufficient_batches_to_establish_repeatability")
    if plan.machine.unknown_disturbances:
        report["review_flags"].append("unmeasured_disturbances")
    if diagnostics["identifiability"].get("at_bound"):
        report["review_flags"].append("physical_parameter_at_bound")
    diagnostics["selection_policy"] = report
    validation = score_machine(final, compiled, dev, frozen) if selected else physical_score
    return final, compiled, frozen, diagnostics, validation
