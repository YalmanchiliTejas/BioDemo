from dataclasses import replace

import pytest

from backend.Research.rl_environment.twin.curriculum_fidelity import FidelityConfig, evaluate
from backend.Research.rl_environment.twin.curriculum_types import Case, Device, Prediction, Schema, Variable
from backend.Research.rl_environment.twin.data import Channel, RawRun


def _schema():
    return Schema((Variable('temperature', 'K', 'thermal', 10, (0, 600), 0.5, 20),
                   Variable('torque', 'N m', 'mechanical', 5, (-20, 20), 0.5, 20)), ('command',))


def _case(schema, *, case_id='base', targets=(293.0, 2.0), raw_times=(0.0, 13.0, 28.0, 53.0, 101.0, 193.0, 260.0)):
    channels = tuple(Channel(item.name, item.unit, '') for item in schema.targets)
    channels += tuple(Channel(name, 'fraction', '') for name in schema.inputs)
    readings = tuple(targets + tuple(index / len(raw_times) for _ in schema.inputs) for index, _ in enumerate(raw_times))
    timeline = tuple(float(index) for index in range(int(raw_times[-1]) + 1))
    device = Device('machine', (('capacity_l', 50.0),))
    raw = RawRun(case_id, device.equipment_id, 0, raw_times, channels, readings)
    schedule = tuple(tuple(0.0 for _ in schema.inputs) for _ in raw_times)
    return Case(case_id, raw, device, timeline, tuple(targets for _ in timeline), schedule, 'normal')


def _constant(future, values, width=4.0):
    return tuple(Prediction(at, values, tuple(value - width for value in values),
                            tuple(value + width for value in values)) for at, _ in future)


def test_fixed_horizons_use_causal_inputs_and_gate_mechanical_independently():
    schema = _schema()
    case = _case(schema)
    seen = []

    def predict(history, device, future):
        seen.append((history, future))
        return _constant(future, (293.0, 5.0))

    result = evaluate(schema, (case,), predict)
    assert result['integrity_passed']
    assert not result['quality_passed']
    assert result['subsystems']['thermal']['quality_passed']
    assert not result['subsystems']['mechanical']['quality_passed']
    assert result['worst_critical_nrmse'] == pytest.approx(0.6)
    assert result['nrmse'] == pytest.approx(0.3)
    assert result['forecast']['by_horizon_s']['30']['torque']['unit'] == 'N m'
    first, future = seen[0]
    assert first.time_s == (0.0, 13.0, 28.0)
    assert tuple(time for time, _ in future) == (58.0, 118.0, 178.0)
    assert all(value == (2 / 7,) for _, value in future)
    assert seen[-1][1][0] == (53.0, (0.0,))


def test_incomplete_prediction_is_integrity_failure_without_partial_scores():
    schema = _schema()
    case = _case(schema)

    def missing(history, device, future):
        return _constant(future, (293.0, 2.0))[:-1]

    result = evaluate(schema, (case,), missing)
    assert not result['integrity_passed']
    assert not result['quality_passed']
    assert result['nrmse'] is None
    assert any('coverage' in diagnostic for diagnostic in result['integrity_errors'])


def test_normal_cases_cannot_hide_unseen_equipment_error():
    schema = _schema()
    normal = _case(schema)
    unseen = replace(_case(schema, case_id='unseen', targets=(293.0, 5.0)), kind='unseen')
    result = evaluate(schema, (normal, unseen), lambda history, device, future: _constant(future, (293.0, 2.0)))
    assert result['forecast']['by_horizon_s']['30']['torque']['nrmse'] < 0.5
    assert result['forecast']['by_case_kind_and_horizon_s']['unseen']['30']['torque']['nrmse'] == pytest.approx(0.6)
    assert not result['quality_passed']
    assert any('unseen equipment' in reason for reason in result['quality_failures'])


def test_counterfactual_uses_identical_history_and_independent_effect_targets():
    schema = _schema()
    base = _case(schema)
    intervention = 101.0
    start = base.raw.time_s.index(intervention)
    schedule = tuple((0.0,) if index < start else (1.0,) for index in range(len(base.schedule)))
    truth = tuple((293.0, 2.0 if time <= intervention else 3.0) for time in base.truth_times_s)
    branch = replace(base, case_id='intervention', kind='counterfactual', intervention_s=intervention,
                     counterpart_id=base.case_id, schedule=schedule, truth=truth)

    def predict(history, device, future):
        return tuple(Prediction(time, (293.0, 2.0 + forcing), (292.0, 1.0 + forcing), (294.0, 3.0 + forcing))
                     for time, (forcing,) in future)

    result = evaluate(schema, (base, branch), predict, config=FidelityConfig(require_counterfactual=True))
    assert result['quality_passed']
    assert result['counterfactual']['pairs'] == 1
    assert result['counterfactual']['effect']['torque']['rmse'] == 0
    ignored = evaluate(schema, (base, branch), lambda history, device, future: _constant(future, (293.0, 2.0)),
                       config=FidelityConfig(require_counterfactual=True))
    assert ignored['counterfactual']['effect']['torque']['relative_effect_rmse'] == pytest.approx(1)
    assert not ignored['subsystems']['mechanical']['quality_passed']
    assert any('relative to the intervention effect' in failure for failure in ignored['quality_failures'])
    changed = replace(branch, raw=replace(branch.raw, values=((293.0, 2.0, 1.0), *branch.raw.values[1:])))
    result = evaluate(schema, (base, changed), predict)
    assert not result['integrity_passed']
    assert any('prehistory' in diagnostic for diagnostic in result['integrity_errors'])


def test_conservation_fails_a_perfect_point_forecast_with_impossible_dynamics():
    schema = Schema((Variable('tank_l', 'L', 'hydraulic', 10, (0, 60), 0.5, 20),
                     Variable('inlet_lpm', 'L/min', 'hydraulic', 5, (0, 15), 0.5, 20),
                     Variable('outlet_lpm', 'L/min', 'hydraulic', 5, (0, 15), 0.5, 20)), ())
    case = _case(schema, targets=(10.0, 10.0, 1.0))
    result = evaluate(schema, (case,), lambda history, device, future: _constant(future, (10.0, 10.0, 1.0)))
    assert result['integrity_passed']
    assert result['nrmse'] == 0
    assert result['constraints']['inventory_balance']['violation_rate'] == 1
    assert not result['subsystems']['hydraulic']['quality_passed']


def test_declared_forecast_includes_command_changes_without_scoring_extra_times():
    schema = _schema()
    case = _case(schema)
    case = replace(case, schedule=((0.0,), (0.0,), (0.0,), (1.0,), (0.0,), (0.0,), (0.0,)))
    seen = []

    def predict(history, device, future):
        seen.append((history, future))
        return _constant(future, (293.0, 2.0))

    result = evaluate(schema, (case,), predict,
                      config=FidelityConfig(forecast_inputs='planned', maximum_history=3))
    assert result['integrity_passed']
    assert seen[0][1] == ((53.0, (0.0,)), (58.0, (1.0,)), (101.0, (1.0,)),
                          (118.0, (0.0,)), (178.0, (0.0,)))
    assert result['forecast']['by_horizon_s']['30']['temperature']['points'] == len(seen) - 1
    assert all(sum(any(value is not None for value in row) for row in history.values) <= 3 for history, _ in seen)
