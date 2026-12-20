"""End-to-end checks of the public construction protocol and independent evaluator."""

from dataclasses import asdict
import json

import pytest

from backend.Research.rl_environment.constructor.episode import Episode, reference
from backend.Research.rl_environment.constructor.rigs import public_task


@pytest.mark.parametrize('rig', ['stage', 'circuit'])
def test_reference_builds_a_model_from_public_observations(rig):
    env = Episode(public_task(rig, 31))
    assert 'investigate' not in env.observation()['legal_tools']
    reference(env)
    record = env.finish()
    assert record['artifact']
    assert record['assessment']['accepted']
    assert record['metrics']['fitting_runs_accessed'] == 4
    assert sum(action['reward'] for action in record['actions']) > 0
    assert 'holdout' not in json.dumps(asdict(env.task))
    assert 'truth' not in json.dumps(asdict(env.task))



def _stage(seed=31, lead=0, **overrides):
    env = Episode(public_task('stage', seed))
    info = env.step({'tool': 'inspect'}).observation['result']
    env.step({'tool': 'read', 'batch': 'B0', 'start': 53})
    ports = {c['description']: c['name'] for c in info['channels']}
    mapping = dict(u=ports['program jack'], d=ports['independent load'], x=['position', 'velocity', 'drive_force'],
                   y=[ports['encoder'], ports['tachometer']], sparse=ports['tachometer'],
                   relay=ports['phase relay'], phases=['excite', 'hold', 'release'], lead=lead)
    laws = dict(storage='kinematics', balance='newton', restoring='hooke', loss='viscous', drive='lag')
    assert not env.step({'tool': 'audit', 'audit': mapping}).observation['error']
    assert not env.step({'tool': 'assemble', 'assembly': {**laws, **overrides}}).observation['error']
    return env, mapping, laws


def test_audit_clocks_sparse_tags_and_revisions():
    env, mapping, laws = _stage()
    assert env.step({'tool': 'read', 'batch': 'final'}).observation['error']
    assert env.step({'tool': 'freeze'}).observation['error']
    reading = env.step({'tool': 'read', 'batch': 'B0'}).observation['result']
    assert reading['samples'][reading['columns'].index(mapping['sparse'])] == 21
    assert env.step({'tool': 'audit', 'audit': {**mapping, 'd': mapping['u']}}).observation['error']
    assert env.step({'tool': 'assemble', 'assembly': {**laws, 'balance': 'kirchhoff'}}).observation['error']
    env.step({'tool': 'audit', 'audit': {**mapping, 'lead': 1}})
    env.step({'tool': 'assemble', 'assembly': laws})
    env.step({'tool': 'calibrate'})
    result = env.step({'tool': 'triage'}).observation
    assert result['route'] == 'alignment'
    assert 'hybridize' not in result['legal_tools']
    assert env.step({'tool': 'hybridize', 'kind': 'serial'}).observation['error']


def test_unobserved_parameters_must_be_fixed_and_cv_is_batch_disjoint():
    env, mapping, laws = _stage()
    result = env.step({'tool': 'calibrate', 'fit': {'free': ['loss', 'extra_loss']}}).observation
    assert not result['result']['passed'] and result['result']['sensitivity_rank'] == 1
    assert 'triage' not in result['legal_tools']
    assert env.step({'tool': 'calibrate', 'fit': {'fixed_loss': -1}}).observation['error']
    assert env.step({'tool': 'calibrate', 'batches': ['B0', 'B1', 'private']}).observation['error']
    batches = ['B0', 'B1', 'B2']
    assert env.step({'tool': 'calibrate', 'batches': batches}).observation['result']['passed']
    result = env.step({'tool': 'triage'}).observation['result']
    assert set(result['by_phase']) == set(mapping['phases'])
    assert {f['held'] for f in result['folds']} == set(batches)
    for fold in result['folds']:
        assert set(fold['trained']) == set(batches) - {fold['held']}
        assert fold['fit']['observations'] == 2 * (76 + 21)
    wrong = env.step({'tool': 'hybridize', 'kind': 'bounded'}).observation
    assert not wrong['result']['passed'] and 'freeze' not in wrong['legal_tools']
    right = env.step({'tool': 'hybridize', 'kind': 'serial'}).observation
    assert right['result']['passed'] and 'freeze' in right['legal_tools']
    assert 'freeze' not in env.step({'tool': 'assemble', 'assembly': laws}).observation['legal_tools']
    assert env.step({'tool': 'freeze'}).observation['error']


