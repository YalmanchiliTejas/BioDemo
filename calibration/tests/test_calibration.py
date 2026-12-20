"""Verify measured outcomes, unseen splits, and frozen model contracts."""
from datetime import UTC, datetime, timedelta
import json

from pydantic import ValidationError
import pytest

from sievance_calibration.cli import main
from sievance_calibration.data import Origin, ReplayInput, SourceCell
from sievance_calibration.engine import FrozenModel, fit, replay, validate
from sievance_calibration.onboarding import prepare
from sievance_calibration.study import learning_curve

from synthetic import TRUE_RATES, cohort, main as write_fixture, thermal_batch


@pytest.fixture(scope="module")
def linear():
    training = cohort(*(thermal_batch(i) for i in range(3)))
    selection = cohort(thermal_batch(3), thermal_batch(4))
    return training, selection, fit(training, selection, gp_points=36)


def test_calibrates_physics_and_scores_completely_unseen_batches(linear):
    _, _, result = linear
    assert result.artifact.model.selected == "physics"
    assert result.artifact.model.parameters.physics_parameters == pytest.approx(TRUE_RATES, abs=0.001)
    diagnostic = result.report["identifiability"]
    assert diagnostic["effective_rank"] == 2
    assert all(item["jackknife_standard_error_per_min"] is not None for item in diagnostic["parameters"])
    unseen = cohort(thermal_batch(5), thermal_batch(6))
    report = validate(result.artifact, unseen)
    assert set(report["comparison"]) == {"physics", "ml", "hybrid"}
    assert report["comparison"]["physics"]["mean_batch_rmse_k"] < 0.01
    assert {item["batch_id"] for item in report["comparison"]["physics"]["batches"]} == {batch.batch_id for batch in unseen.batches}
    assert all(item["scored_timestamps"] == 27 for item in report["comparison"]["physics"]["batches"])


def test_nonlinear_residual_earns_its_improvement_on_unseen_batches():
    batches = [thermal_batch(i, regime="nonlinear") for i in range(7)]
    fitted = fit(cohort(*batches[:3]), cohort(*batches[3:5]), practical_gain_k=0.05, gp_points=64)
    report = validate(fitted.artifact, cohort(*batches[5:]))
    selection = fitted.report["comparison"]
    unseen = report["comparison"]
    assert selection["physics"]["mean_batch_rmse_k"] - selection["hybrid"]["mean_batch_rmse_k"] > 0.1
    assert unseen["hybrid"]["mean_batch_rmse_k"] < 0.5 * unseen["physics"]["mean_batch_rmse_k"]
    assert fitted.artifact.model.selected in {"ml", "hybrid"}
    assert report["selected"] == fitted.artifact.model.selected


def test_replay_is_immutable_and_excludes_future_observations(linear):
    _, _, result = linear
    model = FrozenModel.model_validate_json(result.artifact.model_dump_json())
    untouched = model.model_dump_json()
    batch = thermal_batch(5)
    trace = batch.replay_input()
    first = replay(model, trace)
    assert first.predicted_shelf_temperature_k[0] == trace.initial_shelf_temperature_k
    assert first == replay(model, trace)
    assert first.model_id == model.model_id
    assert model.model_dump_json() == untouched
    with pytest.raises(ValidationError):
        ReplayInput.model_validate(batch.model_dump())
    with pytest.raises(ValidationError):
        model.model.selected = "hybrid"
    payload = model.model_dump(mode="json")
    payload["model"]["selected"] = "hybrid"
    with pytest.raises(ValidationError, match="fingerprint"):
        FrozenModel.model_validate(payload)


def test_overlapping_batch_ids_measurements_and_source_cells_are_rejected(linear):
    training, selection, result = linear
    with pytest.raises(ValueError, match="Repeated batch ID"):
        validate(result.artifact, selection)
    renamed = training.batches[0].model_copy(update={"batch_id": "copied"})
    with pytest.raises(ValueError, match="Identical measurements"):
        validate(result.artifact, cohort(renamed))
    evidence = Origin(dataset_sha256="c" * 64, cells=(SourceCell(sha256="d" * 64, line=50, column="Shelf"),))
    seen = training.batches[0].model_copy(update={"origin": evidence})
    overlap = selection.batches[0].model_copy(update={"origin": evidence})
    with pytest.raises(ValueError, match="Overlapping source cells"):
        fit(cohort(seen), cohort(overlap))


