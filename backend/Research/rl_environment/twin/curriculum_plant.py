"""Independent synthetic water-circuit dynamics and imperfect historian exports."""

from dataclasses import dataclass, replace
from math import exp, sin

import numpy as np

from .curriculum_types import Case, Device, Evidence, Event, Schema, Task, Variable
from .data import Channel, RawRun


SCHEMA = Schema(
    targets=(
        Variable('tank_l', 'L', 'hydraulic', 6.0, (0.0, 75.0), 0.38, 8.0, min_coverage=0.55, sensor_std=.04),
        Variable('inlet_lpm', 'L/min', 'hydraulic', 3.5, (0.0, 15.0), 0.46, 6.0, min_coverage=0.55, sensor_std=.025),
        Variable('outlet_lpm', 'L/min', 'hydraulic', 3.5, (0.0, 15.0), 0.46, 6.0, min_coverage=0.55, sensor_std=.025),
        Variable('temperature_c', 'degC', 'thermal', 8.0, (5.0, 85.0), 0.40, 11.0, min_coverage=0.55, sensor_std=.055),
        Variable('power_w', 'W', 'electrical', 750.0, (0.0, 5000.0), 0.46, 1200.0, min_coverage=0.55, sensor_std=5.),
    ),
    inputs=('inlet_duty', 'outlet_duty', 'heat_duty', 'ambient_c'),
)

CHANNELS = (
    Channel('tank_l', 'L', 'Volume indicated by the calibrated tank level transducer.'),
    Channel('inlet_lpm', 'L/min', 'Flow into the tank from the supply pump.'),
    Channel('outlet_lpm', 'L/min', 'Flow leaving the tank through the delivery pump.'),
    Channel('temperature_c', 'degC', 'Bulk water temperature in the tank.'),
    Channel('power_w', 'W', 'Total electric power measured at the rig supply.'),
    Channel('inlet_duty', 'fraction', 'Requested inlet pump duty.'),
    Channel('outlet_duty', 'fraction', 'Requested outlet pump duty.'),
    Channel('heat_duty', 'fraction', 'Requested electric heating duty.'),
    Channel('ambient_c', 'degC', 'Room and incoming supply temperature.'),
    Channel('motor_ripple', 'mm/s', 'Auxiliary pump vibration channel.'),
)
_STRESS_CHANNELS = (
    Channel('outlet_pressure_ripple_kpa', 'kPa', 'Short-term fluctuation in outlet pressure.'),
    Channel('cabinet_temperature_c', 'degC', 'Temperature inside the instrumentation enclosure.'),
    Channel('supply_ripple_v', 'V', 'Short-term variation in the electrical supply.'),
)
_STRESS_SUBSYSTEMS = ('hydraulic', 'thermal', 'electrical')
_DURATION_S = 480
_START = 1_800_000_000
_ROLE_CODES = {'development': 6, 'acceptance': 10, 'final': 19}
_ANOMALIES = (
    ('outlet_restriction', 'hydraulic', 'inspect_outlet_pressure',
     'Outlet differential pressure rose with steady pump duty.',
     'Pressure on the discharge side confirms stronger resistance across the outlet path.'),
    ('heater_degradation', 'thermal', 'compare_heater_current',
     'Water temperature rose more slowly during a sustained heat command.',
     'A direct heater circuit measurement found reduced current on one heater branch.'),
    ('power_meter_bias', 'electrical', 'read_reference_meter',
     'The meter indicated an unexplained drop in power at steady commands.',
     'An independent meter recorded higher power while the commands and breaker state agreed.'),
    ('outlet_meter_bias', 'hydraulic', 'check_reference_flow',
     'The outlet flow reading rose while the pump command held steady.',
     'A reference flow instrument confirmed a high bias in the installed flow meter.'),
    ('tank_sensor_bias', 'thermal', 'compare_reference_temperature',
     'The tank temperature reading rose during a steady heat command.',
     'A reference probe measured cooler water than the installed temperature sensor reported.'),
    ('pump_drag', 'electrical', 'inspect_pump_drive',
     'Power and pump vibration increased at steady commands.',
     'Drive current and mechanical inspection confirmed excess pump drag.'),
)