def test_missing_law_is_a_structural_error_and_cannot_be_patched_by_ml():
    env, _, _ = _stage(restoring='free')
    result = env.step({'tool': 'calibrate'}).observation
    assert 'parameter reached a bound' in result['result']['failures']
    assert 'triage' not in result['legal_tools']
    env, _, _ = _stage(drive='direct')
    assert env.step({'tool': 'calibrate'}).observation['result']['passed']
    result = env.step({'tool': 'triage'}).observation
    assert result['route'] == 'structure'
    assert 'hybridize' not in result['legal_tools']


def test_truncation_and_invalid_actions_keep_previous_reward_costs():
    env = Episode(public_task('stage', 11), max_steps=2)
    invalid = env.step({'tool': 'investigate'})
    end = env.step({'tool': 'inspect'})
    assert end.truncated and not end.terminated
    assert invalid.reward + end.reward == pytest.approx(-2.025)
    assert env.finish()['artifact'] is None
    with pytest.raises(RuntimeError):
        env.step({'tool': 'inspect'})


def test_signed_reconstruction_rejects_edits_and_grades_both_draws(tmp_path):
    from copy import deepcopy
    from backend.Research.rl_environment.constructor.grading import grade
    from backend.Research.rl_environment.twin.curriculum_provenance import attest

    env = Episode(public_task('circuit', 11))
    reference(env, estimator='ekf')
    row = {**env.finish(), 'arm': 'reference'}
    batch = {'format': 'bench-batch-v1', 'trials': [row]}
    runner = bytes(range(32))
    key = tmp_path / 'key'
    key.write_bytes(bytes(reversed(runner)))
    for field in ('artifact', 'counter', 'signature'):
        edit = deepcopy(batch)
        if field == 'artifact':
            edit['trials'][0]['artifact']['model']['weight'] = 0
        if field == 'counter':
            edit['trials'][0]['metrics']['fit_count'] = 0
        signed = attest(edit, runner)
        if field == 'signature':
            signed['trials'][0]['metrics']['elapsed_seconds'] = 0
        with pytest.raises(ValueError):
            grade(signed, runner, key_file=key)
        assert not (tmp_path / 'key.submission.sha256').exists()
    report = grade(attest(batch, runner), runner, key_file=key)
    a, b = report['trials'][0]['cohorts'].values()
    assert a['artifact_id'] == b['artifact_id']
    assert a['fidelity']['nrmse'] != b['fidelity']['nrmse']
    for cohort in (a, b):
        result = cohort['fidelity']
        assert result['integrity_passed']
        assert result['work_balance']['max_error_j'] < 1.e-6
        assert set(result['forecast']['by_case_kind']) == {'normal', 'unseen'}
        assert result['counterfactual']['pairs'] == 1
        assert set(result['counterfactual']['effect']) == {'capacitor_voltage', 'current'}
        assert set(cohort['ablations']) == {'mask_correction', 'refit_physics', 'mask_physics', 'refit_ml'}
        assert cohort['reward']['decision_utility'] is None
    with pytest.raises(ValueError, match='already belongs'):
        grade(attest({**batch, 'extra': True}, runner), runner, key_file=key)


def test_masked_physics_keeps_the_same_nonzero_forecast_origin_and_ekf_is_causal():
    from backend.Research.rl_environment.constructor.rigs import cases
    from backend.Research.rl_environment.constructor.validation import Artifact, _predictor, forecast

    env = Episode(public_task('stage', 31))
    reference(env, estimator='ekf')
    artifact = Artifact.model_validate_json(env.submission.model_dump_json())
    base, _, _, branch = cases(env.task, 'independent')
    history = base.raw.prefix(33)
    assert history.values == branch.raw.prefix(33).values
    future = ((base.raw.time_s[33], base.schedule[32]),)
    assert forecast(artifact, history, future) == forecast(artifact, branch.raw.prefix(33), future)
    masked, _ = _predictor(artifact, artifact.model, mask_physics=True)
    assert max(map(abs, masked(history, base.device, future)[0].mean)) > .01
    assert forecast(artifact, history, future) != masked(history, base.device, future)
    start = (0., 0., 0.)
    assert artifact.model.balance_error(start, (1., 0., 0.), 0., 0.) > .1


