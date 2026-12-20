import numpy as np
import pytest

from backend.Research.rl_environment.twin.curriculum_plant import SCHEMA, make_cases, make_task


def test_public_histories_are_chronological_sparse_and_reproducible():
    standard = make_task(2, 31)
    limited = make_task(4, 31)
    assert limited == make_task(4, 31)
    assert (len(standard.training), len(standard.validation)) == (6, 2)
    assert (len(limited.training), len(limited.validation)) == (2, 1)
    assert {variable.subsystem for variable in SCHEMA.targets} == {'hydraulic', 'thermal', 'electrical'}
    assert max(run.started_at_s + run.time_s[-1] for run in limited.training) < limited.validation[0].started_at_s
    for run in (*standard.training, *standard.validation):
        assert len(set(np.diff(run.time_s))) > 1
    assert any(value is None for run in standard.training for row in run.values for value in row)


def test_private_roles_hold_out_equipment_and_dense_truth():
    task = make_task(5, 31)
    acceptance = make_cases(5, 31, role='acceptance')
    final = make_cases(5, 31, role='final')
    public_ids = {run.equipment_id for run in (*task.training, *task.validation)}
    accepted_ids = {case.device.equipment_id for case in acceptance}
    final_ids = {case.device.equipment_id for case in final}
    assert not (public_ids & accepted_ids or public_ids & final_ids or accepted_ids & final_ids)
    assert max(case.raw.started_at_s + case.raw.time_s[-1] for case in acceptance) < min(
        case.raw.started_at_s for case in final
    )
    assert all(len(case.truth_times_s) > len(case.raw.time_s) for case in final)
    assert final != make_cases(5, 32, role='final')


def test_intervention_changes_multiple_subsystems_with_identical_causal_prefix():
    cases = make_cases(5, 31, role='final')
    branch, = (case for case in cases if case.kind == 'counterfactual')
    base, = (case for case in cases if case.case_id == branch.counterpart_id)
    switch = int(branch.intervention_s)
    observed_through = branch.raw.time_s.index(branch.intervention_s) + 1
    assert branch.raw.channels == base.raw.channels
    assert branch.raw.time_s == base.raw.time_s
    assert base.raw.values[:observed_through] == branch.raw.values[:observed_through]
    assert base.schedule[:observed_through - 1] == branch.schedule[:observed_through - 1]
    assert base.schedule[observed_through - 1] != branch.schedule[observed_through - 1]
    assert base.truth[:switch + 1] == branch.truth[:switch + 1]
    difference = np.asarray(branch.truth) - base.truth
    assert max(difference[:, 4]) > 200
    assert max(difference[:, 3]) > 0.3
    assert max(abs(difference[:, 2])) > 0.001


def test_inventory_conserves_net_water_and_diagnostic_hints_are_timed():
    for case in make_cases(5, 17, role='final'):
        arr = np.asarray(case.truth)
        net = (arr[:, 1] - arr[:, 2]) / 60
        mass_error = np.diff(arr[:, 0]) - (net[:-1] + net[1:]) / 2
        assert max(abs(mass_error)) < 0.001
        for event in case.events:
            assert 0 < event.onset_s < event.impact_s < event.end_s < case.raw.time_s[-1]
            available = {evidence.source_id: evidence for evidence in case.evidence}
            assert set(event.relevant_evidence_ids) <= available.keys()
            diagnostic, = (item for item in case.evidence if item.request in event.useful_requests)
            assert event.onset_s < diagnostic.available_s < event.impact_s
    with pytest.raises(ValueError, match='evaluator role'):
        make_cases(5, 31, role='training')
