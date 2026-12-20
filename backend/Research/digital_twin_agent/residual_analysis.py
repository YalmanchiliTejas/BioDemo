"""Characterize the discrepancy on whole trajectories before choosing a learner."""
from dataclasses import dataclass
from math import ceil

import numpy as np

from .dynamics import _start, _trajectory


@dataclass(frozen=True)
class Samples:
    x: np.ndarray
    residual: np.ndarray
    batches: np.ndarray
    modes: np.ndarray

    def groups(self):
        return [np.flatnonzero(self.batches == k) for k in dict.fromkeys(self.batches)]

    def errors(self, model=None):
        if model is None:
            return self.residual
        return self.residual - np.array([model.predict(None, row) for row in self.x])


def sample_outputs(plan, program, runs, fitted, features):
    """Observe feature values only at measurement ticks, never internal solver steps."""
    rows = {tag: [] for tag in features}
    machine = plan.machine
    for run in runs:
        recorded = {k: [] for k in plan.hybrids}

        def correct(key, values):
            correction = fitted.corrections.get(key)
            return correction.predict(plan.hybrids[key], values) if correction else 0.

        def record(key, values):
            recorded[key].append(values)
            return correct(key, values)

        predictions = _trajectory(machine, program, run, fitted.parameters, correct, record=record)
        for tag, source in features.items():
            for i in range(_start(machine, tag), len(run.times)):
                x = (recorded[source][i] if isinstance(source, str)
                     else tuple(run.values[k][i] for k in source))
                rows[tag].append((x, run.values[tag][i] - predictions[tag][i], run.batch_id, run.modes[i]))
    return {tag: Samples(*(np.asarray(column) for column in zip(*values, strict=True)))
            for tag, values in rows.items()}


def _correlation(left, right):
    if len(left) < 2 or np.std(left) == 0 or np.std(right) == 0:
        return None
    return float(np.corrcoef(left, right)[0, 1])


def characterize(data, names):
    x, y = data.x, data.residual
    batches = data.groups()
    pairs = [idx for idx in batches if len(idx) > 1]
    lag = None
    if pairs:
        lag = _correlation(np.concatenate([y[idx[:-1]] for idx in pairs]),
                           np.concatenate([y[idx[1:]] for idx in pairs]))
    features = {}
    for column, name in enumerate(names):
        values = x[:, column]
        features[name] = dict(quantiles=np.quantile(values, [0, .1, .5, .9, 1]).tolist(),
                              distinct=len(np.unique(values)), correlation=_correlation(values, y),
                              squared_correlation=_correlation((values - values.mean())**2, y),
                              varying_batches=sum(int(np.ptp(values[idx]) > 0) for idx in batches))
    scale = x.std(axis=0)
    z = (x - x.mean(axis=0)) / np.where(scale > 0, scale, 1)
    rank = int(np.linalg.matrix_rank(z, tol=1e-6 * np.sqrt(len(x)))) if names else 0
    cross = {a: {b: _correlation(x[:, i], x[:, j]) for j, b in enumerate(names[:i])}
             for i, a in enumerate(names) if i}
    return dict(batches=len(batches), samples=len(y), dimensions=len(names), feature_rank=rank,
                distinct_inputs=len(np.unique(x, axis=0)), features=features, correlations=cross,
                residual_mean=float(y.mean()), residual_variance=float(y.var()),
                residual_quantiles=np.quantile(y, [0, .1, .5, .9, 1]).tolist(), lag_one=lag,
                modes=sorted(set(data.modes.tolist())))


def repeatable(train, validation, model=None):
    """Check if a train-only binned residual profile predicts errors on separate validation runs."""
    y, actual = train.errors(model), validation.errors(model)
    source_groups = train.groups()
    groups = validation.groups()
    needed = max(3, ceil(.75 * len(groups)))
    result = dict(repeated=False, agreeing_batches=0, required=needed, feature_index=None)
    for j, values in enumerate(train.x.T):
        edges = np.unique(np.quantile(values, np.arange(1, 8)/8))
        bins = np.searchsorted(edges, values)
        dev_bins = np.searchsorted(edges, validation.x[:, j])
        profile = np.zeros(len(edges)+1)
        supported = np.zeros_like(profile, dtype=bool)
        for b in range(len(profile)):
            means = [y[ids[bins[ids] == b]].mean() for ids in source_groups if np.any(bins[ids] == b)]
            if len(means) >= 3:
                profile[b] = np.mean(means)
                supported[b] = True
        if supported.sum() < 4:
            continue
        votes = 0
        for idx in groups:
            good = idx[supported[dev_bins[idx]]]
            if len(good) < max(3, .8 * len(idx)):
                continue
            expected = profile[dev_bins[good]]
            error = actual[good]
            before = float(np.mean(error**2))
            if before > 1e-20 and np.mean((error-expected)**2) < .8 * before:
                votes += 1
        if votes > result["agreeing_batches"]:
            result.update(repeated=votes >= needed, agreeing_batches=votes, feature_index=j)
    return result


def support(train, validation):
    """Use training scales and same-mode nearest neighbors to flag unsupported extrapolation."""
    from scipy.spatial import cKDTree

    spread = train.x.std(axis=0)
    scale = np.where(spread > 0, spread, 1.)
    inside = np.zeros(len(validation.x), dtype=bool)
    for mode in set(train.modes):
        base = train.x[train.modes == mode]
        idx = validation.modes == mode
        query = validation.x[idx]
        distance = cKDTree(base/scale).query(query/scale)[0]
        in_range = ((query >= base.min(axis=0)) & (query <= base.max(axis=0))).all(axis=1)
        inside[idx] = in_range & (distance <= 1.)
    return min(float(np.mean(inside[group])) for group in validation.groups())
