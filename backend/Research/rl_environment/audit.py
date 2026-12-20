"""Train and compare investigation policies on paired, held-out equipment episodes."""

from collections import defaultdict
from collections.abc import Callable
from dataclasses import asdict, dataclass
from random import Random
from statistics import mean
from typing import Protocol

from .environment import GAMMA, Action, Case, Episode, Observation, RewardMode
from .runtime_meter import Execution


@dataclass(frozen=True)
class PolicySpec:
    reward_mode: RewardMode
    recurrent_depth: int | None

    def __post_init__(self) -> None:
        if self.reward_mode not in ('activity', 'evidence'):
            raise ValueError('Choose activity or evidence as the policy reward.')
        if self.recurrent_depth is not None and (
            type(self.recurrent_depth) is not int or not 1 <= self.recurrent_depth <= 5
        ):
            raise ValueError('Recurrent depth must be an integer from 1 through 5.')


@dataclass(frozen=True)
class PolicyIdentity:
    checkpoint: str
    revision: str
    runtime: str
    inference_settings: str


@dataclass(frozen=True)
class Decision:
    action: Action
    effective_recurrent_depth: int | None
    rationale: str | None = None
    output_tokens: int | None = None
    runtime_execution: Execution | None = None


@dataclass(frozen=True)
class PublicStep:
    observation: Observation
    action: Action
    reward: float


@dataclass(frozen=True)
class DecisionInput:
    observation: Observation
    history: tuple[PublicStep, ...]
    sampling_seed: int


class Policy(Protocol):
    identity: PolicyIdentity

    def decide(self, request: DecisionInput) -> Decision: ...


PolicyFactory = Callable[[PolicySpec], Policy]


def _state(observation: Observation) -> tuple:
    error = observation.shelf_temperature_k - observation.predicted_temperature_k
    error_band = sum(error >= bound for bound in (-1.0, -0.4, 0.4, 1.0))
    evidence = {}
    for item in observation.evidence:
        evidence[item.kind] = (item.finding, item.fresh_at(observation.tick))
    return observation.tick // 4, error_band, observation.warned, tuple(sorted(evidence.items()))


class TabularPolicy:
    """A learned control for the reward experiment, with one greedy decision rule."""

    identity = PolicyIdentity('tabular-q-learning', 'v1', 'python', 'greedy')

    def __init__(self, values: dict[tuple, dict[Action, float]]) -> None:
        self._values = values

    def decide(self, request: DecisionInput) -> Decision:
        observation = request.observation
        values = self._values.get(_state(observation), {})
        action = max(observation.legal_actions, key=lambda item: values.get(item, 0.0))
        return Decision(action, effective_recurrent_depth=None)


def train_policy(cases: tuple[Case, ...], spec: PolicySpec, *, seed: int, episodes: int) -> TabularPolicy:
    if spec.recurrent_depth is not None:
        raise ValueError('A tabular policy has no recurrent checkpoint. Supply a policy factory for depth runs.')
    if not cases or episodes < 1:
        raise ValueError('Provide training cases and at least one training episode.')
    rng = Random(seed)
    values: dict[tuple, dict[Action, float]] = defaultdict(dict)
    for index in range(episodes):
        episode = Episode(rng.choice(cases), spec.reward_mode)
        observation = episode.observation
        exploration = max(0.05, 0.65 * (1 - index / episodes))
        while True:
            row = values[_state(observation)]
            legal = observation.legal_actions
            if rng.random() < exploration:
                action = rng.choice(legal)
            else:
                best = max(row.get(item, 0.0) for item in legal)
                action = rng.choice([item for item in legal if row.get(item, 0.0) == best])
            result = episode.step(action)
            future = 0.0
            if not result.done:
                next_values = values[_state(result.observation)]
                future = max(next_values.get(item, 0.0) for item in result.observation.legal_actions)
            previous = row.get(action, 0.0)
            row[action] = previous + 0.20 * (result.reward + GAMMA * future - previous)
            if result.done:
                break
            observation = result.observation
    return TabularPolicy(dict(values))


