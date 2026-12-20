"""Run public construction episodes or grade a signed batch in a separate process."""

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import sys

from ..twin.__main__ import _write
from ..twin.curriculum_agent import AgentConfig
from ..twin.curriculum_provenance import SMOKE_KEY, attest
from ..twin.efficiency import Usage
from . import policy
from .episode import Episode, reference
from .grading import grade
from .rigs import public_task, RIGS


def emit(value):
    print(json.dumps(value, allow_nan=False), flush=True)


def interact(env):
    emit({'observation': env.observation()})
    while not env.closed:
        line = sys.stdin.readline(65537)
        if not line:
            break
        if len(line) > 65536:
            raise ValueError('Action exceeds 64 KiB.')
        try:
            action = json.loads(line)
        except ValueError:
            action = {}
        emit(asdict(env.step(action)))


def construct(args):
    settings = None
    if args.command == 'agent':
        settings = AgentConfig(args.endpoint, args.model, args.token_budget, args.recurrent_depth)
    rigs = (args.rig,) if args.command == 'interact' else args.rigs
    seeds = (args.seed,) if args.command == 'interact' else args.seeds
    if len(set(rigs)) != len(rigs) or len(set(seeds)) != len(seeds):
        raise ValueError('Use unique rigs and seeds.')
    trials, examples = [], []
    for rig in rigs:
        for seed in seeds:
            task = public_task(rig, seed)
            env = Episode(task)
            usage, error = Usage(), None
            try:
                if settings:
                    policy.run(env, settings, usage)
                elif args.command == 'interact':
                    interact(env)
                else:
                    reference(env, estimator=args.estimator)
            except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
                error = str(exc)
            record = env.finish()
            if not record['artifact'] and not error:
                error = 'No frozen artifact.'
            metrics = record['metrics']
            if args.command == 'interact':
                if args.manual:
                    metrics['human_interventions'] = len(record['actions'])
            else:
                metrics['human_interventions'] = 0
            if settings:
                metrics.update(runtime=asdict(settings), inference_calls=usage.inference_calls,
                               input_tokens=usage.input_tokens, output_tokens=usage.output_tokens,
                               metered_input_calls=usage.metered_input_calls,
                               metered_output_calls=usage.metered_output_calls, usage_events=usage.events)
            elif args.command == 'reference':
                metrics['provider_usd'] = 0.
            trials.append({**record, 'error': error, 'arm': args.command})
            if getattr(args, 'demonstrations', None) and not error:
                examples.extend(policy.demonstrations(task, record))
            emit({'rig': rig, 'seed': seed, 'frozen': bool(record['artifact']), 'error': error})
    if getattr(args, 'demonstrations', None):
        _write(args.demonstrations, ''.join(json.dumps(row, allow_nan=False) + '\n' for row in examples))
    return {'format': 'bench-batch-v1', 'trials': trials}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    ref = sub.add_parser('reference')
    agent = sub.add_parser('agent')
    client = sub.add_parser('interact')
    grader = sub.add_parser('grade')
    for command in (ref, agent, client, grader):
        command.add_argument('--output', type=Path, required=True)
        command.add_argument('--runner-key-file', type=Path, required=command == grader)
    for command in (ref, agent):
        command.add_argument('--rigs', nargs='+', choices=RIGS, default=tuple(RIGS))
        command.add_argument('--seeds', nargs='+', type=int, default=[1, 31, 53])
    ref.add_argument('--estimator', choices=('open', 'ekf'), default='open')
    ref.add_argument('--demonstrations', type=Path)
    agent.add_argument('--endpoint', required=True)
    agent.add_argument('--model', required=True)
    agent.add_argument('--token-budget', type=int, default=4096)
    agent.add_argument('--recurrent-depth', type=int)
    client.add_argument('--rig', choices=RIGS, required=True)
    client.add_argument('--seed', type=int, required=True)
    client.add_argument('--manual', action='store_true')
    grader.add_argument('--submission', type=Path, required=True)
    mode = grader.add_mutually_exclusive_group(required=True)
    mode.add_argument('--key-file', type=Path)
    mode.add_argument('--smoke', action='store_true')
    args = parser.parse_args(argv)
    try:
        paths = [p.resolve() for p in vars(args).values() if isinstance(p, Path)]
        if getattr(args, 'key_file', None):
            key_file = args.key_file.resolve()
            paths.append(key_file.with_name(key_file.name + '.submission.sha256'))
        if len(set(paths)) != len(paths):
            raise ValueError('Use distinct paths for keys, reports, submissions and demonstrations.')
        runner = args.runner_key_file.read_bytes() if args.runner_key_file else None
        if runner is not None and (len(runner) < 32 or runner == SMOKE_KEY):
            raise ValueError('Use a fresh runner key of at least 32 random bytes.')
        if args.command == 'grade':
            report = grade(json.loads(args.submission.read_text()), runner,
                           key_file=args.key_file.resolve() if args.key_file else None)
            emit({'mode': report['mode'], 'trials': len(report['trials']),
                  'accepted': sum(row['accepted'] for row in report['trials'])})
        else:
            report = construct(args)
            if runner is not None:
                report = attest(report, runner)
        _write(args.output, json.dumps(report, indent=2, allow_nan=False) + '\n')
        if any(row['error'] for row in report['trials']):
            raise ValueError('Construction errors recorded in the output.')
    except (ValueError, KeyError, TypeError, OSError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()
