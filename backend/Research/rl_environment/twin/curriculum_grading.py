"""Independent cohort evaluation of frozen water-circuit construction artifacts."""

from dataclasses import asdict
from hashlib import sha256
from hmac import digest as keyed_digest
from time import perf_counter

from sievance_calibration.data import digest

from . import curriculum_model as model
from .curriculum_plant import make_cases, make_task
from .curriculum_policy import DecisionPolicy
from .curriculum_provenance import SMOKE_KEY, authenticate, replay
from .curriculum_scoring import ablate, score_cohort
from .efficiency import estimate


SUBMISSION_FORMAT = 'sievance.equipment_curriculum.submission.v2'
GRADING_FORMAT = 'sievance.equipment_curriculum.grading.v2'


def verify_lineage(task, artifact: model.TwinArtifact) -> None:
    fitting = {run.run_id: digest(asdict(run)) for run in task.training}
    validation = {run.run_id: digest(asdict(run)) for run in task.validation}
    if (any(fitting.get(name) != fingerprint for name, fingerprint in artifact.payload.training_runs)
            or dict(artifact.payload.validation_runs) != validation
            or artifact.payload.scales != tuple(variable.scale for variable in task.schema.targets)):
        raise ValueError('Artifact lineage does not match the public fitting and validation cohorts.')
    if artifact.payload.masked is not None:
        raise ValueError('Submit the complete model. Grading generates the ablations.')


def _private_seed(key: bytes, level: int, seed: int, role: str) -> int:
    return int.from_bytes(keyed_digest(key, f'equipment-curriculum-v1/{level}/{seed}/{role}'.encode(), 'sha256'))


def _grade(frozen: dict, task, private_cohorts) -> dict:
    if frozen.get('artifact') is None:
        return {**frozen, 'accepted': False, 'construction_error': frozen.get('construction_error') or 'No submission.',
                'cohorts': {}}
    artifact = model.TwinArtifact.model_validate(frozen['artifact'])
    verify_lineage(task, artifact)
    proxy = frozen['public_errors']
    choices = DecisionPolicy.model_validate(frozen['decision_policy'] or {})
    start = perf_counter()
    variants = ablate(task, artifact) if task.level >= 3 and artifact.payload.family == 'hybrid' else {}
    ablation_s = perf_counter() - start
    cohorts = {}
    for role, cases in private_cohorts.items():
        start = perf_counter()
        result = score_cohort(task, artifact, choices, cases, variants, proxy)
        cohorts[role] = {**result, 'grading_seconds': perf_counter() - start}
    accepted = bool(cohorts.get('acceptance', {}).get('reward', {}).get('accepted'))
    return {**frozen, 'accepted': accepted,
            'construction_seconds_to_accepted_artifact': frozen['metrics']['elapsed_seconds'] if accepted else None,
            'independent_ablation_preparation_seconds': ablation_s, 'cohorts': cohorts}


def _summary(reports: list[dict], roles: tuple[str, ...]) -> list[dict]:
    def complete(metrics, name):
        if name in ('input_tokens', 'output_tokens') and metrics.get(name[:-1] + '_metering_coverage') != 1:
            return None
        return metrics.get(name)

    groups = {(row['level'], row['arm']) for row in reports}
    metrics = ('elapsed_seconds', 'process_cpu_seconds', 'human_interventions', 'fitting_runs_accessed',
               'validation_runs_accessed', 'historian_rows_accessed', 'estimated_total_compute_usd',
               'input_tokens', 'output_tokens')
    summary = []
    for level, arm in sorted(groups):
        rows = [row for row in reports if row['level'] == level and row['arm'] == arm]
        summary.append({
            'level': level, 'arm': arm, 'trials': len(rows),
            'submitted': sum(row['artifact'] is not None for row in rows),
            'construction_or_integrity_errors': sum(bool(row['construction_error'] or row.get('submission_integrity_error'))
                                                   for row in rows),
            'passed_by_cohort': {role: sum(bool(row['cohorts'].get(role, {}).get('reward', {}).get('accepted'))
                                           for row in rows) for role in roles},
            'construction_metrics': {
                name: estimate([float(value) for row in rows if (value := complete(row['metrics'], name)) is not None])
                for name in metrics},
        })
    return summary


def grade(batch: dict, *, key: bytes | None = None, runner_key: bytes | None = None,
          development: bool = False, smoke: bool = False) -> dict:
    if batch.get('format') != SUBMISSION_FORMAT or not isinstance(batch.get('trials'), list) or not batch['trials']:
        raise ValueError('Use a frozen construction submission with at least one trial.')
    if sum((key is not None, development, smoke)) != 1:
        raise ValueError('Select exactly one evaluation mode.')
    if key is not None and len(key) < 32:
        raise ValueError('Use an evaluator-owned key of at least 32 bytes.')
    authenticate(batch['trials'], runner_key, key)
    roles = ('development',) if development else ('acceptance', 'final')
    evaluation_key = key or SMOKE_KEY
    cached = {}
    reports = []
    seen = set()
    for frozen in batch['trials']:
        level, seed, arm = frozen['level'], frozen['seed'], frozen['arm']
        if (level, seed, arm) in seen:
            raise ValueError('Duplicate level, seed and arm in frozen submissions.')
        seen.add((level, seed, arm))
        if (level, seed) not in cached:
            cached[level, seed] = (make_task(level, seed), {})
        task, cohorts = cached[level, seed]
        try:
            verified = replay(frozen, task, authenticated=runner_key is not None)
            if verified['artifact'] is not None and not cohorts:
                for role in roles:
                    cohorts[role] = make_cases(level, _private_seed(evaluation_key, level, seed, role),
                                               role=role, public_seed=seed)
            reports.append(_grade(verified, task, cohorts))
        except (ArithmeticError, KeyError, TypeError, ValueError, AttributeError) as exc:
            reports.append({'level': level, 'seed': seed, 'arm': arm, 'artifact': None, 'metrics': {},
                            'construction_error': frozen.get('construction_error'), 'accepted': False,
                            'submission_integrity_error': str(exc), 'cohorts': {}})
    return {
        'format': GRADING_FORMAT,
        'mode': 'development' if development else 'smoke' if smoke else 'private',
        'submission_digest': digest(batch),
        'holdout_commitment': sha256(key).hexdigest() if key is not None else None,
        'summary': _summary(reports, roles),
        'trials': reports,
    }