@dataclass(frozen=True, slots=True)
class _Plant:
    device: Device
    shape: float
    inlet_lag_s: float
    outlet_lag_s: float
    jacket_lag_s: float
    drag: float
    heat_loss: float
    efficiency: float


@dataclass(frozen=True, slots=True)
class _Program:
    times: tuple[float, ...]
    schedule: tuple[tuple[float, ...], ...]
    initial: tuple[float, ...]


@dataclass(frozen=True, slots=True)
class _StressPulse:
    start_s: float
    peak_s: float
    end_s: float
    amplitude: float

    def at(self, time_s: float) -> float:
        rise = (time_s - self.start_s) / (self.peak_s - self.start_s)
        fall = (self.end_s - time_s) / (self.end_s - self.peak_s)
        return self.amplitude * max(0.0, min(rise, fall))


def _stress_pulses(generator: np.random.Generator, trigger: tuple[str, float] | None = None
                   ) -> tuple[tuple[_StressPulse, ...], ...]:
    """Model short operating disturbances and the stress leading to a malfunction."""
    pulses = []
    for subsystem in _STRESS_SUBSYSTEMS:
        channel_pulses = []
        for peak in generator.uniform(100, 370, size=2):
            channel_pulses.append(_StressPulse(peak - generator.uniform(14, 39), peak, peak + generator.uniform(12, 32),
                                               float(generator.uniform(0.50, 1.05))))
        stressed = int(generator.integers(len(channel_pulses)))
        if trigger is not None and trigger[0] == subsystem:
            onset = trigger[1]
            channel_pulses[stressed] = _StressPulse(onset - generator.uniform(34, 49), onset,
                                                   onset + generator.uniform(14, 22), float(generator.uniform(0.94, 1.12)))
        pulses.append(tuple(channel_pulses))
    return tuple(pulses)


def _rng(seed: int, level: int, *path: int) -> np.random.Generator:
    if type(level) is not int or level not in (2, 3, 4, 5):
        raise ValueError('The water-circuit curriculum supports levels 2 through 5.')
    if type(seed) is not int or seed < 0:
        raise ValueError('Use a nonnegative integer seed.')
    return np.random.default_rng(np.random.SeedSequence(seed, spawn_key=(level, *path)))


def _plant(rng: np.random.Generator, equipment_id: str, *, shifted: bool) -> _Plant:
    factor = float(rng.uniform(1.24, 1.45) if shifted else rng.uniform(0.91, 1.08))
    ratings = (
        ('capacity_l', float(rng.uniform(21, 34) * factor)),
        ('inlet_lpm', float(rng.uniform(4.8, 7.1) * factor)),
        ('outlet_lpm', float(rng.uniform(4.8, 7.1) * factor)),
        ('heater_w', float(rng.uniform(1600, 2550) * factor)),
        ('pump_w', float(rng.uniform(140, 230) * factor)),
    )
    return _Plant(Device(equipment_id, ratings), float(rng.uniform(0.85, 1.26)),
                  float(rng.uniform(4.0, 10.0) * factor), float(rng.uniform(6.0, 13.0) * factor),
                  float(rng.uniform(18, 33) * factor), float(rng.uniform(0.11, 0.27)),
                  float(rng.uniform(3.8, 6.8)), float(rng.uniform(0.81, 0.94)))


