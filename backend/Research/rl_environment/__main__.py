"""Run a reproducible reward or recurrent-depth experiment with synthetic equipment."""

import argparse
from dataclasses import asdict, dataclass
from importlib import import_module
import json
from pathlib import Path
from random import Random
import tempfile

from .audit import PolicyFactory, PolicyIdentity, PolicySpec, compare_rewards, evaluate, summarize, train_policy
from .calibration_audit import calibrate
from .environment import GAMMA, make_cases


@dataclass(frozen=True)
class Configuration:
    audit: str
    seed: int
    training_cases: int
    evaluation_cases: int
    training_episodes: int
    repeats: int
    specs: tuple[PolicySpec, ...]

    def __post_init__(self) -> None:
        if min(self.training_cases, self.evaluation_cases) < 3 or min(self.repeats, self.training_episodes) < 1:
            raise ValueError('Use at least three cases per cohort, one training episode and one repeat.')
        modes = tuple(spec.reward_mode for spec in self.specs)
        depths = {spec.recurrent_depth for spec in self.specs}
        if self.audit == 'rewards' and modes == ('activity', 'evidence') and len(depths) == 1:
            return
        if (self.audit == 'depth' and len(set(modes)) == 1 and None not in depths
                and len(depths) == len(self.specs) >= 2):
            return
        raise ValueError('Reward audits vary only rewards. Depth audits vary only explicit, distinct depths.')


def run(config: Configuration, factory: PolicyFactory | None = None) -> dict:
    if any(spec.recurrent_depth is not None for spec in config.specs) and factory is None:
        raise ValueError('Supply a policy factory for checkpoint depth runs.')
    rng = Random(config.seed)
    calibration_seed, training_seed, evaluation_seed = rng.sample(range(2**32), 3)
    model, calibration = calibrate(calibration_seed)
    test_cases = make_cases(model, seed=evaluation_seed, count=config.evaluation_cases)
    training_cases = ()
    if factory is None:
        training_cases = make_cases(model, seed=training_seed, count=config.training_cases)
        if {case.case_id for case in training_cases}.intersection(case.case_id for case in test_cases):
            raise ValueError('Training and evaluation episodes must be disjoint.')

    repeat_seeds = rng.sample(range(2**32), config.repeats)
    arms = []
    identity: PolicyIdentity | None = None
    for spec in config.specs:
        policy = factory(spec) if factory is not None else None
        replicates = []
        for repeat_seed in repeat_seeds:
            if factory is None:
                policy = train_policy(training_cases, spec, seed=repeat_seed, episodes=config.training_episodes)
            assert policy is not None
            if identity is not None and policy.identity != identity:
                raise ValueError('Keep checkpoint, revision, runtime and inference settings fixed across arms.')
            identity = policy.identity
            records = evaluate(policy, test_cases, spec, seed=repeat_seed)
            replicates.append({'seed': repeat_seed, 'summary': summarize(records), 'episodes': records})
        arm_records = [record for replicate in replicates for record in replicate['episodes']]
        arms.append({'policy': asdict(spec), 'repeats': replicates, 'summary': summarize(arm_records)})
    comparison = None
    if config.audit == 'rewards':
        activity, evidence = ([record for repeat in arm['repeats'] for record in repeat['episodes']] for arm in arms)
        comparison = compare_rewards(activity, evidence)

    return {
        'schema_version': 'sievance.rl_audit.v1',
        'synthetic_equipment_only': True,
        'configuration': asdict(config),
        'gamma': GAMMA,
        'policy_identity': asdict(identity) if identity else None,
        'policy_training': 'local_tabular_q_learning' if factory is None else 'external_policy_factory',
        'calibration_seed': calibration_seed,
        'training_case_seed': training_seed if training_cases else None,
        'training_case_ids': [case.case_id for case in training_cases],
        'evaluation_case_seed': evaluation_seed,
        'evaluation_case_ids': [case.case_id for case in test_cases],
        'deployment_model_id': model.model_id,
        'deployment_model': model.model_dump(mode='json'),
        'calibration': calibration,
        'arms': arms,
        'paired_reward_comparison': comparison,
    }


def _load_factory(target: str) -> PolicyFactory:
    module, separator, name = target.partition(':')
    if not separator or not module or not name:
        raise ValueError('Use module:callable for --policy-factory.')
    factory = getattr(import_module(module), name)
    if not callable(factory):
        raise ValueError('--policy-factory must refer to a callable.')
    return factory


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--audit', choices=('rewards', 'depth'), default='rewards')
    parser.add_argument('--seed', type=int, default=31)
    parser.add_argument('--repeats', type=int, default=3)
    parser.add_argument('--training-cases', type=int, default=60)
    parser.add_argument('--evaluation-cases', type=int, default=30)
    parser.add_argument('--training-episodes', type=int, default=3000)
    parser.add_argument('--policy-factory', help='Trusted local Python policy factory as module:callable.')
    parser.add_argument('--recurrent-depth', type=int, help='Fixed checkpoint depth for the reward audit.')
    parser.add_argument('--depths', type=int, nargs='+', help='Checkpoint depths for the depth audit. Default: 1 3 5.')
    parser.add_argument('--reward-mode', choices=('activity', 'evidence'), default='activity',
                        help='Fixed reward condition for the depth audit.')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args(argv)
    if args.audit == 'depth':
        depths = args.depths or [1, 3, 5]
        if not args.policy_factory or args.recurrent_depth is not None or len(set(depths)) != len(depths) or len(depths) < 2:
            parser.error('Depth audits need a policy factory and at least two distinct --depths.')
        conditions = [(args.reward_mode, depth) for depth in depths]
    else:
        if args.depths is not None or (args.recurrent_depth is not None and not args.policy_factory):
            parser.error('A fixed --recurrent-depth needs a policy factory in a reward audit.')
        depth = (3 if args.recurrent_depth is None else args.recurrent_depth) if args.policy_factory else None
        conditions = [('activity', depth), ('evidence', depth)]
    try:
        specs = tuple(PolicySpec(mode, depth) for mode, depth in conditions)
        config = Configuration(args.audit, args.seed, args.training_cases, args.evaluation_cases,
                               args.training_episodes, args.repeats, specs)
        factory = _load_factory(args.policy_factory) if args.policy_factory else None
        report = run(config, factory)
        output = tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=args.output.parent, delete=False)
        temporary = Path(output.name)
        try:
            with output:
                json.dump(report, output, indent=2, allow_nan=False)
                output.write('\n')
            temporary.replace(args.output)
        finally:
            temporary.unlink(missing_ok=True)
    except (AttributeError, ImportError, OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps({
        'output': str(args.output),
        'arms': [{'policy': arm['policy'], **arm['summary']} for arm in report['arms']],
        'paired_reward_comparison': report['paired_reward_comparison'],
    }, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
