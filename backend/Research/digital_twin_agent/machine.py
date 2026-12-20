"""Machine-level evidence, proposed scope and executable design contracts."""
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import Field, FiniteFloat, model_serializer, model_validator
from sievance_calibration.data import Contract, Identifier

Positive = Annotated[FiniteFloat, Field(gt=0, strict=True)]
Number = Annotated[FiniteFloat, Field(strict=True)]
Bounds = tuple[Number, Number]
Names = Annotated[tuple[Identifier, ...], Field(min_length=1)]


@dataclass(frozen=True)
class Series:
    batch_id: str
    times: tuple[float, ...]
    values: dict[str, tuple[float, ...]]
    modes: tuple[str, ...]


class Quantity(Contract):
    unit: Identifier
    bounds: Bounds | None = None

    @model_validator(mode="after")
    def ordered(self):
        if self.bounds and self.bounds[0] >= self.bounds[1]:
            raise ValueError("Use increasing physical bounds.")
        return self


class ChannelInfo(Quantity):
    description: Identifier
    role: Literal["control", "disturbance", "output", "mode"] | None = None
    tolerance: Positive | None = None


class Parameter(Contract):
    value: Number
    unit: Identifier
    source: Identifier
    fit_bounds: Bounds | None = None

    @model_validator(mode="after")
    def admissible(self):
        if self.fit_bounds and not self.fit_bounds[0] < self.value < self.fit_bounds[1]:
            raise ValueError("Start each fitted parameter strictly inside its bounds.")
        return self


class Equipment(Contract):
    process: Identifier
    component_families: tuple[Identifier, ...] = ()
    ratings: dict[Identifier, Parameter] = Field(default_factory=dict)
    documents: dict[Identifier, Annotated[str, Field(min_length=1, max_length=4000)]] = Field(min_length=1)
    channels: dict[Identifier, ChannelInfo] = Field(min_length=1)
    modes: Names
    mode_channel: Identifier | None = None
    mode_codes: dict[Identifier, int] = Field(default_factory=dict)
    max_gap_seconds: Positive | None = None

    @model_validator(mode="after")
    def check_inventory(self):
        if any(p.source not in self.documents for p in self.ratings.values()):
            raise ValueError("Bind each equipment rating to a supplied document.")
        if any(not text.strip() for text in self.documents.values()):
            raise ValueError("Provide nonempty source excerpts.")
        if len(set(self.modes)) != len(self.modes):
            raise ValueError("Duplicate equipment mode.")
        if self.mode_channel is None:
            if len(self.modes) != 1 or self.mode_codes:
                raise ValueError("Multiple modes need a recorded mode channel and codes.")
        elif (self.mode_channel not in self.channels or set(self.modes) != self.mode_codes.keys()
              or len(set(self.mode_codes.values())) != len(self.modes)):
            raise ValueError("Bind one distinct code per mode to a known channel.")
        for tag, channel in self.channels.items():
            if channel.role and (channel.role == "mode") != (tag == self.mode_channel):
                raise ValueError("Mode tag conflicts with channel inventory.")
            if channel.tolerance and (channel.role not in (None, "output") or tag == self.mode_channel):
                raise ValueError("Only output channels take replay error tolerances.")
        return self


class State(Quantity):
    initial: Identifier | Number
    source: Identifier


class MachineSpec(Contract):
    boundary: Identifier
    source: Identifier
    subsystems: dict[Identifier, Identifier] = Field(min_length=1)
    connections: tuple[tuple[Identifier, Identifier], ...] = ()
    controls: tuple[Identifier, ...] = ()
    disturbances: tuple[Identifier, ...] = ()
    unknown_disturbances: dict[Identifier, Identifier] = Field(default_factory=dict)
    states: dict[Identifier, State] = Field(default_factory=dict)
    parameters: dict[Identifier, Parameter] = Field(default_factory=dict)
    outputs: dict[Identifier, Identifier] = Field(min_length=1)


class ModelingTask(Contract):
    purpose: Identifier
    subsystem: Identifier
    outputs: tuple[Identifier, ...] = ()
    states: tuple[Identifier, ...] = ()
    depends_on: tuple[Identifier, ...] = ()
    unknown_disturbances: tuple[Identifier, ...] = ()

    @model_serializer(mode="wrap")
    def preserve_existing_receipts(self, serialize):
        value = serialize(self)
        if not self.unknown_disturbances:
            value.pop("unknown_disturbances", None)
        return value


class Law(Contract):
    equation: Identifier
    inputs: dict[Identifier, Identifier] = Field(min_length=1)


class Node(Law):
    task: Identifier
    certainty: Literal["law", "empirical", "hypothesis"]
    source: Identifier
    rationale: Identifier
    modes: dict[Identifier, Law] = Field(default_factory=dict)
    bounds: Bounds | None = None
    gap: Identifier | None = None


class Graph(Contract):
    nodes: dict[Identifier, Node] = Field(min_length=1, max_length=128)
    rates: dict[Identifier, Identifier] = Field(default_factory=dict)


class Hybrid(Contract):
    architecture: Literal["serial", "parallel"]
    target: Identifier | None = None
    features: Names
    learner: Literal["linear", "quadratic", "tanh", "bayesian_ridge", "gp", "auto"]
    unit: Identifier
    limit: Positive | None = None
    rationale: Identifier

    @property
    def indirect(self):
        return self.learner in ("bayesian_ridge", "gp", "auto")

    @model_validator(mode="after")
    def placement(self):
        if self.indirect and self.architecture != "parallel":
            raise ValueError("Indirect learning requires a parallel output residual.")
        if (self.architecture == "serial") != bool(self.target):
            raise ValueError("Only serial corrections take a named input target.")
        if len(set(self.features)) != len(self.features) or len(self.features) > 16:
            raise ValueError("Use one to sixteen distinct causal features.")
        return self


class MachinePlan(Contract):
    machine: MachineSpec
    tasks: dict[Identifier, ModelingTask] = Field(min_length=1)
    graph: Graph
    hybrids: dict[Identifier, Hybrid] = Field(default_factory=dict)
    retained: dict[Identifier, Identifier] = Field(default_factory=dict)
