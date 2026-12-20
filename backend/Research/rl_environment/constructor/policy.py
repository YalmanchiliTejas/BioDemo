"""Small, text-completion policy interface. Supplied demonstrations contain public data only."""

from dataclasses import asdict
import json

from ..runtime_meter import check_response
from ..twin.agent_builder import _request


INSTRUCTIONS = """Build a model for the synthetic bench. Emit one JSON action on one line.
inspect returns the drawing, ports and state vocabulary. catalog lists equations. read needs batch and optional start.
audit needs audit={u:command tag,d:load tag,x:[storage state,rate state,drive state],y:[storage tag,rate tag],
sparse:tag,relay:tag,phases:[phase names in order],lead:0 or 1}. Use the manual and clock.
assemble needs assembly={storage:id,balance:id,restoring:id,loss:id,drive:id} using catalog keys.
calibrate fits loss by default. Optional fit.free is a list of loss, extra_loss or drive_tau_s.
To fix loss remove it from free and supply fit.fixed_loss. Optional batches selects at least 3 IDs.
triage refits leaving each batch out. For alignment repeat audit with corrected lead, for structure repeat assemble.
hybridize kind serial fits rate-dependent resistance, bounded fits a saturating loss, joint fits both together.
Use varied commands. Prefer one term unless masking and refitting without each term worsens every output by
more than 0.005 normalized RMSE. Insufficient evidence means simplify or change batches and recalibrate.
Optional estimator method ekf or open.
Before freeze, read a fitted public batch across release (start 53). freeze submits. Maximize undiscounted reward. Every action costs effort. Only validated models can pass.
Example action: {"tool":"inspect"}"""


def compact(observation):
    result = observation.get('result')
    if not result or 'folds' not in result:
        return observation
    if 'contributions' in result:
        result = {**result, 'contributions': {
            term: {key: gains[key] for key in ('mask', 'refit')}
            for term, gains in result['contributions'].items()}}
    return {**observation, 'result': {**result, 'folds': [
        {'held': f['held'], 'nrmse': f['nrmse'], 'failures': f['fit']['failures']} for f in result['folds']]}}


def prompt(memory, observation):
    return INSTRUCTIONS + '\nContext ' + json.dumps(memory, separators=(',', ':')) + '\nObservation ' + json.dumps(
        compact(observation), separators=(',', ':')) + '\nAction '


def remember(memory, action, observation):
    if observation['error']:
        return
    tool = action['tool']
    if tool in ('inspect', 'catalog'):
        memory[tool] = observation['result']
    elif tool in ('audit', 'assemble', 'calibrate', 'hybridize', 'estimator'):
        order = ('audit', 'assemble', 'calibrate', 'hybridize', 'estimator')
        for key in order[order.index(tool):]:
            memory.pop(key, None)
        memory[tool] = action


def run(env, settings, usage):
    endpoint = settings.endpoint.rstrip('/')
    budget = settings.output_token_budget
    memory = {}
    observation = env.observation()
    if settings.recurrent_depth is not None:
        metadata = _request(endpoint + '/server_info')
        if (metadata.get('inkling2_loop_num_passes') != settings.recurrent_depth
                or (metadata.get('served_model_name') or metadata.get('model_path')) != settings.model):
            raise ValueError('Model server metadata differs from the requested checkpoint or depth.')
    while not env.closed and budget > 0:
        cap = min(384, budget)
        response = _request(endpoint + '/v1/completions', {
            'model': settings.model, 'prompt': prompt(memory, observation), 'max_tokens': cap,
            'temperature': .2, 'stop': ['\n'], 'seed': env.task.seed + len(env.trace)})
        billing = response.get('usage') or {}
        tokens = billing.get('completion_tokens')
        usage.record_inference(input_tokens=billing.get('prompt_tokens'), output_tokens=tokens)
        execution = check_response(response, maximum=cap, depth=settings.recurrent_depth, require_tokens=True)
        if execution is not None:
            usage.events.append({'execution': asdict(execution)})
        budget -= tokens
        try:
            action = json.loads(response['choices'][0]['text'])
        except (TypeError, ValueError):
            action = {}
        observation = env.step(action).observation
        remember(memory, action, observation)
    if env.submission is None:
        raise ValueError('The policy exhausted its budget without a model.')


def demonstrations(task, trial):
    from .episode import Episode

    env = Episode(task, max_steps=trial['max_steps'])
    observation = env.observation()
    memory = {}
    for step in trial['actions']:
        action = step['request']
        context = prompt(memory, observation)
        transition = env.step(action)
        if any(env.trace[-1][key] != step[key] for key in ('result_digest', 'error')):
            raise ValueError('Demonstration replay mismatch.')
        observation = transition.observation
        remember(memory, action, observation)
        yield {'rig': task.rig, 'seed': task.seed, 'prompt': context, 'action': action,
               'reward': step['reward'], 'terminated': transition.terminated, 'truncated': transition.truncated}
