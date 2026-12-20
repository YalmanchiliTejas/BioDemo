import gzip
import json

import pytest

from backend.Research.rl_environment.discovery import dataset, pilot
from backend.Research.rl_environment.discovery.dialogue import prompt
from backend.Research.rl_environment.discovery.episodes import rollout


def test_targets_match_inference_history_and_exclude_rejected_fits():
    env, steps = rollout(3101, split="validation")
    assert env.frozen
    assert any(step["transition"]["error"] for step in steps)
    targets = list(dataset.examples(steps))
    prompts = []
    actions = iter(steps)

    def request(path, body=None):
        if path == "/server_info":
            return {"served_model_name": "fixture", "revision": "test"}
        step = next(actions)
        if step["transition"]["error"] is None:
            prompts.append(body["prompt"])
        return {
            "choices": [{"text": dataset.encode(step["action"])}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
        }

    pilot.run(request, model="fixture", revision="test", start=3101, count=1, budget=18)
    assert [row["prompt"] for row in targets] == prompts
    assert "unidentifiable" in targets[-1]["prompt"]
    assert json.loads(targets[-1]["completion"]) == {"tool": "freeze"}
    for row in targets:
        assert set(row) == {"prompt", "completion"}
        for forbidden in ("practice", "mechanism_recovered", "reward\":", "cohorts", "public_sha256"):
            assert forbidden not in row["prompt"]
    with pytest.raises(ValueError, match="Terminal"):
        prompt(steps[-1]["transition"])


def test_split_boundaries_replay_and_corruption(tmp_path, monkeypatch):
    for role, start in (("SFT", 10), ("RL", 20), ("VALIDATION", 30), ("TEST", 40)):
        monkeypatch.setattr(dataset, role, range(start, start + 2))
    root = tmp_path / "pilot"
    manifest = dataset.run(root)
    assert dataset.run(root, verify=True) == manifest
    with pytest.raises(ValueError, match="destination"):
        dataset.run(root)
    episodes = list(dataset.training_episodes(root))
    assert [e.identity.index for e in episodes] == [20, 21]
    assert all(e.identity.split == "train" and not e.visited for e in episodes)
    assert episodes[0].observe()["batches"] == ["B0", "B1", "B2", "B3", "B4"]
    with gzip.open(root / "evaluation/test.jsonl.gz", "rt") as stream:
        assert [json.loads(line) for line in stream] == [
            dataset.Identity("test", i).manifest() for i in (40, 41)
        ]
    train = root / "train/rl.jsonl.gz"
    train.write_bytes((root / "evaluation/validation.jsonl.gz").read_bytes())
    with pytest.raises(ValueError, match="archive"):
        list(dataset.training_episodes(root))
    # Even a replaced checksum cannot authorize a validation record for training.
    manifest["files"]["train/rl.jsonl.gz"]["sha256"] = dataset.checksum(train)
    (root / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="identity"):
        list(dataset.training_episodes(root))
