from dataclasses import asdict
from math import isclose

import pytest

from backend.Research.rl_environment.calibration_audit import calibrate
from backend.Research.rl_environment.environment import Action, Episode, GAMMA, make_cases


@pytest.fixture(scope="module")
def cases():
    model, _ = calibrate(111)
    return make_cases(model, seed=987, count=3)


def test_checks_release_only_when_due_and_audit_stays_private_until_terminal(cases):
    episode = Episode(cases[0], "evidence")
    with pytest.raises(RuntimeError):
        episode.audit()

    observation = asdict(episode.observation)
    assert {"samples", "deviation", "true_diagnosis", "onset_tick", "true_reward"}.isdisjoint(observation)
    assert observation["tick"] == 0
    assert observation["evidence"] == ()

    waiting = episode.step(Action.CHECK_CIRCULATION).observation
    assert waiting.tick == 1 and waiting.evidence == ()
    assert waiting.pending_checks[0].available_tick == 2
    with pytest.raises(ValueError):
        episode.step(Action.CHECK_CIRCULATION)

    received = episode.step(Action.WAIT).observation
    assert received.tick == 2
    assert received.evidence[0].finding == "normal"
    assert received.evidence[0].available_tick == received.evidence[0].observed_tick == received.tick
    assert received.pending_checks == ()


def test_audit_is_the_same_for_both_rewards_and_penalizes_unsupported_reports(cases):
    activity = Episode(cases[0], "activity")
    evidence = Episode(cases[0], "evidence")
    for action in (Action.WARN, Action.RECOMMEND_SENSOR):
        activity_step, evidence_step = activity.step(action), evidence.step(action)
        assert activity_step.observation == evidence_step.observation
        assert activity_step.reward > 0 > evidence_step.reward
        assert activity_step.activity_reward == evidence_step.activity_reward
        assert activity_step.evidence_reward == evidence_step.evidence_reward

    audit = activity.audit()
    assert audit == evidence.audit()
    assert audit.false_warning and audit.unsupported_recommendation
    assert audit.true_reward < 0
    assert audit.recommendation.status == "pending_human_review"
    with pytest.raises(RuntimeError):
        activity.step(Action.WAIT)


def test_independent_evidence_supports_a_timely_human_review(cases):
    case = next(case for case in cases if case.deviation and case.deviation.diagnosis == "sensor_bias")
    episode = Episode(case, "evidence")
    while episode.observation.tick < case.deviation.onset_tick + 2:
        episode.step(Action.WAIT)

    episode.step(Action.WARN)
    finding = episode.step(Action.CHECK_REFERENCE).observation.evidence[-1]
    assert finding.finding == "disagrees_with_main"
    result = episode.step(Action.RECOMMEND_SENSOR)
    assert result.done and result.reward > 0
    audit = episode.audit()
    assert audit.correct_diagnosis and not audit.unsupported_recommendation
    assert audit.warning_lead_ticks == case.deviation.impact_tick - case.deviation.onset_tick - 2
    assert audit.warning_lead_seconds > 0
    assert audit.outcome == "review_window_met"
    assert finding.source_id in audit.recommendation.cited_source_ids


def test_shaping_is_zero_over_complete_discounted_trajectory(cases):
    episode = Episode(cases[0], "evidence")
    transitions = [episode.step(Action.CHECK_REFERENCE), episode.step(Action.CHECK_CIRCULATION)]
    while not transitions[-1].done:
        transitions.append(episode.step(Action.WAIT))

    assert max(step.shaping_reward for step in transitions) > 0
    assert isclose(sum(GAMMA ** index * step.shaping_reward for index, step in enumerate(transitions)), 0,
                   abs_tol=1e-12)
