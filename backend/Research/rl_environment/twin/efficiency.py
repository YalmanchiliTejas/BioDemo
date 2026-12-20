"""Measure the construction path and keep missing metering explicit."""

from dataclasses import asdict, dataclass, field
from math import isfinite
from random import Random
from statistics import fmean, median


@dataclass(frozen=True)
class Rates:
    cpu_hour_usd: float | None = None
    human_hour_usd: float | None = None

    def __post_init__(self) -> None:
        if any(value is not None and (not isfinite(value) or value < 0) for value in vars(self).values()):
            raise ValueError('Cost rates must be nonnegative finite amounts.')


@dataclass
class Usage:
    input_tokens: int | None = None
    output_tokens: int | None = None
    provider_usd: float | None = None
    human_minutes: float | None = None
    human_interventions: int | None = None
    inference_calls: int = 0
    metered_input_calls: int = 0
    metered_output_calls: int = 0
    events: list[dict] = field(default_factory=list)

    def record(self, *, input_tokens: int | None = None, output_tokens: int | None = None,
               provider_usd: float | None = None, human_minutes: float | None = None,
               human_interventions: int | None = None) -> None:
        measured = {name: value for name, value in locals().copy().items() if name != 'self' and value is not None}
        for name, value in measured.items():
            if not isinstance(value, (float, int)) or isinstance(value, bool) or not isfinite(value) or value < 0:
                raise ValueError(f'Invalid {name} usage.')
            if name in ('input_tokens', 'output_tokens', 'human_interventions') and type(value) is not int:
                raise ValueError(f'{name} must be a whole number.')
        for name, value in measured.items():
            setattr(self, name, (getattr(self, name) or 0) + value)
        self.events.append(measured)

    def record_inference(self, *, input_tokens: int | None, output_tokens: int | None) -> None:
        self.record(input_tokens=input_tokens, output_tokens=output_tokens)
        self.inference_calls += 1
        self.metered_input_calls += int(input_tokens is not None)
        self.metered_output_calls += int(output_tokens is not None)


def measure(*, elapsed_seconds: float, cpu_seconds: float, usage: Usage, rates: Rates,
            tool_calls: int, calibration_attempts: int, historical_runs: int | None,
            validation_runs: int, tfat_seconds: float | None) -> dict:
    cpu_cost = rates.cpu_hour_usd * cpu_seconds / 3600 if rates.cpu_hour_usd is not None else None
    compute_cost = cpu_cost + usage.provider_usd if cpu_cost is not None and usage.provider_usd is not None else None
    labor_cost = None
    if usage.human_minutes == 0:
        labor_cost = 0.0
    elif usage.human_minutes is not None and rates.human_hour_usd is not None:
        labor_cost = rates.human_hour_usd * usage.human_minutes / 60
    return {
        'construction_seconds': elapsed_seconds,
        'construction_cpu_seconds': cpu_seconds,
        'tfat_seconds': tfat_seconds,
        'successful_construction': tfat_seconds is not None,
        'tool_calls': tool_calls,
        'calibration_attempts': calibration_attempts,
        'historical_runs': historical_runs,
        'validation_runs': validation_runs,
        **asdict(usage),
        'input_token_metering_coverage': usage.metered_input_calls / usage.inference_calls if usage.inference_calls else None,
        'output_token_metering_coverage': usage.metered_output_calls / usage.inference_calls if usage.inference_calls else None,
        'estimated_cpu_usd': cpu_cost,
        'estimated_compute_usd': compute_cost,
        'estimated_labor_usd': labor_cost,
        'estimated_onboarding_usd': compute_cost + labor_cost if compute_cost is not None and labor_cost is not None else None,
    }


def estimate(values: list[float], *, binary: bool = False) -> dict:
    """Mean and 95% interval over independent benchmark seeds."""
    if not values:
        return {'n': 0, 'mean': None, 'median': None, 'range': None, 'ci95': None}
    interval = None
    if binary:
        proportion = fmean(values)
        n = len(values)
        z = 1.959963984540054
        denominator = 1 + z * z / n
        center = (proportion + z * z / (2 * n)) / denominator
        half = z * ((proportion * (1 - proportion) / n + z * z / (4 * n * n)) ** 0.5) / denominator
        interval = [max(0.0, center - half), min(1.0, center + half)]
    elif len(values) > 1:
        rng = Random(17)
        draws = sorted(fmean(rng.choices(values, k=len(values))) for _ in range(2000))
        interval = [draws[50], draws[1949]]
    return {'n': len(values), 'mean': fmean(values), 'median': median(values),
            'range': [min(values), max(values)], 'ci95': interval}