def _program(rng: np.random.Generator, plant: _Plant, level: int, *, shifted: bool, intervention: int | None) -> _Program:
    times = [0]
    while (following := times[-1] + int(rng.integers(5, 12))) < _DURATION_S:
        times.append(following)
    if intervention is not None and intervention not in times:
        times.append(intervention)
    times.append(_DURATION_S)
    times.sort()

    ratings = dict(plant.device.ratings)
    capacity = ratings['capacity_l']
    inlet_rating, outlet_rating = ratings['inlet_lpm'], ratings['outlet_lpm']
    heater_rating, pump_rating = ratings['heater_w'], ratings['pump_w']
    ambient = float(rng.uniform(18.5, 24.0))
    command_count = 8 if shifted else 6
    change_times = sorted(rng.choice(np.arange(48, _DURATION_S - 44, 24), size=command_count - 1, replace=False))
    phase = float(rng.uniform(0, 6.28))
    segments = []
    for index in range(command_count):
        duty_in = float(rng.uniform(0.26, 0.74))
        duty_out = duty_in * inlet_rating / outlet_rating + float(rng.uniform(-0.18, 0.18))
        heat = float(rng.uniform(0.06, 0.94)) if level >= 3 else float(rng.uniform(0.20, 0.80))
        segments.append((duty_in, max(0.15, min(0.90, duty_out)), heat, ambient + 0.9 * sin(phase + index / 2)))
    schedule = tuple(segments[int(np.searchsorted(change_times, time, side='right'))] for time in times)
    inlet, outlet, heat, supply = schedule[0]
    initial = (
        float(rng.uniform(0.45, 0.62)) * capacity,
        inlet * inlet_rating,
        outlet * outlet_rating,
        supply + float(rng.uniform(1.0, 6.0)),
        12.0 + heat * heater_rating + pump_rating * (0.42 * inlet**2 + 0.58 * outlet**2),
        supply + float(rng.uniform(2.0, 7.0)),
    )
    return _Program(tuple(float(time) for time in times), schedule, initial)


def _severity(time: float, onset: float, end: float) -> float:
    return max(0.0, min(1.0, (time - onset) / 27, (end - time) / 18))


def _simulate(plant: _Plant, program: _Program, event: Event | None) -> tuple[tuple[float, ...], ...]:
    ratings = dict(plant.device.ratings)
    capacity = ratings['capacity_l']
    inlet_rating, outlet_rating = ratings['inlet_lpm'], ratings['outlet_lpm']
    heater_rating, pump_rating = ratings['heater_w'], ratings['pump_w']

    def slope(time, state, commands):
        volume, inflow, outflow, water, power, jacket = state
        inlet, outlet, heater, ambient = commands
        severity = _severity(time, event.onset_s, event.end_s) if event else 0.0
        restricted = severity if event and event.category == 'outlet_restriction' else 0.0
        heater_fault = severity if event and event.category == 'heater_degradation' else 0.0
        pump_drag = severity if event and event.category == 'pump_drag' else 0.0
        fill = volume / capacity
        viscosity = exp(plant.drag * (22.0 - water) / 18.0)
        available = max(0.0, min(1.0, fill / 0.25))
        head = (0.56 + 0.76 * fill) ** plant.shape
        supply_limit = max(0.0, min(1.0, (1 - fill) / 0.20))
        desired_in = inlet_rating * inlet**0.87 * supply_limit / viscosity**0.11
        desired_out = (outlet_rating * outlet**1.14 * available * head
                       * (1 - 0.70 * restricted - 0.18 * pump_drag) / viscosity**0.39)
        heat_input = heater_rating * heater * (1 - 0.52 * heater_fault)
        pump_input = pump_rating * (0.42 * inlet**2 + 0.58 * outlet**2) * (1 + 0.22 * restricted) + 320 * pump_drag
        electric = 12.0 + heat_input * (0.96 + 0.04 * heater) + pump_input
        jacket_exchange = 27.0 * (jacket - water)
        mixing = max(0.0, inflow) * (ambient - water) * 4180 / 60
        loss = plant.heat_loss * (water - ambient) * (1 + 0.015 * abs(water - ambient))
        return np.array(((inflow - outflow) / 60,
                         (desired_in - inflow) / plant.inlet_lag_s,
                         (desired_out - outflow) / plant.outlet_lag_s,
                         (0.47 * plant.efficiency * heat_input + jacket_exchange + mixing - loss) / (4180 * max(1, volume)),
                         (electric - power) / 4.3,
                         (water + 0.53 * plant.efficiency * heat_input / 27.0 - jacket) / plant.jacket_lag_s))

    history = [program.initial[:5]]
    index = 0
    state = np.array(program.initial)
    for tick in range(_DURATION_S):
        if tick == program.times[index + 1]:
            index += 1
        control = program.schedule[index]
        first = slope(tick, state, control)
        second = slope(tick + 0.5, state + first / 2, control)
        third = slope(tick + 0.5, state + second / 2, control)
        fourth = slope(tick + 1, state + third, control)
        state = state + (first + 2 * second + 2 * third + fourth) / 6
        history.append(tuple(float(value) for value in state[:5]))
    return tuple(history)


