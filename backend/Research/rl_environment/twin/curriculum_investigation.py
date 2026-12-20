"""Causal Level 5 investigation episodes and JSON decision rules."""

from bisect import bisect_right
from dataclasses import asdict, dataclass, replace
from statistics import mean
from typing import Annotated, Literal

from pydantic import Field, FiniteFloat, StringConstraints, TypeAdapter, ValidationError, model_validator
from sievance_calibration.data import Contract

from .curriculum_decisions import InformationRequest, Investigation, available_evidence, evaluate_investigation
from .curriculum_types import Case


# For each subsystem, the instrument and standard checks for its negative and positive signatures.
DIAGNOSTICS = {
    'hydraulic': ('outlet_lpm', ('outlet_restriction', 'inspect_outlet_pressure'),
                  ('outlet_meter_bias', 'check_reference_flow')),
    'thermal': ('temperature_c', ('heater_degradation', 'compare_heater_current'),
                ('tank_sensor_bias', 'compare_reference_temperature')),
    'electrical': ('power_w', ('power_meter_bias', 'read_reference_meter'), ('pump_drag', 'inspect_pump_drive')),
}

InvestigationSignals = tuple[dict[str, float], ...]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256)]


class Request(Contract):
    tool: Literal['request']
    name: Name


class Wait(Contract):
    tool: Literal['wait']
    seconds: FiniteFloat | None = Field(default=None, ge=1)


class Rank(Contract):
    tool: Literal['rank']
    ranked_hypotheses: tuple[Name, ...] = Field(min_length=1, max_length=32)
    cited_sources: tuple[Name, ...] = Field(default=(), max_length=32)

    @model_validator(mode='after')
    def unique_claims(self):
        if (len(set(self.ranked_hypotheses)) != len(self.ranked_hypotheses)
                or len(set(self.cited_sources)) != len(self.cited_sources)):
            raise ValueError('Rank distinct hypotheses and cite distinct sources.')
        return self


class Conclude(Contract):
    tool: Literal['conclude']
    conclusion: Name


class Abstain(Contract):
    tool: Literal['abstain']


InvestigationAction = Annotated[Request | Wait | Rank | Conclude | Abstain, Field(discriminator='tool')]
_ACTION = TypeAdapter(InvestigationAction)


class InvestigationRule(Contract):
    """One ordered, single-use action, conditional on released observations."""

    action: InvestigationAction
    subsystem: Literal['hydraulic', 'thermal', 'electrical'] | None = None
    direction: Literal['negative', 'nonnegative'] | None = None
    after_s: FiniteFloat = Field(default=0, ge=0)
    evidence_request: Name | None = None
    evidence_contains: Name | None = None
    cite_released: Literal['matching', 'all'] | None = None

    @model_validator(mode='after')
    def can_cite(self):
        if self.cite_released is not None and (not isinstance(self.action, Rank) or self.action.cited_sources):
            raise ValueError('Use a citation selector only with a rank action without explicit source IDs.')
        return self

    def select(self, observation: dict) -> InvestigationAction | None:
        if ((self.subsystem is not None and self.subsystem != observation['subsystem'])
                or (self.direction is not None and self.direction != observation['direction'])
                or self.after_s > observation['elapsed_s']):
            return None
        evidence = observation['evidence']
        matching = tuple(item for item in evidence
                         if (self.evidence_request is None or item['request'] == self.evidence_request)
                         and (self.evidence_contains is None or self.evidence_contains.casefold()
                              in item['description'].casefold()))
        if (self.evidence_request is not None or self.evidence_contains is not None) and not matching:
            return None
        if isinstance(self.action, Rank) and self.cite_released is not None:
            sources = evidence if self.cite_released == 'all' else matching
            selected = tuple(dict.fromkeys(item['source_id'] for item in sources))
            return Rank(tool='rank', ranked_hypotheses=self.action.ranked_hypotheses, cited_sources=selected)
        return self.action


@dataclass(frozen=True, slots=True)
class InvestigationTransition:
    observation: dict
    reward: float
    terminated: bool
    truncated: bool


