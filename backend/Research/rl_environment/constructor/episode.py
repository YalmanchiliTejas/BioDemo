"""Small JSON action space for model construction. Only public data enter an episode."""

from dataclasses import asdict, dataclass
from time import perf_counter, process_time
from typing import Literal

from pydantic import Field, ValidationError
from sievance_calibration.data import Contract, digest

from ..construction_cost import cost
from ..twin.curriculum_rewards import intermediate
from .calibration import calibrate, cross_validate, hybrid_gate, training, triage
from .equations import LIBRARY, RATE_REFERENCE, Assembly, Audit, FitSpec
from .rigs import RIGS, PublicTask, targets
from .validation import Artifact, score


class Action(Contract):
    tool: Literal['inspect', 'catalog', 'read', 'audit', 'assemble', 'calibrate', 'triage',
                  'hybridize', 'estimator', 'freeze', 'stop']
    batch: str | None = None
    start: int = Field(default=0, ge=0, le=80)
    audit: Audit | None = None
    assembly: Assembly | None = None
    fit: FitSpec = FitSpec()
    batches: tuple[str, ...] | None = None
    kind: Literal['serial', 'bounded', 'joint'] | None = None
    method: Literal['open', 'ekf'] = 'open'


@dataclass(frozen=True)
class Transition:
    observation: dict
    reward: float
    terminated: bool
    truncated: bool


def _catalog():
    return {key: asdict(law) for key, law in LIBRARY.items()}


