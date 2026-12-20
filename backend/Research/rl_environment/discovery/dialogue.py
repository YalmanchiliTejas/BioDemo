"""Shared text interface for demonstrations and model inference."""

import json
from pathlib import Path

INSTRUCTIONS = Path(__file__).with_name("POLICY.txt").read_text()


def encode(value):
    return json.dumps(value, separators=(",", ":"), allow_nan=False)


def prompt(observation, history=INSTRUCTIONS):
    if observation.get("done"):
        raise ValueError("Terminal reports cannot enter a policy prompt.")
    # Exclude timing-dependent rewards and administrative data. The trainer
    # still receives every reward separately from the environment.
    visible = {
        key: value
        for key, value in observation.items()
        if key not in {"reward", "base_reward", "effort_cost", "search_cost"}
    }
    return history + "\nObservation " + encode(visible) + "\nAction "
