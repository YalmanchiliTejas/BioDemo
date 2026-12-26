import json
import math

import pytest

from backend.Research.digital_twin_agent.data_preprocessing.physics import screen


def run(*offsets):
    # Deliberately non-lexical IDs so a sort would corrupt the time axis.
    rows = {f"batch-{i}": [x] for i, x in enumerate(offsets)}
    result = screen(rows, tolerance=1.0)
    json.dumps(result, allow_nan=False)
    return result


@pytest.mark.parametrize("n", range(4))
def test_too_few_batches(n):
    result = run(*([0] * n))
    assert result["status"] == "halt"
    assert result["bias"] is None


def test_tolerance_inclusive_and_gap_signed():
    assert run(*([1] * 8))["status"] == "pass"
    for offset in (-2, 2):
        result = run(*([offset] * 8))
        assert result["status"] == "hybrid"
        assert result["bias"] == offset
        assert result["outliers"] == []


@pytest.mark.parametrize("sign", [1, -1])
def test_chronology_matters_even_if_all_errors_fit(sign):
    values = [sign * i / 8 for i in range(12)]
    result = run(*values)
    assert result["status"] == "halt"
    assert result["reason"] == "chronological_drift"
    assert result["outliers"] == []
    assert run(*values[::2], *values[1::2])["status"] == "pass"


def test_huber_limits_the_influence_of_one_long_run():
    data = {str(i): [0.25] for i in range(6)}
    data["long"] = [1e6] * 1000
    result = screen(data, tolerance=1.0)
    assert result["bias"] == pytest.approx(0.25 + 1 / 6)
    assert result["status"] == "quarantine"
    assert result["outliers"] == ["long"]


def test_zero_average_can_hide_large_errors():
    data = {str(i): [0] for i in range(10)}
    data["4"] = [-2, 2]
    result = screen(data, tolerance=1)
    assert result["outliers"] == ["4"]
    assert result["batch_rmse"]["4"] == 2


@pytest.mark.parametrize("n,indices,status", [
    (6, [2], "halt"), (7, [2], "quarantine"),
    (13, [3, 9], "halt"), (14, [3, 11], "quarantine"),
    (30, [1, 7, 18], "halt"),
])
def test_both_caps(n, indices, status):
    result = run(*(5 if i in indices else 0 for i in range(n)))
    assert result["status"] == status
    assert result["outliers"] == [f"batch-{i}" for i in indices]


@pytest.mark.parametrize("bad", [[], [math.inf], [math.nan], [[0]]])
def test_malformed_series(bad):
    with pytest.raises(ValueError, match="bad"):
        screen({"bad": bad}, tolerance=1)


@pytest.mark.parametrize("bad", [0, -1, math.nan, math.inf])
def test_reject_invalid_tolerance(bad):
    with pytest.raises(ValueError):
        screen({}, tolerance=bad)


def test_shared_offset_with_variation_near_tolerance():
    result = run(*([0.9, 1.3] * 6))
    assert result["bias"] == pytest.approx(1.1)
    assert result["status"] == "hybrid"


def test_consecutive_outliers_are_not_isolated():
    result = run(*([0] * 7 + [5, 5] + [0] * 6))
    assert result["status"] == "halt"
