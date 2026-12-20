from dataclasses import dataclass

import numpy as np
from scipy.optimize import least_squares

from ..twin.curriculum_scoring import MIN_GAIN
from .equations import Assembly, Audit, FitSpec, Model
from .rigs import PHASES, targets


BOUNDS = {'loss': (.05, 2.5), 'extra_loss': (.01, 2.), 'drive_tau_s': (.1, .8), 'weight': (0., 2.), 'saturation': (0., 2.)}
BALANCE_TOLERANCE_J = 1.e-6


@dataclass(frozen=True)
class Fit:
    model: Model
    diagnostics: dict

    @property
    def passed(self):
        return not self.diagnostics['failures']


def simulate(model, rows, *, check=False):
    state = (0., 0., 0.)
    predicted = [state[:2]]
    peak = 0.
    for u, d, *_ in rows[:-1]:
        after = model.step(state, u, d)
        if check:
            peak = max(peak, model.balance_error(state, after, u, d))
        state = after
        predicted.append(state[:2])
    return np.asarray(predicted), peak


def _measured(rows):
    return np.asarray([row[2:4] for row in rows], dtype=float)


def _fit(task, batches, assembly: Assembly, spec: FitSpec, kind):
    inertia, storage, tau = (rating for _, rating in task.ratings)
    free = spec.free + (() if kind == 'physics' else ('weight',))
    if kind == 'joint':
        free += ('saturation',)
    low, high = np.array([BOUNDS[name] for name in free]).T
    observed = tuple(_measured(rows) for rows in batches)
    scales = np.array([v.scale for v in targets(task.rig).targets])

    def build(values):
        p = dict(zip(free, values, strict=True))
        return Model(assembly=assembly, inertia=inertia, storage=storage, tau=p.get('drive_tau_s', tau),
                     loss=p.get('loss', spec.fixed_loss) + p.get('extra_loss', 0.),
                     kind=kind, weight=p.get('weight', 0.), saturation=p.get('saturation', 0.))

    def errors(values):
        model = build(values)
        residuals = []
        for rows, y in zip(batches, observed, strict=True):
            delta = (simulate(model, rows)[0] - y) / scales
            residuals.extend(delta[np.isfinite(y)])
        return np.asarray(residuals)

    optimum = least_squares(errors, (low + high) / 2, bounds=(low, high), max_nfev=35)
    singular = np.linalg.svd(optimum.jac * (high - low), compute_uv=False)
    rank = int(np.count_nonzero(singular > max(1.e-6, singular[0] * 1.e-5)))
    condition = float(singular[0] / singular[-1]) if rank == len(free) else None
    failures = []
    if not optimum.success or not np.isfinite(optimum.fun).all():
        failures.append('fit did not converge')
    if condition is None or condition > 1.e4:
        failures.append('confounded or unobservable parameters, fix one or simplify')
    at_bound = np.minimum(optimum.x - low, high - optimum.x) <= (high - low) * 1.e-5
    active_bounds = {name: 'low' if value < (lo + hi) / 2 else 'high'
                     for name, value, lo, hi, active in zip(free, optimum.x, low, high, at_bound, strict=True)
                     if active}
    if active_bounds:
        failures.append('parameter reached a bound')
    model = build(optimum.x)
    if model.loss > BOUNDS['loss'][1]:
        failures.append('combined linear loss exceeds the bench limit')
    return Fit(model, {'parameters': dict(zip(free, optimum.x.tolist(), strict=True)),
                       'bounds': {p: BOUNDS[p] for p in free}, 'sensitivity_rank': rank,
                       'condition': condition, 'active_bounds': active_bounds,
                       'observations': int(optimum.fun.size), 'failures': failures})


def training(task, audit: Audit, names):
    available = {batch.run_id: batch for batch in task.batches}
    if not 3 <= len(names) == len(set(names)) or not set(names) <= available.keys():
        raise ValueError('Select at least three different public batches.')
    return {name: audit.rows(available[name]) for name in names}


def calibrate(task, rows, assembly, spec, kind='physics'):
    assembly.check(task.rig)
    spec.check()
    return _fit(task, tuple(rows.values()), assembly, spec, kind)


def _scores(errors, variables):
    return {v.name: float(np.sqrt(np.nanmean(errors[:, i] ** 2)) / v.scale)
            for i, v in enumerate(variables)}