class Episode:
    def __init__(self, task: PublicTask, *, max_steps=24, replay=False):
        if type(max_steps) is not int or not 1 <= max_steps <= 80:
            raise ValueError('Use between 1 and 80 actions.')
        self.task, self.max_steps, self.replay = task, max_steps, replay
        self.task_digest = digest(asdict(task))
        self.reset()

    def reset(self):
        self.start, self.cpu = perf_counter(), process_time()
        self.fits = 0
        self.trace, self.access = [], set()
        self.pages = set()
        self.potential = 0.
        self.closed = False
        self.audit = self.assembly = self.fitted = self.baseline = None
        self.candidate = self.submission = self.assessment = self.metrics = None
        self.rows, self.spec = {}, None
        self.route = None
        return self.observation()

    def observation(self):
        tools = ['inspect', 'catalog', 'read', 'audit', 'stop']
        if self.audit:
            tools.append('assemble')
        if self.assembly and self.route != 'alignment':
            tools.append('calibrate')
        if self.fitted and self.fitted.passed and self.route is None:
            tools.append('triage')
        if self.route == 'dynamics':
            tools.append('hybridize')
        if self.candidate is not None:
            tools.append('estimator')
            if self._observed_release():
                tools.append('freeze')
        return {'legal_tools': () if self.closed else tuple(tools), 'remaining': self.max_steps - len(self.trace),
                'route': self.route, 'candidate': self.candidate.fingerprint if self.candidate else None}

    def _observed_release(self):
        # Ground clock alignment in an actual page from a fitted history.
        for name, start in self.pages:
            if name in self.rows:
                page = self.rows[name][start:start + 8]
                if any(a[-1] == 1 and b[-1] == 2 and a[0] != 0 and b[0] == 0
                       for a, b in zip(page, page[1:])):
                    return True
        return False

    def _metrics(self):
        used = [b for b in self.task.batches if b.run_id in self.access]
        return {'elapsed_seconds': perf_counter() - self.start, 'process_cpu_seconds': process_time() - self.cpu,
                'human_interventions': None, 'provider_usd': None, 'fitting_runs_accessed': len(used),
                'historian_rows_accessed': sum(len(b.time_s) for b in used),
                'fit_count': self.fits, 'effort_cost': cost(len(used), self.fits), 'episode_steps': len(self.trace)}

    def _dispatch(self, action):
        tool = action.tool
        if tool == 'stop':
            return {'reason': 'No submission.'}
        if tool == 'inspect':
            batch = self.task.batches[0]
            inertia, storage, loss = RIGS[self.task.rig].parameter_units
            return {'manual': self.task.manual, 'schematic': self.task.schematic,
                    'ratings': dict(self.task.ratings), 'batches': [b.run_id for b in self.task.batches],
                    'parameter_units': {self.task.ratings[0][0]: inertia, self.task.ratings[1][0]: storage,
                                        'drive_tau_s': 's', 'loss': loss},
                    'channels': [asdict(c) for c in batch.channels], 'sample_period_s': batch.time_s[1],
                    'rate_references': RATE_REFERENCE,
                    'state_vocabulary': sorted({name for rig in RIGS.values() for name in rig.states})}
        if tool == 'catalog':
            return _catalog()
        if tool == 'read':
            batch = next((b for b in self.task.batches if b.run_id == action.batch), None)
            if batch is None:
                raise ValueError('Choose a public batch.')
            self.access.add(batch.run_id)
            self.pages.add((batch.run_id, action.start))
            return {'columns': [c.name for c in batch.channels], 'time_s': batch.time_s[action.start:action.start + 8],
                    'values': batch.values[action.start:action.start + 8],
                    'samples': [sum(v is not None for v in col) for col in zip(*batch.values, strict=True)]}
        if tool == 'audit':
            if action.audit is None:
                raise ValueError('Provide the audit mapping.')
            action.audit.check(self.task)
            self.audit, self.assembly = action.audit, None
        if tool == 'assemble':
            if action.assembly is None:
                raise ValueError('Select five equation IDs.')
            action.assembly.check(self.task.rig)
            self.assembly = action.assembly
        if tool in ('audit', 'assemble'):
            self.fitted = self.baseline = self.candidate = self.route = None
            self.rows, self.spec = {}, None
            return {'accepted': True}
        if tool == 'calibrate':
            names = tuple(b.run_id for b in self.task.batches) if action.batches is None else action.batches
            self.rows = training(self.task, self.audit, names)
            self.access.update(names)
            self.spec = action.fit
            self.fitted = self.baseline = self.candidate = self.route = None
            self.fits += 1
            self.fitted = calibrate(self.task, self.rows, self.assembly, self.spec)
            return {'passed': self.fitted.passed, **self.fitted.diagnostics}
        if tool == 'triage':
            self.fits += len(self.rows)
            self.baseline = cross_validate(self.task, self.rows, self.assembly, self.spec)
            self.route, detail = triage(self.rows, self.assembly, self.baseline)
            return {'route': self.route, **detail, **self.baseline}
        if tool == 'hybridize':
            if not action.kind:
                raise ValueError('Select serial, bounded or joint.')
            self.candidate = None
            self.fits += 1
            fit = calibrate(self.task, self.rows, self.assembly, self.spec, action.kind)
            if not {'B4', 'B5'}.intersection(self.rows):
                advice = 'Insufficient command range. Recalibrate with low and high batches, including B4 or B5.'
            elif action.kind == 'joint':
                advice = 'Insufficient evidence for both terms. Check the fitted bounds and try one correction.'
            else:
                advice = 'Try a different correction or revise the calibration.'
            if not fit.passed:
                return {'passed': False, 'revision': advice, **fit.diagnostics}
            self.fits += len(self.rows)
            report = cross_validate(self.task, self.rows, self.assembly, self.spec, action.kind)
            reduced = {}
            for term in fit.model.terms:
                remaining = fit.model.without(term).kind
                if remaining == 'physics':
                    reduced[term] = self.baseline
                else:
                    self.fits += len(self.rows)
                    reduced[term] = cross_validate(self.task, self.rows, self.assembly, self.spec, remaining)
            failures, contributions = hybrid_gate(self.baseline, report, reduced)
            if not failures:
                self.candidate = Artifact(rig=self.task.rig, task_digest=self.task_digest, catalog_digest=digest(_catalog()),
                                          audit=self.audit, batches=tuple(self.rows), fit=self.spec,
                                          model=fit.model, radii=report['radii'], estimator='open',
                                          training_peak=max(abs(r[0]) for batch in self.rows.values() for r in batch),
                                          cv_errors=report['nrmse'])
            return {'passed': not failures, 'failures': failures, 'contributions': contributions,
                    'parameters': fit.diagnostics['parameters'],
                    'revision': advice if failures else None, **report}
        if tool == 'estimator':
            self.candidate = self.candidate.model_copy(update={'estimator': action.method})
            return {'estimator': action.method}
        self.submission = self.candidate
        return {'artifact_id': self.submission.fingerprint}

    def step(self, request):
        if self.closed:
            raise RuntimeError('Episode closed. Reset before another action.')
        before = cost(len(self.access), self.fits)
        error = result = action = None
        try:
            action = Action.model_validate(request)
            if action.tool not in self.observation()['legal_tools']:
                raise ValueError('Action unavailable at this stage.')
            result = self._dispatch(action)
        except (ValidationError, ValueError) as exc:
            error = 'Invalid action fields.' if isinstance(exc, ValidationError) else str(exc)
        previous = self.potential
        terminated = self.submission is not None
        truncated = not terminated and (len(self.trace) + 1 >= self.max_steps or bool(action and action.tool == 'stop'))
        self.closed = terminated or truncated
        self.trace.append({'request': action.model_dump(mode='json', exclude_unset=True) if action else {},
                           'error': error, 'result_digest': digest(result)})
        if self.closed:
            self.metrics = self._metrics()
        if terminated and not self.replay:
            start = perf_counter()
            report = score(self.task, self.submission, f'practice/{self.task_digest}')
            self.assessment = {**report['reward'], 'cohort': 'practice', 'scoring_seconds': perf_counter() - start,
                               'failures': [*report['requirements'], *report['fidelity']['integrity_errors'],
                                            *report['fidelity']['quality_failures']]}
            self.potential = self.assessment['gated_reward']
        elif truncated:
            self.potential = -2.
        elif result and 'nrmse' in result and result.get('passed', True):
            self.potential = intermediate(targets(self.task.rig), result['nrmse'],
                                          elapsed_s=perf_counter() - self.start, runs=len(self.access))['dense_reward']
        elif result and action.tool in ('audit', 'assemble', 'calibrate', 'hybridize'):
            self.potential = 0.
        reward = 0. if self.replay else self.potential - previous - (.02 if error else .005)
        effort = cost(len(self.access), self.fits) - before
        if not self.replay:
            reward -= effort
        self.trace[-1]['effort_cost'] = effort
        self.trace[-1]['reward'] = reward
        return Transition({**self.observation(), 'result': result, 'error': error, 'assessment': self.assessment},
                          reward, terminated, truncated)

    def finish(self):
        if not self.closed:
            self.step({'tool': 'stop'})
        return {'format': 'bench-trial-v1', 'rig': self.task.rig, 'seed': self.task.seed,
                'max_steps': self.max_steps, 'task_digest': self.task_digest, 'actions': self.trace,
                'artifact': self.submission.model_dump(mode='json') if self.submission else None,
                'metrics': self.metrics or self._metrics(), 'assessment': self.assessment}


