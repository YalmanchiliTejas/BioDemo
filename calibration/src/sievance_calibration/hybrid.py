"""Serializable model proposals and small train-only correction functions."""
from __future__ import annotations

from math import isfinite
from typing import Literal

import numpy as np
from pydantic import FiniteFloat, Field, model_validator
from scipy.optimize import least_squares

from .data import Contract, Identifier


class Design(Contract):
    architecture: Literal["physics", "serial", "parallel"]
    rationale: Identifier
    correction: Literal["none", "bounded", "unbounded"]
    target: Identifier | None = None
    feature: Identifier | None = None
    learner: Literal["linear", "quadratic"] | None = None
    unit: Identifier | None = None
    limit: FiniteFloat | None = Field(default=None, gt=0, strict=True)

    @model_validator(mode="after")
    def coherent(self):
        if self.architecture == "physics":
            if self.correction != "none" or any((self.feature, self.learner, self.unit, self.limit, self.target)):
                raise ValueError("Physics alone requires correction=none and no learned terms.")
            return self
        if self.correction == "none" or not all((self.feature, self.learner, self.unit)):
            raise ValueError("Hybrid designs require a correction, feature, learner and unit.")
        if (self.correction == "bounded") != (self.limit is not None):
            raise ValueError("Only a bounded correction takes a positive limit.")
        if (self.architecture == "serial") != (self.target is not None):
            raise ValueError("Specify a target only for a serial correction.")
        return self


class Delta(Contract):
    center: FiniteFloat
    scale: FiniteFloat = Field(gt=0)
    coefficients: tuple[FiniteFloat, ...] = Field(min_length=2, max_length=3)

    def predict(self, feature, design):
        if len(self.coefficients) != (3 if design.learner == "quadratic" else 2):
            raise ValueError("Correction coefficients do not match the proposed learner.")
        z = (feature - self.center) / self.scale
        value = self.coefficients[0] + z * self.coefficients[1]
        if len(self.coefficients) == 3:
            value += z * z * self.coefficients[2]
        if not isfinite(value):
            raise ValueError("Non-finite correction.")
        return float(design.limit * np.tanh(value) if design.limit else value)


def fit_delta(design, feature, errors):
    """Fit through the proposed equation. The callback maps a vector of deltas to errors."""
    x = np.asarray(feature, dtype=float)
    center, scale = float(x.mean()), float(x.std())
    if not isfinite(scale) or scale <= np.finfo(float).eps * max(1, abs(center)):
        raise ValueError("Correction feature has no usable training variation.")
    z = (x - center) / scale
    basis = np.column_stack([np.ones_like(z), z] + ([z*z] if design.learner == "quadratic" else []))

    def objective(weights):
        delta = basis @ weights
        if design.limit:
            delta = design.limit * np.tanh(delta)
        return errors(delta)

    result = least_squares(objective, np.zeros(basis.shape[1]), max_nfev=100)
    if not result.success or not np.isfinite(result.fun).all():
        raise ValueError("Correction fit did not converge.")
    rank = int(np.linalg.matrix_rank(result.jac))
    if rank < basis.shape[1]:
        raise ValueError("Correction is not identifiable on the training runs.")
    return Delta(center=center, scale=scale, coefficients=result.x.tolist())
