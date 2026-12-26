"""Train and freeze one additive output residual without retaining estimator objects."""
from collections import defaultdict
from functools import cached_property
from math import isfinite, sqrt
from typing import Annotated, Literal

import numpy as np
from pydantic import Field, FiniteFloat, model_validator
from scipy.linalg import solve_triangular
from scipy.spatial.distance import cdist
from sievance_calibration.data import Contract, Identifier
from sklearn.gaussian_process import GaussianProcessRegressor
from sklearn.gaussian_process.kernels import Matern, RBF
from sklearn.linear_model import BayesianRidge

from .fit_meter import metered

MAX_SUPPORT = 384
RIDGE_BASES = ("linear", "quadratic", "tanh")
GP_KERNELS = ("matern", "rbf")
Vector = tuple[FiniteFloat, ...]
Matrix = tuple[Vector, ...]
Positive = Annotated[FiniteFloat, Field(gt=0)]


def _design(z, basis):
    if basis == "quadratic":
        z = np.column_stack((z, z*z))
    elif basis == "tanh":
        z = np.tanh(z)
    return np.column_stack((np.ones(len(z)), z))


def _groups(batches, size):
    groups = defaultdict(list)
    for i, batch in enumerate(batches):
        if not isinstance(batch, str) or not batch.strip():
            raise ValueError("Supply a batch ID for every residual.")
        groups[batch].append(i)
    if sum(map(len, groups.values())) != size:
        raise ValueError("Batch IDs must align with residuals.")
    weights = np.empty(size)
    for indices in groups.values():
        weights[indices] = 1 / len(indices)
    return groups, weights


def _support(groups):
    quota = MAX_SUPPORT // len(groups)
    if not quota:
        raise ValueError("Too many batches for the exact GP support budget.")
    selected, noise = [], []
    for rows in groups.values():
        count = min(quota, len(rows))
        positions = ((np.arange(count) + 0.5) * len(rows) / count).astype(int)
        selected.extend(rows[i] for i in positions)
        # Give every batch equal total observation precision, even on a denser grid.
        noise.extend([0.05**2 * count] * count)
    return selected, np.asarray(noise)