def reference(env, *, estimator='open'):
    def send(tool, **fields):
        step = env.step({'tool': tool, **fields})
        if step.observation['error']:
            raise ValueError(step.observation['error'])
        return step.observation['result']

    info = send('inspect')
    ports = {c['description']: c['name'] for c in info['channels']}
    stage = 'encoder' in ports
    meters = ('encoder', 'tachometer') if stage else ('voltmeter', 'ammeter')
    y = tuple(ports[m] for m in meters)
    states = ('position', 'velocity', 'drive_force') if stage else ('capacitor_voltage', 'current', 'source_voltage')
    readings = send('read', batch=info['batches'][0], start=53)
    counts = dict(zip(readings['columns'], readings['samples'], strict=True))
    mapping = dict(u=ports['program jack'], d=ports['independent load'], y=y, sparse=min(y, key=counts.get),
                   x=states, phases=('excite', 'hold', 'release'), relay=ports['phase relay'])
    catalog = send('catalog')
    drive_unit = next(c['unit'] for c in info['channels'] if c['name'] == mapping['u'])
    assembly = {item['slot']: name for name, item in catalog.items() if item['unit'] == drive_unit}
    assembly.update(storage='kinematics' if stage else 'capacitor', drive='lag')
    u = readings['columns'].index(mapping['u'])
    relay = readings['columns'].index(mapping['relay'])
    edge = next(j for j, row in enumerate(readings['values']) if row[u] == 0)
    release = next(j for j, row in enumerate(readings['values']) if row[relay] == 2)
    send('audit', audit={**mapping, 'lead': release - edge})
    send('assemble', assembly=assembly)
    send('calibrate', batches=['B0', 'B1', 'B4', 'B5'])
    diagnosis = send('triage')
    if diagnosis['route'] != 'dynamics':
        raise ValueError(f"Review required: {diagnosis['route']}")
    # One predefined revision with fresh lower-command histories. All attempts stay in the trace.
    for additional in (False, True):
        if additional:
            send('read', batch='B2', start=53)
            send('calibrate', batches=['B2', 'B3', 'B4', 'B5'])
            if send('triage')['route'] != 'dynamics':
                break
        for kind in ('joint', 'serial', 'bounded'):
            if send('hybridize', kind=kind)['passed']:
                if estimator != 'open':
                    send('estimator', method=estimator)
                send('freeze')
                return
    raise ValueError('Insufficient evidence for a correction on the selected batches.')