class InvestigationEpisode:
    """Replay a historian clock and release evidence only once its request can be fulfilled."""

    def __init__(self, case: Case, *, subsystem: str, start_index: int = 0, max_steps: int = 30,
                 observations: InvestigationSignals | None = None, feedback: bool = True):
        if subsystem not in DIAGNOSTICS or not 0 <= start_index < len(case.raw.time_s) or max_steps < 1:
            raise ValueError('Choose a known subsystem, a historian start index and a positive step limit.')
        if observations is not None and len(observations) != len(case.raw.time_s):
            raise ValueError('Investigation signals must align with the historian clock.')
        self._case, self._subsystem, self._start_index = case, subsystem, start_index
        self._signals, self._max_steps, self._feedback = observations, max_steps, feedback
        self.reset()

    def reset(self) -> dict:
        self._time_s = self._case.raw.time_s[self._start_index]
        self._requests: list[InformationRequest] = []
        self._reports: list[Investigation] = []
        self._ranking: Rank | None = None
        self._feedback_result = None
        self.trace: list[dict] = []
        self.closed = False
        return self.observation()

    @property
    def reports(self) -> tuple[Investigation, ...]:
        return tuple(self._reports)

    @property
    def report(self) -> Investigation | None:
        return self._reports[-1] if self._reports else None

    def observation(self) -> dict:
        raw = self._case.raw
        index = bisect_right(raw.time_s, self._time_s) - 1
        instrument, negative, positive = DIAGNOSTICS[self._subsystem]
        residual = self._signals[self._start_index].get(instrument) if self._signals is not None else None
        tools = ('request', 'rank', 'abstain')
        if self._time_s < raw.time_s[-1]:
            tools += ('wait',)
        if self._ranking is not None:
            tools += ('conclude',)
        evidence = available_evidence(self._case, self._time_s, tuple(self._requests))
        return {
            'subsystem': self._subsystem, 'time_s': self._time_s,
            'elapsed_s': self._time_s - raw.time_s[self._start_index],
            'measurement_time_s': raw.time_s[index],
            'measurements': {channel.name: value for channel, value in zip(raw.channels, raw.values[index], strict=True)},
            'residuals': dict(self._signals[index]) if self._signals is not None else {},
            'direction': None if residual is None else 'negative' if residual < 0 else 'nonnegative',
            'actions_remaining': self._max_steps - len(self.trace), 'legal_tools': () if self.closed else tools,
            'request_options': (negative[1], positive[1], 'verify_nameplate'),
            'hypothesis_options': (negative[0], positive[0]),
            'requests': tuple(asdict(item) for item in self._requests),
            'evidence': tuple(asdict(item) for item in evidence),
            'ranked_hypotheses': self._ranking.ranked_hypotheses if self._ranking is not None else (),
            'cited_sources': self._ranking.cited_sources if self._ranking is not None else (),
            'training_feedback': self._feedback_result,
        }

    def _record(self, hypotheses: tuple[str, ...], sources: tuple[str, ...], conclusion: str | None = None) -> None:
        self._reports.append(Investigation(self._time_s, self._subsystem, hypotheses, sources,
                                           tuple(self._requests), conclusion))

    def _dispatch(self, action: InvestigationAction) -> None:
        if isinstance(action, Request):
            if action.name not in self.observation()['request_options']:
                raise ValueError('Choose a diagnostic from the available request options.')
            self._requests.append(InformationRequest(self._time_s, action.name))
            self._record((), ())
        elif isinstance(action, Wait):
            times = self._case.raw.time_s
            self._time_s = (times[bisect_right(times, self._time_s)] if action.seconds is None
                            else min(times[-1], self._time_s + action.seconds))
        elif isinstance(action, Rank):
            self._ranking = action
            self._record(action.ranked_hypotheses, action.cited_sources)
        else:
            hypotheses = self._ranking.ranked_hypotheses if self._ranking is not None else ()
            sources = self._ranking.cited_sources if self._ranking is not None else ()
            conclusion = action.conclusion if isinstance(action, Conclude) else None
            if conclusion is not None and conclusion not in hypotheses:
                raise ValueError('The conclusion must name a ranked hypothesis.')
            self._record(hypotheses, sources, conclusion)

    def step(self, raw_action: dict | InvestigationAction) -> InvestigationTransition:
        if self.closed:
            raise RuntimeError('Reset the investigation before taking another step.')
        before = self.observation()
        action, error = None, None
        try:
            action = _ACTION.validate_python(raw_action)
            if action.tool not in before['legal_tools']:
                raise ValueError('This action is unavailable in the current investigation state.')
            self._dispatch(action)
        except ValueError as exc:
            error = 'Invalid investigation action fields.' if isinstance(exc, ValidationError) else str(exc)
        terminated = error is None and isinstance(action, (Conclude, Abstain))
        truncated = not terminated and len(self.trace) + 1 == self._max_steps
        self.closed = terminated or truncated
        self.trace.append({'time_s': before['time_s'], 'result_time_s': self._time_s,
                           'action': action.model_dump(mode='json') if action is not None else None,
                           'visible_source_ids': tuple(item['source_id'] for item in before['evidence']),
                           'error': error})
        reward = 0.0
        if self._feedback:
            reward = -.02 if error else -.005
            if self.closed:
                relevant = replace(self._case, events=tuple(event for event in self._case.events
                                                            if event.subsystem == self._subsystem))
                self._feedback_result = score = evaluate_investigation(relevant, self.reports)
                reports = score['reports']
                recalls = [item['evidence_recall'] for item in reports if item['scored']]
                evidence_recall = mean(recalls) if recalls else 0.0
                reward += ((score['mean_reciprocal_rank'] or 0.0) + evidence_recall) / 2
                reward -= score['unsupported_conclusions'] + sum(len(item['invalid_source_ids']) for item in reports)
        self.trace[-1]['reward'] = reward
        return InvestigationTransition({**self.observation(), 'error': error}, reward, terminated, truncated)


