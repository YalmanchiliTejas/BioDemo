from types import SimpleNamespace
import json

import pytest

from backend.Research.training.cold_release import INVENTORY, build_one
from backend.Research.training.curriculum import cold_start
from backend.Research.training.inputs import TeacherEpisode, sha


def test_actual_model_build_and_cache_binding(tmp_path):
    result = build_one((tmp_path, "press_density", 0, "calibrate"))
    assert result["result"] == "submit"
    row = TeacherEpisode.model_validate_json((tmp_path/result["name"]/"episode.json").read_text())
    assert row.rubric.partitions == INVENTORY
    assert {"calculate","identify_gaps","submit"} <= {a["tool"] for a in row.actions}
    row = row.model_copy(update={"clean_file":tmp_path/row.clean_file})
    data = SimpleNamespace(rows=lambda: iter([row]), count=1, receipt=lambda: {"sha256":"release"})
    args = SimpleNamespace(max_steps=24,output=tmp_path)
    examples = cold_start(data,args)
    actions = tmp_path/"actions.jsonl"
    examples.path.rename(actions)
    receipt = dict(source=data.receipt(),actions=examples.count,examples_sha256=sha(actions),reviewed_halts=0)
    (tmp_path/"verified.json").write_text(json.dumps(receipt))
    args.cold_cache = tmp_path
    assert cold_start(data,args).count == len(row.actions)
    actions.write_text(actions.read_text()+"\n")
    with pytest.raises(ValueError,match="mismatch"):
        cold_start(data,args)
