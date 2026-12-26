"""Independent simulation of an electrically heated test enclosure."""

from dataclasses import dataclass, replace
from math import isfinite
from typing import Literal

import numpy as np


TARGETS = ("core_c", "shell_c")
INPUTS = ("heater", "ambient_c")
CHANNEL_ALIASES = {"core_c": "HX-01", "shell_c": "HX-02", "heater": "ACT-11", "ambient_c": "ENV-07"}
CaseKind = Literal["standard", "unseen_regime", "corrupted", "anomaly", "counterfactual"]
Anomaly = Literal["sensor_bias", "heater_loss"]
Regime = Literal["steady", "transient"]


@dataclass(frozen=True, slots=True)
class Channel:
    name: str
    unit: str
    description: str


@dataclass(frozen=True, slots=True)
class RawRun:
    run_id: str
    equipment_id: str
    started_at_s: int
    time_s: tuple[float, ...]
    channels: tuple[Channel, ...]
    values: tuple[tuple[float | None, ...], ...]

    def __post_init__(self) -> None:
        if not self.time_s or self.time_s[0] != 0 or not all(map(isfinite, self.time_s)):
            raise ValueError("A historian timeline must start at zero and be finite.")
        if any(a >= b for a, b in zip(self.time_s, self.time_s[1:])):
            raise ValueError("Historian timestamps must increase strictly.")
        if not self.channels or len({channel.name for channel in self.channels}) != len(self.channels):
            raise ValueError("Historian channel names must be unique.")
        if len(self.values) != len(self.time_s) or any(len(row) != len(self.channels) for row in self.values):
            raise ValueError("Historian samples must align with their timestamps and channels.")
        if any(value is not None and not isfinite(value) for row in self.values for value in row):
            raise ValueError("Historian readings must be finite or marked missing.")

    def prefix(self, end: int) -> "RawRun":
        """Return only the observations at indices below end."""
        if not 1 <= end <= len(self.time_s):
            raise ValueError("An observation prefix must contain at least the initial reading.")
        return replace(self, time_s=self.time_s[:end], values=self.values[:end])


@dataclass(frozen=True, slots=True)
class EquipmentSpec:
    equipment_id: str
    rated_power_w: float
    nominal_mass_kg: float

    def __post_init__(self) -> None:
        if not all(isfinite(value) and value > 0 for value in (self.rated_power_w, self.nominal_mass_kg)):
            raise ValueError("Equipment power and nominal mass must be positive and finite.")


@dataclass(frozen=True, slots=True)
class PublicTask:
    training: tuple[RawRun, ...]
    validation: tuple[RawRun, ...]
    specs: tuple[EquipmentSpec, ...]


@dataclass(frozen=True, slots=True)
class Scenario:
    case_id: str
    raw: RawRun
    spec: EquipmentSpec
    truth: tuple[tuple[float, float], ...]
    regimes: tuple[Regime, ...]
    planned_inputs: tuple[tuple[float, float], ...]
    kind: CaseKind
    anomaly_onset_s: float | None = None
    anomaly_impact_s: float | None = None
    anomaly_kind: Anomaly | None = None
    intervention_index: int | None = None
    counterpart_id: str | None = None


@dataclass(frozen=True, slots=True)
class Benchmark:
    public: PublicTask
    acceptance: tuple[Scenario, ...]
    final: tuple[Scenario, ...]

    def __post_init__(self) -> None:
        groups = (self.public.training, self.public.validation,
                  tuple(case.raw for case in self.acceptance), tuple(case.raw for case in self.final))
        if any(not group for group in groups):
            raise ValueError("Every dataset role must contain at least one equipment run.")
        seen_equipment: set[str] = set()
        seen_runs: set[str] = set()
        last_end: float | None = None
        for group in groups:
            equipment = {run.equipment_id for run in group}
            run_ids = {run.run_id for run in group}
            if seen_equipment & equipment or seen_runs & run_ids or len(run_ids) != len(group):
                raise ValueError("Equipment and run identifiers must be disjoint across dataset roles.")
            if last_end is not None and min(run.started_at_s for run in group) <= last_end:
                raise ValueError("Dataset roles must progress chronologically without overlap.")
            seen_equipment.update(equipment)
            seen_runs.update(run_ids)
            last_end = max(run.started_at_s + run.time_s[-1] for run in group)
        public_equipment = {run.equipment_id for group in groups[:2] for run in group}
        public_specs = {spec.equipment_id for spec in self.public.specs}
        if public_equipment != public_specs or len(public_specs) != len(self.public.specs):
            raise ValueError("Public equipment specifications must cover only public equipment.")


