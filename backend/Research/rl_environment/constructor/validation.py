from dataclasses import asdict
from typing import Literal

import numpy as np
from pydantic import Field, FiniteFloat
from sievance_calibration.data import Contract, digest

from ..twin.curriculum_fidelity import FidelityConfig, evaluate
from ..twin.curriculum_rewards import audited
from ..twin.curriculum_scoring import MIN_GAIN
from ..twin.curriculum_types import Prediction
from .calibration import BALANCE_TOLERANCE_J, calibrate, training, usable_comparison
from .equations import Audit, FitSpec, Model
from .rigs import DT, cases, targets


CONFIG = FidelityConfig(horizons_s=(.5, 1., 2.), origin_stride_s=1., forecast_inputs='planned',
                        require_counterfactual=True)


class Artifact(Contract):
    version: Literal['bench-construction-v2'] = 'bench-construction-v2'
    rig: Literal['stage', 'circuit']
    sample_period_s: FiniteFloat = Field(default=DT, ge=DT, le=DT)
    task_digest: str
    catalog_digest: str
    audit: Audit
    batches: tuple[str, ...]
    fit: FitSpec
    model: Model
    radii: tuple[FiniteFloat, FiniteFloat]
    training_peak: FiniteFloat = Field(gt=0)
    estimator: Literal['open', 'ekf']
    cv_errors: dict[str, FiniteFloat]

    @property
    def fingerprint(self):
        return digest(self.model_dump(mode='json'))


def estimate(model, rows, method):
    """Filter a measured prefix, ignoring absent readings and all future samples."""
    state = (0., 0., 0.)
    covariance = np.eye(3) * 1.e-6
    for prior, current in zip(rows, rows[1:]):
        command, load = prior[:2]
        predicted = model.step(state, command, load)
        if method == 'open':
            state = predicted
            continue
        jacobian = np.column_stack([(np.asarray(model.step(np.asarray(state) + delta, command, load))
                                     - predicted) / 1.e-6 for delta in np.eye(3) * 1.e-6])
        covariance = jacobian @ covariance @ jacobian.T + np.diag([1.e-6, 2.e-5, 1.e-5])
        state = np.asarray(predicted)
        for i, reading in enumerate(current[2:4]):
            if reading is not None:
                gain = covariance[:, i] / (covariance[i, i] + .002 ** 2)
                state += gain * (reading - state[i])
                covariance -= np.outer(gain, covariance[i])
    return tuple(map(float, state))


def _arx(batches):
    features, labels = [], []
    for rows in batches.values():
        last = (0., 0.)
        last_features = None
        for u, d, q, v, _ in rows:
            if last_features is not None:
                features.append(last_features)
                labels.append((q, v))
            current = tuple(x if x is not None else y for x, y in zip((q, v), last, strict=True))
            last_features = (*current, *last, u, d, 1.)
            last = current
    x, y = np.asarray(features), np.asarray(labels, dtype=float)

    def fit(values):
        valid = np.isfinite(values)
        return np.linalg.lstsq(x[valid], values[valid], rcond=None)[0]

    return np.column_stack([fit(col) for col in y.T])


def _predictor(artifact, model, *, ml=None, mask_physics=False):
    balances = []

    def predict(history, device, future):
        rows = artifact.audit.rows(history, synchronized=True)
        state = estimate(model, rows, artifact.estimator) if ml is None else (0., 0., 0.)
        if ml is not None:
            previous = (0., 0.)
            for row in rows:
                previous, measured = state[:2], tuple(x if x is not None else y
                                                      for x, y in zip(row[2:4], state[:2], strict=True))
                state = (*measured, 0.)
        time = history.time_s[-1]
        peak = max(abs(row[0]) for row in rows)
        predictions = []
        for end, (u, d) in future:
            peak = max(peak, abs(u))
            steps = round((end - time) / DT)
            if steps < 1 or abs(time + steps * DT - end) > 1.e-9:
                raise ValueError('Forecast is off the instrument clock.')
            for _ in range(steps):
                if ml is not None:
                    output = np.asarray([*state[:2], *previous, u, d, 1.]) @ ml
                    previous, state = state[:2], (*output, 0.)
                elif mask_physics:
                    v = state[1]
                    state = (state[0], v - DT * (model.resistance(v) - model.loss) * v / model.inertia, 0.)
                else:
                    after = model.step(state, u, d)
                    balances.append(model.balance_error(state, after, u, d))
                    state = after
            time = end
            mean = np.asarray(state[:2])
            radius = np.asarray(artifact.radii) * max(1., (peak / artifact.training_peak) ** 2)
            predictions.append(Prediction(end, tuple(mean), tuple(mean - radius), tuple(mean + radius)))
        return tuple(predictions)

    return predict, balances


