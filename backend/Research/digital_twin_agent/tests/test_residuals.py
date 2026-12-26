"""Check train-only residual fits, uncertainty, bounds and numeric artifacts."""
import json

import numpy as np
import pytest

from backend.Research.digital_twin_agent.residuals import MAX_SUPPORT, ResidualModel


def fit(x, y, batches, basis, limit=None):
    family = "gp" if basis in ("matern", "rbf") else "bayesian_ridge"
    return ResidualModel.fit(x, y, batches, family=family, basis=basis, limit=limit, unit="K")


@pytest.mark.parametrize("basis", ["linear", "quadratic", "tanh", "matern", "rbf"])
def test_numerical_roundtrip_matches_known_curve_and_bounds(basis):
    x = np.linspace(-2, 2, 81)
    z = x / x.std()
    y = {"linear": 0.2 + z, "quadratic": 0.3 + z*z, "tanh": np.tanh(z),
         "matern": np.sin(x), "rbf": np.sin(x)}[basis]
    batches = [f"r{i//9}" for i in range(len(x))]
    model = fit(x[:, None], y, batches, basis)
    predictions = [model.predict_with_uncertainty((value,)) for value in x]
    means, std = np.array(predictions).T
    assert np.isfinite(std).all() and np.all(std > 0)
    assert np.sqrt(np.mean((means - y)**2)) < 0.01
    assert model.predict(None, (x[2],)) == pytest.approx(means[2])
    assert model.predict_with_uncertainty(None, (x[2],)) == pytest.approx(predictions[2])
    assert model.serialize_bounds(None) == model.serialize_bounds()
    saved = model.model_dump_json()
    frozen = ResidualModel.model_validate_json(saved)
    assert frozen.predict_with_uncertainty((x[2],)) == pytest.approx(predictions[2])
    assert frozen.model_dump_json() == saved
    assert json.loads(saved)["unit"] == "K"
    clipped = fit(x[:, None], y, batches, basis, limit=0.2)
    assert clipped.predict_with_uncertainty((2.,))[0] == pytest.approx(0.2)
    assert clipped.serialize_bounds()["lower"] == -0.2


@pytest.mark.parametrize("basis", ["matern", "rbf"])
def test_gp_zero_prior_instead_of_residual_mean_far_from_support(basis):
    x = np.linspace(-2, 2, 300)
    batches = [f"r{i//20}" for i in range(len(x))]
    model = fit(x[:, None], 2 + np.sin(x), batches, basis)
    near, near_sd = model.predict_with_uncertainty((0.,))
    far, far_sd = model.predict_with_uncertainty((100.,))
    assert near == pytest.approx(2, abs=0.05)
    assert far == pytest.approx(0, abs=1e-10)
    assert far_sd == pytest.approx(model.amplitude)
    assert far_sd > near_sd
    assert model.predict(None, (1.e200,)) == 0.


@pytest.mark.parametrize("basis", ["linear", "quadratic", "tanh", "matern", "rbf"])
def test_unequal_batch_sizes_have_equal_total_influence(basis):
    # Identical controls, opposite residuals, 10 times as many samples on the first run.
    x = np.tile(np.arange(5), 11)
    batches = ["long"]*50 + ["short"]*5
    y = np.array([1]*50 + [-1]*5)
    model = fit(x[:, None], y, batches, basis)
    assert model.predict(None, (2,)) == pytest.approx(0., abs=1e-8)


def test_gp_has_bounded_support_and_uses_all_batches_for_scaling():
    x = np.arange(10 * MAX_SUPPORT, dtype=float)
    batches = ["short"]*4 + ["long"]*(len(x)-4)
    model = fit(x[:, None], np.cos(x), batches, "matern")
    assert len(model.support) <= MAX_SUPPORT
    assert model.center == pytest.approx([(x[:4].mean() + x[4:].mean())/2])
    assert model.support == fit(x[:, None], np.cos(x), batches, "matern").support


@pytest.mark.parametrize("basis", ["linear", "matern"])
def test_reject_invalid_posterior_or_malformed_evidence(basis):
    x = [[0], [1], [2], [3]]
    batches = ["a", "a", "b", "b"]
    y = [1., 2., 3., 4.]
    for features, target, runs in (
        (x, y, batches[:-1]), (x, [1.0, 2.0, 3.0, np.inf], batches), (x, y[:-1], batches),
        ([[1.]] * 4, y, batches), (x, y, ["a", "", "b", "b"]),
    ):
        with pytest.raises(ValueError):
            fit(features, target, runs, basis)
    model = fit(x, y, batches, basis)
    for update in (dict(scale=[0.]), dict(center=[np.inf]), dict(weights=[]),
                   dict(cholesky=[[1.]]), dict(limit=-1.), dict(basis="unknown")):
        with pytest.raises(ValueError):
            ResidualModel.model_validate(model.model_dump() | update)
    for features in ((np.inf,), (1., 2.)):
        with pytest.raises(ValueError):
            model.predict_with_uncertainty(features)


def test_identical_denser_grid_does_not_shrink_ridge_uncertainty():
    x = np.linspace(-1, 1, 8)
    y = x + np.random.default_rng(4).normal(0, 0.4, 8)
    batches = np.arange(8).astype(str)
    sparse = fit(x[:, None], y, batches, "linear")
    dense = fit(np.repeat(x, 100)[:, None], np.repeat(y, 100), np.repeat(batches, 100), "linear")
    assert dense.predict_with_uncertainty((1.,)) == pytest.approx(sparse.predict_with_uncertainty((1.,)))
