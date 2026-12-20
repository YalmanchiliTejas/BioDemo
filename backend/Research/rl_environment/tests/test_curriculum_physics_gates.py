from dataclasses import replace
from math import cos, pi, sin

import pytest

from backend.Research.rl_environment.twin.curriculum_fidelity import evaluate
from backend.Research.rl_environment.twin.curriculum_types import Case, Device, Event, Prediction, Schema, Variable
from backend.Research.rl_environment.twin.data import Channel, RawRun


def _case(schema, readings, *, case_id='base'):
    times = tuple(range(0, 321, 10))
    truth_times = tuple(range(321))
    device = Device('rig', (('capacity_l', 50.0),))
    raw = RawRun(case_id, device.equipment_id, 0, times,
                 tuple(Channel(variable.name, variable.unit, '') for variable in schema.targets),
                 (readings,) * len(times))
    return Case(case_id, raw, device, truth_times, (readings,) * len(truth_times), ((),) * len(times), 'normal')


def _prediction(time, mean):
    return Prediction(time, mean, tuple(value - 1 for value in mean), tuple(value + 1 for value in mean))


def _water_schema():
    return Schema((Variable('tank_l', 'L', 'hydraulic', 6, (0, 75), .38, 8),
                   Variable('inlet_lpm', 'L/min', 'hydraulic', 3.5, (0, 15), .46, 6),
                   Variable('outlet_lpm', 'L/min', 'hydraulic', 3.5, (0, 15), .46, 6)), ())


def test_fixed_forecast_checks_the_scored_predictions_when_a_dense_call_looks_conservative():
    schema = _water_schema()
    case = _case(schema, (10, 1, 1))

    def predict(history, device, future):
        return tuple(_prediction(time, (10 if len(future) > 3 else 11 if time - history.time_s[-1] == 30 else 9, 1, 1))
                     for time, _ in future)

    result = evaluate(schema, (case,), predict)

    assert result['integrity_passed']
    assert not result['subsystems']['hydraulic']['quality_passed']
    assert result['forecast']['by_horizon_s']['30']['tank_l']['mae'] == 1
    balance = result['constraints']['inventory_balance']['by_path']
    assert balance['fixed_forecast']['violation_rate'] > 0
    assert balance['scheduled_replay']['violation_rate'] == 0
    assert not balance['scheduled_replay']['failing_trajectories']


def test_inventory_drift_over_a_fixed_window_fails_even_if_local_changes_pass():
    schema = _water_schema()
    case = _case(schema, (10, 1, 1))

    def predict(history, device, future):
        drift = history.time_s[-1] == 20 and future[-1][0] == 170
        return tuple(_prediction(time, (10 + .02 * (time - 20) if drift else 10, 1, 1)) for time, _ in future)

    result = evaluate(schema, (case,), predict)

    assert result['integrity_passed']
    assert not result['quality_passed']
    balance = result['constraints']['inventory_balance']['by_path']
    forecast = balance['fixed_forecast']
    assert forecast['violation_rate'] == 0
    failed, = forecast['failing_trajectories']
    assert failed['case_id'] == 'base'
    assert failed['origin_s'] == 20
    assert failed['transition_violation_rate'] == 0
    assert failed['integrated_window_violation_rate'] > 0
    assert forecast['integrated_windows']['violation_rate'] > 0
    assert balance['scheduled_replay']['violation_rate'] == 0


def test_constant_volume_offset_cannot_hide_in_first_transition():
    schema = _water_schema()
    case = _case(schema, (10., 1., 1.))

    def predict(history, device, future):
        return tuple(_prediction(time, (11.5, 1., 1.)) for time, _ in future)

    result = evaluate(schema, (case,), predict)
    paths = result['constraints']['inventory_balance']['by_path']
    assert result['integrity_passed'] and not result['quality_passed']
    assert paths['fixed_forecast']['integrated_windows']['violation_rate'] > 0
    assert paths['scheduled_replay']['violation_rate'] > 0


