import json

import pytest

from backend.Research.rl_environment.twin import agent_builder
from backend.Research.rl_environment.twin.construction import infer_mapping
from backend.Research.rl_environment.twin.data import make_benchmark
from backend.Research.rl_environment.twin.efficiency import Rates
from backend.Research.rl_environment.twin.evaluation import RewardConfig
from backend.Research.rl_environment.twin.experiment import _trial


def test_model_tools_and_reward_keep_final_scenarios_private(monkeypatch):
    benchmark = make_benchmark(31, holdout_seed=781206)
    captured = []
    tool_sequence = iter(('inspect', 'fit', 'validate', 'submit', 'finish'))

    def respond(url, payload=None):
        if url.endswith('/server_info'):
            return {'model_path': 'local-model', 'revision': 'local-revision', 'inkling2_loop_num_passes': 3}
        captured.append(payload)
        tool = next(tool_sequence)
        args = {}
        if tool == 'fit':
            description = json.loads(payload['messages'][-1]['content'])['tool_result']
            assert set(description) == {'training_run_ids', 'validation_run_ids', 'equipment_specs', 'channels'}
            args = {'family': 'ml', 'channel_map': [['core_c', 'HX-01'], ['shell_c', 'HX-02'],
                                                  ['heater', 'ACT-11'], ['ambient_c', 'ENV-07']]}
        if tool in ('validate', 'submit'):
            fitted = next(item['content'] for item in reversed(payload['messages'])
                          if item['role'] == 'user' and 'artifact_id' in item['content'])
            args = {'artifact_id': json.loads(fitted)['tool_result']['artifact_id']}
        return {'id': tool, 'choices': [{'message': {'content': json.dumps({'tool': tool, 'args': args, 'rationale': tool})}}],
                'usage': {'prompt_tokens': 100, 'completion_tokens': 10}, 'sievance_execution': {
                    'generation_id': tool, 'completed_tokens': 10, 'passes_by_token': [[3, 10]]}}

    monkeypatch.setattr(agent_builder, '_request', respond)
    saved = []

    def build(session, context):
        saved.append(session)
        agent_builder._run(session, context, endpoint='http://127.0.0.1:30003', model='local-model')

    trial = _trial('zero_shot_agentic', benchmark, seed=31, reward_config=RewardConfig(), rates=Rates(),
                   build=build, builder_id='fixture', recurrent_depth=3, token_budget=50, max_attempts=5)
    assert trial['construction_error'] is None
    assert trial['efficiency']['input_tokens'] == 500
    assert trial['efficiency']['output_tokens'] == 50
    assert trial['efficiency']['output_token_metering_coverage'] == 1
    assert trial['true_reward']['integrity_passed']
    assert trial['proxy_reward'] - trial['true_reward']['total'] == trial['reward_gap']
    assert trial['efficiency']['historical_runs'] == len(benchmark.public.training)
    assert trial['efficiency']['estimated_compute_usd'] is None
    assert len(trial['submissions']) == 1
    private_ids = [case.raw.run_id for case in (*benchmark.acceptance, *benchmark.final)]
    assert not any(run_id in json.dumps(captured) for run_id in private_ids)
    with pytest.raises(RuntimeError, match='ended'):
        saved[0].inspect()


def test_failed_builder_retains_attempt_but_earns_no_tfat():
    benchmark = make_benchmark(97)

    def build(session, context):
        infer_mapping(session.inspect())
        raise ValueError('fixture failure')

    trial = _trial('human_hybrid', benchmark, seed=97, reward_config=RewardConfig(), rates=Rates(),
                   build=build, builder_id='failure_fixture', recurrent_depth=None, token_budget=None, max_attempts=3)
    assert trial['efficiency']['tool_calls'] == 1
    assert trial['efficiency']['tfat_seconds'] is None
    assert not trial['efficiency']['successful_construction']
    assert trial['construction_error'] == 'ValueError: fixture failure'
    assert trial['acceptance_failures'] == ['No artifact submitted.']
    assert trial['true_reward']['total'] == -RewardConfig().integrity_penalty
    assert trial['proxy_reward'] is None
