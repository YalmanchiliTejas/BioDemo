from dataclasses import dataclass
from math import sin, tanh
from random import Random

from ..twin.curriculum_types import Case, Device, Schema, Variable
from ..twin.data import Channel, RawRun


@dataclass(frozen=True)
class Rig:
    description: str
    states: tuple[str, str, str]
    units: tuple[str, str, str]
    laws: tuple[str, str, str]
    domains: tuple[str, str]
    parameter_units: tuple[str, str, str]


RIGS = {
    'stage': Rig('Voice-coil stage with a return spring and a damped moving carriage.',
                 ('position', 'velocity', 'drive_force'), ('m', 'm/s', 'N'),
                 ('kinematics', 'newton', 'hooke'), ('travel', 'motion'), ('kg', 'N/m', 'N s/m')),
    'circuit': Rig('Series inductor, resistor and capacitor driven by a filtered source.',
                   ('capacitor_voltage', 'current', 'source_voltage'), ('V', 'A', 'V'),
                   ('capacitor', 'kirchhoff', 'capacitor_drop'), ('capacitor', 'inductor'), ('H', 'F', 'ohm')),
}
PHASES = ('excite', 'hold', 'release')
DT = .125
STEPS = 80
SWITCH = 32
RELEASE = 56


@dataclass(frozen=True)
class PublicTask:
    seed: int
    rig: str
    manual: str
    schematic: tuple[str, ...]
    ratings: tuple[tuple[str, float], ...]
    batches: tuple[RawRun, ...]


def targets(rig):
    info = RIGS[rig]
    return Schema(tuple(Variable(name, unit, domain, scale, (-15., 15.), .12, .55,
                                 min_coverage=.5, sensor_std=.002)
                        for name, unit, domain, scale in zip(info.states[:2], info.units[:2],
                                                            info.domains, (1., 1.5), strict=True)),
                  ('command', 'disturbance'))


def _device(rig, seed):
    rng = Random(f'equipment/{rig}/{seed}')
    return Device(f'bench-{seed}', (
        ('mass' if rig == 'stage' else 'inductance', round(rng.uniform(.85, 1.15), 4)),
        ('spring' if rig == 'stage' else 'capacitance',
         round(rng.uniform(1.7, 2.3) if rig == 'stage' else rng.uniform(.5, .7), 4)),
        ('drive_tau_s', round(rng.uniform(.28, .41), 4))))


def _tags(rig, seed):
    info = RIGS[rig]
    rng = Random(f'drawing/{seed}/{rig}')
    names = [f'J{i}' for i in rng.sample(range(10, 100), 5)]
    units = (info.units[2], info.units[2], *info.units[:2], 'code')
    ports = ('program jack', 'independent load', 'encoder' if rig == 'stage' else 'voltmeter',
             'tachometer' if rig == 'stage' else 'ammeter', 'phase relay')
    return tuple(Channel(name, unit, port) for name, unit, port in zip(names, units, ports, strict=True))


def _profile(rng, shifted, strong):
    bounds = (6., 7.) if strong else (1.25, 2.1)
    amp = rng.uniform(8., 9.) if shifted else rng.uniform(*bounds)
    sign = rng.choice([-1, 1])
    freq = rng.uniform(2.8, 3.5) if shifted else rng.uniform(.7, 1.7)
    offset = rng.uniform(0., 6.)
    return tuple((sign * amp * (1. if i < 10 else -.6 if i < 20 else .8 if i < SWITCH
                                else -.45 if i < RELEASE else 0.),
                  .23 * sin(freq * i * DT + offset)) for i in range(STEPS + 1))


