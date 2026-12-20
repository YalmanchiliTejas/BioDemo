"""Construct and grade multi-domain equipment twins using synthetic historian data."""

import argparse
from dataclasses import asdict
import json
from math import isfinite
from pathlib import Path
import subprocess
import sys
from secrets import token_bytes
from tempfile import NamedTemporaryFile

from .__main__ import _write
from . import curriculum_agent
from .curriculum_episode import ConstructionEpisode, reference
from .curriculum_grading import SUBMISSION_FORMAT, grade
from .curriculum_plant import make_task
from .curriculum_provenance import attest, authenticate, bind_holdout
from .efficiency import Usage


FAMILIES = ('persistence', 'physics', 'ml', 'hybrid')
MODULE = 'backend.Research.rl_environment.twin.curriculum'


def _trial(episode, *, seed, arm, rate, error=None):
    record = episode.finish()
    metrics = record['metrics']
    cpu_cost = metrics['process_cpu_seconds'] * rate / 3600 if rate is not None else None
    metrics['estimated_cpu_usd'] = cpu_cost
    metrics['cpu_hour_usd'] = rate
    provider_cost = metrics['provider_usd']
    metrics['estimated_total_compute_usd'] = (
        cpu_cost + provider_cost if cpu_cost is not None and provider_cost is not None else None)
    return {'level': episode.task.level, 'seed': seed, 'arm': arm, 'construction_error': error, **record}


def _write_json(path, payload):
    _write(path, json.dumps(payload, indent=2, allow_nan=False) + '\n')


def _freeze(path, rows, runner_key):
    trials = [attest(row, runner_key) for row in rows] if runner_key is not None else rows
    _write_json(path, {'format': SUBMISSION_FORMAT, 'trials': trials})


def _construct(args, output):
    rows = []
    if len(set(args.levels)) != len(args.levels) or len(set(args.seeds)) != len(args.seeds):
        raise ValueError('Levels and seeds must be unique.')
    if args.families and len(set(args.families)) != len(args.families):
        raise ValueError('Families must be unique.')
    for level in args.levels:
        for index, seed in enumerate(args.seeds):
            task = make_task(level, seed)
            families = args.families or ('persistence', 'physics', 'ml', 'hybrid')
            offset = index % len(families)
            for family in families[offset:] + families[:offset]:
                episode = ConstructionEpisode(task, max_steps=args.max_steps, max_fits=args.max_fits, automated=True)
                error = None
                try:
                    reference(episode, family)
                except (ArithmeticError, RuntimeError, ValueError) as exc:
                    error = str(exc)
                rows.append(_trial(episode, seed=seed, arm=family, rate=args.cpu_hour_usd, error=error))
    _freeze(output, rows, args.runner_key)


def _emit(value):
    print(json.dumps(value, allow_nan=False), flush=True)


def _interact(args):
    episode = ConstructionEpisode(make_task(args.level, args.seed), max_steps=args.max_steps, max_fits=args.max_fits)
    _emit({'observation': episode.observation()})
    while not episode.closed:
        line = sys.stdin.readline(65537)
        if not line:
            break
        if len(line) > 65536:
            raise ValueError('JSON actions must fit in 64 KiB.')
        try:
            action = json.loads(line)
        except ValueError:
            action = {}
        _emit(asdict(episode.step(action)))
    record = _trial(episode, seed=args.seed, arm=args.arm, rate=args.cpu_hour_usd)
    if args.manual:
        record['metrics']['human_interventions'] = len(record['actions'])
        record['metrics']['human_intervention_source'] = 'declared_manual_json_client'
    _freeze(args.output, [record], args.runner_key)
    _emit({'submission_written': str(args.output), 'submitted': record['artifact'] is not None})