def forecast(artifact: Artifact, history, future):
    """Use synchronized observations and declared future command and disturbance pairs."""
    artifact.model.assembly.check(artifact.rig)
    if any(abs(t - i * DT) > 1.e-9 for i, t in enumerate(history.time_s)):
        raise ValueError('Provide the complete synchronized prefix on the bench clock.')
    predict, _ = _predictor(artifact, artifact.model)
    return predict(history, None, future)


def score(task, artifact, draw):
    """Only the runner supplies a practice draw. Private draws belong to the evaluator."""
    schema = targets(task.rig)
    cohort = cases(task, draw)
    model = artifact.model
    rows = training(task, artifact.audit, artifact.batches)
    physics = calibrate(task, rows, model.assembly, artifact.fit)

    def assess(candidate, **options):
        predict, balances = _predictor(artifact, candidate, **options)
        result = evaluate(schema, cohort, predict, config=CONFIG, constraints=())
        result['work_balance'] = {'steps': len(balances), 'max_error_j': max(balances, default=None)}
        return result

    full = assess(model)
    requirements = []
    balance = full['work_balance']
    if not balance['steps'] or balance['max_error_j'] > BALANCE_TOLERANCE_J:
        requirements.append('The forecast violates the work balance.')
    if not physics.passed:
        requirements.append('Physics refit failed identification.')
    ablations = {}
    variants = {
        'mask_correction': assess(model.without(model.kind)),
        'refit_physics': assess(physics.model),
        'mask_physics': assess(model, mask_physics=True),
        'refit_ml': assess(model, ml=_arx(rows)),
    }
    comparisons = ['mask_correction', 'refit_physics']
    refits = {}
    if model.kind == 'joint':
        for term in model.terms:
            masked = model.without(term)
            reduced = calibrate(task, rows, model.assembly, artifact.fit, masked.kind)
            refits[term] = reduced.diagnostics
            if not usable_comparison(reduced.diagnostics):
                requirements.append(f'Invalid comparison after removing {term}.')
            variants[f'mask_{term}'] = assess(masked)
            variants[f'refit_without_{term}'] = assess(reduced.model)
            comparisons.extend((f'mask_{term}', f'refit_without_{term}'))

    def error(result, variable):
        return result['subsystems'][variable.subsystem]['variables'][variable.name]['nrmse']

    for key, variant in variants.items():
        gains = {}
        if not variant['integrity_passed']:
            requirements.append(f'{key} could not provide a complete comparison.')
        elif full['integrity_passed']:
            for variable in schema.targets:
                gains[variable.name] = error(variant, variable) - error(full, variable)
        ablations[key] = {'gain': gains, 'integrity_errors': variant['integrity_errors']}
    if full['integrity_passed']:
        for v in schema.targets:
            for key in comparisons:
                if ablations[key]['gain'].get(v.name, 0.) <= MIN_GAIN:
                    requirements.append(f'Unverified learned contribution to {v.name} against {key}.')
        if not any(all(ablations[key]['gain'].get(v.name, 0.) > MIN_GAIN for key in ('mask_physics', 'refit_ml'))
                   for v in schema.targets):
            requirements.append('Unverified physical contribution.')
    reward = audited(schema, artifact.cv_errors, full, requirements=requirements, eligible=model.kind != 'physics')
    return {'reward': reward, 'fidelity': full, 'requirements': requirements, 'ablations': ablations,
            'reduced_fits': refits, 'config': asdict(CONFIG), 'artifact_id': artifact.fingerprint}
