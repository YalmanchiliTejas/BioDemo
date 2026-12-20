"""Connect a loopback language model to the public equipment construction episode."""

from dataclasses import asdict, dataclass
import json
from urllib.parse import urlsplit

from ..runtime_meter import check_response
from .agent_builder import _request
from .curriculum_episode import ConstructionEpisode
from .efficiency import Usage


SYSTEM = """Construct a digital twin for a synthetic water circuit. Fit data-driven or physical models using only
public historian runs. Preserve independent accuracy in hydraulic, thermal, and electrical targets. Use public
validation to select corrections by relationship. Submit one validated artifact. Reply with one JSON action object.

{"tool":"inspect"} shows the schema, equipment ratings, runs, and available corrections.
{"tool":"read","run_id":"..."} returns raw data. Use profile for coverage and plan for declared input schedules.
{"tool":"fit","family":"hybrid"} fits a model. Families include persistence, physics, ml, and hybrid.
For fit, optional run_ids limits fitting histories and ridge sets regularization. For hybrid, optional residuals
chooses the corrected relationships. An omitted residual list enables all supported corrections.
At levels 3–5 choose a nonempty subset. Each correction must improve its own normalized error by more than
0.005 against masking, a refit without it and the physics-only refit. Compare candidates before submitting.
{"tool":"validate","artifact_id":"..."} returns normalized public error by variable.
{"tool":"submit","artifact_id":"..."} freezes a validated model and ends the episode.
At Level 5, submit may include a decisions object with alert_threshold, per-domain overrides named
hydraulic_alert_threshold, thermal_alert_threshold and electrical_alert_threshold, trend_weight, probability_scale,
diagnostic_wait_s, and conclude_on_diagnostic. Practice on separate public cases with
{"tool":"practice","case_index":0,"subsystem":"hydraulic"} (indices 0 through 8). Then send
{"tool":"investigate","action":{"tool":"request","name":"check_reference_flow"}} or a nested wait
with optional seconds, rank with ranked_hypotheses and cited_sources, conclude with conclusion, or abstain.
Return to construction by concluding or abstaining. Submit decisions.investigation_rules as an ordered list
of single-use rules with an action and optional subsystem, direction (negative or nonnegative), after_s,
evidence_request or evidence_contains conditions. Rank rules may use cite_released="matching" to cite
released evidence. The evaluator replays those rules on unseen alerts. Omission runs the reference investigator.
Observe remaining steps, fit limits and legal tools after each action."""


@dataclass(frozen=True)
class AgentConfig:
    endpoint: str
    model: str
    output_token_budget: int
    recurrent_depth: int | None = None

    def __post_init__(self):
        address = urlsplit(self.endpoint)
        if (address.scheme != 'http' or address.hostname not in {'127.0.0.1', '::1', 'localhost'}
                or address.path not in ('', '/') or address.query or address.fragment or address.username is not None):
            raise ValueError('Use a loopback model server base URL.')
        if self.output_token_budget < 1 or (self.recurrent_depth is not None and self.recurrent_depth < 1):
            raise ValueError('Provide a positive token budget and recurrent depth.')


def run(episode: ConstructionEpisode, settings: AgentConfig, *, seed: int, usage: Usage) -> None:
    endpoint = settings.endpoint.rstrip('/')
    if settings.recurrent_depth is not None:
        metadata = _request(f'{endpoint}/server_info')
        if (metadata.get('inkling2_loop_num_passes') != settings.recurrent_depth
                or (metadata.get('served_model_name') or metadata.get('model_path')) != settings.model):
            raise ValueError('Model server metadata does not match the requested checkpoint and recurrent depth.')
        usage.events.append({'checkpoint': metadata.get('model_path'), 'revision': metadata.get('revision'),
                             'recurrent_depth': settings.recurrent_depth, 'runtime': metadata.get('version')})
    budget = settings.output_token_budget
    messages = [{'role': 'system', 'content': SYSTEM},
                {'role': 'user', 'content': json.dumps(episode.observation())}]
    usage.record(human_minutes=0, human_interventions=0)
    while not episode.closed and budget > 0:
        cap = min(1024, budget)
        response = _request(f'{endpoint}/v1/chat/completions', {
            'model': settings.model, 'messages': messages, 'temperature': 0.2,
            'max_tokens': cap, 'seed': (seed + episode.steps) % (2**32),
            'response_format': {'type': 'json_object'},
        })
        billing = response.get('usage') or {}
        tokens = billing.get('completion_tokens')
        usage.record_inference(input_tokens=billing.get('prompt_tokens'), output_tokens=tokens)
        execution = check_response(response, maximum=cap, depth=settings.recurrent_depth, require_tokens=True)
        if execution is not None:
            usage.events.append({'runtime_execution': asdict(execution), 'requested_cap': cap})
        budget -= tokens
        response_text = response['choices'][0]['message']['content']
        messages.append({'role': 'assistant', 'content': response_text})
        try:
            action = json.loads(response_text)
        except (TypeError, ValueError):
            action = {}
        transition = episode.step(action)
        messages.append({'role': 'user', 'content': json.dumps(asdict(transition), allow_nan=False)})
    if episode.submission is None:
        raise ValueError('The agent ended or exhausted its budget without submitting a validated artifact.')
