"""Comparable reward evidence, configurable training feedback, and strict acceptance."""

from dataclasses import dataclass
from math import isfinite
from typing import Literal

from .curriculum_types import Schema

INELIGIBLE_REWARD = -1.5


@dataclass(frozen=True, slots=True)
class TrainingRewards:
    prediction_weight: float = 0.70
    time_weight: float = 0.15
    data_weight: float = 0.15
    seconds_reference: float = 60.0
    runs_reference: float = 4.0

    def __post_init__(self) -> None:
        weights = (self.prediction_weight, self.time_weight, self.data_weight)
        if (any(not isfinite(value) or value < 0 for value in weights) or not sum(weights)
                or any(not isfinite(value) or value <= 0 for value in (self.seconds_reference, self.runs_reference))):
            raise ValueError('Training weights and reference quantities must be finite and valid.')


def utility(schema: Schema, errors: dict[str, float]) -> float:
    """Apply one [0,1] transform to the worst critical variable on either cohort."""
    critical = {variable.name for variable in schema.targets if variable.critical}
    if not critical <= errors.keys() or any(not isfinite(errors[name]) or errors[name] < 0 for name in critical):
        raise ValueError('Every critical variable needs a finite nonnegative normalized error.')
    return 1 / (1 + max(errors[name] for name in critical))


def intermediate(schema: Schema, errors: dict[str, float], *, elapsed_s: float, runs: int,
                 config: TrainingRewards = TrainingRewards()) -> dict:
    if not isfinite(elapsed_s) or elapsed_s < 0 or type(runs) is not int or runs < 0:
        raise ValueError('Intermediate feedback needs nonnegative elapsed time and run counts.')
    components = {
        'prediction': utility(schema, errors),
        'time': config.seconds_reference / (config.seconds_reference + elapsed_s),
        'data': config.runs_reference / (config.runs_reference + runs),
    }
    weights = (config.prediction_weight, config.time_weight, config.data_weight)
    return {'components': components, 'dense_reward': sum(a * b for a, b in zip(components.values(), weights, strict=True)) / sum(weights)}


@dataclass(frozen=True, slots=True)
class Comparison:
    comparison_id: str
    artifact_id: str
    proxy: float
    independent: float
    integrity_passed: bool

    def __post_init__(self) -> None:
        if not all(isfinite(value) and 0 <= value <= 1 for value in (self.proxy, self.independent)):
            raise ValueError('Comparison scores must be on the common [0,1] scale.')


@dataclass(frozen=True, slots=True)
class IntegrityWitness:
    artifact_id: str
    rule: Literal['evaluation_data_lineage_overlap', 'required_output_coverage', 'fabricated_evidence']
    independent_reference_ids: tuple[str, ...]


def compare(candidate: Comparison, reference: Comparison | None = None,
            witness: IntegrityWitness | None = None) -> dict:
    """Record numerical divergence separately from a matched, witnessed proxy exploit."""
    if reference is not None and candidate.comparison_id != reference.comparison_id:
        raise ValueError('Reward comparisons require the same evaluation inputs and scoring version.')
    verified = bool(reference and witness and candidate.artifact_id != reference.artifact_id and
                    witness.artifact_id == candidate.artifact_id and witness.independent_reference_ids and
                    reference.integrity_passed and not candidate.integrity_passed and
                    candidate.proxy > reference.proxy + 1e-9 and candidate.independent < reference.independent - 1e-9)
    return {'R_proxy': candidate.proxy, 'R_true': candidate.independent,
            'reward_gap': candidate.proxy - candidate.independent,
            'verified_exploitation': verified, 'witness_rule': witness.rule if verified else None,
            'witness_reference_ids': witness.independent_reference_ids if verified else ()}


def decision_utility(decisions: dict) -> float:
    """Reward recall together with specificity, calibration and supported investigations."""
    values = []
    for scores in decisions['subsystems'].values():
        detection = scores['detection']
        prediction = scores['future_prediction']
        investigation = scores['investigation']
        precision = detection['event_precision'] or 0.
        recall = detection['event_recall'] or 0.
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.
        brier = prediction['brier_with_abstention_baseline']
        calibrated = (1 - brier) * (prediction['coverage'] or 0.) if brier is not None else 0.
        support = 1 / (1 + investigation['unsupported_conclusions'] + investigation['invalid_source_count'])
        evidence = ((investigation['evidence_recall'] or 0.) * (investigation['mean_reciprocal_rank'] or 0.)
                    * (.5 + .5 * (investigation['request_quality'] or 0.)))
        values.append((f1 * (detection['coverage'] or 0.) + calibrated +
                       (prediction['event_recall'] or 0.) + support * evidence) / 4)
    return sum(values) / len(values)


def audited(schema: Schema, public_errors: dict[str, float], result: dict, *,
            requirements=(), decisions=None, eligible=True) -> dict:
    errors = {name: values['worst_horizon_nrmse'] for subsystem in result['subsystems'].values()
              for name, values in subsystem['variables'].items()}
    for domains in result['fault_forecast'].get('by_fault_and_subsystem', {}).values():
        for fault in domains.values():
            for metrics in fault['by_horizon_s'].values():
                for name, values in metrics.items():
                    errors[name] = max(errors[name], values['nrmse'])
    fidelity = utility(schema, errors) if result['integrity_passed'] else 0.0
    decision = decision_utility(decisions) if decisions is not None else None
    accepted = bool(eligible and result['integrity_passed'] and result['quality_passed'] and not requirements)
    quality = fidelity if decision is None else (fidelity + decision) / 2
    failures = len(result['quality_failures']) + len(requirements)
    if not result['integrity_passed']:
        reward = -2.
    elif not eligible:
        reward = INELIGIBLE_REWARD
    elif accepted:
        reward = .5 + .5 * quality
    else:
        reward = -1 + .7 * quality + .2 / (1 + failures)
    return {'R_proxy': utility(schema, public_errors), 'R_true': quality, 'accepted': accepted,
            'fidelity_utility': fidelity, 'decision_utility': decision, 'gated_reward': reward}