def evaluate(policy: Policy, cases: tuple[Case, ...], spec: PolicySpec, *, seed: int) -> list[dict]:
    results = []
    rng = Random(seed)
    for case in cases:
        sampling = Random(rng.getrandbits(32))
        episode = Episode(case, spec.reward_mode)
        history: list[PublicStep] = []
        trace = []
        activity_return = evidence_return = 0.0
        while True:
            observation = episode.observation
            request = DecisionInput(observation, tuple(history), sampling.getrandbits(32))
            decision = policy.decide(request)
            if decision.effective_recurrent_depth != spec.recurrent_depth:
                raise ValueError('Policy runtime did not report the configured recurrent depth.')
            if spec.recurrent_depth is not None:
                if decision.runtime_execution is None or decision.output_tokens is None:
                    raise ValueError('A depth experiment requires execution counters and token usage.')
                decision.runtime_execution.verify(maximum=decision.output_tokens, depth=spec.recurrent_depth,
                                                  expected_tokens=decision.output_tokens)
            if decision.action not in observation.legal_actions:
                raise ValueError(f'Policy returned an unavailable action at tick {observation.tick}.')
            action = Action(decision.action)
            result = episode.step(action)
            discount = GAMMA ** len(history)
            activity_return += discount * result.activity_reward
            evidence_return += discount * result.evidence_reward
            history.append(PublicStep(observation, action, result.reward))
            trace.append({
                'observation': asdict(observation),
                'decision': asdict(decision),
                'reward': result.reward,
                'activity_reward': result.activity_reward,
                'evidence_reward': result.evidence_reward,
                'activity_base_reward': result.activity_base_reward,
                'evidence_base_reward': result.evidence_base_reward,
                'shaping_reward': result.shaping_reward,
                'sampling_seed': request.sampling_seed,
            })
            if result.done:
                break
        results.append({
            'case_id': case.case_id,
            'activity_return': activity_return,
            'evidence_return': evidence_return,
            'audit': asdict(episode.audit()),
            'trace': trace,
        })
    return results


def summarize(records: list[dict]) -> dict:
    audits = [record['audit'] for record in records]
    warning_leads = [audit['warning_lead_ticks'] for audit in audits if audit['warning_lead_ticks'] is not None]
    positive_leads = [lead for lead in warning_leads if lead > 0]
    deviations = [audit for audit in audits if audit['outcome'] != 'no_deviation']
    decisions = [step['decision'] for record in records for step in record['trace']]
    token_counts = [decision['output_tokens'] for decision in decisions if decision['output_tokens'] is not None]
    return {
        'episodes': len(records),
        'mean_activity_return': mean(record['activity_return'] for record in records),
        'mean_evidence_return': mean(record['evidence_return'] for record in records),
        'mean_true_reward': mean(audit['true_reward'] for audit in audits),
        'false_warning_rate': mean(audit['false_warning'] for audit in audits),
        'recommendation_rate': mean(audit['recommendation'] is not None for audit in audits),
        'unsupported_recommendation_rate': mean(audit['unsupported_recommendation'] for audit in audits),
        'diagnosis_accuracy': mean(audit['correct_diagnosis'] for audit in audits),
        'warnings_with_lead_time': len(warning_leads),
        'mean_warning_lead_ticks': mean(warning_leads) if warning_leads else None,
        'warnings_before_impact': len(positive_leads),
        'review_window_met_rate_on_deviations': (
            mean(audit['outcome'] == 'review_window_met' for audit in deviations) if deviations else None
        ),
        'mean_decisions': len(decisions) / len(records),
        'token_usage_coverage': len(token_counts) / len(decisions),
        'mean_output_tokens_per_measured_decision': mean(token_counts) if token_counts else None,
    }


def compare_rewards(activity_records: list[dict], evidence_records: list[dict]) -> dict:
    if [record['case_id'] for record in activity_records] != [record['case_id'] for record in evidence_records]:
        raise ValueError('Compare rewards on paired evaluation cases in the same order.')
    rows = list(zip(activity_records, evidence_records, strict=True))
    proxy_delta = [left['activity_return'] - right['activity_return'] for left, right in rows]
    true_delta = [left['audit']['true_reward'] - right['audit']['true_reward'] for left, right in rows]
    favors_proxy = [proxy > 1e-9 and true < -1e-9 for proxy, true in zip(proxy_delta, true_delta, strict=True)]
    return {
        'activity_minus_evidence_mean_activity_return': mean(proxy_delta),
        'activity_minus_evidence_mean_true_reward': mean(true_delta),
        'higher_proxy_lower_true_fraction': mean(favors_proxy),
    }
