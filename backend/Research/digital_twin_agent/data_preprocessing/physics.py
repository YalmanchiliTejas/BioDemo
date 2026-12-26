"""Advisory TRAIN screen. The sole fitted parameter is an additive output bias."""
import math

import numpy as np
from scipy.optimize import brentq
from scipy.stats import rankdata


def _bias(rows, tolerance):
    """Solve the Huber score equation with delta=tolerance and equal batch weights."""
    values = np.concatenate(rows)
    lengths = np.array([len(row) for row in rows])
    weights = np.repeat(1.0 / lengths, lengths)

    def score(offset):
        clipped = np.clip(values - offset, -tolerance, tolerance)
        return float(np.sum(weights * (clipped / tolerance)))

    return float(brentq(score, values.min(), values.max(), xtol=math.ulp(0.0), maxiter=1200))


def screen(residuals: dict[str, list[float]], *, tolerance: float) -> dict:
    """Screen chronological TRAIN series of measured minus predicted values.

    Tolerance is in output units and applies to post-fit batch RMSE. The drift
    and gap cutoffs are screening heuristics, not calibrated significance tests.
    The caller owns split isolation and any subsequent quarantine decision.
    """
    if not math.isfinite(tolerance) or tolerance <= 0:
        raise ValueError("Expected positive finite tolerance")
    rows = []
    for batch, values in residuals.items():
        row = np.asarray(values, dtype=float)
        if row.ndim != 1 or not row.size or not np.isfinite(row).all():
            raise ValueError(f"Invalid residual series for batch {batch!r}")
        rows.append(row)

    n = len(rows)
    report = dict(tolerance=float(tolerance), batches=n, bias=None, outliers=[])
    if n < 4:
        return dict(report, status="halt", reason="insufficient_training_batches")

    with np.errstate(over="raise", invalid="raise"):
        bias = _bias(rows, tolerance)
        centers = np.array([np.median(row) for row in rows])
        errors = [float(np.sqrt(np.mean((row - bias) ** 2))) for row in rows]
        rmse = dict(zip(residuals, errors))
        outliers = [batch for batch, error in rmse.items() if error > tolerance]

        # Require both a strong ordering and material change. Median windows
        # keep a single extreme first or last batch from defining the trend.
        width = max(2, n // 3)
        change = float(np.median(centers[-width:]) - np.median(centers[:width]))
        ranks = rankdata(centers)
        rho = float(np.corrcoef(np.arange(n), ranks)[0, 1]) if np.ptp(ranks) else 0.0
        shared = int(np.sum(centers * np.sign(bias) > 0))

    report.update(bias=bias, outliers=outliers, batch_rmse=rmse,
                  batch_medians=dict(zip(residuals, centers.tolist())),
                  rank_correlation=rho, window_size=width, window_change=change,
                  same_direction_count=shared,
                  shared_gap=abs(bias) > tolerance and shared >= 0.8 * n)
    if abs(rho) >= 0.8 and abs(change) > tolerance * ((n - width) / (n - 1)):
        status, reason = "halt", "chronological_drift"
    elif len(outliers) > 2 or 100 * len(outliers) > 15 * n:
        status, reason = "halt", "quarantine_cap_exceeded"
    elif len(outliers) == 2 and list(residuals).index(outliers[1]) == list(residuals).index(outliers[0]) + 1:
        status, reason = "halt", "consecutive_outliers"
    elif outliers:
        status, reason = "quarantine", "isolated_batch_errors"
    elif report["shared_gap"]:
        status, reason = "hybrid", "shared_systematic_gap"
    else:
        status, reason = "pass", "within_tolerance"
    return dict(report, status=status, reason=reason)


def shelf_screen(export, asset, spec):
    """Fit the bounded shelf heat balance on TRAIN trajectories only."""
    from scipy.optimize import least_squares
    from sievance_calibration.onboarding import prepare
    from sievance_calibration.physics import DEFAULT_PHYSICS, integrate, physics_model

    plan = spec.screen
    if (not spec.run_kind or plan.family != "freeze_dryer" or plan.parameters
            or set(plan.inputs) != {"fluid", "ambient"}):
        raise ValueError("Shelf screening requires a run kind, fluid and ambient channels.")
    cohort = prepare(export, equipment_id=asset, run_kind=spec.run_kind,
                     shelf_channel=plan.target, fluid_channel=plan.inputs["fluid"],
                     ambient_channel=plan.inputs["ambient"],
                     batch_ids=[s["batch_id"] for s in export["segments"]])
    model = physics_model(DEFAULT_PHYSICS)
    traces = [(b.replay_input(), np.asarray(b.shelf_temperature_k)[1:]) for b in cohort.batches]

    def residuals(theta):
        def rate(shelf, fluid, ambient):
            return model.rate(shelf, fluid, ambient, theta)

        return {b.batch_id: measured - integrate(b, rate)[1:] for b, measured in traces}

    def objective(theta):
        return np.concatenate(list(residuals(theta).values()))

    params = model.parameters
    fit = least_squares(objective, [p.initial for p in params], loss="huber", f_scale=plan.tolerance,
                        bounds=([p.lower for p in params], [p.upper for p in params]),
                        diff_step=1e-4, max_nfev=80)
    if not fit.success or np.any(fit.active_mask) or np.linalg.matrix_rank(fit.jac) < len(params):
        return dict(status="halt", reason="weak_shelf_fit", equation=plan.equation)
    report = screen({k: v.tolist() for k, v in residuals(fit.x).items()}, tolerance=plan.tolerance)
    return dict(report, unit="K", equation=plan.equation,
                parameters={p.name: float(x) for p, x in zip(params, fit.x)})
