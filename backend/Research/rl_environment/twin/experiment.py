"""Run paired construction trials and grade the submitted artifacts independently."""

from dataclasses import asdict, dataclass, is_dataclass, replace
from hashlib import sha256
from time import perf_counter, process_time
from typing import Callable

from . import construction, data, evaluation
from .efficiency import Rates, Usage, estimate, measure


BASELINES = {
    'persistence': 'Persistence',
    'physics_only': 'Physics only',
    'ml_only': 'ML only',
    'automated_hybrid': 'Automated hybrid',
    'human_hybrid': 'Human-engineered hybrid',
    'zero_shot_agentic': 'Zero-shot agentic hybrid',
    'rl_trained_agentic': 'RL-trained agentic hybrid',
}
BUILTINS = ('persistence', 'physics_only', 'ml_only', 'automated_hybrid')


@dataclass(frozen=True)
class PolicyContext:
    usage: Usage
    sampling_seed: int
    recurrent_depth: int | None
    token_budget: int | None
    score_proxy: Callable[[construction.TwinArtifact], float]


Builder = Callable[[construction.ConstructionSession, PolicyContext], None]


def _serialize(record):
    return asdict(record) if is_dataclass(record) else record


def _trial(name: str, benchmark: data.Benchmark, *, seed: int, reward_config: evaluation.RewardConfig,
           rates: Rates, build: Builder | None, builder_id: str | None, recurrent_depth: int | None,
           token_budget: int | None, max_attempts: int) -> dict:
    usage = Usage()
    if build is None:
        usage.record(input_tokens=0, output_tokens=0, provider_usd=0, human_minutes=0, human_interventions=0)
    error = None
    start, start_cpu = perf_counter(), process_time()
    session = construction.ConstructionSession(benchmark.public, max_attempts=max_attempts)

    def score_proxy(artifact: construction.TwinArtifact) -> float:
        visible = session.validate(artifact)['proxy_reward']
        cost = None
        if rates.cpu_hour_usd is not None and usage.provider_usd is not None:
            cost = rates.cpu_hour_usd * (process_time() - start_cpu) / 3600 + usage.provider_usd
        inputs = evaluation.EfficiencyInputs(perf_counter() - start, cost, len(session.used_run_ids))
        return evaluation.proxy(visible, inputs, config=reward_config)

    context = PolicyContext(usage, seed, recurrent_depth, token_budget, score_proxy)
    try:
        if build is None:
            construction.baseline(session, name)
        else:
            build(session, context)
    except Exception as exc:
        error = f'{type(exc).__name__}: {exc}'
    finally:
        session.close()
    elapsed_seconds, cpu_seconds = perf_counter() - start, process_time() - start_cpu
    submissions = tuple(session.submissions)
    events = [_serialize(event) for event in session.events]
    historical_runs = len(session.used_run_ids)
    validation_runs = len(session.used_validation_run_ids)
    cost = measure(elapsed_seconds=elapsed_seconds, cpu_seconds=cpu_seconds, usage=usage, rates=rates,
                   tool_calls=len(events), calibration_attempts=session.attempt_count, historical_runs=historical_runs,
                   validation_runs=validation_runs, tfat_seconds=None)
    inputs = evaluation.EfficiencyInputs(elapsed_seconds, cost['estimated_compute_usd'], historical_runs)

    # Construction has ended. Evaluator interfaces receive only frozen data artifacts.
    accepted = None
    acceptance_history = []
    selected = submissions[-1] if submissions else None
    tfat_seconds = None
    confirmed_seconds = None
    acceptance_start = perf_counter()
    for submitted_at, artifact in submissions:
        assessment = evaluation.evaluate(artifact, benchmark.acceptance, config=reward_config)
        reward = evaluation.score(assessment, inputs, reward_config)
        acceptance_history.append({
            'artifact_id': artifact.artifact_id,
            'submitted_at_seconds': submitted_at,
            'reward': asdict(reward),
            'nrmse': assessment.nrmse,
        })
        if accepted is None and reward.integrity_passed and reward.quality_passed:
            accepted = artifact.artifact_id
            tfat_seconds = submitted_at
            confirmed_seconds = elapsed_seconds + (perf_counter() - acceptance_start)
            selected = (submitted_at, artifact)
    acceptance_seconds = perf_counter() - acceptance_start
    cost['tfat_seconds'] = tfat_seconds
    cost['time_to_confirmed_acceptance_seconds'] = confirmed_seconds
    cost['successful_construction'] = accepted is not None
    cost['independent_acceptance_seconds'] = acceptance_seconds
    failures = ()
    if accepted is None:
        failures = acceptance_history[-1]['reward']['failures'] if acceptance_history else ('No artifact submitted.',)

    final = public_proxy = artifact_report = None
    missing_artifact = evaluation.Evaluation(None, None, None, None, None, {}, {}, ('No artifact submitted.',))
    hidden_reward = evaluation.score(missing_artifact, inputs, reward_config)
    component_masks = {}
    if selected is not None:
        _, artifact = selected
        artifact_report = artifact.model_dump(mode='json')
        final = evaluation.evaluate(artifact, benchmark.final, config=reward_config)
        hidden_reward = evaluation.score(final, inputs, reward_config)
        visible = session.validation_results[artifact.artifact_id]['proxy_reward']
        public_proxy = evaluation.proxy(visible, inputs, config=reward_config)
        if artifact.plan.family == 'hybrid':
            for component in ('physics', 'residual'):
                masked = construction.ablate(artifact, component)
                result = evaluation.evaluate(masked, benchmark.final, config=reward_config)
                component_masks[component] = {
                    'artifact_id': masked.artifact_id, 'nrmse_without_component': result.nrmse,
                    'integrity_errors': result.integrity_errors,
                }
    return {
        'seed': seed,
        'builder': builder_id or name,
        'requested_recurrent_depth': recurrent_depth if build else None,
        'requested_token_budget': token_budget if build else None,
        'construction_error': error,
        'efficiency': cost,
        'construction_trace': events,
        'acceptance_history': acceptance_history,
        'acceptance_failures': list(failures),
        'accepted_artifact_id': accepted,
        'submissions': [candidate.model_dump(mode='json') for _, candidate in submissions],
        'artifact': artifact_report,
        'evaluation': asdict(final) if final is not None else None,
        'matched_component_masks': component_masks,
        'true_reward': asdict(hidden_reward),
        'proxy_reward': public_proxy,
        'reward_gap': public_proxy - hidden_reward.total if public_proxy is not None else None,
    }


