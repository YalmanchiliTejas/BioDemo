"""Fit Gaussian-process rates and serialize only their numeric prediction state."""
from __future__ import annotations

import warnings

import numpy as np
from pydantic import PositiveFloat, FiniteFloat, model_validator
from sklearn.exceptions import ConvergenceWarning
from sklearn.gaussian_process import GaussianProcessRegressor
from sklearn.gaussian_process.kernels import ConstantKernel, RBF, WhiteKernel
from threadpoolctl import threadpool_limits

from .data import Contract
from .physics import Vector


class GaussianRate(Contract):
    center: tuple[FiniteFloat, ...]
    scale: tuple[PositiveFloat, ...]
    length: tuple[PositiveFloat, ...]
    points: tuple[tuple[FiniteFloat, ...], ...]
    coefficients: tuple[FiniteFloat, ...]

    @model_validator(mode="after")
    def dimensions(self) -> "GaussianRate":
        size = len(self.center)
        if (not size or len(self.scale) != size or len(self.length) != size
                or not self.points or len(self.points) != len(self.coefficients)
                or any(len(point) != size for point in self.points)):
            raise ValueError("Invalid Gaussian process dimensions.")
        if not np.isfinite((*self.length, *self.scale)).all():
            raise ValueError("Gaussian process scales must be finite.")
        return self

    def predictor(self):
        center, scale, length, points, coefficients = (np.asarray(value) for value in
            (self.center, self.scale, self.length, self.points, self.coefficients))

        def predict(features: Vector) -> float:
            delta = (points - (features - center) / scale) / length
            squared_distance = np.einsum("ij,ij->i", delta, delta)
            return float(np.exp(-0.5 * squared_distance) @ coefficients)

        return predict


def fit_gaussian(features: Vector, rate: Vector, *, seed: int) -> tuple[GaussianRate, list[str]]:
    center = features.mean(axis=0)
    scale = np.maximum(features.std(axis=0), 0.1)
    target_scale = max(float(np.sqrt(np.mean(rate ** 2))), 1e-4)
    points = (features - center) / scale
    kernel = ConstantKernel(1.0, (1e-4, 100.0)) * RBF(np.ones(features.shape[1]), (0.2, 30.0)) + WhiteKernel(0.02, (1e-6, 1.0))
    regressor = GaussianProcessRegressor(kernel=kernel, alpha=1e-9, random_state=seed)
    with warnings.catch_warnings(record=True) as caught, threadpool_limits(limits=1, user_api="blas"):
        warnings.simplefilter("always", ConvergenceWarning)
        regressor.fit(points, rate / target_scale)
    signal = regressor.kernel_.k1
    # The white-noise kernel affects training weights, but its cross-covariance is zero at prediction.
    return GaussianRate(center=center.tolist(), scale=scale.tolist(), length=signal.k2.length_scale.tolist(),
                        points=points.tolist(),
                        coefficients=(regressor.alpha_ * signal.k1.constant_value * target_scale).tolist()), [
        str(item.message) for item in caught if issubclass(item.category, ConvergenceWarning)
    ]