def _agent(args):
    settings = curriculum_agent.AgentConfig(args.endpoint, args.model, args.token_budget, args.recurrent_depth)
    rows = []
    if len(set(args.levels)) != len(args.levels) or len(set(args.seeds)) != len(args.seeds):
        raise ValueError('Levels and seeds must be unique.')
    for level in args.levels:
        for seed in args.seeds:
            episode = ConstructionEpisode(make_task(level, seed), max_steps=args.max_steps, max_fits=args.max_fits)
            usage, error = Usage(), None
            try:
                curriculum_agent.run(episode, settings, seed=seed, usage=usage)
            except (AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError) as exc:
                error = str(exc)
            row = _trial(episode, seed=seed, arm=args.arm, rate=args.cpu_hour_usd, error=error)
            row['runtime'] = {'model': settings.model, 'output_token_budget': settings.output_token_budget,
                              'requested_recurrent_depth': settings.recurrent_depth}
            row['metrics'].update({
                'human_interventions': usage.human_interventions, 'human_minutes': usage.human_minutes,
                'input_tokens': usage.input_tokens, 'output_tokens': usage.output_tokens, 'inference_calls': usage.inference_calls,
                'input_token_metering_coverage': usage.metered_input_calls / usage.inference_calls if usage.inference_calls else None,
                'output_token_metering_coverage': usage.metered_output_calls / usage.inference_calls if usage.inference_calls else None,
                'runtime_usage_events': usage.events,
            })
            rows.append(row)
            _freeze(args.output, rows, args.runner_key)
            _emit({'level': level, 'seed': seed, 'submitted': row['artifact'] is not None, 'error': error})


def _grade(args):
    paths = [*(path.resolve() for path in args.submission), args.output.resolve()]
    if args.key_file is not None:
        key_file = args.key_file.resolve()
        paths.extend((key_file, key_file.with_name(key_file.name + '.submission.sha256')))
    if args.runner_key_file is not None:
        paths.append(args.runner_key_file.resolve())
    if len(set(paths)) != len(paths):
        raise ValueError('Choose distinct files for input, output and evaluator key.')
    key = args.key_file.read_bytes() if args.key_file is not None else None
    batches = [json.loads(path.read_text()) for path in args.submission]
    if any(batch.get('format') != SUBMISSION_FORMAT for batch in batches):
        raise ValueError('Each submission file must be a frozen construction batch.')
    batch = {'format': SUBMISSION_FORMAT, 'trials': [row for item in batches for row in item['trials']]}
    if key is not None:
        if len(key) < 32 or not batch['trials']:
            raise ValueError('Private grading needs a nonempty batch and at least 32 bytes of key material.')
        authenticate(batch['trials'], args.runner_key, key)
        bind_holdout(key_file, batch)
    report = grade(batch, key=key, runner_key=args.runner_key, development=args.development, smoke=args.smoke)
    _write_json(args.output, report)
    _emit({'report': str(args.output), 'mode': report['mode'], 'trials': len(report['trials']),
           'construction_errors': sum(row['construction_error'] is not None for row in report['trials']),
           'submission_integrity_errors': sum(bool(row.get('submission_integrity_error')) for row in report['trials']),
           'accepted': sum(row['accepted'] for row in report['trials'])})