class ResidualModel(Contract):
    family: Literal["bayesian_ridge", "gp"]
    basis: Literal["linear", "quadratic", "tanh", "matern", "rbf"]
    unit: Identifier
    limit: Positive | None
    center: Vector
    scale: tuple[Positive, ...]
    weights: Vector
    cholesky: Matrix
    support: tuple[Vector, ...] = Field(default=(), max_length=MAX_SUPPORT)
    amplitude: Positive = 1.

    @model_validator(mode="after")
    def dimensions(self):
        n = len(self.center)
        if n == 0 or len(self.scale) != n:
            raise ValueError("Inconsistent correction feature dimensions.")
        if self.family == "gp":
            if self.basis not in GP_KERNELS or not self.support or any(len(x) != n for x in self.support):
                raise ValueError("Require a GP kernel and one support column per feature.")
            width = len(self.support)
        else:
            if self.basis not in RIDGE_BASES or self.support or self.amplitude != 1:
                raise ValueError("Require a fixed Bayesian Ridge basis without GP support.")
            width = 1 + n * (2 if self.basis == "quadratic" else 1)
        if (len(self.weights) != width or len(self.cholesky) != width
                or any(len(row) != width or row[i] <= 0 or any(row[i+1:])
                       for i, row in enumerate(self.cholesky))):
            raise ValueError("Inconsistent posterior dimensions or Cholesky factor.")
        return self

    @classmethod
    @metered
    def fit(cls, x, y, batches, *, family, basis, limit, unit):
        """Fit observed minus nominal output. The caller supplies training records only."""
        x, y = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
        if (x.ndim != 2 or not x.size or y.shape != (len(x),)
                or not np.isfinite(x).all() or not np.isfinite(y).all()):
            raise ValueError("Require finite aligned training features and scalar residuals.")
        groups, weights = _groups(batches, len(x))
        center = np.average(x, axis=0, weights=weights)
        scale = np.sqrt(np.average((x-center)**2, axis=0, weights=weights))
        if np.any(scale <= np.finfo(float).eps * np.maximum(1, abs(center))):
            raise ValueError("A correction feature lacks training variation.")
        z = (x-center)/scale
        common = dict(family=family, basis=basis, unit=unit, limit=limit, center=center, scale=scale)
        if family == "bayesian_ridge" and basis in RIDGE_BASES:
            design = _design(z, basis)
            if np.linalg.matrix_rank(design) < design.shape[1]:
                raise ValueError("Rank-deficient residual basis. Reduce features or choose a simpler basis.")
            # An explicit intercept gives it posterior uncertainty as well.
            estimator = BayesianRidge(fit_intercept=False)
            # Repeating a batch's samples must not tighten posterior uncertainty.
            # Keep effective count above the basis rank for the noise-precision update.
            effective_count = max(len(groups), design.shape[1] + 1)
            estimator.fit(design, y, sample_weight=weights * effective_count / len(groups))
            return cls(**common, weights=estimator.coef_, cholesky=np.linalg.cholesky(estimator.sigma_))
        if family == "gp" and basis in GP_KERNELS:
            ids, noise = _support(groups)
            amplitude = float(np.sqrt(np.average(y*y, weights=weights)))
            if not amplitude:
                raise ValueError("No discrepancy for a GP to learn.")
            kernel = Matern(nu=1.5) if basis == "matern" else RBF()
            estimator = GaussianProcessRegressor(kernel=kernel, optimizer=None, normalize_y=False, alpha=noise)
            estimator.fit(z[ids], y[ids] / amplitude)
            return cls(**common, support=z[ids], weights=estimator.alpha_, cholesky=estimator.L_,
                       amplitude=amplitude)
        raise ValueError("Unsupported correction family or incompatible basis.")

    def __eq__(self, other):
        # Cached NumPy arrays are execution details, not model parameters.
        return isinstance(other, ResidualModel) and self.model_dump() == other.model_dump()

    @cached_property
    def _points(self):
        return np.asarray(self.support)

    @cached_property
    def _factor(self):
        return np.asarray(self.cholesky)

    def _row(self, features):
        x = np.asarray(features, dtype=float)
        if x.shape != (len(self.center),) or not np.isfinite(x).all():
            raise ValueError("Supply one finite value per correction feature.")
        z = ((x - self.center) / self.scale)[None, :]
        if self.family == "bayesian_ridge":
            return _design(z, self.basis)[0]
        if self.basis == "rbf":
            return np.exp(-0.5 * cdist(z, self._points, "sqeuclidean")[0])
        distance = sqrt(3.) * cdist(z, self._points, "euclidean")[0]
        # Infinite distances from squared-distance overflow have zero covariance.
        return (1 + np.where(np.isinf(distance), 0., distance)) * np.exp(-distance)

    def _mean(self, row):
        value = float(row @ self.weights) * self.amplitude
        if not isfinite(value):
            raise ValueError("Non-finite residual prediction.")
        return value if self.limit is None else max(-self.limit, min(self.limit, value))

    def predict(self, hybrid, features):
        """Use only the stored fit and bounds when replaying a frozen model."""
        return self._mean(self._row(features))

    def predict_with_uncertainty(self, hybrid=None, features=None):
        """Bounded prediction and latent posterior SD before clipping. Excludes sensor and physics error."""
        row = self._row(hybrid if features is None else features)
        if self.family == "gp":
            projected = solve_triangular(self._factor, row, lower=True, check_finite=False)
            std = self.amplitude * sqrt(max(0., 1. - projected @ projected))
        else:
            std = float(np.linalg.norm(row @ self._factor))
        if not isfinite(std):
            raise ValueError("Non-finite posterior uncertainty.")
        return self._mean(row), std

    def serialize_bounds(self, hybrid=None):
        return dict(unit=self.unit, limit=self.limit, lower=-self.limit if self.limit else None,
                    upper=self.limit, uncertainty="latent_posterior_sd_before_clipping")