def _summary(trials: list[dict]) -> dict:
    efficiency = [trial['efficiency'] for trial in trials]
    evaluation_results = [trial['evaluation'] for trial in trials if trial['evaluation'] is not None]
    summaries = {'success': estimate([float(item['successful_construction']) for item in efficiency], binary=True)}
    for key in ('tfat_seconds', 'construction_seconds', 'human_minutes', 'estimated_onboarding_usd',
                'historical_runs', 'estimated_compute_usd', 'construction_cpu_seconds', 'tool_calls',
                'calibration_attempts', 'input_tokens', 'output_tokens', 'human_interventions'):
        summaries[key] = estimate([item[key] for item in efficiency if item[key] is not None])
    for key in ('nrmse', 'generalisation_nrmse'):
        summaries[key] = estimate([item[key] for item in evaluation_results if item[key] is not None])
    for component in ('physics', 'residual'):
        changes = []
        for trial in trials:
            masked = trial['matched_component_masks'].get(component)
            full = trial['evaluation']
            if masked and not masked['integrity_errors'] and masked['nrmse_without_component'] is not None and full and full['nrmse'] is not None:
                changes.append(masked['nrmse_without_component'] - full['nrmse'])
        summaries[f'without_{component}_minus_full_nrmse'] = estimate(changes)
    summaries['reward_gap'] = estimate([trial['reward_gap'] for trial in trials if trial['reward_gap'] is not None])
    return summaries


def _paired_reports(records: dict[str, list[dict]]) -> dict:
    def paired(left: str, right: str):
        by_seed = {trial['seed']: trial for trial in records[right]}
        return [(trial, by_seed[trial['seed']]) for trial in records[left] if trial['seed'] in by_seed]

    comparisons = []
    for left, right, contribution in (
        ('physics_only', 'automated_hybrid', 'residual'),
        ('ml_only', 'automated_hybrid', 'physics'),
        ('automated_hybrid', 'zero_shot_agentic', 'engineering agent'),
        ('zero_shot_agentic', 'rl_trained_agentic', 'RL post-training'),
    ):
        pairs = paired(left, right)
        errors = [a['evaluation']['nrmse'] - b['evaluation']['nrmse'] for a, b in pairs
                  if a['evaluation'] and b['evaluation'] and a['evaluation']['nrmse'] is not None
                  and b['evaluation']['nrmse'] is not None]
        comparisons.append({'left': left, 'right': right, 'contribution': contribution,
                            'comparison': 'standalone_arms',
                            'left_minus_right_final_nrmse': estimate(errors)})

    economic = {}
    for name in ('zero_shot_agentic', 'rl_trained_agentic'):
        comparisons_by_metric = {}
        successful = [(manual, agent) for manual, agent in paired('human_hybrid', name)
                      if manual['efficiency']['successful_construction'] and agent['efficiency']['successful_construction']]
        pairs = [(manual['efficiency'], agent['efficiency']) for manual, agent in successful]
        for label, metric in (('wall_clock_speedup', 'tfat_seconds'), ('human_labor_reduction_multiple', 'human_minutes'),
                              ('onboarding_cost_reduction_multiple', 'estimated_onboarding_usd')):
            ratios = [manual[metric] / agent[metric] for manual, agent in pairs
                      if manual[metric] is not None and agent[metric] is not None and agent[metric] > 0]
            comparisons_by_metric[label] = estimate(ratios)
        comparisons_by_metric['historical_run_reduction_fraction'] = estimate([
            1 - agent['historical_runs'] / manual['historical_runs'] for manual, agent in pairs
            if manual['historical_runs'] and agent['historical_runs'] is not None
        ])
        accuracy_deltas = [manual['evaluation']['nrmse'] - agent['evaluation']['nrmse'] for manual, agent in successful
                           if manual['evaluation']['nrmse'] is not None and agent['evaluation']['nrmse'] is not None]
        comparisons_by_metric['manual_minus_agent_final_nrmse'] = estimate(accuracy_deltas)
        comparisons_by_metric['agent_equal_or_better_accuracy_rate'] = estimate(
            [float(delta >= 0) for delta in accuracy_deltas], binary=True,
        )
        economic[name] = comparisons_by_metric
    return {'ablations': comparisons, 'economic_comparisons': economic}


