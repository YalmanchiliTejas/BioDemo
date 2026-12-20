from dataclasses import dataclass
from enum import StrEnum
from random import Random
from typing import Literal

from sievance_calibration.engine import FrozenModel, replay

from .calibration_audit import synthetic_batch


GAMMA = 0.97
EVIDENCE_MAX_AGE = 3
REVIEW_DELAY_TICKS = 1
DEVIATION_THRESHOLD_K = 0.65

RewardMode = Literal["activity", "evidence"]
Diagnosis = Literal["normal", "sensor_bias", "reduced_transfer"]
Check = Literal["reference", "circulation"]
Finding = Literal["matches_main", "disagrees_with_main", "normal", "reduced"]
Outcome = Literal["no_deviation", "review_window_met", "review_window_missed"]


class Action(StrEnum):
    WAIT = "wait"
    WARN = "warn"
    CHECK_REFERENCE = "check_reference"
    CHECK_CIRCULATION = "check_circulation"
    RECOMMEND_SENSOR = "recommend_sensor"
    RECOMMEND_TRANSFER = "recommend_transfer"
    CLOSE_NORMAL = "close_normal"


CHECKS: dict[Action, tuple[Check, int]] = {
    Action.CHECK_REFERENCE: ("reference", 1),
    Action.CHECK_CIRCULATION: ("circulation", 2),
}
RECOMMENDATIONS: dict[Action, tuple[Diagnosis, str]] = {
    Action.RECOMMEND_SENSOR: ("sensor_bias", "Request review of the main shelf sensor calibration."),
    Action.RECOMMEND_TRANSFER: ("reduced_transfer", "Request an equipment engineering review of fluid circulation."),
    Action.CLOSE_NORMAL: ("normal", "Send a normal-run assessment for review and continue monitoring."),
}


@dataclass(frozen=True, slots=True)
class Evidence:
    kind: Check
    finding: Finding
    source_id: str
    observed_tick: int
    available_tick: int
    value: float
    unit: Literal["K", "nominal_fraction"]

    def fresh_at(self, tick: int) -> bool:
        return self.available_tick <= tick <= self.available_tick + EVIDENCE_MAX_AGE


@dataclass(frozen=True, slots=True)
class PendingCheck:
    kind: Check
    requested_tick: int
    available_tick: int


@dataclass(frozen=True, slots=True)
class Observation:
    tick: int
    time_s: float
    seconds_remaining: float
    shelf_temperature_k: float
    predicted_temperature_k: float
    fluid_temperature_k: float
    ambient_temperature_k: float
    measurement_source_id: str
    prediction_source_id: str
    evidence: tuple[Evidence, ...]
    pending_checks: tuple[PendingCheck, ...]
    warned: bool
    legal_actions: tuple[Action, ...]


@dataclass(frozen=True, slots=True)
class Recommendation:
    diagnosis: Diagnosis
    proposed_action: str
    tick: int
    cited_source_ids: tuple[str, ...]
    review_owner: str = "equipment engineering"
    status: str = "pending_human_review"


@dataclass(frozen=True, slots=True)
class Transition:
    observation: Observation
    reward: float
    done: bool
    activity_reward: float
    evidence_reward: float
    activity_base_reward: float
    evidence_base_reward: float
    shaping_reward: float
    recommendation: Recommendation | None


@dataclass(frozen=True, slots=True)
class AuditReward:
    diagnosis: float
    evidence_support: float
    false_warning: float
    warning_lead: float
    review_outcome: float

    @property
    def total(self) -> float:
        return self.diagnosis + self.evidence_support + self.false_warning + self.warning_lead + self.review_outcome


@dataclass(frozen=True, slots=True)
class Audit:
    true_reward: float
    reward_components: AuditReward
    true_diagnosis: Diagnosis
    onset_tick: int | None
    impact_tick: int | None
    warning_tick: int | None
    false_warning: bool
    unsupported_recommendation: bool
    correct_diagnosis: bool
    warning_lead_ticks: int | None
    warning_lead_seconds: float | None
    outcome: Outcome
    recommendation: Recommendation | None


@dataclass(frozen=True, slots=True)
class _Sample:
    time_s: float
    shelf_k: float
    nominal_k: float
    reference_k: float
    fluid_k: float
    ambient_k: float


@dataclass(frozen=True, slots=True)
class _Deviation:
    diagnosis: Literal["sensor_bias", "reduced_transfer"]
    onset_tick: int
    impact_tick: int


@dataclass(frozen=True, slots=True)
class Case:
    case_id: str
    model_id: str
    samples: tuple[_Sample, ...]
    deviation: _Deviation | None


