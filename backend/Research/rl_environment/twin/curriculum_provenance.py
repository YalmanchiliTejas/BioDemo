"""Reconstruct public fits and authenticate measurements from the construction runner."""

from dataclasses import asdict
from hmac import compare_digest, digest as mac

from sievance_calibration.data import digest

from .curriculum_episode import ConstructionEpisode
from .curriculum_types import Task

SMOKE_KEY = b'public fixture for equipment curriculum smoke runs'


def _tag(row: dict, runner_key: bytes) -> str:
    if len(runner_key) < 32:
        raise ValueError('Use a separate random runner key of at least 32 bytes.')
    content = {name: value for name, value in row.items() if name != 'runner_signature'}
    message = b'equipment-trial-v2\0' + digest(content).encode()
    return mac(runner_key, message, 'sha256').hex()


def attest(row: dict, runner_key: bytes) -> dict:
    return {**row, 'runner_signature': _tag(row, runner_key)}


def authenticate(rows: list[dict], runner_key: bytes | None, key: bytes | None) -> None:
    if any(not isinstance(row, dict) or type(row.get('level')) is not int or row['level'] not in range(2, 6)
           or type(row.get('seed')) is not int or row['seed'] < 0 or not isinstance(row.get('arm'), str)
           or not row['arm'].strip() for row in rows):
        raise ValueError('Each trial requires a valid level, seed and arm.')
    verify_signatures(rows, runner_key, key)


def bind_holdout(key_file, batch):
    record = key_file.with_name(key_file.name + '.submission.sha256')
    fingerprint = digest(batch)
    try:
        with record.open('x') as stream:
            stream.write(fingerprint + '\n')
    except FileExistsError:
        if record.read_text().strip() != fingerprint:
            raise ValueError('This holdout already belongs to another batch. Use a fresh evaluator key.')


def verify_signatures(rows, runner_key, key):
    if key == SMOKE_KEY or runner_key == SMOKE_KEY:
        raise ValueError('The public smoke fixture cannot authenticate a runner or protect a holdout.')
    if key is not None and (runner_key is None or key == runner_key):
        raise ValueError('Private evaluation requires distinct holdout and trusted runner keys.')
    if runner_key is not None:
        for row in rows:
            signature = row.get('runner_signature')
            if not isinstance(signature, str) or not signature.isascii() or not compare_digest(signature, _tag(row, runner_key)):
                raise ValueError('Missing or invalid runner signature. Freeze submissions with the trusted runner.')


def replay(row: dict, task: Task, *, authenticated: bool) -> dict:
    if row['task_digest'] != digest(asdict(task)):
        raise ValueError('Public task, including plans and device ratings, changed since construction.')
    actions, limits = row['actions'], row['limits']
    if not isinstance(actions, list) or not isinstance(limits, dict):
        raise ValueError('Missing public action transcript or episode limits.')
    episode = ConstructionEpisode(task, max_steps=limits['max_steps'], max_fits=limits['max_fits'],
                                  training_feedback=False)
    for action in actions:
        if episode.closed:
            raise ValueError('Actions recorded after episode termination.')
        episode.step(action['request'])
        observed = episode.trace[-1]
        if any(observed[field] != action[field] for field in ('tool', 'error', 'artifact_id')):
            raise ValueError('Action result differs from independent construction replay.')
    expected = episode.finish()
    if digest(expected['artifact']) != digest(row['artifact']):
        raise ValueError('Submitted artifact differs from independent refit of the recorded public actions.')
    if digest(expected['decision_policy']) != digest(row['decision_policy']):
        raise ValueError('Decision policy differs from the frozen submission action.')
    if digest(expected['public_errors']) != digest(row['public_errors']):
        raise ValueError('Submitted public errors do not match independent public replay.')
    counts = {name: value for name, value in expected['metrics'].items()
              if name not in ('elapsed_seconds', 'process_cpu_seconds', 'human_interventions', 'provider_usd')}
    if any(digest(row['metrics'][name]) != digest(value) for name, value in counts.items()):
        raise ValueError('Construction measurements disagree with the public operation trace.')
    metrics = row['metrics'] if authenticated else {
        **counts, 'elapsed_seconds': None, 'process_cpu_seconds': None,
        'human_interventions': None, 'estimated_total_compute_usd': None,
    }
    record = row if authenticated else {
        **expected, 'level': row['level'], 'seed': row['seed'], 'arm': row['arm'],
        'construction_error': row.get('construction_error'),
        'actions': [{**action, 'reward': None} for action in expected['actions']],
    }
    return {**record, 'metrics': metrics, 'provenance': {'runner_authenticated': authenticated,
                                                       'replayed_actions': len(actions)}}
