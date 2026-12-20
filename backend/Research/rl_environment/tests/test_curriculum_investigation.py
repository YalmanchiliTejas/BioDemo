"""Verify the evidence timing, report provenance, and frozen policy entry points."""

import json
from dataclasses import replace

import pytest

from backend.Research.rl_environment.twin import curriculum_model as model
from backend.Research.rl_environment.twin.curriculum_investigation import InvestigationEpisode, replay
from backend.Research.rl_environment.twin.curriculum_plant import make_cases, make_task
from backend.Research.rl_environment.twin.curriculum_decisions import Detection
from backend.Research.rl_environment.twin.curriculum_policy import DecisionPolicy, _investigate, evaluate_reference
from backend.Research.rl_environment.twin.curriculum_types import Case, Device, Evidence, Event
from backend.Research.rl_environment.twin.data import Channel, RawRun


@pytest.fixture
def case():
    raw = RawRun('run', 'device', 0, (0., 4., 12., 20.), (Channel('outlet_lpm', 'L/min', 'Outlet flow.'),),
                 ((3.,), (2.,), (1.,), (0.,)))
    event = Event('event', 'outlet_restriction', 'hydraulic', 3., 18., 14., ('instrument', 'pressure'),
                  ('inspect_outlet_pressure',))
    evidence = (Evidence('instrument', 4., 'Outlet flow fell.'),
                Evidence('pressure', 7., 'Discharge pressure rose.', 'inspect_outlet_pressure'))
    return Case('case', raw, Device('device', ()), (), (), (), 'anomaly', events=(event,), evidence=evidence)


def test_public_investigation_releases_evidence_in_time_and_scores_only_at_end(case):
    episode = InvestigationEpisode(case, subsystem='hydraulic')
    assert episode.observation()['evidence'] == ()
    assert episode.observation()['measurements'] == {'outlet_lpm': 3.}
    assert 'case_id' not in episode.observation()
    transitions = [episode.step({'tool': 'wait'}),
                   episode.step({'tool': 'request', 'name': 'inspect_outlet_pressure'}),
                   episode.step({'tool': 'wait', 'seconds': 4.})]
    waiting = transitions[-1].observation
    assert waiting['time_s'] == 8.
    assert waiting['measurement_time_s'] == 4.
    assert waiting['measurements'] == {'outlet_lpm': 2.}
    assert [item['source_id'] for item in waiting['evidence']] == ['instrument']
    transitions.append(episode.step({'tool': 'wait', 'seconds': 1.}))
    released = transitions[-1].observation
    assert released['time_s'] == 9.
    assert [item['source_id'] for item in released['evidence']] == ['instrument', 'pressure']
    transitions.append(episode.step({'tool': 'rank', 'ranked_hypotheses': ['outlet_restriction'],
                                     'cited_sources': ['instrument', 'pressure']}))
    assert all(step.observation['training_feedback'] is None and step.reward < 0 for step in transitions)
    final = episode.step({'tool': 'conclude', 'conclusion': 'outlet_restriction'})
    score = final.observation['training_feedback']
    assert final.terminated and not final.truncated and final.reward > 0
    assert score['mean_reciprocal_rank'] == 1.0 and score['unsupported_conclusions'] == 0
    assert score['reports'][-1]['evidence_recall'] == 1.0
    assert episode.trace[3]['visible_source_ids'] == ('instrument',)
    with pytest.raises(RuntimeError):
        episode.step({'tool': 'wait'})
    assert episode.reset()['evidence'] == ()


def test_ready_time_and_request_delay_both_apply_and_early_citations_remain_invalid(case):
    episode = InvestigationEpisode(case, subsystem='hydraulic')
    episode.step({'tool': 'request', 'name': 'inspect_outlet_pressure'})
    assert [item['source_id'] for item in episode.step({'tool': 'wait', 'seconds': 6.}).observation['evidence']] == [
        'instrument']
    episode.step({'tool': 'rank', 'ranked_hypotheses': ['outlet_restriction'], 'cited_sources': ['pressure']})
    assert [item['source_id'] for item in episode.step({'tool': 'wait', 'seconds': 1.}).observation['evidence']] == [
        'instrument', 'pressure']
    final = episode.step({'tool': 'conclude', 'conclusion': 'outlet_restriction'})
    reports = final.observation['training_feedback']['reports']
    assert any(item['invalid_source_ids'] == ['pressure'] for item in reports)
    assert final.reward < 0


