from dataclasses import replace

import numpy as np
import pytest

from backend.Research.rl_environment.twin import curriculum_model as model
from backend.Research.rl_environment.twin.curriculum_plant import make_task


def test_masking_preserves_parameters_and_refit_learns_its_own(tmp_path):
    task = make_task(3, 41)
    artifact = model.fit(task, 'hybrid', residuals=('inlet_lpm', 'power_w'))
    masked = model.mask(artifact, 'physics')
    retrained = model.retrain(task, artifact, 'physics')
    assert masked.artifact_id != artifact.artifact_id != retrained.artifact_id
    assert masked.payload.correction == artifact.payload.correction
    assert masked.payload.radii == artifact.payload.radii
    assert retrained.payload.correction != masked.payload.correction
    assert retrained.training_run_ids == masked.training_run_ids == artifact.training_run_ids
    run = task.validation[0]
    device = next(device for device in task.devices if device.equipment_id == run.equipment_id)
    history = run.prefix(3)
    future = tuple((history.time_s[-1] + horizon, model.last_inputs(history)) for horizon in (30, 90, 150))
    original = model.predict(artifact, history, device, future)
    assert all(len(point.mean) == 5 for point in original)
    assert [point.time_s for point in original] == [time for time, _ in future]
    assert not np.allclose([point.mean for point in original], [point.mean for point in model.predict(masked, history, device, future)])
    file = tmp_path / 'twin.json'
    file.write_text(artifact.model_dump_json())
    restored = model.TwinArtifact.model_validate_json(file.read_text())
    assert original == model.predict(restored, history, device, future)


def test_construction_records_limited_inputs_and_rejects_invalid_units():
    task = make_task(4, 41)
    session = model.ConstructionSession(task)
    inspected = session.inspect()
    fitting_id = inspected['training_run_ids'][0]
    inspected_run = session.profile(fitting_id)
    assert inspected_run['rows'] > 2
    assert 'power_w' in inspected_run['available_rows']
    artifact = session.fit('physics', run_ids=(fitting_id,))
    assert artifact.training_run_ids == (fitting_id,)
    assert set(session.validate(artifact)) == set(model.TARGETS)
    assert session.submit(artifact) == artifact
    trace = session.trace()
    assert trace['fitting_runs_accessed'] == 1
    assert trace['calibration_attempts'] == 1
    validation_id = inspected['validation_run_ids'][0]
    with pytest.raises(ValueError, match='public task'):
        session.fit('physics', run_ids=(validation_id,))
    assert session.trace()['events'][-1]['error']

    source = task.training[0]
    wrong_units = tuple(replace(channel, unit='W') if channel.name == 'tank_l' else channel for channel in source.channels)
    corrupt = replace(task, training=(replace(source, channels=wrong_units), *task.training[1:]))
    with pytest.raises(ValueError, match='units'):
        model.fit(corrupt, 'physics')