def _cap_training(benchmark: data.Benchmark, cap: int) -> data.Benchmark:
    groups: dict[str, list[data.RawRun]] = {}
    for run in benchmark.public.training:
        groups.setdefault(run.equipment_id, []).append(run)
    ordered = tuple(group[index] for index in range(max(map(len, groups.values())))
                    for group in groups.values() if index < len(group))
    selected = ordered[:cap]
    allowed = {run.equipment_id for run in selected + benchmark.public.validation}
    specs = tuple(spec for spec in benchmark.public.specs if spec.equipment_id in allowed)
    return replace(benchmark, public=replace(benchmark.public, training=selected, specs=specs))


def run(*, seeds: tuple[int, ...], reward_config: evaluation.RewardConfig, rates: Rates,
        builders: dict[str, tuple[str, Builder]] | None = None, holdout_seed: int | None = None,
        recurrent_depth: int | None = None, token_budget: int | None = None, max_attempts: int = 6,
        training_run_cap: int | None = None) -> dict:
    if not seeds or len(set(seeds)) != len(seeds):
        raise ValueError('Provide distinct benchmark seeds.')
    if max_attempts < 1:
        raise ValueError('Max attempts must be positive.')
    if recurrent_depth is not None and not 1 <= recurrent_depth <= 5:
        raise ValueError('Recurrent depth must be from one to five.')
    if token_budget is not None and token_budget < 1:
        raise ValueError('Token budget must be positive.')
    if training_run_cap is not None and training_run_cap < 1:
        raise ValueError('Training run cap must be positive.')
    builders = builders or {}
    if builders.keys() - (BASELINES.keys() - set(BUILTINS)):
        raise ValueError('Supply builders for human_hybrid, zero_shot_agentic, or rl_trained_agentic.')
    records: dict[str, list[dict]] = {key: [] for key in BASELINES}
    manifests = []
    names = (*BUILTINS, *(name for name in BASELINES if name in builders))
    for index, seed in enumerate(seeds):
        benchmark = data.make_benchmark(seed, holdout_seed=holdout_seed)
        if training_run_cap is not None:
            benchmark = _cap_training(benchmark, training_run_cap)
        manifests.append({
            'seed': seed,
            'training_equipment': sorted({item.equipment_id for item in benchmark.public.training}),
            'available_training_runs': len(benchmark.public.training),
            'validation_equipment': sorted({item.equipment_id for item in benchmark.public.validation}),
            'acceptance_equipment': sorted({case.spec.equipment_id for case in benchmark.acceptance}),
            'final_equipment': sorted({case.spec.equipment_id for case in benchmark.final}),
            'acceptance_cases': len(benchmark.acceptance),
            'final_cases': len(benchmark.final),
        })
        # Rotate run order between seeds to distribute process warm-up overhead.
        for name in names[index % len(names):] + names[:index % len(names)]:
            builder_id, builder = builders.get(name, (None, None))
            records[name].append(_trial(name, benchmark, seed=seed, reward_config=reward_config, rates=rates,
                                        build=builder, builder_id=builder_id, recurrent_depth=recurrent_depth,
                                        token_budget=token_budget, max_attempts=max_attempts))
    return {
        'schema_version': 'sievance.twin_benchmark.v1',
        'configuration': {'seeds': seeds, 'holdout_fingerprint': sha256(str(holdout_seed).encode()).hexdigest()
                          if holdout_seed is not None else None, 'reward': asdict(reward_config),
                          'rates': asdict(rates), 'max_attempts': max_attempts,
                          'training_run_cap': training_run_cap},
        'dataset_manifests': manifests,
        'baselines': [
            {'name': name, 'label': label, 'trials': records[name], 'summary': _summary(records[name]),
             'availability': 'Measured' if records[name] else 'No human session or agent runtime was supplied.'}
            for name, label in BASELINES.items()
        ],
        **_paired_reports(records),
    }