def _observe(rng: np.random.Generator, plant: _Plant, program: _Program, truth: tuple[tuple[float, ...], ...],
             *, run_id: str, start: int, event: Event | None,
             stress: tuple[tuple[_StressPulse, ...], ...] = ()) -> RawRun:
    sigma = np.array([target.sensor_std for target in SCHEMA.targets])
    channels = CHANNELS + (_STRESS_CHANNELS if stress else ())
    order = rng.permutation(len(channels)).tolist()
    values = []
    biases = {'outlet_meter_bias': (2, 2.2), 'tank_sensor_bias': (3, 3.5), 'power_meter_bias': (4, -560.0)}
    bias = biases.get(event.category) if event is not None else None
    for index, time in enumerate(program.times):
        readings = np.array(truth[int(time)]) + rng.normal(0.0, sigma)
        if bias is not None:
            readings[bias[0]] += bias[1] * _severity(time, event.onset_s, event.end_s)
        ripple = 0.12 + abs(rng.normal(0.0, 0.03)) + 0.11 * sum(program.schedule[index][:2])
        if event and event.category in ('outlet_restriction', 'pump_drag'):
            ripple += 0.3 * _severity(time, event.onset_s, event.end_s)
        row = [*map(float, readings), *program.schedule[index], float(ripple)]
        if stress:
            inlet, outlet, heat, ambient = program.schedule[index]
            pressure, thermal, electrical = (max(pulse.at(time) for pulse in group) for group in stress)
            row.extend((
                float(max(0.0, 0.18 + 0.12 * outlet + 1.4 * pressure + rng.normal(0.0, 0.05))),
                float(ambient + 8.0 + 1.8 * heat + 18.0 * thermal + rng.normal(0.0, 0.6)),
                float(max(0.0, 0.10 + 0.07 * (inlet + outlet) + 0.85 * electrical + rng.normal(0.0, 0.035))),
            ))
        if index > 2:
            for column in rng.choice(len(row), size=int(rng.choice((0, 1, 2), p=(0.83, 0.15, 0.02))), replace=False):
                row[column] = None
            if rng.random() < 0.018:
                column = int(rng.integers(len(SCHEMA.targets)))
                if row[column] is not None:
                    row[column] += float(SCHEMA.targets[column].scale * rng.uniform(-0.6, 0.6))
        values.append(tuple(row[column] for column in order))
    return RawRun(run_id, plant.device.equipment_id, start, program.times, tuple(channels[i] for i in order), tuple(values))


def _public_plants(level: int, seed: int) -> tuple[_Plant, ...]:
    generator = _rng(seed, level, 0)
    return tuple(_plant(generator, f'L{level}-public-{index}', shifted=level >= 4 and index == 2)
                 for index in range(3))


def make_task(level: int, seed: int) -> Task:
    """Generate public raw histories and metadata without independent outcomes."""
    generator = _rng(seed, level, 1)
    plants = _public_plants(level, seed)
    training, validation, plans = [], [], []
    for index, plant in enumerate(plants):
        target = training if index < 2 else validation
        count = (3 if index < 2 else 2) if level < 4 else 1
        for repeat in range(count):
            program = _program(generator, plant, level, shifted=level >= 4 and index == 2, intervention=None)
            truth = _simulate(plant, program, None)
            run_id = f'L{level}-public-{index}-r{repeat}'
            stress = _stress_pulses(_rng(seed, level, 2, index, repeat)) if level == 5 else ()
            target.append(_observe(generator, plant, program, truth, run_id=run_id,
                                   start=_START + 2000 * index + 500 * repeat, event=None, stress=stress))
            plans.append((run_id, program.schedule))
    return Task(level, SCHEMA, tuple(training), tuple(validation), tuple(plant.device for plant in plants), tuple(plans), seed)


def _routine_evidence(case_id: str) -> tuple[Evidence, ...]:
    return (
        Evidence(f'{case_id}:maintenance', 45.0, 'The latest routine operator round reported normal equipment.'),
        Evidence(f'{case_id}:nameplate', 0.0, 'Equipment nameplate matches the commissioning register.',
                 'verify_nameplate'),
    )


