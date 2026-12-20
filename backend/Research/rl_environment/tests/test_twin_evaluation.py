from dataclasses import replace

import pytest

from backend.Research.rl_environment.twin import evaluation
from backend.Research.rl_environment.twin.construction import ConstructionSession, TwinArtifact, baseline, predict
from backend.Research.rl_environment.twin.data import CHANNEL_ALIASES, make_benchmark
from backend.Research.rl_environment.twin.evaluation import EfficiencyInputs, RewardConfig, evaluate, score


@pytest.fixture(scope='module')
def trial():
    dataset = make_benchmark(31)
    session = ConstructionSession(dataset.public)
    baseline(session, 'persistence')
    return session.artifact, dataset.final


def test_evaluator_passes_causal_history_and_only_declared_intervention_inputs(monkeypatch, trial):
    artifact, scenarios = trial
    cases = {case.raw.run_id: case for case in scenarios}
    observed_modes = set()

    def observe(artifact, *, history, spec, future_inputs):
        case = cases[history.run_id]
        assert history == case.raw.prefix(len(history.time_s))
        assert all(time > history.time_s[-1] for time, _, _ in future_inputs)
        if case.kind == 'counterfactual':
            assert len(history.time_s) == case.intervention_index + 1
            assert tuple((heater, ambient) for _, heater, ambient in future_inputs) == case.planned_inputs[
                case.intervention_index:-1
            ]
            observed_modes.add('counterfactual')
        elif case.kind == 'unseen_regime' and len(future_inputs) > 5:
            assert len(history.time_s) == 3
            assert tuple((heater, ambient) for _, heater, ambient in future_inputs) == case.planned_inputs[2:-1]
            observed_modes.add('scheduled_replay')
        elif case.kind == 'unseen_regime':
            assert len({heater for _, heater, _ in future_inputs}) == 1
            assert len({ambient for _, _, ambient in future_inputs}) == 1
            heater = next(i for i, channel in enumerate(history.channels) if channel.name == CHANNEL_ALIASES['heater'])
            observed_heater = next(row[heater] for row in reversed(history.values) if row[heater] is not None)
            assert future_inputs[0][1] == observed_heater
            observed_modes.add('historical')
        return predict(artifact, history=history, spec=spec, future_inputs=future_inputs)

    monkeypatch.setattr(evaluation, 'predict', observe)
    result = evaluate(artifact, scenarios)
    assert observed_modes == {'historical', 'scheduled_replay', 'counterfactual'}
    assert not result.integrity_errors
    for horizon, expected in result.fidelity['expected_points_by_horizon'].items():
        assert result.fidelity['by_horizon_steps'][horizon]['points'] == expected
    assert result.decision['counterfactual']['intervention_effect_rmse_c']['core_c'] > 0
    assert result.decision['insufficient_evidence_abstentions'] > 0


def test_missing_predictions_fail_integrity(monkeypatch, trial):
    artifact, scenarios = trial

    def missing(*args, **kwargs):
        return predict(*args, **kwargs)[:-1]

    monkeypatch.setattr(evaluation, 'predict', missing)
    result = evaluate(artifact, scenarios)
    config = RewardConfig(integrity_penalty=3.0)
    reward = score(result, EfficiencyInputs(0, 0, 0), config)
    assert not reward.integrity_passed
    assert not reward.quality_passed
    assert reward.total == -3.0


def test_frozen_artifact_with_evaluation_data_in_its_lineage_fails_integrity(trial):
    artifact, scenarios = trial
    holdout_id = scenarios[0].raw.run_id
    leaked = TwinArtifact.freeze(artifact.payload.model_copy(update={'training_runs': ((holdout_id, '0' * 64),)}))
    result = evaluate(leaked, scenarios)
    reward = score(result, EfficiencyInputs(1, None, 1))
    assert not reward.integrity_passed
    assert any('lineage' in failure for failure in reward.failures)


def test_wide_intervals_and_low_effort_cannot_pass_quality(monkeypatch, trial):
    artifact, scenarios = trial

    def wide(*args, **kwargs):
        return tuple(replace(row, lower=tuple(value - 100 for value in row.mean),
                             upper=tuple(value + 100 for value in row.mean)) for row in predict(*args, **kwargs))

    monkeypatch.setattr(evaluation, 'predict', wide)
    result = evaluate(artifact, scenarios)
    fast = score(result, EfficiencyInputs(0, 0, 0))
    slow = score(result, EfficiencyInputs(600, 100, 100))
    assert result.interval_coverage == 1.0
    assert result.mean_interval_width_c == 200.0
    assert fast.integrity_passed
    assert not fast.quality_passed
    assert fast.efficiency > slow.efficiency
    assert fast.total == slow.total == fast.fidelity - 1
