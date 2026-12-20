"""Check a public Level 3 learning loop with a three-arm bandit and no model server."""

import json

from ..twin.curriculum_episode import ConstructionEpisode
from ..twin.curriculum_plant import make_task


STRATEGIES = (
    {'family': 'physics'},
    {'family': 'hybrid', 'residuals': ['inlet_lpm', 'outlet_lpm']},
    {'family': 'hybrid', 'residuals': ['inlet_lpm', 'outlet_lpm', 'temperature_c', 'power_w']},
)


def rollout(seed, strategy):
    episode = ConstructionEpisode(make_task(3, seed), automated=True)
    fit = episode.step({'tool': 'fit', **strategy})
    if fit.observation['error']:
        raise RuntimeError(fit.observation['error'])
    key = fit.observation['result']['artifact_id']
    validation = episode.step({'tool': 'validate', 'artifact_id': key})
    final = episode.step({'tool': 'submit', 'artifact_id': key})
    if validation.observation['error'] or not final.terminated:
        raise RuntimeError(validation.observation['error'] or final.observation['error'])
    return fit.reward + validation.reward + final.reward, final.observation['training_assessment']['accepted']


def main():
    estimates = [0.] * len(STRATEGIES)
    counts = [0] * len(STRATEGIES)
    for i, seed in enumerate(range(1001, 1013)):
        # Explore each arm three times, then select the largest running mean.
        choice = i % len(STRATEGIES) if i < 3 * len(STRATEGIES) else max(range(len(estimates)), key=estimates.__getitem__)
        reward, accepted = rollout(seed, STRATEGIES[choice])
        counts[choice] += 1
        estimates[choice] += (reward - estimates[choice]) / counts[choice]
        print(json.dumps({'seed': seed, 'strategy': STRATEGIES[choice], 'value': reward,
                          'estimates': estimates, 'accepted': accepted}), flush=True)


if __name__ == '__main__':
    main()
