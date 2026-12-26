"""Generate reproducible equipment-only telemetry for tests and CLI demonstrations."""
from math import exp, sin, tanh
from pathlib import Path
import sys

from sievance_calibration.cli import write
from sievance_calibration.data import COHORT_SCHEMA, Batch, Cohort

TRUE_RATES = (0.16, 0.035)


def thermal_batch(index: int, *, regime: str = "linear") -> Batch:
    minutes = 0.65
    samples = 28
    k_fluid, k_ambient = TRUE_RATES
    k = k_fluid + k_ambient
    fluid = [296 + index * 0.4 + 10 * sin(i * 0.29 + 0.19 * index) for i in range(samples)]
    ambient = [291 + index * 0.19 + 4 * sin(i * 0.11 - 0.12 * index) for i in range(samples)]
    if regime == "collinear":
        ambient = fluid[:]
    shelf = [285 + index * 0.6]
    for fluid0, fluid1, ambient0, ambient1 in zip(fluid, fluid[1:], ambient, ambient[1:]):
        if regime == "nonlinear":
            # Independent fourth-order integration of a nonlinear equipment fixture.
            def rate(fraction: float, state: float) -> float:
                u = fluid0 + fraction * (fluid1 - fluid0)
                a = ambient0 + fraction * (ambient1 - ambient0)
                return k_fluid * (u - state) + k_ambient * (a - state) + 1.10 * tanh((u - state) / 3) ** 2

            state = shelf[-1]
            dt = minutes / 32
            for j in range(32):
                first = rate(j / 32, state)
                second = rate((j + 0.5) / 32, state + dt * first / 2)
                third = rate((j + 0.5) / 32, state + dt * second / 2)
                fourth = rate((j + 1) / 32, state + dt * third)
                state += dt * (first + 2 * second + 2 * third + fourth) / 6
            shelf.append(state)
        else:
            equilibrium0 = (k_fluid * fluid0 + k_ambient * ambient0) / k
            equilibrium1 = (k_fluid * fluid1 + k_ambient * ambient1) / k
            slope = (equilibrium1 - equilibrium0) / minutes
            shelf.append(equilibrium1 - slope / k + exp(-k * minutes) * (shelf[-1] - equilibrium0 + slope / k))
    return Batch(batch_id=f"SYN-{regime}-{index:02}", equipment_id="SYN-SHELF-1", run_kind="empty_chamber",
                 elapsed_seconds=tuple(i * minutes * 60 for i in range(samples)),
                 fluid_temperature_k=tuple(fluid), ambient_temperature_k=tuple(ambient),
                 initial_shelf_temperature_k=shelf[0], shelf_temperature_k=tuple(shelf))


def cohort(*batches: Batch) -> Cohort:
    return Cohort(schema_version=COHORT_SCHEMA, synthetic=True, batches=batches)


def main(directory: Path) -> None:
    groups = {"train": (0, 1, 2), "selection": (3, 4), "unseen": (5, 6)}
    for name, indices in groups.items():
        write(directory / f"{name}.json", cohort(*(thermal_batch(index, regime="nonlinear") for index in indices)))
    write(directory / "replay-input.json", thermal_batch(5, regime="nonlinear").replay_input())


if __name__ == "__main__":
    main(Path(sys.argv[1]))
