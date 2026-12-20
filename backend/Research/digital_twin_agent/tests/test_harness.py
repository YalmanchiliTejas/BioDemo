import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from calibration.tests.synthetic import thermal_batch
from backend.Research.digital_twin_agent.harness import Bundle, Task, audit, build, prompt
from backend.Research.digital_twin_agent.inkling import DEFAULT_MODEL, propose

PLAN = dict(shelf_channel="shelf", fluid_channel="fluid", ambient_channel="room",
            equations=["conductance", "thermal_storage"])
TASK = dict(equipment_id="SYN-SHELF-1", equipment_revision="test-r1", run_kind="empty_chamber",
            decision="Assess historical replay error", use="shelf_temperature_replay",
            horizon="whole_batch", max_mean_batch_rmse_k=2,
            train=["B0", "B1", "B2"], selection=["B3", "B4"], reserved=["B5"], suspected_faults=["B6"])


def export(indices, nonlinear_fraction=0.25):
    rows, segments = [], []
    for index in indices:
        batch = thermal_batch(index, regime="nonlinear")
        linear = thermal_batch(index)
        shelf = [y + nonlinear_fraction * (x - y) for x, y in
                 zip(batch.shelf_temperature_k, linear.shelf_temperature_k, strict=True)]
        keys = dict(equipment_id=batch.equipment_id, batch_id=f"B{index}")
        segments.append(dict(**keys, method="historian_batch_id"))
        start = datetime(2025, 1, 1, tzinfo=UTC) + timedelta(days=index)
        for channel, values in (("shelf", shelf), ("fluid", batch.fluid_temperature_k),
                                ("room", batch.ambient_temperature_k)):
            for i, (seconds, value) in enumerate(zip(batch.elapsed_seconds, values, strict=True)):
                rows.append(dict(**keys, channel=channel, value=value, unit="K", variable="temperature",
                                 timestamp=(start + timedelta(seconds=seconds)).isoformat(),
                                 source=[dict(document_id="history", column=channel, line=100*index+i+1)]))
    return dict(schema="sievance.simulation_dataset.v1", ready=True, synthetic=True, site_id="test",
                evidence_scope="offline", sources=[dict(document_id="history", sha256="a"*64)],
                observations=rows, segments=segments, counts={"observations": len(rows)})


def test_inkling_public_proposal():
    text = prompt(export(range(5)), Task(**TASK))
    assert "fluid" in text and "B5" not in text and "history" not in text
    revision = "a"*40

    def server(path, body=None):
        if path == "/server_info":
            return {"model_path": DEFAULT_MODEL, "revision": revision}
        assert path == "/v1/completions" and body["prompt"] == text
        return {"choices": [{"text": json.dumps(PLAN)}], "usage": {"completion_tokens": 44}}

    assert propose(text, revision=revision, request=server) == PLAN
    with pytest.raises(ValueError, match="checkpoint"):
        propose(text, revision="b"*40, request=server)
    with pytest.raises(ValueError, match="reserved"):
        prompt(export(range(6)), Task(**TASK))


@pytest.mark.parametrize("changes", [{"reserved": ["B0"]}, {"train": ["B6"]}, {"decision": " "}])
def test_block_unsafe_task(changes):
    with pytest.raises(ValidationError):
        Task(**(TASK | changes))


@pytest.mark.parametrize("change", [{"unit": "C"}, {"quality": "bad"}, {"available_at": "2026-01-01T00:00:00Z"}])
def test_bad_evidence(change):
    payload = export(range(5))
    payload["observations"][0].update(change)
    with pytest.raises(ValueError):
        build(payload, Task(**TASK), PLAN, planner={})


def test_tools_reject_unsupported_proposals():
    for change in ({"equations": ["unknown"]}, {"shelf_channel": "room"}, {"stop": "ambiguous"}):
        with pytest.raises(ValueError):
            build(export(range(5)), Task(**TASK), PLAN | change, planner={})


def test_aliased_channels():
    payload = export(range(5))
    for reading in payload["observations"]:
        if reading["channel"] == "fluid":
            reading["source"][0]["column"] = "shelf"
    with pytest.raises(ValueError, match="share"):
        build(payload, Task(**TASK), PLAN, planner={})


@pytest.mark.parametrize("mismatch", [{"equipment_revision": "other"}, {"run_kind": "inert_load"}])
def test_conflicting_equipment_record(mismatch):
    payload = export(range(5))
    payload["segments"][0].update(mismatch)
    with pytest.raises(ValueError, match="conflicts"):
        build(payload, Task(**TASK), PLAN, planner={})


def test_preview_rejected():
    payload = export(range(5))
    payload["observations"] = payload["observations"][:8]
    with pytest.raises(ValueError, match="complete export"):
        prompt(payload, Task(**TASK))


def test_bound_fit_needs_more_evidence():
    with pytest.raises(ValueError, match="Weakly identified"):
        build(export(range(5), 1.0), Task(**TASK), PLAN, planner={})


def test_offline_build_and_independent_audit(tmp_path):
    for name, data in (("dev", export(range(5))), ("task", TASK), ("plan", PLAN), ("later", export([5]))):
        (tmp_path / name).write_text(json.dumps(data))

    def run(*args):
        subprocess.run([sys.executable, "-m", "backend.Research.digital_twin_agent", *args],
                       check=True)

    output = tmp_path / "frozen.json"
    run("build", "--export", tmp_path/"dev", "--task", tmp_path/"task", "--plan", tmp_path/"plan",
        "--output", output)
    frozen = Bundle.model_validate_json(output.read_text())
    assert frozen.candidate.artifact.model.selected == "hybrid"
    assert set(frozen.candidate.fit_report["comparison"]) == {"physics", "hybrid", "ml"}
    report = tmp_path / "report.json"
    run("audit", "--candidate", output, "--export", tmp_path/"later", "--output", report)
    result = json.loads(report.read_text())
    assert result["candidate_id"] == frozen.candidate_id
    assert result["status"] == "review_required"
    assert result["audit"]["validation_batches"] == 1
    assert audit(frozen, export([5]), previous=frozen)["shadow"]["change_k"] == 0
    modified = json.loads(output.read_text())
    modified["candidate"]["task"]["max_mean_batch_rmse_k"] = 999
    with pytest.raises(ValidationError):
        Bundle.model_validate(modified)
    early = export([5])
    for row in early["observations"]:
        row["timestamp"] = row["timestamp"].replace("2025", "2024")
    with pytest.raises(ValueError, match="after development"):
        audit(frozen, early)
    changed = export([5])
    for row in changed["observations"]:
        if row["channel"] == "shelf" and row["source"][0]["line"] > 501:
            row["value"] += 5
    assert audit(frozen, changed)["status"] == "blocked"
