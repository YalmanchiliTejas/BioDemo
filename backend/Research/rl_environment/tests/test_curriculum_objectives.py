from backend.Research.rl_environment.twin.curriculum_episode import ConstructionEpisode, reference
from backend.Research.rl_environment.twin.curriculum_grading import SUBMISSION_FORMAT, grade
from backend.Research.rl_environment.twin.curriculum_plant import make_task


def construct(level, family, *, seed=31, decisions=None, residuals=None):
    episode = ConstructionEpisode(make_task(level, seed), automated=True)
    fit = episode.step({'tool': 'fit', 'family': family, 'residuals': residuals})
    artifact_id = fit.observation['result']['artifact_id']
    episode.step({'tool': 'validate', 'artifact_id': artifact_id})
    final = episode.step({'tool': 'submit', 'artifact_id': artifact_id, 'decisions': decisions})
    assert final.terminated
    return dict(level=level, arm=family, seed=seed, construction_error=None, **episode.finish())


def test_pure_physics_remains_a_control_and_cannot_win_a_hybrid_level():
    for level in (3, 4, 5):
        row = construct(level, 'physics', seed=53)
        assert sum(action['reward'] for action in row['actions']) < 0
        result = grade(dict(format=SUBMISSION_FORMAT, trials=[row]), smoke=True)['trials'][0]
        assert not result['accepted']
        for cohort in result['cohorts'].values():
            assert any('hybrid' in reason for reason in cohort['level_requirement_failures'])
            assert cohort['reward']['gated_reward'] == row['training_assessment']['gated_reward'] == -1.5


def test_blanket_corrections_fail_even_if_one_improves():
    row = construct(3, 'hybrid')
    result = grade(dict(format=SUBMISSION_FORMAT, trials=[row]), smoke=True)['trials'][0]
    acceptance = result['cohorts']['acceptance']
    assert not result['accepted']
    assert any('temperature_c' in reason for reason in acceptance['level_requirement_failures'])
    assert acceptance['ablations']['refit_without_relationship:inlet_lpm']['nrmse_without_minus_full']['inlet_lpm'] > .005


def test_training_return_distinguishes_decisions_with_identical_model():
    rows = [construct(5, 'hybrid', decisions={'alert_threshold': value}, residuals=('inlet_lpm',))
            for value in (.01, 2.99)]
    assert rows[0]['artifact'] == rows[1]['artifact']
    scores = [row['training_assessment']['decision_utility'] for row in rows]
    assert all(value is not None for value in scores) and scores[0] != scores[1]
    returns = [sum(action['reward'] for action in row['actions']) for row in rows]
    assert (returns[0] - returns[1]) * (scores[0] - scores[1]) > 0
