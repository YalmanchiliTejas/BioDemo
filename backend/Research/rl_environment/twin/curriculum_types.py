"""Shared data shapes for equipment construction and independent evaluators."""

from dataclasses import dataclass
from math import isfinite

from .data import RawRun


@dataclass(frozen=True, slots=True)
class Variable:
    name: str
    unit: str
    subsystem: str
    scale: float
    bounds: tuple[float, float]
    max_nrmse: float
    max_width: float
    min_coverage: float = 0.50
    critical: bool = True
    sensor_std: float = 0.0

    def __post_init__(self) -> None:
        values = (self.scale, self.max_nrmse, self.max_width, self.min_coverage, *self.bounds)
        if (not self.name or not self.unit or not self.subsystem or not all(map(isfinite, values))
                or min(self.scale, self.max_nrmse, self.max_width) <= 0 or self.bounds[0] >= self.bounds[1]
                or not 0 <= self.min_coverage <= 1 or not isfinite(self.sensor_std) or self.sensor_std < 0):
            raise ValueError('Every variable needs finite bounds, scale and acceptance limits.')


@dataclass(frozen=True, slots=True)
class Device:
    equipment_id: str
    ratings: tuple[tuple[str, float], ...]


@dataclass(frozen=True, slots=True)
class Schema:
    targets: tuple[Variable, ...]
    inputs: tuple[str, ...]

    def __post_init__(self) -> None:
        names = tuple(variable.name for variable in self.targets) + self.inputs
        if not self.targets or not any(variable.critical for variable in self.targets) or len(set(names)) != len(names):
            raise ValueError('Equipment schemas need unique variables and a critical target.')


@dataclass(frozen=True, slots=True)
class Task:
    level: int
    schema: Schema
    training: tuple[RawRun, ...]
    validation: tuple[RawRun, ...]
    devices: tuple[Device, ...]
    plans: tuple[tuple[str, tuple[tuple[float, ...], ...]], ...] = ()
    public_seed: int | None = None


@dataclass(frozen=True, slots=True)
class Evidence:
    source_id: str
    available_s: float
    description: str
    request: str | None = None


@dataclass(frozen=True, slots=True)
class Event:
    event_id: str
    category: str
    subsystem: str
    onset_s: float
    end_s: float
    impact_s: float
    relevant_evidence_ids: tuple[str, ...] = ()
    useful_requests: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Case:
    case_id: str
    raw: RawRun
    device: Device
    truth_times_s: tuple[float, ...]
    truth: tuple[tuple[float, ...], ...]
    schedule: tuple[tuple[float, ...], ...]
    kind: str
    intervention_s: float | None = None
    counterpart_id: str | None = None
    events: tuple[Event, ...] = ()
    evidence: tuple[Evidence, ...] = ()


@dataclass(frozen=True, slots=True)
class Prediction:
    time_s: float
    mean: tuple[float, ...]
    lower: tuple[float, ...]
    upper: tuple[float, ...]
