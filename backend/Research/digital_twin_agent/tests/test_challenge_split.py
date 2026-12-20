"""Keep preregistered fault events outside normal development and sealed evaluation."""
import json

import pytest

from backend.Research.digital_twin_agent.data_preprocessing import development, evaluator
from backend.Research.digital_twin_agent.data_preprocessing.pipeline import CLEAN, FINAL, REVIEW
from .test_data_preprocessing import SPEC, prepare, snapshot


def events():
    data = snapshot()
    for index in (2, 3):
        data["qms"][index].update(status="confirmed_fault", fault_id="compressor")
    data["qms"][18].update(status="confirmed_fault", fault_id="valve")
    return data


def assign(*ids):
    return SPEC | {"development_fault_ids": ids}


def batches(export):
    return {item["batch_id"] for item in export["observations"]}


def test_default_preserves_pre_challenge_receipt(tmp_path):
    data = events()
    manifest = prepare(tmp_path, data)
    assert manifest == "6d4a24e15177ddaeb8166039aa7f7c5ff76ce13c113fb786310c25cb40c79013"
    assert prepare(tmp_path, data, assign()) == manifest
    clean, _ = development(manifest, clean_file=tmp_path/"result"/CLEAN)
    assert "fault_challenge" not in clean
    _, faults = evaluator(manifest, final_file=tmp_path/"result"/FINAL)
    assert batches(faults) == {"B2", "B3", "B18"}


def test_separate_whole_events_and_lock_challenge_readings(tmp_path):
    data = events()
    data["qms"][2]["note"] = "confidential compressor adjudication"
    data["historian"]["observations"][24]["fault_id"] = "compressor"
    manifest = prepare(tmp_path, data, assign("compressor"))
    root = tmp_path/"result"
    clean, split = development(manifest, clean_file=root/CLEAN)
    challenge = clean["fault_challenge"]
    assert challenge["ready"]
    assert batches(challenge) == {"challenge-1", "challenge-2"}
    assert batches(clean) == set(split["train"] + split["selection"])
    assert batches(clean).isdisjoint({"B2", "B3", "B18"} | batches(challenge))
    assert challenge["counts"]["observations"] == len(challenge["observations"]) == 24
    assert [row["batch_id"] for row in challenge["segments"]] == ["challenge-1", "challenge-2"]
    assert all(s not in (root/CLEAN).read_text() for s in ("compressor", "valve", "adjudication", "record-2"))
    assert json.loads((root/REVIEW).read_text())["challenge_lineage"]["challenge-1"]["batch_id"] == "B2"
    _, faults = evaluator(manifest, final_file=root/FINAL)
    assert batches(faults) == {"B18"}
    assert "compressor" not in (root/FINAL).read_text()
    with pytest.raises(ValueError, match="locked"):
        prepare(tmp_path, data)
    payload = json.loads((root/CLEAN).read_text())
    payload["fault_challenge"]["observations"][0]["value"] += 1
    edited = tmp_path/"edited"
    edited.write_text(json.dumps(payload))
    with pytest.raises(ValueError, match="manifest"):
        development(manifest, clean_file=edited)


@pytest.mark.parametrize("ids", [("compressor", "compressor"), ("",), (" compressor",), ("missing",),
                                 ("valve",), ("compressor", "valve")])
def test_reject_duplicate_missing_and_late_challenges(tmp_path, ids):
    with pytest.raises(ValueError, match="fault"):
        prepare(tmp_path, events(), assign(*ids))
    assert not (tmp_path/"result").exists()


def test_require_separate_sealed_event(tmp_path):
    data = events()
    data["qms"][18].update(status="released", fault_id=None)
    with pytest.raises(ValueError, match="independent"):
        prepare(tmp_path, data, assign("compressor"))


@pytest.mark.parametrize("case", ["unconfirmed", "bad_sensor", "duplicate_disposition", "overlap", "ambiguous_id"])
def test_reject_incomplete_or_unverified_event_group(tmp_path, case):
    data = events()
    if case == "unconfirmed":
        data["qms"][3]["status"] = "released"
    elif case == "bad_sensor":
        data["historian"]["observations"][36]["quality"] = "bad"
    elif case == "duplicate_disposition":
        data["qms"].append(data["qms"][3].copy())
    elif case == "overlap":
        data["mes"][3]["start"] = data["mes"][2]["start"]
    elif case == "ambiguous_id":
        data["qms"][3]["fault_id"] = "compressor "
    with pytest.raises(ValueError, match="reliable"):
        prepare(tmp_path, data, assign("compressor"))


def test_alias_cannot_overwrite_training_batch(tmp_path):
    data = events()
    for name in ("mes", "lims", "qms", "cmms"):
        data[name][0]["batch_id"] = "challenge-1"
    with pytest.raises(ValueError, match="aliases"):
        prepare(tmp_path, data, assign("compressor"))
