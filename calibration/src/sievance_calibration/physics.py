"""Reusable scalar state model interface and the lyophilizer shelf heat balance."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Protocol

import numpy as np
from numpy.typing import NDArray
from scipy.integrate import solve_ivp

from .data import ReplayInput

Vector = NDArray[np.float64]
# State and control temperatures are in K. Rates and integration time use minutes.
RateFunction = Callable[[float, float, float], float]


@dataclass(frozen=True)
class Parameter:
    name: str
    initial: float
    lower: float
    upper: float


class PhysicsModel(Protocol):
    id: str
    parameters: tuple[Parameter, ...]

    def features(self, shelf: float, fluid: float, ambient: float) -> Vector: ...
    def rate(self, shelf: float, fluid: float, ambient: float, parameters: Vector) -> float: ...


class ShelfThermalModel:
    id = "lyophilizer-shelf-thermal.v1"
    parameters = (
        Parameter("fluid_coupling_per_min", 0.18, 0.0, 3.0),
        Parameter("ambient_coupling_per_min", 0.025, 0.0, 3.0),
    )

    def features(self, shelf: float, fluid: float, ambient: float) -> Vector:
        return np.array([fluid - shelf, ambient - shelf], dtype=float)

    def rate(self, shelf: float, fluid: float, ambient: float, parameters: Vector) -> float:
        fluid_rate, ambient_rate = parameters
        return float(fluid_rate * (fluid - shelf) + ambient_rate * (ambient - shelf))


class RadiativeShelf(ShelfThermalModel):
    """Use a fourth-power room exchange term instead of a linear room term."""
    id = "lyophilizer-shelf-radiative.v1"
    # Scale the fitted coefficient to the local slope at 300 K, in inverse minutes.
    reference_k = 300.0

    def features(self, shelf, fluid, ambient):
        return np.array([fluid - shelf, (ambient**4 - shelf**4) / (4 * self.reference_k**3)])

    def rate(self, shelf, fluid, ambient, parameters):
        return float(self.features(shelf, fluid, ambient) @ parameters)


DEFAULT_PHYSICS = ShelfThermalModel.id
PHYSICS_MODELS: dict[str, PhysicsModel] = {
    DEFAULT_PHYSICS: ShelfThermalModel(), RadiativeShelf.id: RadiativeShelf(),
}


def physics_model(model_id: str) -> PhysicsModel:
    try:
        return PHYSICS_MODELS[model_id]
    except KeyError as exc:
        raise ValueError(f"Unknown physics model {model_id!r}.") from exc


def integrate(batch: ReplayInput, rate: RateFunction) -> Vector:
    minutes = np.asarray(batch.elapsed_seconds) / 60
    fluid = np.asarray(batch.fluid_temperature_k)
    ambient = np.asarray(batch.ambient_temperature_k)

    def rhs(time: float, state: Vector) -> list[float]:
        return [rate(float(state[0]), float(np.interp(time, minutes, fluid)), float(np.interp(time, minutes, ambient)))]

    result = solve_ivp(rhs, (0.0, float(minutes[-1])), [batch.initial_shelf_temperature_k],
                       t_eval=minutes, rtol=1e-7, atol=1e-7, max_step=float(np.median(np.diff(minutes))))
    if not result.success or result.y.shape != (1, len(minutes)) or not np.isfinite(result.y).all():
        raise ValueError(f"Temperature integration failed for batch {batch.batch_id!r}.")
    return result.y[0]