def cross_validate(task, rows, assembly, spec, kind='physics'):
    variables = targets(task.rig).targets
    folds, residuals, phases = [], [], []
    masked = {}
    peak = 0.
    for held, test in rows.items():
        train = {key: batch for key, batch in rows.items() if key != held}
        fit = calibrate(task, train, assembly, spec, kind)
        predicted, balance = simulate(fit.model, test, check=True)
        delta = _measured(test) - predicted
        residuals.append(delta)
        for term in fit.model.terms:
            reduced, _ = simulate(fit.model.without(term), test)
            masked.setdefault(term, []).append(_measured(test) - reduced)
        phases.extend(row[-1] for row in test)
        peak = max(peak, balance)
        folds.append({'held': held, 'trained': tuple(train), 'fit': fit.diagnostics,
                      'nrmse': _scores(delta, variables)})
    delta = np.vstack(residuals)
    by_phase = {name: _scores(delta[np.array(phases) == i], variables) for i, name in enumerate(PHASES)}
    radii = np.nanquantile(np.abs(delta), .95, axis=0)
    return {'folds': folds, 'nrmse': _scores(delta, variables), 'by_phase': by_phase,
            'masked_nrmse': {term: _scores(np.vstack(errors), variables) for term, errors in masked.items()},
            'radii': tuple(max(3 * v.sensor_std, float(r)) for r, v in zip(radii, variables, strict=True)),
            'max_balance_error_j': peak}


def triage(rows, assembly, report):
    mismatch = []
    for name, batch in rows.items():
        release = next(i for i, row in enumerate(batch) if row[-1] == 2)
        edge = next(i for i, row in enumerate(batch) if row[0] == 0)
        if release != edge:
            mismatch.append((name, release - edge))
    if mismatch:
        return 'alignment', {'release_minus_command_ticks': mismatch}
    if assembly.restoring == 'free' or assembly.drive == 'direct':
        return 'structure', {'reason': 'The assembly omits storage feedback or the documented drive dynamics.'}
    if any(fold['fit']['failures'] for fold in report['folds']):
        return 'calibration', {'reason': 'A training fold failed the parameter gate.'}
    if max(report['nrmse'].values()) <= MIN_GAIN:
        return 'noise', {'reason': 'Insufficient residual error to justify a correction.'}
    return 'dynamics', {'reason': 'Test a correction on held batches before accepting it.'}


def usable_comparison(diagnostics):
    # A constrained optimum at zero is a legitimate simpler prediction, never a candidate.
    return not diagnostics['failures'] or (diagnostics['failures'] == ['parameter reached a bound']
                                           and diagnostics['active_bounds'] == {'weight': 'low'})


def hybrid_gate(physics, hybrid, reduced):
    """Require each term to help even after the remaining parameters are re-optimized."""
    failures = []
    if any(fold['fit']['failures'] for fold in hybrid['folds']):
        failures.append('A hybrid fold failed the parameter gate.')
    if hybrid['max_balance_error_j'] > BALANCE_TOLERANCE_J:
        failures.append('Power balance failed.')
    for name, value in hybrid['nrmse'].items():
        if physics['nrmse'][name] - value <= MIN_GAIN:
            failures.append(f'{name} needs more than {MIN_GAIN} out-of-fold improvement.')
    contributions = {}
    for term, masked in hybrid['masked_nrmse'].items():
        refit = reduced[term]
        diagnostics = [f['fit'] for f in refit['folds']]
        if not all(map(usable_comparison, diagnostics)):
            failures.append(f'Invalid comparison after removing {term}.')
        gains = {key: {name: errors[name] - value for name, value in hybrid['nrmse'].items()}
                 for key, errors in [('mask', masked), ('refit', refit['nrmse'])]}
        contributions[term] = {**gains, 'refit_folds': [
            {'held': f['held'], 'trained': f['trained'], 'failures': f['fit']['failures'],
             'active_bounds': f['fit']['active_bounds']} for f in refit['folds']]}
        for name in masked:
            if min(gains['mask'][name], gains['refit'][name]) <= MIN_GAIN:
                failures.append(f'Insufficient evidence for {term} on {name} after masking and refitting.')
    return failures, contributions
