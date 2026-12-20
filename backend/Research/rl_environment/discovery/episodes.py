"""Run a public policy and capture actual transitions, including truncation and effort charges."""

from copy import deepcopy

from .bench import Episode
from .reference import reference


def rollout(seed, *, policy=reference, **limits):
    env = Episode(seed, **limits)
    observation = env.observe()
    transitions = []

    def send(**action):
        nonlocal observation
        if env.done:
            raise StopIteration
        out = env.step(action)
        transitions.append(
            {
                "group": seed,
                "observation": observation,
                "action": deepcopy(action),
                "transition": deepcopy(out),
            }
        )
        observation = deepcopy(out)
        return out

    try:
        policy(deepcopy(observation), send)
    except StopIteration:
        if not env.done:
            raise
    if not env.done:
        send(tool="stop")
    transitions[-1]["construction_metrics"] = env.metrics
    return env, transitions