def test_base_completion_adapter_only_receives_public_tools_and_meters_calls(monkeypatch):
    from backend.Research.rl_environment.constructor import policy
    from backend.Research.rl_environment.twin.curriculum_agent import AgentConfig
    from backend.Research.rl_environment.twin.efficiency import Usage

    task = public_task('stage', 31)
    control = Episode(task)
    reference(control)
    actions = iter(control.trace)

    def respond(url, payload):
        assert url.endswith('/v1/completions')
        assert all(x not in payload['prompt'] for x in ('holdout', 'case_manifest', 'investigate', 'final-case'))
        return {'choices': [{'text': json.dumps(next(actions)['request'])}],
                'usage': {'prompt_tokens': 100, 'completion_tokens': 20}}

    monkeypatch.setattr(policy, '_request', respond)
    env, usage = Episode(task), Usage()
    policy.run(env, AgentConfig('http://localhost:30003', 'fixture', 1024, None), usage)
    assert env.submission == control.submission
    assert usage.inference_calls == len(control.trace)
    assert usage.output_tokens == 20 * len(control.trace)


def test_no_positive_return_for_an_abandoned_candidate():
    env, _, _ = _stage()
    env.step({'tool': 'calibrate'})
    env.step({'tool': 'triage'})
    record = env.finish()
    assert record['artifact'] is None
    assert sum(step['reward'] for step in record['actions']) < -2


def test_joint_requires_evidence_and_can_recover_by_changing_the_batch_selection():
    from backend.Research.rl_environment.twin.curriculum_scoring import MIN_GAIN

    env, _, _ = _stage(seed=1, lead=1)
    for strong in (False, True):
        names = ['B0', 'B1'] + (['B4', 'B5'] if strong else ['B2', 'B3'])
        assert env.step({'tool': 'calibrate', 'batches': names}).observation['result']['passed']
        assert env.step({'tool': 'triage'}).observation['route'] == 'dynamics'
        before = env.fits
        step = env.step({'tool': 'hybridize', 'kind': 'joint'})
        result = step.observation['result']
        if not strong:
            assert not result['passed'] and 'B4' in result['revision']
            assert 'freeze' not in step.observation['legal_tools']
            assert env.potential == 0.
            continue
        assert env.fits - before == 1 + 3 * len(names)
        assert result['passed'] and 'freeze' in step.observation['legal_tools']
        assert set(result['contributions']) == {'serial', 'bounded'}
        for evidence in result['contributions'].values():
            for check in ('mask', 'refit'):
                assert set(evidence[check]) == {'position', 'velocity'}
                assert min(evidence[check].values()) > MIN_GAIN
            for fold in evidence['refit_folds']:
                assert set(fold['trained']) == set(names) - {fold['held']}
    assert env.step({'tool': 'freeze'}).terminated
    assert env.metrics['fitting_runs_accessed'] == 6
    assert env.assessment['accepted']


def test_single_effect_does_not_earn_a_second_correction():
    env, _, _ = _stage()
    env.step({'tool': 'calibrate', 'batches': ['B0', 'B1', 'B4', 'B5']})
    env.step({'tool': 'triage'})
    single = env.step({'tool': 'hybridize', 'kind': 'serial'})
    assert single.observation['result']['passed']
    extra = env.step({'tool': 'hybridize', 'kind': 'joint'})
    assert not extra.observation['result']['passed']
    assert 'freeze' not in extra.observation['legal_tools']
    assert extra.reward < 0 and env.candidate is None
    assert env.step({'tool': 'hybridize', 'kind': 'serial'}).observation['result']['passed']
    assert env.step({'tool': 'freeze'}).terminated
    assert env.assessment['accepted']