def test_inventory_audit_integrates_changing_flow_between_sparse_fixed_targets():
    schema = _water_schema()

    def state(time):
        phase = time * pi / 60
        return (10 + (1 - cos(phase)) * 2 / pi, 4 + 2 * sin(phase), 4)

    case = _case(schema, state(0))
    case = replace(case, truth=tuple(map(state, case.truth_times_s)),
                   raw=replace(case.raw, values=tuple(map(state, case.raw.time_s))))

    def predict(history, device, future):
        return tuple(_prediction(time, state(time)) for time, _ in future)

    result = evaluate(schema, (case,), predict)

    assert result['quality_passed']
    forecast = result['constraints']['inventory_balance']['by_path']['fixed_forecast']
    assert forecast['integrated_windows']['points'] > 0
    assert forecast['integrated_windows']['violation_rate'] == 0


def test_fault_fidelity_uses_active_dense_truth_without_leaking_the_event_to_predictor():
    schema = Schema((Variable('temperature', 'K', 'thermal', 10, (0, 600), .3, 20),
                     Variable('power', 'W', 'electrical', 5, (0, 100), .3, 20)), ())
    baseline = (293, 10)
    normal = _case(schema, baseline)
    fault = _case(schema, baseline, case_id='deviation')
    onset, end = 95, 225
    case = replace(fault, kind='anomaly', events=(Event('heat', 'heater_degradation', 'thermal', onset, end, 130),),
                   truth=tuple((283, 10) if onset <= time <= end else baseline for time in fault.truth_times_s))
    requests = {'base': [], 'deviation': []}

    def predict(history, device, future):
        requests[history.run_id].append((history.time_s, future))
        return tuple(_prediction(time, baseline) for time, _ in future)

    result = evaluate(schema, (normal, case), predict)

    assert result['integrity_passed']
    assert not result['quality_passed']
    assert requests['deviation'] == requests['base'][:-1]
    assert result['forecast']['by_horizon_s']['30']['temperature']['rmse'] == 0
    active = result['fault_forecast']['by_fault_and_subsystem']['heater_degradation']['thermal']
    assert set(active['by_horizon_s']) == {'30', '90', '150'}
    assert active['subsystems']['electrical']['quality_passed']
    assert not active['subsystems']['thermal']['quality_passed']
    for metrics in active['by_horizon_s'].values():
        assert metrics['temperature']['rmse'] == pytest.approx(10)
        assert metrics['temperature']['points'] in (2, 3)
        assert metrics['power']['rmse'] == 0


def test_only_the_first_heat_step_allows_initial_sensor_uncertainty():
    schema = Schema((*_water_schema().targets,
                     Variable('temperature_c', 'degC', 'thermal', 8, (5, 85), .4, 11, sensor_std=.055),
                     Variable('power_w', 'W', 'electrical', 750, (0, 5000), .46, 1200)), ('ambient_c',))
    case = _case(schema, (20., 0., 0., 20., 0.))
    raw = replace(case.raw, channels=(*case.raw.channels, Channel('ambient_c', 'degC', '')),
                  values=tuple((*row, 20.) for row in case.raw.values))
    case = replace(case, raw=raw, schedule=((20.,),) * len(raw.time_s))

    def grade_jump(rise, delay):
        def predict(history, device, future):
            return tuple(_prediction(time, (20., 0., 0., 20. + rise * (time - history.time_s[-1] > delay), 0.))
                         for time, _ in future)
        result = evaluate(schema, (case,), predict)
        assert result['integrity_passed']
        return result['constraints']['thermal_power_consistency']['by_path']['fixed_forecast']

    assert not grade_jump(.14, 0.)['failing_trajectories']
    assert grade_jump(.50, 0.)['failing_trajectories']
    assert grade_jump(.14, 10.)['failing_trajectories']
