"""Diagnostic only. Compare two internal loss terms on public mechanical and electrical rigs."""

import json

import numpy as np

from ..constructor.calibration import calibrate, cross_validate, hybrid_gate, simulate, training
from ..constructor.episode import Episode, reference
from ..constructor.rigs import DT, RIGS, cases, public_task, targets


def mixed_rows(rows, base, rng=None):
    """Generate both losses. Only the training batches inherit missing sensors and noise."""
    model = base.model_copy(update={'kind': 'joint', 'loss': .3, 'weight': 1.2, 'saturation': .4})
    state = (0., 0., 0.)
    output = []
    for u, d, q, v, phase in rows:
        y = state[:2]
        if rng is not None:
            y = tuple(None if obs is None else true + rng.normal(0., .002)
                      for obs, true in zip((q, v), state[:2], strict=True))
        output.append((u, d, *y, phase))
        for _ in range(8):
            state = model.step(state, u, d, DT / 8)
    return output


def trajectory_error(model, rows, scales):
    observed = np.asarray([r[2:4] for r in rows], dtype=float)
    prediction, _ = simulate(model, rows)
    return np.sqrt(np.mean(((prediction - observed) / scales) ** 2, axis=0))


def shifted_check(task, artifact, batches, mixed, scales, best_single):
    base = artifact.model
    fitted = calibrate(task, batches, base.assembly, artifact.fit, 'joint')
    single = calibrate(task, batches, base.assembly, artifact.fit, best_single)
    gains = []
    for draw in range(5):
        shift, = [c for c in cases(task, f'term-check/{draw}/{task.seed}') if c.kind == 'unseen']
        test = [(*inputs, *y, None) for inputs, y in zip(shift.schedule, shift.truth, strict=True)]
        if mixed:
            test = mixed_rows(test, base)
        gains.append((trajectory_error(single.model, test, scales)
                      - trajectory_error(fitted.model, test, scales)).tolist())
    return {'single_selected_on_public_folds': best_single, 'single_identified_and_in_bounds': single.passed,
            'joint_identified_and_in_bounds': fitted.passed, 'gains_by_draw': gains}


def compare(task, artifact, mixed, names):
    batches = training(task, artifact.audit, names)
    base = artifact.model
    if artifact.fit.free != ('loss',):
        raise ValueError('The probe assumes only the nameplate parameters are shared across folds.')
    if mixed:
        rng = np.random.default_rng(task.seed)
        batches = {key: mixed_rows(rows, base, rng) for key, rows in batches.items()}
    variables = targets(task.rig).targets
    scales = np.asarray([v.scale for v in variables])
    reports = {kind: cross_validate(task, batches, base.assembly, artifact.fit, kind)
               for kind in ('physics', 'serial', 'bounded', 'joint')}
    full = calibrate(task, batches, base.assembly, artifact.fit, 'joint')
    reduced = {term: reports[full.model.without(term).kind] for term in full.model.terms}
    failures, gains = hybrid_gate(reports['physics'], reports['joint'], reduced)
    best_single = min(('serial', 'bounded'), key=lambda k: max(reports[k]['nrmse'].values()))
    failures.extend(full.diagnostics['failures'])
    return {'rig': task.rig, 'seed': task.seed, 'mixed_control': mixed, 'batches': names,
            'folds': reports['joint']['folds'], 'contributions': gains, 'failures': failures,
            'peak_work_error_j': reports['joint']['max_balance_error_j'],
            'shifted_check': shifted_check(task, artifact, batches, mixed, scales, best_single),
            'nrmse': {k: v['nrmse'] for k, v in reports.items()},
            'minimum_gain_over_single_refits': min(min(g['refit'].values()) for g in gains.values()),
            'both_terms_supported': not failures}


if __name__ == '__main__':
    for rig in RIGS:
        for seed in (11, 31, 53):
            task = public_task(rig, seed)
            env = Episode(task, replay=True)
            reference(env)
            for mixed in (False, True):
                for names in [('B0', 'B1', 'B2', 'B3'), ('B0', 'B1', 'B4', 'B5')]:
                    print(json.dumps(compare(task, env.submission, mixed, names), allow_nan=False), flush=True)