_CHANNELS = (
    Channel("HX-01", "degC", "Heating core surface temperature"),
    Channel("HX-02", "degC", "Outer enclosure shell temperature"),
    Channel("ACT-11", "fraction", "Requested electric heater duty"),
    Channel("ENV-07", "degC", "Ambient room temperature"),
    Channel("MTR-02", "mm/s", "Fan vibration display"),
)


@dataclass(frozen=True, slots=True)
class _Plant:
    spec: EquipmentSpec
    capacity: tuple[float, float, float]
    core_shell: float
    core_load: float
    shell_load: float
    shell_ambient: float
    heater_delay_s: float
    efficiency: float


@dataclass(frozen=True, slots=True)
class _Protocol:
    time_s: tuple[float, ...]
    planned_inputs: tuple[tuple[float, float], ...]
    initial: tuple[float, float, float, float]


def _make_plant(rng: np.random.Generator, device_prefix: str, varying_geometry: bool) -> _Plant:
    spec = EquipmentSpec(
        f"{device_prefix}-{rng.integers(0, 2**48):012x}",
        float(rng.uniform(95, 155) if varying_geometry else rng.uniform(105, 140)),
        float(rng.uniform(1.35, 2.40) if varying_geometry else rng.uniform(1.55, 2.05)),
    )
    mass = spec.nominal_mass_kg
    return _Plant(
        spec,
        tuple(float(value * mass) for value in (
            rng.uniform(390, 490), rng.uniform(280, 360), rng.uniform(320, 620)
        )),
        float(rng.uniform(4.4, 6.1)), float(rng.uniform(2.6, 5.2)),
        float(rng.uniform(1.5, 2.7)), float(rng.uniform(2.8, 4.6)),
        float(rng.uniform(20, 55)), float(rng.uniform(0.82, 0.98)),
    )