def test_identifiability_flags_collinear_temperature_differences():
    batches = tuple(thermal_batch(i, regime="collinear") for i in range(3))
    result = fit(cohort(*batches[:2]), cohort(batches[2]), gp_points=16)
    diagnostics = result.report["identifiability"]
    assert diagnostics["effective_rank"] == 1
    assert diagnostics["condition_number"] is None
    assert any("independently excite" in message for message in diagnostics["information_gaps"])
    assert all(item["jackknife_standard_error_per_min"] is None for item in diagnostics["parameters"])


def test_prepare_preserves_source_locations_and_identifies_channel_gaps():
    temperature_channels = {"column:Shelf": [285, 286, 287, 288], "column:Fluid": [292, 294, 294, 293],
                            "column:Ambient": [290, 290, 290, 290]}
    readings = [
        {"timestamp": (datetime(2026, 12, 1, tzinfo=UTC) + timedelta(minutes=index)).isoformat(), "batch_id": "B-7",
         "equipment_id": "LYO-1", "channel": tag, "variable": "temperature", "unit": "K", "value": value,
         "source": [{"document_id": "historian", "line": index + 2, "column": tag.removeprefix("column:")}]}
        for tag, series in temperature_channels.items() for index, value in enumerate(series)
    ]
    export = {"schema": "sievance.simulation_dataset.v1", "ready": True, "synthetic": True,
              "site_id": "TEST", "evidence_scope": "equipment study", "sources": [{"document_id": "historian", "sha256": "c" * 64}],
              "segments": [{"batch_id": "B-7", "equipment_id": "LYO-1", "method": "historian_batch_id"}],
              "observations": readings}
    options = {"shelf_channel": "column:Shelf", "fluid_channel": "column:Fluid", "ambient_channel": "column:Ambient",
               "equipment_id": "LYO-1", "run_kind": "inert_load", "batch_ids": ["B-7"]}
    batch = prepare(export, **options).batches[0]
    assert batch.elapsed_seconds == (0, 60, 120, 180)
    assert batch.initial_shelf_temperature_k == 285
    assert {source.sha256 for source in batch.origin.cells} == {"c" * 64}
    assert len(batch.origin.cells) == 12
    with pytest.raises(ValueError, match="Ambient missing 1"):
        prepare({**export, "observations": readings[:-1]}, **options)
    export["segments"][0]["method"] = "change_point"
    with pytest.raises(ValueError, match="historian ID or verified batch record"):
        prepare(export, **options)


def test_learning_curve_compares_whole_batches(linear):
    training, selection, _ = linear
    result = learning_curve(training, selection, cohort(thermal_batch(6)), sizes=[1, 2], repeats=1, seed=3,
                            target_rmse_k=0.05, gp_points=12)
    assert result["minimum_tested_training_batches_meeting_target_in_every_trial"] == 1
    one, two = result["learning_curve"]
    assert one["trials"][0]["training_batch_ids"] == two["trials"][0]["training_batch_ids"][:1]
    assert two["trials"][0]["training_timestamps"] == 56
    assert result["evaluation_batch_ids"] == ["SYN-linear-06"]


def test_cli_writes_and_replays_a_portable_artifact(tmp_path):
    write_fixture(tmp_path)
    def path(name: str) -> str:
        return str(tmp_path / name)

    assert main(["fit", "--train", path("train.json"), "--selection", path("selection.json"), "--model", path("model.json"),
                 "--report", path("fit.json"), "--gp-points", "24"]) == 0
    snapshot = (tmp_path / "model.json").read_bytes()
    assert main(["validate", "--model", path("model.json"), "--test", path("unseen.json"), "--report", path("validation.json")]) == 0
    assert main(["replay", "--model", path("model.json"), "--input", path("replay-input.json"), "--output", path("replay.json")]) == 0
    assert (tmp_path / "model.json").read_bytes() == snapshot
    report = json.loads((tmp_path / "validation.json").read_bytes())
    prediction = json.loads((tmp_path / "replay.json").read_bytes())
    assert report["model_id"] == prediction["model_id"]
    assert len(prediction["predicted_shelf_temperature_k"]) == 28
