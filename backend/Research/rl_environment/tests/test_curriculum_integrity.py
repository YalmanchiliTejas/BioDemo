from copy import deepcopy

import pytest

from backend.Research.rl_environment.twin.curriculum_episode import ConstructionEpisode, reference
from backend.Research.rl_environment.twin.curriculum_grading import SMOKE_KEY, SUBMISSION_FORMAT, grade
from backend.Research.rl_environment.twin.curriculum_model import TwinArtifact
from backend.Research.rl_environment.twin.curriculum_plant import make_task
from backend.Research.rl_environment.twin.curriculum_provenance import attest


def trial(level=3, family='hybrid', seed=31):
    episode = ConstructionEpisode(make_task(level, seed), automated=True)
    reference(episode, family)
    return dict(level=level, seed=seed, arm=family, construction_error=None, **episode.finish())


def batch(*rows):
    return {'format': SUBMISSION_FORMAT, 'trials': list(rows)}


def test_independent_reconstruction_rejects_relabelled_physics_and_device_overrides():
    original = trial(3, 'physics')
    payload = TwinArtifact.model_validate(original['artifact']).payload
    correction = [list(row) for row in payload.correction]
    correction[4][7] = .2

    def shift(matrix):
        return matrix[:3] + ((matrix[3][0] - .2, *matrix[3][1:]),)

    forged = payload.model_copy(update={
        'family': 'hybrid', 'residuals': ('power_w',), 'correction': tuple(map(tuple, correction)),
        'physics': shift(payload.physics),
        'equipment_physics': tuple((name, shift(matrix)) for name, matrix in payload.equipment_physics),
    })
    injected = payload.model_copy(update={
        'equipment_physics': (*payload.equipment_physics, ('L3-final-equipment-0', payload.physics))})
    for changed in (forged, injected):
        row = deepcopy(original)
        row['artifact'] = TwinArtifact.freeze(changed).model_dump(mode='json')
        row['metrics']['submissions'] = [row['artifact']['artifact_id']]
        for event in [*row['metrics']['events'], *row['actions']]:
            if event.get('artifact_id'):
                event['artifact_id'] = row['artifact']['artifact_id']
        result = grade(batch(row), smoke=True)['trials'][0]
        assert result['submission_integrity_error']
        assert not result['cohorts'] and not result['accepted']


def test_replayed_counts_and_authenticated_time_are_distinct():
    original = trial(2, 'physics')
    edited = deepcopy(original)
    edited['arm'] = 'edited'
    edited['metrics'].update(elapsed_seconds=0, fitting_runs_accessed=0, historian_rows_accessed=0)
    report = grade(batch(original, edited), smoke=True)
    clean, bad = report['trials']
    assert clean['metrics']['elapsed_seconds'] is None
    assert clean['training_assessment'] is None
    assert all(action['reward'] is None for action in clean['actions'])
    assert clean['metrics']['fitting_runs_accessed'] == 6
    assert bad['submission_integrity_error']
    assert all(row['construction_metrics']['elapsed_seconds']['n'] == 0 for row in report['summary'])
    runner = bytes(range(32))
    holdout = bytes(reversed(runner))
    with pytest.raises(ValueError):
        grade(batch(original), key=holdout)
    signed = attest(original, runner)
    trusted = grade(batch(signed), key=holdout, runner_key=runner)['trials'][0]
    assert trusted['metrics']['elapsed_seconds'] == original['metrics']['elapsed_seconds']
    assert trusted['provenance']['runner_authenticated']
    for field in ('elapsed_seconds', 'human_interventions', 'process_cpu_seconds'):
        tampered = deepcopy(signed)
        tampered['metrics'][field] = 99
        with pytest.raises(ValueError, match='signature'):
            grade(batch(tampered), key=holdout, runner_key=runner)
    with pytest.raises(ValueError):
        grade(batch(signed), key=runner, runner_key=runner)
    with pytest.raises(ValueError, match='public smoke'):
        grade(batch(signed), key=SMOKE_KEY, runner_key=runner)


def test_only_complete_token_totals_enter_efficiency_comparisons():
    row = trial(2, 'physics')
    row['metrics'].update(inference_calls=3, input_tokens=112, output_tokens=75,
                          input_token_metering_coverage=1 / 3, output_token_metering_coverage=1.)
    key = bytes(range(32))
    report = grade(batch(attest(row, key)), runner_key=key, development=True)
    metrics = report['summary'][0]['construction_metrics']
    assert report['trials'][0]['metrics']['input_tokens'] == 112
    assert metrics['input_tokens']['n'] == 0 and metrics['input_tokens']['mean'] is None
    assert metrics['output_tokens']['mean'] == 75


def test_private_cli_authenticates_before_reserving_holdout_and_rejects_changed_batches(tmp_path, capsys):
    import json

    from backend.Research.rl_environment.twin.curriculum import main

    runner = bytes(range(32))
    key_file = tmp_path / 'holdout'
    key_file.write_bytes(bytes(reversed(runner)))
    runner_file = tmp_path / 'runner'
    runner_file.write_bytes(runner)
    record = tmp_path / 'holdout.submission.sha256'
    path = tmp_path / 'batch.json'
    output = tmp_path / 'report.json'
    args = ['grade', '--submission', str(path), '--key-file', str(key_file),
            '--runner-key-file', str(runner_file), '--output', str(output)]
    row = trial(2, 'physics')
    forged = attest(row, runner)
    forged['arm'] = 'edited'
    path.write_text(json.dumps(batch(forged)))
    with pytest.raises(SystemExit):
        main(args)
    assert 'invalid runner signature' in capsys.readouterr().err
    assert not record.exists() and not output.exists()
    path.write_text(json.dumps(batch(attest(row, runner))))
    main(args)
    assert json.loads(output.read_text())['trials'][0]['provenance']['runner_authenticated']
    original = record.read_bytes()
    path.write_text(json.dumps(batch(attest({**row, 'arm': 'second'}, runner))))
    with pytest.raises(SystemExit):
        main(args)
    assert 'already belongs' in capsys.readouterr().err
    assert record.read_bytes() == original