def _protocol(rng: np.random.Generator, fast_cycles: bool) -> _Protocol:
    count = 53
    time_s = tuple(float(value) for value in (0, *np.cumsum(rng.integers(16, 37, size=count - 1))))
    base = float(rng.uniform(18, 24))
    period = 4 if fast_cycles else 9
    levels = rng.uniform(0.10, 0.93, size=count // period + 1)
    levels[0] = rng.uniform(0.05, 0.17)
    levels[1] = rng.uniform(0.70, 0.93)
    if fast_cycles:
        levels[1::2] = rng.uniform(0.72, 0.97, size=len(levels[1::2]))
        levels[2::2] = rng.uniform(0.05, 0.32, size=len(levels[2::2]))
    ambient_path = base + 0.45 * np.sin(np.asarray(time_s) / 190 + rng.uniform(0, 5))
    if fast_cycles:
        ambient_path += np.linspace(0, rng.choice((-3.0, 3.0)), count)
    planned = tuple((float(levels[index // period]), float(ambient))
                    for index, ambient in enumerate(ambient_path))
    initial = (base + float(rng.uniform(0.0, 4.0)), base + float(rng.uniform(0.0, 2.8)),
               base + float(rng.uniform(-0.5, 4.5)), planned[0][0])
    return _Protocol(time_s, planned, initial)


def _simulate(plant: _Plant, protocol: _Protocol, anomaly: Anomaly | None, onset: int | None) -> np.ndarray:
    core_capacity, shell_capacity, load_capacity = plant.capacity
    state = np.asarray(protocol.initial)
    truth = [state[:2].copy()]
    for index, (start, end) in enumerate(zip(protocol.time_s, protocol.time_s[1:])):
        duty, ambient = protocol.planned_inputs[index]
        fault = anomaly == "heater_loss" and onset is not None and index >= onset
        efficiency = plant.efficiency * (0.32 if fault else 1.0)

        def rate(values: np.ndarray) -> np.ndarray:
            core, shell, load, actual_duty = values
            core_shell = plant.core_shell * (core - shell)
            core_load = plant.core_load * (core - load)
            shell_load = plant.shell_load * (shell - load)
            shell_delta = shell - ambient
            convection = plant.shell_ambient * shell_delta * (1 + 0.025 * abs(shell_delta))
            heater_w = plant.spec.rated_power_w * efficiency * actual_duty / (1 + 0.005 * max(0.0, core - ambient))
            return np.array(((heater_w - core_shell - core_load) / core_capacity,
                             (core_shell - shell_load - convection) / shell_capacity,
                             (core_load + shell_load) / load_capacity,
                             (duty - actual_duty) / plant.heater_delay_s))

        step = (end - start) / 3
        for _ in range(3):
            k1 = rate(state)
            k2 = rate(state + step * k1 / 2)
            k3 = rate(state + step * k2 / 2)
            k4 = rate(state + step * k3)
            state += step * (k1 + 2 * k2 + 2 * k3 + k4) / 6
        truth.append(state[:2].copy())
    return np.asarray(truth)


def _observe(
    truth: np.ndarray, planned: tuple[tuple[float, float], ...], seed: int, corrupted: bool,
    anomaly: Anomaly | None, onset: int | None,
) -> tuple[tuple[Channel, ...], tuple[tuple[float | None, ...], ...]]:
    rng = np.random.default_rng(seed)
    noise_scale = 0.5 if corrupted else 0.12
    duty = np.asarray(planned)[:, 0]
    vibration = 0.5 + 0.7 * duty + rng.normal(0, 0.3, size=len(truth))
    measured = np.column_stack((truth + rng.normal(0, noise_scale, size=truth.shape), planned, vibration))
    measured[:, 3] += rng.normal(0, 0.06, size=len(truth))
    if anomaly == "sensor_bias" and onset is not None:
        measured[onset:, 0] += np.minimum(6.0, (1 + np.arange(len(truth) - onset)) * 1.25)
    missing = rng.random(size=measured.shape) < (0.24 if corrupted else 0.06)
    outlier = rng.random(size=truth.shape) < (0.11 if corrupted else 0.015)
    missing[0] = False
    outlier[0] = False
    if corrupted:
        missing[11:17, 0] = True
        missing[25:29, 2] = True
    if anomaly == "heater_loss" and onset is not None:
        missing[onset: onset + 4, :2] = True
    measured[:, :2] += outlier * rng.choice((-9.0, 9.0), size=outlier.shape)
    order = tuple(int(index) for index in rng.permutation(len(_CHANNELS)))
    channels = tuple(_CHANNELS[index] for index in order)
    readings = tuple(tuple(None if mask[index] else float(row[index]) for index in order)
                     for row, mask in zip(measured, missing, strict=True))
    return channels, readings


def _case(
    plant: _Plant, protocol: _Protocol, *, case_id: str, started_at_s: int, noise_seed: int,
    kind: CaseKind, anomaly: Anomaly | None = None, intervention: int | None = None,
    counterpart_id: str | None = None,
) -> Scenario:
    onset = 17 if anomaly else None
    truth = _simulate(plant, protocol, anomaly, onset)
    channels, readings = _observe(truth, protocol.planned_inputs, noise_seed, kind == "corrupted", anomaly, onset)
    regimes: list[Regime] = []
    change = 0
    for index, (duty, _) in enumerate(protocol.planned_inputs):
        if index and abs(duty - protocol.planned_inputs[index - 1][0]) >= 0.12:
            change = index
        if index - change < 3:
            regimes.append("transient")
        else:
            step_minutes = (protocol.time_s[index] - protocol.time_s[index - 1]) / 60
            highest_rate = max(abs(truth[index] - truth[index - 1])) / step_minutes
            regimes.append("steady" if highest_rate < 0.5 else "transient")
    raw = RawRun(case_id, plant.spec.equipment_id, started_at_s, protocol.time_s, channels, readings)
    return Scenario(
        case_id, raw, plant.spec, tuple((float(core), float(shell)) for core, shell in truth),
        tuple(regimes), protocol.planned_inputs, kind,
        protocol.time_s[onset] if onset is not None else None,
        protocol.time_s[onset + 9] if onset is not None else None,
        anomaly, intervention, counterpart_id,
    )


def _generate_group(
    rng: np.random.Generator, prefix: str, earliest_start: int, *, equipment: int, public_runs: int = 0,
) -> tuple[tuple[EquipmentSpec, ...], tuple[Scenario, ...]]:
    specs = []
    cases = []
    for index in range(equipment):
        plant = _make_plant(rng, prefix, varying_geometry=not public_runs)
        specs.append(plant.spec)
        kinds: tuple[CaseKind, ...] = (("standard",) * public_runs if public_runs else
                                    ("standard", "unseen_regime", "corrupted", "anomaly"))
        for run_number, kind in enumerate(kinds):
            protocol = _protocol(rng, fast_cycles=kind == "unseen_regime")
            case_id = f"run-{rng.integers(0, 2**48):012x}"
            noise_seed = int(rng.integers(0, 2**32))
            start = earliest_start + (index * 12 + run_number) * 3600
            branch_id = f"run-{rng.integers(0, 2**48):012x}" if kind == "standard" and not public_runs else None
            intervention = 20 if branch_id else None
            anomaly = ("sensor_bias" if index % 2 == 0 else "heater_loss") if kind == "anomaly" else None
            observed = _case(plant, protocol, case_id=case_id, started_at_s=start, noise_seed=noise_seed,
                             kind=kind, anomaly=anomaly, intervention=intervention, counterpart_id=branch_id)
            cases.append(observed)
            if branch_id is not None and intervention is not None:
                switch_to = 0.09 if protocol.planned_inputs[intervention][0] > 0.45 else 0.93
                intervention_plan = tuple((switch_to if intervention <= tick < intervention + 9 else duty, ambient)
                                          for tick, (duty, ambient) in enumerate(protocol.planned_inputs))
                branch = replace(protocol, planned_inputs=intervention_plan)
                alternate = _case(plant, branch, case_id=branch_id, started_at_s=start, noise_seed=noise_seed,
                                  kind="counterfactual", intervention=intervention, counterpart_id=case_id)
                history_end = intervention + 1
                values = observed.raw.values[:history_end] + alternate.raw.values[history_end:]
                cases.append(replace(alternate, raw=replace(alternate.raw, values=values)))
    return tuple(specs), tuple(cases)


def make_public_task(seed: int) -> PublicTask:
    """Build public construction data without constructing the evaluator's cases."""
    training, validation = np.random.SeedSequence(seed).spawn(2)
    start = 1_800_000_000
    training_specs, training_cases = _generate_group(np.random.default_rng(training), "thermal-tr", start,
                                                    equipment=3, public_runs=3)
    validation_specs, validation_cases = _generate_group(
        np.random.default_rng(validation), "thermal-val", start + 300_000, equipment=2, public_runs=2,
    )
    return PublicTask(tuple(case.raw for case in training_cases), tuple(case.raw for case in validation_cases),
                      training_specs + validation_specs)


def make_evaluation_cases(seed: int, *, role: str, holdout_seed: int | None = None) -> tuple[Scenario, ...]:
    roles = {'acceptance': (0, 'thermal-acc', 600_000), 'final': (1, 'thermal-eval', 900_000)}
    if role not in roles:
        raise ValueError('Use acceptance or final thermal cases.')
    index, name, offset = roles[role]
    private_seed = seed if holdout_seed is None else (seed, holdout_seed)
    sequence = np.random.SeedSequence(private_seed, spawn_key=(2,)).spawn(2)[index]
    return _generate_group(np.random.default_rng(sequence), name, 1_800_000_000 + offset, equipment=2)[1]


def make_benchmark(seed: int, *, holdout_seed: int | None = None) -> Benchmark:
    """Build chronological, equipment-disjoint public, acceptance and final cohorts."""
    return Benchmark(make_public_task(seed), make_evaluation_cases(seed, role='acceptance', holdout_seed=holdout_seed),
                     make_evaluation_cases(seed, role='final', holdout_seed=holdout_seed))