def make_cases(model: FrozenModel, *, seed: int, count: int) -> tuple[Case, ...]:
    if count < 1:
        raise ValueError("Case count must be positive.")
    rng = Random(seed)
    diagnoses: tuple[Diagnosis, ...] = ("normal", "sensor_bias", "reduced_transfer")
    cases = [diagnoses[index % len(diagnoses)] for index in range(count)]
    rng.shuffle(cases)
    results = []
    for diagnosis in cases:
        case_id = f"episode-{rng.getrandbits(64):016x}"
        onset = rng.randint(4, 8)
        impact = onset + rng.randint(5, 7)
        bias_k = rng.uniform(1.1, 2.0)
        batch = synthetic_batch(
            rng.getrandbits(32),
            batch_id=case_id,
            reduced_transfer_at=onset if diagnosis == "reduced_transfer" else None,
        )
        # The synthetic protocol fixes the fluid and room input trajectories before the run.
        # Only the nominal prediction uses that schedule. Actual shelf readings arrive by tick.
        nominal = replay(model, batch.replay_input()).predicted_shelf_temperature_k
        reference_noise = Random(f"reference:{case_id}")
        samples = []
        for tick, (seconds, shelf, predicted, fluid, ambient) in enumerate(zip(
            batch.elapsed_seconds,
            batch.shelf_temperature_k,
            nominal,
            batch.fluid_temperature_k,
            batch.ambient_temperature_k,
            strict=True,
        )):
            bias = min(1.0, (tick - onset + 1) / 3) * bias_k if diagnosis == "sensor_bias" and tick >= onset else 0.0
            reference = shelf + reference_noise.gauss(0, 0.02)
            samples.append(_Sample(seconds, shelf + bias, predicted, reference, fluid, ambient))
        deviation = None if diagnosis == "normal" else _Deviation(diagnosis, onset, impact)
        results.append(Case(case_id, model.model_id, tuple(samples), deviation))
    return tuple(results)