def _smoke(args):
    args.output_dir.mkdir(parents=True, exist_ok=True)
    frozen = args.output_dir / 'levels-2-5-submissions.json'
    report = args.output_dir / 'levels-2-5-report.json'
    with NamedTemporaryFile() as runner:
        args.runner_key = token_bytes(32)
        runner.write(args.runner_key)
        runner.flush()
        _construct(args, frozen)
        subprocess.run([sys.executable, '-m', MODULE, 'grade', '--smoke', '--submission', str(frozen),
                        '--runner-key-file', runner.name, '--output', str(report)], check=True)
    if not args.skip_level_one:
        legacy = [sys.executable, '-m', 'backend.Research.rl_environment.twin',
                  '--seeds', *(str(seed) for seed in args.seeds),
                  '--output', str(args.output_dir / 'level-1-report.json')]
        if args.cpu_hour_usd is not None:
            legacy += ['--cpu-hour-usd', str(args.cpu_hour_usd)]
        subprocess.run(legacy, check=True)
    trials = json.loads(report.read_text())['trials']
    if any(row['construction_error'] or row.get('submission_integrity_error')
           or any(not cohort['fidelity']['integrity_passed'] for cohort in row['cohorts'].values())
           for row in trials):
        raise ValueError(f'Smoke run found construction or integrity errors. See {report}.')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    construct = commands.add_parser('construct', help='Freeze submissions from local reference policies.')
    interact = commands.add_parser('interact', help='Run one public construction episode over JSON lines.')
    agent = commands.add_parser('agent', help='Evaluate a language model over a loopback inference endpoint.')
    grader = commands.add_parser('grade', help='Grade frozen submissions in an evaluator process.')
    smoke = commands.add_parser('smoke', help='Run the existing thermal benchmark and the synthetic curriculum locally.')
    for command in (construct, interact, agent, smoke):
        command.add_argument('--max-steps', type=int, default=30)
        command.add_argument('--max-fits', type=int, default=8)
        command.add_argument('--cpu-hour-usd', type=float)
    for command in (construct, agent, smoke):
        command.add_argument('--levels', type=int, nargs='+', choices=range(2, 6), default=(2, 3, 4, 5))
        command.add_argument('--seeds', type=int, nargs='+', default=(31,))
    for command in (construct, smoke):
        command.add_argument('--families', nargs='+', choices=FAMILIES)
    interact.add_argument('--level', type=int, choices=range(2, 6), required=True)
    interact.add_argument('--seed', type=int, required=True)
    interact.add_argument('--arm', default='external_policy')
    interact.add_argument('--manual', action='store_true', help='Count each action as a manual operator intervention.')
    agent.add_argument('--endpoint', required=True)
    agent.add_argument('--model', required=True)
    agent.add_argument('--arm', required=True)
    agent.add_argument('--token-budget', type=int, default=8192)
    agent.add_argument('--recurrent-depth', type=int)
    for command in (construct, interact, agent, grader):
        command.add_argument('--output', type=Path, required=True)
        command.add_argument('--runner-key-file', type=Path, help='Trusted construction runner key for signing or verifying trials.')
    grader.add_argument('--submission', type=Path, nargs='+', required=True)
    mode = grader.add_mutually_exclusive_group(required=True)
    mode.add_argument('--key-file', type=Path, help='Path readable only by the evaluator. Use at least 32 random bytes.')
    mode.add_argument('--development', action='store_true', help='Expose reproducible development scores for policy training.')
    mode.add_argument('--smoke', action='store_true', help='Use the public fixture key and label the report as a smoke test.')
    smoke.add_argument('--output-dir', type=Path, required=True)
    smoke.add_argument('--skip-level-one', action='store_true')
    args = parser.parse_args(argv)
    try:
        rate = getattr(args, 'cpu_hour_usd', None)
        if rate is not None and (not isfinite(rate) or rate < 0):
            raise ValueError('Specify a finite nonnegative CPU hourly rate.')
        output = getattr(args, 'output', None)
        runner_file = getattr(args, 'runner_key_file', None)
        if runner_file is not None and runner_file.resolve() == output.resolve():
            raise ValueError('Choose distinct files for the runner key and output.')
        args.runner_key = runner_file.read_bytes() if runner_file is not None else None
        if args.runner_key is not None and len(args.runner_key) < 32:
            raise ValueError('Provide at least 32 random bytes for the runner key.')
        if output is not None and not output.parent.is_dir():
            raise ValueError('Create the output directory before starting.')
        if args.command == 'construct':
            _construct(args, args.output)
        elif args.command == 'interact':
            _interact(args)
        elif args.command == 'agent':
            _agent(args)
        elif args.command == 'grade':
            _grade(args)
        else:
            _smoke(args)
    except (KeyError, OSError, TypeError, ValueError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