_PASSIVE_TERMS = {'hydraulic': ('pressure', 'outlet flow'), 'thermal': ('temperature',),
                  'electrical': ('meter', 'power')}


def _reference_action(observation: dict, wait_s: float, conclude: bool) -> InvestigationAction:
    subsystem = observation['subsystem']
    _, negative, positive = DIAGNOSTICS[subsystem]
    primary, alternate = (negative, positive) if observation['direction'] == 'negative' else (positive, negative)
    requests = observation['requests']
    evidence = observation['evidence']
    requested = {item['name'] for item in requests}
    responses = {item['request'] for item in evidence if item['request'] is not None}
    diagnoses = [candidate for candidate in (primary, alternate) if candidate[1] in responses]
    time_s = observation['time_s']
    if not diagnoses:
        if not requests:
            return Request(tool='request', name=primary[1])
        if 'wait' in observation['legal_tools']:
            elapsed = time_s - requests[-1]['time_s']
            if elapsed < wait_s:
                return Wait(tool='wait')
            if alternate[1] not in requested:
                return Request(tool='request', name=alternate[1])
    if observation['ranked_hypotheses']:
        if conclude and len(diagnoses) == 1:
            return Conclude(tool='conclude', conclusion=diagnoses[0][0])
        return Abstain(tool='abstain')
    ranking = tuple(dict.fromkeys(candidate[0] for candidate in (*diagnoses, primary, alternate)))
    citations = tuple(item['source_id'] for item in evidence
                      if item['request'] in (primary[1], alternate[1]) or (item['request'] is None and any(
                          term in item['description'].casefold() for term in _PASSIVE_TERMS[subsystem])))
    return Rank(tool='rank', ranked_hypotheses=ranking, cited_sources=citations)


def replay(episode: InvestigationEpisode, rules: tuple[InvestigationRule, ...] | None, *,
           wait_s: float, conclude: bool) -> None:
    """Run the frozen policy against the same public observations an interactive policy sees."""
    applied = set()
    observation = episode.observation()
    while not episode.closed:
        if rules is None:
            action = _reference_action(observation, wait_s, conclude)
        else:
            action = Wait(tool='wait') if 'wait' in observation['legal_tools'] else Abstain(tool='abstain')
            for index, rule in enumerate(rules):
                if index not in applied and (selected := rule.select(observation)) is not None:
                    applied.add(index)
                    action = selected
                    break
        observation = episode.step(action).observation