def test_joint_frozen_artifact_requires_both_weights_and_independent_gains():
    from copy import deepcopy
    from backend.Research.rl_environment.constructor.grading import replay
    from backend.Research.rl_environment.constructor.validation import Artifact, score
    from backend.Research.rl_environment.twin.curriculum_scoring import MIN_GAIN

    env = Episode(public_task('circuit', 1))
    reference(env)
    record = env.finish()
    artifact = Artifact.model_validate(record['artifact'])
    model = artifact.model
    assert model.kind == 'joint' and model.weight > 0 and model.saturation > 0
    for rate in (-2., 0., .1, 3.):
        combined = model.without('serial').resistance(rate) + model.without('bounded').resistance(rate)
        assert model.resistance(rate) == pytest.approx(combined - model.loss)
        assert model.without('joint').resistance(rate) == model.loss
    for parameter in ('saturation', 'weight'):
        edited = deepcopy(record)
        edited['artifact']['model'][parameter] *= .9
        with pytest.raises(ValueError, match='reconstruction'):
            replay(edited)
    report = score(env.task, artifact, 'independent-joint')
    assert report['reward']['accepted']
    assert len(report['ablations']) == 8
    for key in ('mask_serial', 'mask_bounded', 'refit_without_serial', 'refit_without_bounded'):
        assert min(report['ablations'][key]['gain'].values()) > MIN_GAIN
    assert report['fidelity']['work_balance']['max_error_j'] < 1.e-6
    for name, term in (('saturation', 'bounded'), ('weight', 'serial')):
        disabled = model.model_copy(update={name: 0.})
        rejected = score(env.task, artifact.model_copy(update={'model': disabled}), 'independent-joint')
        assert any('mask_' + term in failure for failure in rejected['requirements'])
        assert rejected['reward']['gated_reward'] < 0


def test_only_a_redundant_zero_weight_can_touch_a_bound_in_a_reduced_comparison():
    from backend.Research.rl_environment.constructor.calibration import usable_comparison

    bound = {'failures': ['parameter reached a bound']}
    assert usable_comparison({**bound, 'active_bounds': {'weight': 'low'}})
    for limits in ({'weight': 'high'}, {'weight': 'low', 'loss': 'low'}, {'loss': 'low'}):
        assert not usable_comparison({**bound, 'active_bounds': limits})
    assert not usable_comparison({'failures': ['fit did not converge']})


def test_reference_revises_once_when_no_term_set_has_sufficient_support():
    env = Episode(public_task('stage', 28))
    reference(env)
    record = env.finish()
    attempts = [a['request']['batches'] for a in record['actions'] if a['request']['tool'] == 'calibrate']
    assert attempts[-2:] == [['B0', 'B1', 'B4', 'B5'], ['B2', 'B3', 'B4', 'B5']]
    assert env.submission.batches == tuple(attempts[-1])
    assert env.metrics['fitting_runs_accessed'] == 6
    assert env.metrics['historian_rows_accessed'] == 486
    assert env.assessment['accepted']


def test_baseline_replay_uses_recorded_horizon_and_rewards():
    from backend.Research.rl_environment.constructor.policy import demonstrations

    env = Episode(public_task("stage", 31), max_steps=2)
    env.step({"tool": "inspect"})
    last = env.step({"tool": "catalog"})
    examples = list(demonstrations(env.task, env.finish()))
    assert examples[-1]["truncated"] and examples[-1]["reward"] == last.reward
    assert '"remaining":1,' in examples[-1]["prompt"]


def test_baseline_needs_sensor_evidence_and_retains_cost_of_extra_data():
    env, _, _ = _stage()
    env.step({"tool": "calibrate", "batches": ["B0", "B1", "B4", "B5"]})
    env.step({"tool": "triage"})
    env.step({"tool": "hybridize", "kind": "serial"})
    assert env.candidate is not None
    blind = Episode(env.task)
    for row in env.trace:
        if row["request"]["tool"] != "read":
            blind.step(row["request"])
    assert "freeze" not in blind.observation()["legal_tools"]
    blind.step({"tool": "read", "batch": "B0", "start": 53})
    blind.step({"tool": "read", "batch": "B2"})
    env.step({"tool": "read", "batch": "B1"})
    for e in (env, blind):
        assert e.step({"tool": "freeze"}).terminated
    assert env.submission == blind.submission and len(env.trace) == len(blind.trace)
    assert all(r["error"] is None for r in env.trace + blind.trace)
    assert sum(r["reward"] for r in env.trace) > sum(r["reward"] for r in blind.trace)
    assert sum(r["effort_cost"] for r in env.trace) < sum(r["effort_cost"] for r in blind.trace)
