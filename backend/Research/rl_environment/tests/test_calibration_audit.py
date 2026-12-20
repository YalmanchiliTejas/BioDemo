from math import isclose

from backend.Research.rl_environment.calibration_audit import calibrate, synthetic_batch


def test_reduced_transfer_changes_the_equipment_trace_at_the_requested_sample():
    nominal = synthetic_batch(31, batch_id="nominal")
    deviation = synthetic_batch(31, batch_id="deviation", reduced_transfer_at=8)

    assert nominal == synthetic_batch(31, batch_id="nominal")
    assert deviation.elapsed_seconds == nominal.elapsed_seconds
    assert deviation.fluid_temperature_k == nominal.fluid_temperature_k
    assert deviation.ambient_temperature_k == nominal.ambient_temperature_k
    assert deviation.shelf_temperature_k[:8] == nominal.shelf_temperature_k[:8]
    assert deviation.shelf_temperature_k[8] < nominal.shelf_temperature_k[8]


def test_calibration_uses_disjoint_cohorts_and_scores_every_eligible_target():
    artifact, report = calibrate(31)

    roles = report["cohorts"]
    fingerprints = [batch["measurements_sha256"] for evidence in roles.values() for batch in evidence]
    assert len(fingerprints) == len(set(fingerprints)) == 10
    assert report["normalizer_k"] > 0
    assert set(report["selection"]) == {"physics", "ml", "hybrid"}
    assert report["selected"] == artifact.model.selected == "hybrid"
    assert report["held_out"]["model_id"] == artifact.model_id
    assert [horizon["horizon_seconds"] for horizon in report["held_out"]["horizons"]] == [30, 90, 150]
    assert [horizon["scored_forecasts"] for horizon in report["held_out"]["horizons"]] == [69, 63, 57]
    assert isclose(report["held_out"]["model_reward"], 1 / (1 + report["held_out"]["nrmse"]))
    assert report["held_out"]["selection_reward"] < report["held_out"]["model_reward"]
    assert report["selection"]["physics"]["compute_penalty"] == 0
