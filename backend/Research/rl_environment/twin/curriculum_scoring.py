"""Shared scoring contract for practice, independent acceptance and final evaluation."""

from dataclasses import asdict, replace
from functools import partial

from . import curriculum_model as model
from .curriculum_fidelity import TRANSFER_HISTORY, FidelityConfig, evaluate, water_constraints
from .curriculum_policy import evaluate_reference
from .curriculum_rewards import audited


MIN_GAIN = .005


def has_corrections(artifact):
    return artifact.payload.family == 'hybrid' and bool(artifact.payload.residuals)


def hybrid_failures(artifact, ablations, schema):
    if not has_corrections(artifact):
        return ['This level requires a hybrid fit with at least one selected learned correction.']

    def gain(variant, target):
        comparison = ablations.get(variant)
        if not comparison or comparison['integrity_errors']:
            return float('-inf')
        return comparison['nrmse_without_minus_full'].get(target, float('-inf'))

    failures = []
    for name in artifact.payload.residuals:
        tests = (f'mask_relationship:{name}', f'refit_without_relationship:{name}', 'refit_without_residual')
        for variant in tests:
            if gain(variant, name) <= MIN_GAIN:
                failures.append(f'{name} needs a verified improvement above {MIN_GAIN} NRMSE against {variant}.')
    if not any(min(gain('mask_physics', var.name), gain('refit_without_physics', var.name)) > MIN_GAIN
               for var in schema.targets if var.critical):
        failures.append('Physics must improve a critical target against both its mask and the ML-only refit.')
    return failures


def ablate(task, artifact) -> dict[str, tuple[model.TwinArtifact | None, str | None]]:
    variants = {}
    for component in ('physics', 'residual'):
        variants[f'mask_{component}'] = (model.mask(artifact, component), None)
        try:
            variants[f'refit_without_{component}'] = (model.retrain(task, artifact, component), None)
        except (ArithmeticError, RuntimeError, ValueError) as exc:
            variants[f'refit_without_{component}'] = (None, str(exc))
    for name in artifact.payload.residuals:
        start = model.TARGETS.index(name)
        coefficients = tuple((0.0,) * len(row) if index == start else row
                             for index, row in enumerate(artifact.payload.correction))
        remaining = tuple(value for value in artifact.payload.residuals if value != name)
        variants[f'mask_relationship:{name}'] = (model.TwinArtifact.freeze(artifact.payload.model_copy(
            update={'correction': coefficients, 'residuals': remaining})), None)
        try:
            refitted = model.fit(task, 'hybrid', residuals=remaining, run_ids=artifact.training_run_ids,
                                 ridge=artifact.payload.ridge)
            variants[f'refit_without_relationship:{name}'] = (refitted, None)
        except (ArithmeticError, RuntimeError, ValueError) as exc:
            variants[f'refit_without_relationship:{name}'] = (None, str(exc))
    return variants


def _errors(result: dict) -> dict[str, float]:
    return {name: metrics['nrmse'] for domain in result['subsystems'].values()
            for name, metrics in domain['variables'].items()}


def score_cohort(task, artifact, choices, cases, variants, proxy) -> dict:
    config = FidelityConfig(forecast_inputs='planned', require_counterfactual=task.level == 5,
                            maximum_history=TRANSFER_HISTORY if task.level >= 4 else None)
    constraints = water_constraints(task.schema)

    def score(candidate, options=config):
        return evaluate(task.schema, cases, partial(model.predict, candidate), config=options, constraints=constraints)

    result = score(artifact)
    public_inputs_only = score(artifact, replace(config, forecast_inputs='observed'))
    full = _errors(result)
    ablations = {}
    for label, (variant, error) in variants.items():
        scored = (evaluate(task.schema, cases, partial(model.predict, variant), config=config, constraints=())
                  if variant is not None else None)
        without = _errors(scored) if scored is not None else {}
        ablations[label] = {
            'artifact_id': variant.artifact_id if variant is not None else None,
            'integrity_errors': scored['integrity_errors'] if scored is not None else [error],
            'nrmse_by_variable': without,
            'nrmse_without_minus_full': {name: without[name] - value for name, value in full.items() if name in without},
            'subsystem_scores': {name: item['score'] for name, item in scored['subsystems'].items()} if scored else {},
        }
    decision_metrics = None
    requirements = []
    if task.level >= 3:
        requirements.extend(hybrid_failures(artifact, ablations, task.schema))
    if task.level >= 4:
        seen = {run.equipment_id for run in (*task.training, *task.validation)}
        if any(case.device.equipment_id in seen for case in cases):
            requirements.append('All evaluated equipment must be unseen during construction.')
    if task.level == 5 and result['integrity_passed']:
        decision_metrics = evaluate_reference(artifact, task.schema, cases, policy=choices)
        requirements.extend(decision_metrics['quality_failures'])
    reward = audited(task.schema, proxy, result, requirements=requirements, decisions=decision_metrics,
                     eligible=task.level < 3 or has_corrections(artifact))
    return {
        'reward': reward,
        'evaluation_spec': {'fidelity': asdict(config), 'minimum_ablation_gain': MIN_GAIN,
                            'constraints': [{'name': item.name, 'unit': item.unit, 'tolerance': item.tolerance,
                                             'subsystem': item.subsystem} for item in constraints]},
        'fidelity': result, 'without_announced_commands': public_inputs_only,
        'decisions': decision_metrics, 'ablations': ablations,
        'level_requirement_failures': requirements,
        'case_manifest': [{'case_id': case.case_id, 'device': asdict(case.device), 'kind': case.kind,
                           'observed_rows': len(case.raw.time_s), 'outcome_rows': len(case.truth_times_s),
                           'intervention_s': case.intervention_s, 'counterpart_id': case.counterpart_id}
                          for case in cases],
    }