def test_frozen_json_rules_rank_and_conclude_only_when_diagnostic_releases(case):
    rules = [
        {'action': {'tool': 'request', 'name': 'inspect_outlet_pressure'}},
        {'evidence_request': 'inspect_outlet_pressure', 'evidence_contains': 'pressure rose',
         'action': {'tool': 'rank', 'ranked_hypotheses': ['outlet_restriction']}, 'cite_released': 'all'},
        {'evidence_request': 'inspect_outlet_pressure', 'evidence_contains': 'pressure rose',
         'action': {'tool': 'conclude', 'conclusion': 'outlet_restriction'}},
        {'after_s': 16, 'action': {'tool': 'abstain'}},
    ]
    policy = DecisionPolicy.model_validate_json(json.dumps({'investigation_rules': rules}))
    assert DecisionPolicy.model_validate_json(policy.model_dump_json()) == policy
    for with_response in (True, False):
        view = case if with_response else replace(case, evidence=case.evidence[:1])
        episode = InvestigationEpisode(view, subsystem='hydraulic', feedback=False)
        replay(episode, policy.investigation_rules, wait_s=policy.diagnostic_wait_s, conclude=True)
        assert episode.closed and episode.observation()['training_feedback'] is None
        assert all(action['reward'] == 0 for action in episode.trace)
        assert episode.trace[0]['action']['tool'] == 'request'
        if with_response:
            assert episode.report.conclusion == 'outlet_restriction'
            assert episode.report.cited_sources == ('instrument', 'pressure')
            assert episode.report.time_s == 12.0
        else:
            assert episode.trace[-1]['action']['tool'] == 'abstain'
            assert not episode.report.ranked_hypotheses


def test_level_five_scoring_replays_submitted_actions_on_held_out_cases():
    task = make_task(5, 31)
    artifact = model.ConstructionSession(task).fit('physics')
    cases = make_cases(5, 31, role='development')
    no_reports = evaluate_reference(artifact, task.schema, cases, policy=DecisionPolicy(investigation_rules=()))
    baseline = evaluate_reference(artifact, task.schema, cases)
    assert no_reports['summary']['investigation']['investigation_coverage'] == 0.0
    assert baseline['summary']['investigation']['investigation_coverage'] > 0.0
    assert baseline['summary']['detection'] == no_reports['summary']['detection']
    assert baseline['summary']['future_prediction'] == no_reports['summary']['future_prediction']
    traces = [episode for row in baseline['cases'] for episode in row['investigation']['episodes']]
    assert any(action['action']['tool'] == 'request' for episode in traces for action in episode['actions'])
    assert any(action['action']['tool'] == 'rank' for episode in traces for action in episode['actions'])


def test_construction_agent_can_practice_investigation_and_submit_frozen_rules():
    from backend.Research.rl_environment.twin.curriculum_episode import ConstructionEpisode

    episode = ConstructionEpisode(make_task(5, 31), training_feedback=False)
    practice = episode.step({'tool': 'practice', 'subsystem': 'thermal', 'case_index': 0})
    assert practice.observation['legal_tools'] == ('investigate',)
    assert practice.observation['result']['training_feedback'] is None
    assert 'events' not in practice.observation['result']
    for action in ({'tool': 'request', 'name': 'compare_heater_current'},
                   {'tool': 'wait', 'seconds': 30}, {'tool': 'abstain'}):
        transition = episode.step({'tool': 'investigate', 'action': action})
        assert not transition.observation['error']
    assert transition.observation['result']['terminated']
    assert 'fit' in transition.observation['legal_tools']
    key = episode.step({'tool': 'fit', 'family': 'hybrid', 'residuals': ['inlet_lpm']}).observation['result']['artifact_id']
    episode.step({'tool': 'validate', 'artifact_id': key})
    policy = {'investigation_rules': [{'action': {'tool': 'abstain'}}]}
    assert episode.step({'tool': 'submit', 'decisions': policy, 'artifact_id': key}).terminated
    frozen = episode.finish()
    assert frozen['metrics']['investigation_cases_accessed'] == 1
    assert frozen['decision_policy']['investigation_rules'][0]['action']['tool'] == 'abstain'


def test_an_early_conclusion_cannot_suppress_a_later_alert(case):
    detections = tuple(Detection(time, 'hydraulic', 'alert' if time in (0., 12.) else 'clear')
                       for time in case.raw.time_s)
    signals = tuple({'outlet_lpm': -1.} for _ in detections)
    policy = DecisionPolicy(investigation_rules=[
        {'action': {'tool': 'rank', 'ranked_hypotheses': ['outlet_restriction']}},
        {'action': {'tool': 'conclude', 'conclusion': 'outlet_restriction'}}])
    reports, traces = _investigate(case, ('hydraulic',), signals, detections, policy)
    assert [trace['opened_s'] for trace in traces] == [0., 12.]
    assert [report.time_s for report in reports if report.conclusion] == [0., 12.]


def test_every_level_five_prediction_obeys_the_history_limit(monkeypatch):
    from backend.Research.rl_environment.twin.curriculum_scoring import score_cohort

    task = make_task(5, 31)
    cases = make_cases(5, 31, role='development')
    artifact = model.fit(task, 'physics')
    original = model.predict
    seen = set()
    branch_ids = {case.case_id for case in cases if case.kind == 'counterfactual'}

    def capture(artifact, history, device, future):
        observed = sum(any(value is not None for value in row) for row in history.values)
        assert observed <= 8
        seen.add('intervention' if history.run_id in branch_ids else 'detection' if len(future) == 1 else 'ordinary')
        return original(artifact, history, device, future)

    monkeypatch.setattr(model, 'predict', capture)
    result = score_cohort(task, artifact, DecisionPolicy(), cases, {}, model.validation_errors(artifact, task)[1])
    assert result['fidelity']['integrity_passed']
    assert seen == {'intervention', 'detection', 'ordinary'}
