import pytest

from backend.Research.rl_environment.discovery.readiness import study, sweep


def test_blind_search_needs_no_residuals(monkeypatch):
    monkeypatch.setattr(
        "backend.Research.rl_environment.discovery.readiness.prepare",
        lambda obs, send: {"stage": "learn"},
    )
    calls = []

    def send(**action):
        calls.append(action)
        return {"stage": "ready" if len(calls) == 6 else "learn", "done": False}

    sweep({}, send)
    assert [a["tool"] for a in calls] == ["learn"] * 6 + ["freeze"]
    assert len(calls[5]["terms"]) == 2


def test_public_study_preserves_denominators_and_prices_extra_work():
    # One electrical, one joint and one physics-only validation motor.
    report = study(2000, 3)
    ref = report["policies"]["reference"]
    assert ref["exact_site_and_driver"] == 3
    assert (
        report["same_artifact_after_extra_work"] == report["extra_work_penalized"] == 3
    )
    for policy in report["policies"].values():
        groups = policy["by_true_terms"]
        assert [g["total"] for g in groups] == [1, 1, 1]
        assert (
            sum(g["passed"] for g in groups) == policy["passed"] <= policy["submitted"]
        )
        assert (
            sum(g["passed_without_exact_match"] for g in groups)
            == policy["passed_without_exact_match"]
        )
    assert report["policies"]["fixed"]["exact_site_and_driver"] == 2


@pytest.mark.parametrize("start,count", [(0, 0), (-1, 1), (999999, 2)])
def test_public_study_rejects_invalid_ranges(start, count):
    with pytest.raises(ValueError):
        study(start, count)
