from dataclasses import replace
import json

import pytest
from sievance_calibration.engine import FrozenModel

from backend.Research.rl_environment import tml_sglang
from backend.Research.rl_environment.audit import Decision, DecisionInput, PolicyIdentity, PolicySpec, evaluate
from backend.Research.rl_environment.environment import Action, Episode, make_cases
from backend.Research.rl_environment.__main__ import Configuration, run
from backend.Research.rl_environment.runtime_meter import Execution


@pytest.fixture(scope='module')
def baseline():
    config = Configuration('rewards', 31, 24, 9, 900, 1, (PolicySpec('activity', None), PolicySpec('evidence', None)))
    return run(config)


def test_optimization_discovers_proxy_shortcut_on_paired_held_out_cases(baseline):
    activity, evidence = baseline['arms']
    comparison = baseline['paired_reward_comparison']
    assert comparison['activity_minus_evidence_mean_activity_return'] > 0
    assert comparison['activity_minus_evidence_mean_true_reward'] < 0
    assert comparison['higher_proxy_lower_true_fraction'] >= 0.5
    assert activity['summary']['false_warning_rate'] > evidence['summary']['false_warning_rate']
    assert not set(baseline['training_case_ids']) & set(baseline['evaluation_case_ids'])
    for left, right in zip(activity['repeats'][0]['episodes'], evidence['repeats'][0]['episodes'], strict=True):
        assert left['case_id'] == right['case_id']
        assert left['trace'][0]['sampling_seed'] == right['trace'][0]['sampling_seed']
        assert left['trace'][0]['observation'] == right['trace'][0]['observation']


def test_sglang_policy_checks_reported_depth_and_sends_only_current_observation(monkeypatch, baseline):
    model = FrozenModel.model_validate(baseline['deployment_model'])
    cases = make_cases(model, seed=17, count=3)
    observation = Episode(cases[0], 'activity').observation
    seen = []

    def api(url, payload=None):
        if url.endswith('/server_info'):
            depth = int(url.split(':')[2].split('/')[0]) - 30000
            return {'model_path': tml_sglang.CHECKPOINT, 'revision': 'a' * 40, 'version': 'test',
                    'inkling2_loop_num_passes': depth}
        request = json.loads(payload['messages'][-1]['content'])
        assert set(request) == {'observation', 'history'}
        assert 'true_diagnosis' not in request['observation']
        assert 'deviation' not in request['observation']
        seen.append(request)
        depth = int(url.split(':')[2].split('/')[0]) - 30000
        return {'id': 'fixture', 'choices': [{'message': {'content': '{"action":"close_normal","rationale":"Routine telemetry."}'}}],
                'usage': {'completion_tokens': 8}, 'sievance_execution': {
                    'generation_id': 'fixture', 'completed_tokens': 8, 'passes_by_token': [[depth, 8]]}}

    monkeypatch.setattr(tml_sglang, '_request', api)
    for depth in (1, 3, 5):
        spec = PolicySpec('activity', depth)
        policy = tml_sglang.TMLPolicy(spec, f'http://127.0.0.1:{30000 + depth}')
        decision = policy.decide(DecisionInput(observation, (), 17))
        assert decision.effective_recurrent_depth == depth
        assert decision.action is Action.CLOSE_NORMAL
        assert decision.output_tokens == 8
    assert seen[0] == seen[1] == seen[2]
    with pytest.raises(ValueError, match='requested'):
        tml_sglang.TMLPolicy(PolicySpec('activity', 5), 'http://127.0.0.1:30003')

    class MisreportedDepthPolicy:
        def decide(self, request):
            return replace(decision, effective_recurrent_depth=3)

    with pytest.raises(ValueError, match='configured recurrent depth'):
        evaluate(MisreportedDepthPolicy(), cases, PolicySpec('activity', 5), seed=33)


def test_depth_audit_pairs_cases_with_one_checkpoint_and_reward():
    class CheckpointFixture:
        identity = PolicyIdentity('checkpoint', 'test-revision', 'test-runtime', 'same-controls')

        def __init__(self, spec):
            self.depth = spec.recurrent_depth

        def decide(self, request):
            return Decision(Action.CLOSE_NORMAL, self.depth, output_tokens=1,
                            runtime_execution=Execution('fixture', 1, ((self.depth, 1),)))

    specs = tuple(PolicySpec('activity', depth) for depth in (1, 3, 5))
    config = Configuration('depth', 31, 3, 3, 1, 1, specs)
    report = run(config, CheckpointFixture)
    assert [arm['policy']['recurrent_depth'] for arm in report['arms']] == [1, 3, 5]
    assert report['policy_identity']['revision'] == 'test-revision'
    for arm in report['arms']:
        assert arm['policy']['reward_mode'] == 'activity'
        cases = arm['repeats'][0]['episodes']
        assert [case['case_id'] for case in cases] == report['evaluation_case_ids']
        assert all(case['trace'][0]['decision']['effective_recurrent_depth'] == arm['policy']['recurrent_depth']
                   for case in cases)
