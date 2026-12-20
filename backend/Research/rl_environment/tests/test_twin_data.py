from dataclasses import replace

import pytest

from backend.Research.rl_environment.twin.data import make_benchmark


@pytest.fixture(scope="module")
def benchmark():
    return make_benchmark(31)


def test_holdout_seed_changes_private_equipment_and_leaves_public_data_identical(benchmark):
    alternate = make_benchmark(31, holdout_seed=95)
    second_trial = make_benchmark(32, holdout_seed=95)
    assert alternate.public == benchmark.public
    assert alternate.acceptance != benchmark.acceptance
    assert alternate.final != benchmark.final
    assert second_trial.acceptance != alternate.acceptance
    assert second_trial.final != alternate.final
    assert benchmark == make_benchmark(31)


def test_equipment_splits_are_chronological_and_reject_leaked_runs(benchmark):
    groups = [benchmark.public.training, benchmark.public.validation,
              tuple(case.raw for case in benchmark.acceptance), tuple(case.raw for case in benchmark.final)]
    equipment_sets = [{run.equipment_id for run in group} for group in groups]
    assert all(len(ids) >= 2 for ids in equipment_sets)
    assert len(set.union(*equipment_sets)) == sum(map(len, equipment_sets))
    for earlier, later in zip(groups, groups[1:]):
        assert max(run.started_at_s + run.time_s[-1] for run in earlier) < min(run.started_at_s for run in later)
    with pytest.raises(ValueError):
        replace(benchmark, final=benchmark.acceptance)


def test_counterfactual_shares_past_and_has_independent_future(benchmark):
    final = {case.case_id: case for case in benchmark.final}
    for alternate in (case for case in benchmark.final if case.kind == "counterfactual"):
        observed = final[alternate.counterpart_id]
        intervention = alternate.intervention_index
        assert intervention is not None
        assert alternate.spec == observed.spec
        assert alternate.raw.time_s == observed.raw.time_s
        end = intervention + 1
        assert len(alternate.raw.prefix(end).time_s) == end
        assert alternate.raw.prefix(end).values == observed.raw.prefix(end).values
        assert alternate.truth[:end] == observed.truth[:end]
        assert alternate.planned_inputs[:intervention] == observed.planned_inputs[:intervention]
        assert alternate.planned_inputs[intervention] != observed.planned_inputs[intervention]
        assert max(abs(a[0] - b[0]) for a, b in zip(alternate.truth[end:], observed.truth[end:])) > 1.0


def test_corruption_preserves_hidden_targets_and_anomalies_cover_both_failure_types(benchmark):
    corrupted = next(case for case in benchmark.final if case.kind == "corrupted")
    core = next(index for index, channel in enumerate(corrupted.raw.channels) if channel.name == "HX-01")
    assert all(row[core] is None for row in corrupted.raw.values[11:17])
    assert all(10 < point[0] < 70 for point in corrupted.truth[11:17])
    gaps = {b - a for a, b in zip(corrupted.raw.time_s, corrupted.raw.time_s[1:])}
    assert len(gaps) > 5
    assert {case.anomaly_kind for case in benchmark.final if case.kind == "anomaly"} == {"sensor_bias", "heater_loss"}
    heater_loss = next(case for case in benchmark.final if case.anomaly_kind == "heater_loss")
    onset = heater_loss.raw.time_s.index(heater_loss.anomaly_onset_s)
    temperatures = [index for index, channel in enumerate(heater_loss.raw.channels)
                    if channel.name in {"HX-01", "HX-02"}]
    assert all(row[index] is None for row in heater_loss.raw.values[onset:onset + 4] for index in temperatures)


def test_steady_labels_require_slow_change_in_both_hidden_temperatures(benchmark):
    standard = next(case for case in benchmark.final if case.kind == "standard")
    assert set(standard.regimes) == {"steady", "transient"}
    for tick, regime in enumerate(standard.regimes):
        if regime == "steady":
            minutes = (standard.raw.time_s[tick] - standard.raw.time_s[tick - 1]) / 60
            assert max(abs(after - before) / minutes for before, after in
                       zip(standard.truth[tick - 1], standard.truth[tick])) < 0.5
