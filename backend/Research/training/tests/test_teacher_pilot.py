import json
import pytest

from backend.Research.rl_environment.grpo import EquipmentSplit
from backend.Research.training.inputs import Dataset, TeacherEpisode
from backend.Research.training.teacher_pilot import export


def test_scripted_teachers_pass_or_stop_on_visible_evidence(tmp_path):
    root = tmp_path / "pilot"
    report = export(root)
    assert report["episodes"] == 3 and report["submissions"] == 2 and report["evidence_halts"] == 1
    meter, chamber, halt = report["results"]
    assert meter["workflow"][7]["indirect_trials"]["power"]["selected"] == "gp"
    for result in (meter, chamber):
        assert result["lobo"]["folds"] == result["training_runs"]
        assert result["workflow"][-1]["deployed"] is False
        assert result["workflow"][-1]["submission"]["preview_id"] == 2
    assert halt["training_min_w"] > halt["documented_min_w"] == 0
    inventory = EquipmentSplit.model_validate_json((root/"partitions.json").read_text())
    episodes = root/"private"/"teachers.jsonl"
    teachers = [TeacherEpisode.model_validate_json(line) for line in episodes.read_text().splitlines()]
    assert all((episodes.parent/t.clean_file).is_file() and not t.clean_file.is_absolute() for t in teachers)
    with pytest.raises(ValueError, match="300"):
        Dataset(episodes, "cold-start", inventory)
    rows = list(Dataset(root/"actions.jsonl", "sft", inventory).rows())
    assert [json.loads(r.completion) for r in rows] == [a for t in teachers for a in t.actions]
    assert all("rated_band" not in r.prompt and "sealed-event" not in r.prompt for r in rows)
    with pytest.raises(FileExistsError):
        export(root)