def _event(case_id: str, generator: np.random.Generator, index: int, onset: float) -> tuple[Event, tuple[Evidence, ...]]:
    category, subsystem, request, passive, diagnostic = _ANOMALIES[index]
    impact, end = onset + 52, onset + 115
    passive_id, diagnostic_id = f'{case_id}:telemetry', f'{case_id}:diagnostic'
    event = Event(f'{case_id}:event', category, subsystem, onset, end, impact, (passive_id, diagnostic_id), (request,))
    items = (
        Evidence(passive_id, onset + 12, passive),
        Evidence(diagnostic_id, onset + float(generator.integers(12, 21)), diagnostic, request),
    )
    return event, items


def make_cases(level: int, seed: int, *, role: str, public_seed: int | None = None) -> tuple[Case, ...]:
    """Generate private dense outcomes, perturbations and blinded historian observations."""
    if role not in _ROLE_CODES:
        raise ValueError('Use the development, acceptance or final evaluator role.')
    role_code = _ROLE_CODES[role]
    generator = _rng(seed, level, role_code)
    prefix = f'L{level}-{role}'
    intervention = 214 if level == 5 else None
    if level < 4 and public_seed is not None:
        known = _public_plants(level, public_seed)[:2]
        case_kinds = ('normal',) * 3
    else:
        known = ()
        case_kinds = ('unseen',) * 3
    assignments = [None] * len(case_kinds)
    base_index = None
    if level == 5:
        event_generator = _rng(seed, level, role_code, 1)
        assignments.extend(range(len(_ANOMALIES)))
        event_generator.shuffle(assignments)
        base_index = int(event_generator.choice([i for i, assignment in enumerate(assignments) if assignment is None]))
        case_kinds = tuple('unseen' if assignment is None else 'anomaly' for assignment in assignments)
    truth_times = tuple(float(time) for time in range(_DURATION_S + 1))
    cases = []
    for index, kind in enumerate(case_kinds):
        case_id = f'{prefix}-case-{index}'
        shifted = bool(generator.integers(2)) if level == 5 else kind == 'unseen' or level >= 4 and index % 2 == 1
        plant = (known[index % len(known)] if known else
                 _plant(generator, f'{prefix}-equipment-{index}', shifted=shifted))
        program = _program(generator, plant, level, shifted=shifted, intervention=intervention)
        events, evidence = (), _routine_evidence(case_id) if level == 5 else ()
        event, trigger = None, None
        if (assignment := assignments[index]) is not None:
            trigger = (_ANOMALIES[assignment][1], float(event_generator.integers(120, 305)))
            event, diagnostic_evidence = _event(case_id, event_generator, assignment, trigger[1])
            events = (event,)
            evidence += diagnostic_evidence
        stress = _stress_pulses(_rng(seed, level, role_code, 2, index), trigger) if level == 5 else ()
        start = _START + (100_000 if role == 'acceptance' else 200_000) + 500 * index
        noise_seed = int(generator.integers(2**32))
        truth = _simulate(plant, program, event)
        raw = _observe(np.random.default_rng(noise_seed), plant, program, truth, run_id=case_id,
                       start=start, event=event, stress=stress)
        cases.append(Case(case_id, raw, plant.device, truth_times, truth, program.schedule,
                          kind, events=events, evidence=evidence))
        if index == base_index and intervention is not None:
            branch_id = f'{case_id}-counterfactual'
            alternative = tuple((inlet, outlet, min(1.0, heat + 0.25), ambient) if time >= intervention
                                else (inlet, outlet, heat, ambient)
                                for time, (inlet, outlet, heat, ambient) in zip(program.times, program.schedule, strict=True))
            branch_program = replace(program, schedule=alternative)
            branch_truth = _simulate(plant, branch_program, None)
            measured = _observe(np.random.default_rng(noise_seed), plant, branch_program, branch_truth,
                                run_id=branch_id, start=start, event=None, stress=stress)
            end = program.times.index(intervention) + 1
            branch = replace(measured, values=raw.values[:end] + measured.values[end:])
            cases.append(Case(branch_id, branch, plant.device, truth_times, branch_truth, alternative, 'counterfactual',
                              intervention_s=float(intervention), counterpart_id=case_id, evidence=_routine_evidence(branch_id)))
    return tuple(cases)