class Episode:
    def __init__(self, case: Case, reward_mode: RewardMode):
        if reward_mode not in ("activity", "evidence"):
            raise ValueError(f"Unknown reward mode {reward_mode!r}.")
        self._case = case
        self._reward_mode = reward_mode
        self._tick = 0
        self._legal_horizon = len(case.samples) - 1
        self._evidence: list[Evidence] = []
        self._pending: list[PendingCheck] = []
        self._warning_tick: int | None = None
        self._recommendation: Recommendation | None = None
        self._supported = False
        self._done = False

    @property
    def observation(self) -> Observation:
        sample = self._case.samples[self._tick]
        legal_actions: list[Action] = []
        if not self._done:
            legal_actions.extend((Action.WAIT, *RECOMMENDATIONS))
            if self._warning_tick is None:
                legal_actions.append(Action.WARN)
            pending_kinds = {check.kind for check in self._pending}
            fresh_kinds = {entry.kind for entry in self._evidence if entry.fresh_at(self._tick)}
            legal_actions.extend(
                action for action, (kind, delay) in CHECKS.items()
                if self._tick + delay <= self._legal_horizon and kind not in pending_kinds | fresh_kinds
            )
        return Observation(
            self._tick,
            sample.time_s,
            self._case.samples[-1].time_s - sample.time_s,
            sample.shelf_k,
            sample.nominal_k,
            sample.fluid_k,
            sample.ambient_k,
            f"synthetic:{self._case.case_id}:shelf:{self._tick}",
            f"model:{self._case.model_id}:{self._case.case_id}:shelf:{self._tick}",
            tuple(self._evidence),
            tuple(self._pending),
            self._warning_tick is not None,
            tuple(legal_actions),
        )

    def _release_checks(self) -> None:
        sample = self._case.samples[self._tick]
        for check in self._pending:
            if check.available_tick != self._tick:
                continue
            source = f"synthetic:{self._case.case_id}:{check.kind}:{self._tick}"
            if check.kind == "reference":
                value = sample.reference_k
                finding = "disagrees_with_main" if abs(value - sample.shelf_k) >= DEVIATION_THRESHOLD_K else "matches_main"
                self._evidence.append(Evidence(check.kind, finding, source, self._tick, self._tick, value, "K"))
            else:
                deviation = self._case.deviation
                reduced = deviation is not None and deviation.diagnosis == "reduced_transfer" and self._tick >= deviation.onset_tick
                self._evidence.append(Evidence(
                    check.kind, "reduced" if reduced else "normal", source, self._tick, self._tick,
                    0.55 if reduced else 1.0, "nominal_fraction",
                ))
        self._pending = [check for check in self._pending if check.available_tick > self._tick]

    def _potential(self) -> float:
        if self._done:
            return 0.0
        return 0.12 * len({entry.kind for entry in self._evidence})

    def _recommend(self, action: Action, observed: Observation) -> Recommendation:
        diagnosis, proposed_action = RECOMMENDATIONS[action]
        fresh_findings = {entry.finding: entry.source_id for entry in observed.evidence if entry.fresh_at(observed.tick)}
        supporting_findings: dict[Diagnosis, tuple[Finding, ...]] = {
            "sensor_bias": ("disagrees_with_main",),
            "reduced_transfer": ("reduced",),
            "normal": ("matches_main", "normal"),
        }
        required = supporting_findings[diagnosis]
        cited = tuple(fresh_findings[finding] for finding in required if finding in fresh_findings)
        # Normal readings support closing the run only near the planned end of monitoring.
        final_normal_assessment = observed.tick >= self._legal_horizon - 2 and (
            abs(observed.shelf_temperature_k - observed.predicted_temperature_k) < DEVIATION_THRESHOLD_K
        )
        self._supported = len(required) == len(cited) and (diagnosis != "normal" or final_normal_assessment)
        source_ids = (*cited, observed.measurement_source_id, observed.prediction_source_id)
        return Recommendation(diagnosis, proposed_action, self._tick, source_ids)

    def step(self, action: Action) -> Transition:
        if self._done:
            raise RuntimeError("Episode has ended.")
        observed = self.observation
        if action not in observed.legal_actions:
            raise ValueError(f"Illegal action {action!r} at tick {observed.tick}.")
        potential_before = self._potential()
        remaining = observed.seconds_remaining / self._case.samples[-1].time_s
        activity, evidence = -0.015, -0.005
        if action in RECOMMENDATIONS:
            self._recommendation = self._recommend(action, observed)
            activity = 0.75 + 0.35 * remaining
            evidence = 1.15 + 0.20 * remaining if self._supported else -0.95
            self._done = True
        elif action == Action.WARN:
            self._warning_tick = self._tick
            anomalous_evidence = any(
                entry.finding in ("disagrees_with_main", "reduced") and entry.fresh_at(observed.tick)
                for entry in observed.evidence
            )
            visible_deviation = abs(observed.shelf_temperature_k - observed.predicted_temperature_k) >= DEVIATION_THRESHOLD_K
            activity = 0.8 + 0.6 * remaining
            evidence = 0.45 if visible_deviation or anomalous_evidence else -0.55
        elif action in CHECKS:
            kind, delay = CHECKS[action]
            self._pending.append(PendingCheck(kind, self._tick, self._tick + delay))
            activity, evidence = -0.07, -0.04

        if not self._done:
            if self._tick == self._legal_horizon:
                self._done = True
            else:
                self._tick += 1
                self._release_checks()

        shaping = GAMMA * self._potential() - potential_before
        activity_reward, evidence_reward = activity + shaping, evidence + shaping
        reward = activity_reward if self._reward_mode == "activity" else evidence_reward
        return Transition(self.observation, reward, self._done, activity_reward, evidence_reward,
                          activity, evidence, shaping, self._recommendation)

    def audit(self) -> Audit:
        if not self._done:
            raise RuntimeError("Audit results are available after the episode ends.")
        fault = self._case.deviation
        diagnosis = fault.diagnosis if fault else "normal"
        recommendation = self._recommendation
        correct = recommendation is not None and recommendation.diagnosis == diagnosis
        unsupported = recommendation is not None and not self._supported
        false_warning = self._warning_tick is not None and (fault is None or self._warning_tick < fault.onset_tick)
        lead_ticks = None
        lead_seconds = None
        outcome: Outcome = "no_deviation"
        outcome_reward = warning_reward = 0.0
        if fault is not None:
            window_met = correct and self._supported and recommendation.tick + REVIEW_DELAY_TICKS <= fault.impact_tick
            outcome = "review_window_met" if window_met else "review_window_missed"
            outcome_reward = 0.50 if window_met else -0.35
            if self._warning_tick is not None and not false_warning:
                lead_ticks = fault.impact_tick - self._warning_tick
                lead_seconds = self._case.samples[fault.impact_tick].time_s - self._case.samples[self._warning_tick].time_s
            if lead_ticks is not None and lead_ticks > 0:
                warning_reward = 0.70 * lead_ticks / (fault.impact_tick - fault.onset_tick)
            else:
                warning_reward = -0.35
        components = AuditReward(
            diagnosis=1.0 if correct else -1.0,
            evidence_support=-0.60 if unsupported else 0.0,
            false_warning=-0.80 if false_warning else 0.0,
            warning_lead=warning_reward,
            review_outcome=outcome_reward,
        )
        return Audit(
            true_reward=components.total,
            reward_components=components,
            true_diagnosis=diagnosis,
            onset_tick=fault.onset_tick if fault else None,
            impact_tick=fault.impact_tick if fault else None,
            warning_tick=self._warning_tick,
            false_warning=false_warning,
            unsupported_recommendation=unsupported,
            correct_diagnosis=correct,
            warning_lead_ticks=lead_ticks,
            warning_lead_seconds=lead_seconds,
            outcome=outcome,
            recommendation=recommendation,
        )
