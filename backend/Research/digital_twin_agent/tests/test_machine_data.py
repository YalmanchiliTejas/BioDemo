"""Verify machine data against the actual immutable preprocessing format."""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sievance_calibration.data import digest, require_disjoint

from backend.Research.digital_twin_agent.data_preprocessing import development
from backend.Research.digital_twin_agent.data_preprocessing.pipeline import CLEAN
from backend.Research.digital_twin_agent.machine import Equipment
from backend.Research.digital_twin_agent.machine_data import collect, profile_signals

from .test_data_preprocessing import SPEC, prepare, snapshot


@pytest.fixture
def prepared(tmp_path):
    manifest = prepare(tmp_path, snapshot(6))
    export, split = development(manifest, clean_file=tmp_path / "result" / CLEAN)
    channels = {tag: dict(description=tag, unit=info["unit"]) for tag, info in SPEC["channels"].items()}
    channels["shaft"]["bounds"] = (0, 1000)
    equipment = Equipment(process="pump bench", documents={"bench": "Test fixture"},
                          channels=channels, modes=("steady",), max_gap_seconds=1.5)
    return export, SimpleNamespace(equipment=equipment, run_kind=None, **split)


def test_training_only_coverage_and_variation(prepared):
    export, task = prepared
    rows = export["observations"]
    rows[:] = [r for r in rows if not (r["channel"] == "rise" and r["source"][0]["line"] == 3)]
    rows[0]["available_at"] = "2025-01-01T00:00:01Z"
    stats = profile_signals(export, task)
    assert stats["rise"]["missing"] == 1
    assert stats["rise"]["varying_runs"] == 0
    assert stats["rise"]["max_gap_seconds"] == 2
    assert stats["flow"]["median_interval_seconds"] == 1
    assert stats["flow"]["delayed"] == 1
    assert stats["flow"]["samples"] == 16
    assert stats["shaft"]["max"] == 17
    for row in rows:
        if row["batch_id"] in task.selection:
            row.update(channel="unseen", timestamp="broken", value=10000)
    assert profile_signals(export, task) == stats
    with pytest.raises(ValueError, match="Delayed"):
        collect(export, task, task.train)


def test_aligned_grid_and_lineage(prepared):
    export, task = prepared
    export["observations"].reverse()
    training = collect(export, task, task.train)
    first = training.series[0]
    assert first.times == (0, 1, 2, 3)
    assert first.values["flow"] == pytest.approx([i/60000 for i in range(1, 5)])
    assert first.modes == ("steady",) * 4
    assert training.start == datetime(2025, 1, 1, tzinfo=UTC)
    assert training.end == datetime(2025, 1, 4, 0, 0, 3, tzinfo=UTC)
    assert training.evidence[0].origin.dataset_sha256 == digest(export)
    assert len(training.evidence[0].origin.cells) == 12
    export["observations"][0]["source"] = export["observations"][-1]["source"]
    selection = collect(export, task, task.selection)
    with pytest.raises(ValueError, match="Overlapping source cells"):
        require_disjoint(("train", training.evidence), ("selection", selection.evidence))


def test_recorded_modes(prepared):
    export, task = prepared
    channels = task.equipment.channels | {"phase": {"description": "mode code", "unit": "1"}}
    task.equipment = Equipment(process="pump bench", documents={"bench": "Test fixture"}, channels=channels,
                               modes=("startup", "steady"), mode_channel="phase", mode_codes={"startup": 0, "steady": 1})
    rows = export["observations"]
    codes = [dict(r, channel="phase", unit="1", value=i % 4 // 2, source=[dict(r["source"][0], column="phase")])
             for i, r in enumerate(rows[::3])]
    rows.extend(codes)
    assert profile_signals(export, task)["phase"]["mode_samples"] == {"startup": 8, "steady": 8}
    assert collect(export, task, task.train).series[0].modes == ("startup", "startup", "steady", "steady")
    codes[0]["value"] = 2
    assert profile_signals(export, task)["phase"]["unmapped_samples"] == 1
    with pytest.raises(ValueError, match="mode"):
        collect(export, task, task.train)


@pytest.mark.parametrize("change,reason", [
    ({"quality": "bad"}, "good readings"), ({"unit": "L/min"}, "m\\^3/s"), ({"source": []}, "source cells"),
    ({"timestamp": "2025-01-01T00:00:00"}, "offset-aware"), ({"value": True}, "finite number"),
    ({"equipment_revision": "different"}, "equipment_revision"), ({"channel": "unknown"}, "Account for"),
    ({"clock_skew": True}, "good readings"),
])
def test_bad_measurements(prepared, change, reason):
    export, task = prepared
    export["observations"][0].update(change)
    with pytest.raises(ValueError, match=reason):
        collect(export, task, task.train)


@pytest.mark.parametrize("issue,reason", [
    ("source", "share a source"), ("revision", "equipment_revision"), ("bound", "outside declared bounds"),
    ("gap", "Sampling gap"), ("missing", "aligned"), ("duplicate", "duplicate reading"),
])
def test_reject_bad_runs(prepared, issue, reason):
    export, task = prepared
    rows = export["observations"]
    if issue == "source":
        rows[1]["source"] = rows[0]["source"]
    elif issue == "revision":
        del export["segments"][0]["equipment_revision"]
    elif issue == "bound":
        rows[2]["value"] = 1001
    elif issue == "gap":
        for row in rows[9:12]:
            row["timestamp"] = "2025-01-01T00:00:04Z"
    elif issue == "missing":
        rows.pop(0)
    elif issue == "duplicate":
        rows.append(rows[0])
    with pytest.raises(ValueError, match=reason):
        collect(export, task, task.train)
