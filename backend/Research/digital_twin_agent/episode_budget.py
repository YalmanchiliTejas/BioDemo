"""Replayable reference scheduling costs. Real elapsed time is measured separately."""

from dataclasses import dataclass

COSTS = {"CNLS": 1.0, "BayesianRidge": 1.5, "GaussianProcess": 4.0}


def cost(corrections):
    learners = {v["learner"] for v in corrections.values()}
    if learners & {"gp", "auto"}:
        return COSTS["GaussianProcess"]
    if "bayesian_ridge" in learners:
        return COSTS["BayesianRidge"]
    return COSTS["CNLS"]


@dataclass
class Budget:
    max_iters: int = 6
    max_fits: int = 8
    cap: float = 30.0
    iterations: int = 0
    fits: int = 0
    elapsed: float = 0.0

    def charge(self, proposals=()):
        # One slot per proposal, including failed attempts and cache hits. Parallel
        # candidates share one decision and the longest scheduled wall time.
        self.iterations += 1
        self.fits += len(proposals)
        self.elapsed += 0.25 + max((cost(p) for p in proposals), default=0.0)
        if (
            self.iterations > self.max_iters
            or self.fits > self.max_fits
            or self.elapsed > self.cap
        ):
            raise ValueError("Episode budget exhausted")

    def render(self):
        costs = " | ".join(f"{k}={v:g}s" for k, v in COSTS.items())
        return (
            f"[BUDGET]\nwall_clock_sec: {self.elapsed:g} / {self.cap:g} | "
            f"iterations_used: {self.iterations} / {self.max_iters} | "
            f"solver_fits_used: {self.fits} / {self.max_fits}\n"
            f"avg_fit_cost_sec: {costs}"
        )

    def speed(self):
        return max(
            0.0,
            1
            - (
                self.elapsed / self.cap
                + self.fits / self.max_fits
                + self.iterations / self.max_iters
            )
            / 3,
        )
