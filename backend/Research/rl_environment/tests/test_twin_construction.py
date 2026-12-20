from dataclasses import replace

import pytest

from backend.Research.rl_environment.twin.construction import (
    ConstructionSession,
    ModelPlan,
    TwinArtifact,
    ablate,
    forecast_inputs,
    infer_mapping,
    predict,
)
from backend.Research.rl_environment.twin.data import make_benchmark


def _choices(session, **options):
    return ModelPlan(family="physics", channel_map=infer_mapping(session.inspect()), **options)


def test_visible_proxy_keeps_the_same_targets_and_logs_all_accessed_runs():
    task = make_benchmark(31).public
    session = ConstructionSession(task)
    subset = _choices(session, run_ids=(task.training[0].run_id,),
                      validation_run_ids=(task.validation[0].run_id,))
    reduced = session.fit(subset)
    session.submit(reduced)
    full = session.fit(_choices(session, physics="uncoupled"))
    full_result = session.validate(full)
    session.submit(full)

    assert reduced.training_run_ids == (task.training[0].run_id,)
    assert reduced.validation_run_ids == (task.validation[0].run_id,)
    first_result = session.validation_results[reduced.artifact_id]
    assert first_result["observed_predictions"] == full_result["observed_predictions"]
    assert session.used_run_ids == tuple(sorted(run.run_id for run in task.training))
    assert session.used_validation_run_ids == tuple(sorted(run.run_id for run in task.validation))
    assert [artifact.artifact_id for _, artifact in session.submissions] == [reduced.artifact_id, full.artifact_id]
    assert session.submissions[1][0] >= session.submissions[0][0]


def test_frozen_twin_serializes_and_predicts_from_the_prefix_and_declared_controls():
    task = make_benchmark(45).public
    session = ConstructionSession(task)
    artifact = session.fit(_choices(session).model_copy(update={"family": "hybrid"}))
    raw = task.validation[0]
    spec = next(spec for spec in task.specs if spec.equipment_id == raw.equipment_id)
    prefix = raw.prefix(9)
    future_times = raw.time_s[9:15]
    future = forecast_inputs(prefix, artifact.plan.channel_map, future_times)

    loaded = TwinArtifact.model_validate_json(artifact.model_dump_json())
    predictions = predict(loaded, history=prefix, spec=spec, future_inputs=future)
    edited = replace(raw, values=(*raw.values[:9], *(tuple(None for _ in raw.channels) for _ in raw.values[9:])))
    assert predictions == predict(artifact, history=edited.prefix(9), spec=spec, future_inputs=future)
    assert len(predictions) == len(future_times)
    assert all(lo <= mean <= hi for point in predictions
               for lo, mean, hi in zip(point.lower, point.mean, point.upper, strict=True))
    physics = ablate(artifact, "residual")
    assert physics.payload.physics_rates == artifact.payload.physics_rates
    assert physics.payload.interval_radii_c == artifact.payload.interval_radii_c
    assert physics.artifact_id != artifact.artifact_id
    cold = tuple((time, 0, ambient) for time, _, ambient in future)
    hot = tuple((time, 1, ambient) for time, _, ambient in future)
    assert predict(physics, history=prefix, spec=spec, future_inputs=hot)[-1].mean[0] > (
        predict(physics, history=prefix, spec=spec, future_inputs=cold)[-1].mean[0]
    )
    with pytest.raises(ValueError):
        session.submit(loaded.model_copy(update={"artifact_id": "a" * 64}))
    assert session.events[-1]["tool"] == "submit" and session.events[-1]["error"]
    session.close()
    with pytest.raises(RuntimeError):
        session.inspect()
