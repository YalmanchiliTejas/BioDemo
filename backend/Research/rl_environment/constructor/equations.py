from dataclasses import dataclass
from math import tanh
from typing import Literal

from pydantic import Field, FiniteFloat
from sievance_calibration.data import Contract

from .rigs import PHASES, RIGS, DT


SOURCE = 'https://ocw.mit.edu/courses/18-034-honors-differential-equations-spring-2009/5143aa0eeba318f53ff7fc53c150b585_MIT18_034s09_lec07.pdf'


@dataclass(frozen=True)
class Law:
    slot: str
    equation: str
    unit: str
    source: str = SOURCE


LIBRARY = {
    'kinematics': Law('storage', 'dq/dt = v', 'm/s'),
    'capacitor': Law('storage', 'dV/dt = I / C', 'V/s'),
    'newton': Law('balance', 'm dv/dt = drive + load - restoring - loss', 'N'),
    'kirchhoff': Law('balance', 'L dI/dt = source + offset - restoring - loss', 'V'),
    'hooke': Law('restoring', 'restoring = k q', 'N'),
    'capacitor_drop': Law('restoring', 'restoring = V', 'V'),
    'free': Law('restoring', 'restoring = 0', 'N or V', 'simplifying assumption'),
    'viscous': Law('loss', 'loss = b v', 'N'),
    'ohm': Law('loss', 'loss = R I', 'V'),
    'lag': Law('drive', 'tau da/dt = u - a', 'N or V', 'bench manual'),
    'direct': Law('drive', 'a = u', 'N or V', 'simplifying assumption'),
}
RATE_REFERENCE = {'kinematics': (1., 'm/s'), 'capacitor': (1., 'A')}


class Audit(Contract):
    u: str
    d: str
    x: tuple[str, str, str]
    y: tuple[str, str]
    sparse: str
    relay: str
    phases: tuple[str, str, str]
    lead: int = Field(ge=0, le=1, strict=True)

    def check(self, task):
        info = RIGS[task.rig]
        ports = {c.description: c.name for c in task.batches[0].channels}
        meters = ('encoder', 'tachometer') if task.rig == 'stage' else ('voltmeter', 'ammeter')
        if (self.u != ports['program jack'] or self.d != ports['independent load']
                or self.y != tuple(ports[m] for m in meters) or self.relay != ports['phase relay']
                or self.x != info.states or self.sparse != self.y[1] or self.phases != PHASES):
            raise ValueError('Check the signal roles, instrument cadence, states and phase order against the drawing.')

    def rows(self, raw, *, synchronized=False):
        columns = tuple(c.name for c in raw.channels)
        u, d, q, v, relay = (columns.index(tag) for tag in (self.u, self.d, *self.y, self.relay))
        lead = 0 if synchronized else self.lead
        return tuple((raw.values[max(i - lead, 0)][u], row[d], row[q], row[v], int(row[relay]))
                     for i, row in enumerate(raw.values))


class Assembly(Contract):
    storage: str
    balance: str
    restoring: str
    loss: str
    drive: str

    def check(self, rig):
        for slot, key in self.model_dump().items():
            if key not in LIBRARY or LIBRARY[key].slot != slot:
                raise ValueError(f'Choose a catalog entry for {slot}.')
        storage, balance, restoring = RIGS[rig].laws
        if (self.storage != storage or self.balance != balance or self.restoring not in (restoring, 'free')
                or self.loss != ('viscous' if rig == 'stage' else 'ohm')):
            raise ValueError('The equation units do not match the instrument and drive units.')


class FitSpec(Contract):
    free: tuple[Literal['loss', 'extra_loss', 'drive_tau_s'], ...] = ('loss',)
    fixed_loss: FiniteFloat | None = Field(default=None, ge=.05, le=2.5)

    def check(self):
        if len(set(self.free)) != len(self.free) or not self.free or (
                ('loss' in self.free) == (self.fixed_loss is not None)):
            raise ValueError('Fit distinct parameters. Either fit loss or fix it within its bounds.')


class Model(Contract):
    assembly: Assembly
    inertia: FiniteFloat
    storage: FiniteFloat
    tau: FiniteFloat
    loss: FiniteFloat
    kind: Literal['physics', 'serial', 'bounded', 'joint'] = 'physics'
    weight: FiniteFloat = Field(default=0., ge=0., le=2.)

    # For a joint fit, weight is the rate coefficient and saturation is the opposing force or voltage.
    saturation: FiniteFloat = Field(default=0., ge=0., le=2.)

    @property
    def terms(self):
        if self.kind == 'joint':
            return ('serial', 'bounded')
        return () if self.kind == 'physics' else (self.kind,)

    def without(self, term):
        if self.kind == 'joint':
            if term == 'serial':
                return self.model_copy(update={'kind': 'bounded', 'weight': self.saturation, 'saturation': 0.})
            if term == 'bounded':
                return self.model_copy(update={'kind': 'serial', 'saturation': 0.})
        if term == self.kind:
            return self.model_copy(update={'kind': 'physics', 'weight': 0., 'saturation': 0.})
        raise ValueError('Cannot remove an inactive correction.')

    def resistance(self, rate):
        normalized = rate / RATE_REFERENCE[self.assembly.storage][0]
        resistance = self.loss
        if self.kind in ('serial', 'joint'):
            resistance += self.weight * abs(normalized) / (1. + abs(normalized))
        if self.kind in ('bounded', 'joint') and rate:
            amplitude = self.saturation if self.kind == 'joint' else self.weight
            resistance += amplitude * tanh(3 * normalized) / rate
        return resistance

    def factors(self):
        slope = 1. if self.assembly.storage == 'kinematics' else 1. / self.storage
        restoring = {'hooke': self.storage, 'capacitor_drop': 1., 'free': 0.}[self.assembly.restoring]
        return slope, restoring

    def step(self, state, u, d, dt=DT):
        """Resolve loss changes within a sensor interval while holding the command constant."""
        half = self._midpoint(state, u, d, dt / 2)
        return self._midpoint(half, u, d, dt / 2)

    def _midpoint(self, state, u, d, dt):
        """Implicit midpoint preserves the work balance for quadratic stored energy."""
        q, v, a = state
        slope, k = self.factors()
        drive = u if self.assembly.drive == 'direct' else (2 * self.tau * a + dt * u) / (2 * self.tau + dt)
        effective = 2 * self.inertia / dt
        force = effective * v + drive + d - k * q
        mid = v
        for _ in range(24 if self.weight or self.saturation else 1):
            updated = force / (effective + self.resistance(mid) + k * slope * dt / 2)
            if abs(updated - mid) < 1.e-12:
                break
            mid = updated
        return q + dt * slope * mid, 2 * mid - v, 2 * drive - a if self.assembly.drive == 'lag' else u

    def balance_error(self, before, after, u, d, dt=DT):
        """Check both substeps so opposite work errors cannot cancel."""
        half = self._midpoint(before, u, d, dt / 2)
        return max(self._work_error(before, half, u, d, dt / 2),
                   self._work_error(half, after, u, d, dt / 2))

    def _work_error(self, before, after, u, d, dt):
        """Check stored energy against external work minus dissipated energy, in joules."""
        q, v, a = before
        end, rate, drive = after
        elastic = self.storage if self.assembly.restoring != 'free' else 0.
        change = .5 * (self.inertia * (rate ** 2 - v ** 2) + elastic * (end ** 2 - q ** 2))
        mid = (v + rate) / 2
        source = u if self.assembly.drive == 'direct' else (a + drive) / 2
        return abs(change - dt * mid * (source + d - self.resistance(mid) * mid))
