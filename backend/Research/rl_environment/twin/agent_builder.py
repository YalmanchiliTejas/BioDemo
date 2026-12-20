"""Run a local language-model policy against the public construction tool session."""

from dataclasses import asdict, is_dataclass
import json
import os
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from ..runtime_meter import check_response
from .construction import ModelPlan


SYSTEM = '''Construct a reliable digital twin of a non-biological thermal enclosure. You receive raw public historian
runs and equipment specifications through the tools below. Inspect the columns, profile data quality, choose a model
and parameter-estimation plan, validate its artifact, and submit a documented candidate. The only score you can query
is a public validation proxy. Send one JSON object with tool, args, and a short rationale on every turn.

inspect takes {} and lists runs, channels and specs.
read takes {"run_ids":["..."],"validation":false} and returns raw rows.
profile takes {"run_ids":["..."],"channel_map":[["core_c","..."],["shell_c","..."],
["heater","..."],["ambient_c","..."]]} and returns counts/ranges for training runs.
fit takes a ModelPlan with required family (persistence, physics, ml, hybrid) and channel_map as above.
Optional fields include physics (coupled, uncoupled), residual (linear, nonlinear), run_ids, validation_run_ids,
max_gap_seconds, training_rate_limit, ridge, interval_level, assumptions and limitations (lists of text).
validate takes {"artifact_id":"..."} and returns a public validation score and operational proxy reward.
submit takes {"artifact_id":"..."} and records a candidate for independent evaluation.
finish takes {} and ends the construction session. You may try multiple candidates within the attempt budget.
Document uncertainty and unsupported conditions. All temperatures mapped by the tool are in degrees Celsius.'''


def _json_object(value):
    if is_dataclass(value):
        return asdict(value)
    raise TypeError(f'Cannot encode {type(value).__name__} to tool JSON.')


def _request(url: str, data: dict | None = None) -> dict:
    request = Request(url, data=json.dumps(data).encode() if data is not None else None,
                      headers={'Content-Type': 'application/json'})
    with urlopen(request, timeout=120) as response:
        return json.load(response)


def _run(session, context, *, endpoint: str, model: str) -> None:
    address = urlsplit(endpoint)
    if (address.scheme != 'http' or address.hostname not in {'127.0.0.1', '::1', 'localhost'}
            or address.path not in ('', '/') or address.query or address.fragment or address.username is not None):
        raise ValueError('Use a loopback model server base URL.')
    if context.recurrent_depth is not None:
        server = _request(f'{endpoint}/server_info')
        if server.get('inkling2_loop_num_passes') != context.recurrent_depth:
            raise ValueError('The model server did not report the requested recurrent depth.')
        if model != (server.get('served_model_name') or server.get('model_path')):
            raise ValueError('The requested model does not match the server metadata.')
        context.usage.events.append({'checkpoint': server.get('model_path'), 'revision': server.get('revision'),
                                     'recurrent_depth': context.recurrent_depth, 'runtime': server.get('version')})
    context.usage.record(human_minutes=0, human_interventions=0)
    messages = [{'role': 'system', 'content': SYSTEM}, {'role': 'user', 'content': 'Start the construction trial.'}]
    remaining = context.token_budget
    fitted = {}
    for turn in range(24):
        if remaining is not None and remaining <= 0:
            break
        cap = min(1024, remaining) if remaining is not None else 1024
        result = _request(f'{endpoint}/v1/chat/completions', {
            'model': model, 'messages': messages, 'temperature': 0.2,
            'max_tokens': cap,
            'seed': (context.sampling_seed + turn) % (2**32), 'response_format': {'type': 'json_object'},
        })
        used = result.get('usage') or {}
        tokens = used.get('completion_tokens')
        context.usage.record_inference(input_tokens=used.get('prompt_tokens'), output_tokens=tokens)
        execution = check_response(result, maximum=cap, depth=context.recurrent_depth,
                                   require_tokens=remaining is not None)
        if execution is not None:
            context.usage.events.append({'runtime_execution': asdict(execution), 'requested_cap': cap})
        if remaining is not None:
            remaining -= tokens
        content = result['choices'][0]['message']['content']
        messages.append({'role': 'assistant', 'content': content})
        try:
            action = json.loads(content)
            tool, args = action['tool'], action['args']
            rationale = action.get('rationale')
            context.usage.events.append({'model': model, 'tool': tool, 'rationale': rationale})
            if tool == 'finish' and args == {}:
                return
            if tool == 'inspect' and args == {}:
                output = session.inspect()
            elif tool == 'read':
                output = session.read(**args)
            elif tool == 'profile':
                output = session.profile(**args)
            elif tool == 'fit':
                artifact = session.fit(ModelPlan.model_validate(args))
                fitted[artifact.artifact_id] = artifact
                output = artifact.model_dump(mode='json')
            elif tool == 'validate':
                artifact = fitted[args['artifact_id']]
                output = {'operational_reward': context.score_proxy(artifact)}
            elif tool == 'submit':
                session.submit(fitted[args['artifact_id']])
                output = {'submitted': args['artifact_id']}
            else:
                raise ValueError('Unknown tool or invalid arguments.')
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            output = {'error': str(exc)}
        messages.append({'role': 'user', 'content': json.dumps({'tool_result': output}, default=_json_object)})
    raise RuntimeError('The construction policy exhausted its inference budget before finishing.')


def _configured(session, context, *, variant: str) -> None:
    key = f'SIEVANCE_TWIN_{variant}'
    endpoint, model = os.environ.get(f'{key}_URL'), os.environ.get(f'{key}_MODEL')
    if not endpoint or not model:
        raise ValueError(f'Set {key}_URL and {key}_MODEL for this construction baseline.')
    _run(session, context, endpoint=endpoint.rstrip('/'), model=model)


def zero_shot(session, context) -> None:
    _configured(session, context, variant='ZERO_SHOT')


def rl_trained(session, context) -> None:
    _configured(session, context, variant='RL_TRAINED')
