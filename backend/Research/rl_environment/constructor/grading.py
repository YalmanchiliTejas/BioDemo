"""The external evaluator authenticates and replays public actions before drawing hidden batches."""

from hashlib import sha256
from hmac import digest as mac
from time import perf_counter

from sievance_calibration.data import digest

from ..twin.curriculum_provenance import SMOKE_KEY, bind_holdout, verify_signatures
from .episode import Episode
from .rigs import public_task
from .validation import score


def replay(trial):
    if trial['format'] != 'bench-trial-v1':
        raise ValueError('Unsupported construction trial.')
    env = Episode(public_task(trial['rig'], trial['seed']), max_steps=trial['max_steps'], replay=True)
    if trial['task_digest'] != env.task_digest:
        raise ValueError('Public task differs from the submitted task.')
    for step in trial['actions']:
        if env.closed:
            raise ValueError('Actions after termination.')
        env.step(step['request'])
        if any(env.trace[-1][key] != step[key] for key in ('result_digest', 'error')):
            raise ValueError('The public replay differs from the transcript.')
    record = env.finish()
    if digest(record['artifact']) != digest(trial['artifact']):
        raise ValueError('The artifact differs from the independent reconstruction.')
    for key in ('episode_steps', 'fit_count', 'fitting_runs_accessed', 'historian_rows_accessed'):
        if record['metrics'][key] != trial['metrics'][key]:
            raise ValueError('Resource counters disagree with replay.')
    return env.task, env.submission


def grade(batch, runner_key, *, key_file=None):
    if batch.get('format') != 'bench-batch-v1' or not batch.get('trials'):
        raise ValueError('Use a frozen bench batch.')
    key = key_file.read_bytes() if key_file is not None else None
    if runner_key is None or (key is not None and len(key) < 32):
        raise ValueError('Use a runner key and at least 32 bytes of private key material.')
    verify_signatures([batch], runner_key, key)
    trials = batch['trials']
    if len(set((r['rig'], r['seed'], r['arm']) for r in trials)) != len(trials):
        raise ValueError('Duplicate rig, seed and arm.')
    rebuilt = [replay(trial) for trial in trials]
    if key_file is not None:
        bind_holdout(key_file, batch)
    results = []
    for trial, (task, frozen) in zip(trials, rebuilt, strict=True):
        cohorts = {}
        if frozen is not None:
            for role in ('acceptance', 'final'):
                start = perf_counter()
                namespace = f'bench-v1/{task.rig}/{task.seed}/{role}'.encode()
                draw = mac(key or SMOKE_KEY, namespace, 'sha256').hex()
                cohorts[role] = score(task, frozen, draw)
                cohorts[role]['grading_seconds'] = perf_counter() - start
        results.append({'rig': task.rig, 'seed': task.seed, 'arm': trial['arm'], 'metrics': trial['metrics'],
                        'error': trial.get('error'), 'cohorts': cohorts,
                        'replayed_actions': len(trial['actions']), 'runner_authenticated': True,
                        'accepted': bool(cohorts and all(c['reward']['accepted'] for c in cohorts.values()))})
    return {'format': 'bench-evaluation-v1', 'mode': 'private' if key else 'smoke',
            'submission_digest': digest(batch), 'holdout_commitment': sha256(key).hexdigest() if key else None,
            'trials': results}