def _truth(rig, device, seed, profile):
    inertia, storage, tau = (value for _, value in device.ratings)
    rng = Random(f'plant/{rig}/{seed}')
    friction = rng.uniform(.25, .39)
    extra = rng.uniform(1.15, 1.48)
    # The command schedule is independent of the loss mechanisms.
    if Random(f'mixed/{seed}').randrange(3) == 0:
        rate_loss, saturation = extra, rng.uniform(.35, .5)
    elif Random(f'friction/{rig}/{seed}').randrange(2):
        rate_loss, saturation = 0., .32 * extra
    else:
        rate_loss, saturation = extra, 0.

    def derivative(x, command, load):
        q, v, drive = x
        loss = friction * v + saturation * tanh(3.2 * v) + rate_loss * v * abs(v) / (.95 + abs(v))
        if rig == 'stage':
            return v, (drive + load - storage * q - loss) / inertia, (command - drive) / tau
        return v / storage, (drive + load - q - loss) / inertia, (command - drive) / tau

    def add(x, dx, scale):
        return tuple(a + scale * b for a, b in zip(x, dx, strict=True))

    x = (0., 0., 0.)
    rows = [x[:2]]
    h = DT / 8
    for u, d in profile[:-1]:
        for _ in range(8):
            a = derivative(x, u, d)
            b = derivative(add(x, a, h / 2), u, d)
            c = derivative(add(x, b, h / 2), u, d)
            e = derivative(add(x, c, h), u, d)
            x = add(x, tuple(w + 2 * y + 2 * z + t for w, y, z, t in zip(a, b, c, e, strict=True)), h / 6)
        rows.append(x[:2])
    return tuple(rows)


def _case(rig, seed, draw, name, *, shifted=False, strong=False, branch=False, training=False):
    device = _device(rig, seed)
    rng = Random(draw)
    original = plan = _profile(rng, shifted, strong)
    if branch:
        plan = tuple((u + (1.25 if SWITCH <= i < RELEASE else 0.), d) for i, (u, d) in enumerate(plan))
    truth = _truth(rig, device, seed, plan)
    channels = _tags(rig, seed)
    order = list(range(5))
    rng.shuffle(order)
    values = []
    command_lead_ticks = Random(f'clock/{rig}/{seed}').randrange(2) if training else 0
    for i, (q, v) in enumerate(truth):
        command_index = min(i + command_lead_ticks, STEPS)
        u, d = plan[command_index][0], plan[i][1]
        if branch and i == SWITCH:
            u = original[i][0]
        sample = (u, d, q + rng.gauss(0, .002) if i % 17 != 11 else None,
                  v + rng.gauss(0, .002) if i % 4 == 0 else None,
                  float(i >= SWITCH) + float(i >= RELEASE))
        values.append(tuple(sample[j] for j in order))
    times = tuple(i * DT for i in range(STEPS + 1))
    raw = RawRun(name, device.equipment_id, 0, times, tuple(channels[j] for j in order), tuple(values))
    return Case(name, raw, device, times, truth, plan, 'counterfactual' if branch else 'unseen' if shifted else 'normal',
                intervention_s=SWITCH * DT if branch else None, counterpart_id='base' if branch else None)


def public_task(rig: str, seed: int) -> PublicTask:
    if rig not in RIGS or type(seed) is not int or seed < 0:
        raise ValueError('Choose stage or circuit and a nonnegative integer seed.')
    info = RIGS[rig]
    u, d, q, v, phase = _tags(rig, seed)
    return PublicTask(seed, rig,
                      f'{info.description} Start at rest. The program passes through a first-order drive. '
                      f'Nominal release time is {RELEASE * DT:g} s. '
                      'B0-B3 use lower commands and B4-B5 use higher commands. '
                      'Relay 0 excites, 1 holds, 2 releases. Command stamps may lead the relay by one tick. '
                      'The second instrument samples every fourth tick. The drive state is uninstrumented.',
                      (f'{u.name} -> drive -> summing node <- {d.name}',
                       f'storage -> {q.name} ({q.description})', f'rate -> {v.name} ({v.description})',
                       f'controller -> {phase.name} (relay)'),
                      _device(rig, seed).ratings,
                      tuple(_case(rig, seed, f'public/{seed}/{j}', f'B{j}', strong=j >= 4, training=True).raw
                            for j in range(6)))


def cases(task, draw):
    """The grading process owns the draw. The two branches share all noise and past inputs."""
    return (_case(task.rig, task.seed, f'{draw}/regular', 'base'),
            _case(task.rig, task.seed, f'{draw}/new', 'new', strong=True),
            _case(task.rig, task.seed, f'{draw}/shift', 'shift', shifted=True),
            _case(task.rig, task.seed, f'{draw}/regular', 'intervention', branch=True))
