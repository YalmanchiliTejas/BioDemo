"""Benchmark construction of synthetic thermal equipment twins."""

import argparse
from importlib import import_module
import json
from pathlib import Path
import tempfile

from .dashboard import render
from .efficiency import Rates
from .evaluation import RewardConfig
from .experiment import BUILTINS, BASELINES, Builder, run


def _builder(specification: str) -> tuple[str, tuple[str, Builder]]:
    arm, separator, target = specification.partition('=')
    module, colon, name = target.partition(':')
    if not separator or not colon or not module or not name or arm not in BASELINES.keys() - set(BUILTINS):
        raise ValueError('Use --builder human_hybrid=module:callable, zero_shot_agentic or rl_trained_agentic.')
    callback = getattr(import_module(module), name)
    if not callable(callback):
        raise ValueError('A builder must name a callable.')
    return arm, (target, callback)


def _write(path: Path, content: str) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, mode='w', encoding='utf-8', delete=False) as output:
        temporary = Path(output.name)
        try:
            output.write(content)
            output.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seeds', nargs='+', type=int, default=[31, 53, 73, 97, 109])
    parser.add_argument('--reward-config', type=Path, help='Optional JSON object overriding RewardConfig fields.')
    parser.add_argument('--holdout-key-file', type=Path, help='Evaluator-only file containing a private integer seed.')
    parser.add_argument('--cpu-hour-usd', type=float, help='Assumed rate for local process CPU time.')
    parser.add_argument('--human-hour-usd', type=float, help='Assumed hourly rate for recorded engineering time.')
    parser.add_argument('--builder', action='append', default=[], help='Trusted public-session adapter as arm=module:callable.')
    parser.add_argument('--recurrent-depth', type=int, help='Fixed depth request passed to external builders.')
    parser.add_argument('--token-budget', type=int, help='Fixed inference budget request passed to external builders.')
    parser.add_argument('--max-attempts', type=int, default=6)
    parser.add_argument('--training-run-cap', type=int, help='Limit available raw fitting runs per trial for all arms.')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--dashboard', type=Path, help='HTML output location. Defaults to the JSON path with .html.')
    args = parser.parse_args(argv)
    dashboard = args.dashboard or args.output.with_suffix('.html')
    try:
        if dashboard.resolve() == args.output.resolve():
            raise ValueError('Choose distinct destinations for JSON and HTML.')
        if not dashboard.parent.is_dir() or not args.output.parent.is_dir():
            raise ValueError('Output directories must exist before running the benchmark.')
        config = RewardConfig(**json.loads(args.reward_config.read_text())) if args.reward_config else RewardConfig()
        holdout_seed = int(args.holdout_key_file.read_text().strip()) if args.holdout_key_file else None
        if holdout_seed is not None and holdout_seed < 0:
            raise ValueError('Use a nonnegative private holdout seed.')
        builders = dict(_builder(item) for item in args.builder)
        if len(builders) != len(args.builder):
            raise ValueError('Provide one builder per arm.')
        report = run(seeds=tuple(args.seeds), reward_config=config, rates=Rates(args.cpu_hour_usd, args.human_hour_usd),
                     builders=builders, holdout_seed=holdout_seed, recurrent_depth=args.recurrent_depth,
                     token_budget=args.token_budget, max_attempts=args.max_attempts, training_run_cap=args.training_run_cap)
        report_text = json.dumps(report, indent=2, allow_nan=False) + '\n'
        _write(args.output, report_text)
        _write(dashboard, render(report))
    except (AttributeError, ImportError, OSError, TypeError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps({
        'report': str(args.output),
        'dashboard': str(dashboard),
        'baselines': {arm['name']: {'trials': len(arm['trials']), 'accepted': sum(
            trial['efficiency']['successful_construction'] for trial in arm['trials'])} for arm in report['baselines']},
    }, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
