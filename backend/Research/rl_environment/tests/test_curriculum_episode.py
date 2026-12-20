from copy import deepcopy

import pytest

from backend.Research.rl_environment.twin.curriculum_episode import ConstructionEpisode, reference
from backend.Research.rl_environment.twin.curriculum_grading import SUBMISSION_FORMAT, grade
from backend.Research.rl_environment.twin.curriculum_plant import make_cases, make_task


def test_episode_limits_attempts_and_exposes_only_public_feedback():
    episode = ConstructionEpisode(make_task(4, 31), max_steps=5, max_fits=1)
    assert episode.step({'tool': 'read', 'run_id': 'L4-final-case-0'}).observation['error']
    fit = episode.step({'tool': 'fit', 'family': 'physics'})
    artifact_id = fit.observation['result']['artifact_id']
    assert 'fit' not in fit.observation['legal_tools']
    rejected = episode.step({'tool': 'submit', 'artifact_id': artifact_id})
    assert not rejected.terminated
    assert rejected.observation['error']
    validated = episode.step({'tool': 'validate', 'artifact_id': artifact_id})
    assert set(validated.observation['training_feedback']['components']) == {'prediction', 'time', 'data'}
    submitted = episode.step({'tool': 'submit', 'artifact_id': artifact_id})
    assert submitted.terminated and not submitted.truncated
    assert submitted.observation['legal_tools'] == ()
    assert episode.finish()['metrics']['fitting_runs_accessed'] == 2
    assert episode.finish()['metrics']['human_interventions'] is None
    with pytest.raises(RuntimeError, match='Reset'):
        episode.step({'tool': 'inspect'})
    assert episode.reset()['candidate_ids'] == ()


def test_truncation_removes_public_reward_potential_and_does_not_create_a_submission():
    episode = ConstructionEpisode(make_task(2, 31), max_steps=3, max_fits=1)
    fitted = episode.step({'tool': 'fit', 'family': 'persistence'})
    artifact = fitted.observation['result']['artifact_id']
    measured = episode.step({'tool': 'validate', 'artifact_id': artifact})
    cutoff = episode.step({'tool': 'inspect'})
    assert cutoff.truncated and not cutoff.terminated
    assert sum(item.reward for item in (fitted, measured, cutoff)) == pytest.approx(-2.015)
    assert episode.finish()['artifact'] is None


def test_frozen_level_three_trial_has_matched_ablations_and_independent_private_roles():
    episode = ConstructionEpisode(make_task(3, 31), automated=True)
    reference(episode, 'hybrid')
    trial = {'level': 3, 'seed': 31, 'arm': 'hybrid', 'construction_error': None, **episode.finish()}
    batch = {'format': SUBMISSION_FORMAT, 'trials': [trial]}
    scored = grade(batch, smoke=True)['trials'][0]
    acceptance, final = scored['cohorts']['acceptance'], scored['cohorts']['final']
    assert acceptance['fidelity']['integrity_passed'] and final['fidelity']['integrity_passed']
    assert {case['case_id'] for case in acceptance['case_manifest']}.isdisjoint(
        case['case_id'] for case in final['case_manifest'])
    known = {run.equipment_id for run in episode.task.training}
    assert all(case['device']['equipment_id'] in known for case in final['case_manifest'])
    assert final['fidelity']['forecast']['input_protocol'] == 'planned'
    assert final['without_announced_commands']['forecast']['input_protocol'] == 'observed'
    assert {'mask_physics', 'mask_residual', 'refit_without_physics', 'refit_without_residual'} <= final['ablations'].keys()
    assert all(f'mask_relationship:{item}' in final['ablations'] for item in trial['artifact']['payload']['residuals'])
    assert 'thermal_power_consistency' in final['fidelity']['constraints']
    modified = deepcopy(batch)
    modified['trials'][0]['public_errors']['power_w'] = 0
    rejected = grade(modified, development=True)['trials'][0]
    assert 'public errors' in rejected['submission_integrity_error']
    assert not rejected['cohorts']
    assert not rejected['accepted']


def test_level_five_varies_fault_cause_within_each_subsystem():
    cases = make_cases(5, 31, role='final')
    for domain in ('hydraulic', 'thermal', 'electrical'):
        events = [event for case in cases for event in case.events if event.subsystem == domain]
        assert len({event.category for event in events}) >= 2
        assert len({request for event in events for request in event.useful_requests}) >= 2


def test_agent_adapter_meters_tokens_and_uses_public_transitions(monkeypatch):
    from backend.Research.rl_environment.twin import curriculum_agent
    from backend.Research.rl_environment.twin.efficiency import Usage
    import json

    episode = ConstructionEpisode(make_task(2, 31))
    settings = curriculum_agent.AgentConfig('http://127.0.0.1:30003', 'fixture', 40, 3)
    tools = iter(('fit', 'validate', 'submit'))

    def respond(url, payload=None):
        if url.endswith('/server_info'):
            return {'inkling2_loop_num_passes': 3, 'served_model_name': 'fixture'}
        assert 'final-case' not in json.dumps(payload)
        tool = next(tools)
        fields = {'family': 'physics'} if tool == 'fit' else {'artifact_id': next(iter(episode.candidates))}
        return {'id': tool, 'usage': {'prompt_tokens': 5, 'completion_tokens': 4},
                'sievance_execution': {'generation_id': tool, 'completed_tokens': 4, 'passes_by_token': [[3, 4]]},
                'choices': [{'message': {'content': json.dumps({'tool': tool, **fields})}}]}

    monkeypatch.setattr(curriculum_agent, '_request', respond)
    usage = Usage()
    curriculum_agent.run(episode, settings, seed=31, usage=usage)
    assert episode.finish()['artifact'] is not None
    assert usage.output_tokens == 12 and usage.input_tokens == 15
    assert usage.inference_calls == usage.metered_output_calls == 3


def test_level_five_decision_rubrics_accept_a_label_oracle_and_reject_bad_evidence():
    from backend.Research.rl_environment.twin.curriculum_decisions import (
        Detection, EventForecast, InformationRequest, Investigation,
        evaluate_detection, evaluate_event_prediction, evaluate_investigation, forecast_times,
    )

    case = next(row for row in make_cases(5, 31, role='final') if row.events)
    event, = case.events
    domain = (event.subsystem,)
    detected = tuple(Detection(t, event.subsystem, 'alert' if event.onset_s <= t <= event.end_s else 'clear')
                     for t in case.raw.time_s)
    predictions = tuple(EventForecast(t, event.subsystem, float(t < event.onset_s <= t + 60))
                        for t in forecast_times(case, 60))
    reports = (Investigation(event.impact_s, event.subsystem, (event.category,), event.relevant_evidence_ids,
                             (InformationRequest(event.onset_s + 5, event.useful_requests[0]),), event.category),)
    assert evaluate_detection(case, detected, domain)['event_recall'] == 1
    scored = evaluate_event_prediction(case, predictions, domain)
    assert scored['brier_on_answered'] == 0 and scored['event_recall'] == 1
    assert evaluate_investigation(case, reports)['mean_reciprocal_rank'] == 1
    bad = (Investigation(event.onset_s, event.subsystem, (event.category,), event.relevant_evidence_ids, (),
                         event.category),)
    assert evaluate_investigation(case, bad)['unsupported_conclusions'] == 1
