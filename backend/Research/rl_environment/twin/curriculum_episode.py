"""Bounded, public-only construction episodes for agent and RL policies."""

from dataclasses import asdict, dataclass
from math import isfinite
from time import perf_counter
from typing import Literal

from pydantic import Field, FiniteFloat, ValidationError
from sievance_calibration.data import Contract, digest

from . import curriculum_model as model
from .curriculum_investigation import InvestigationAction, InvestigationEpisode
from .curriculum_policy import DecisionPolicy
from .curriculum_plant import make_cases
from .curriculum_rewards import INELIGIBLE_REWARD, TrainingRewards, intermediate, utility
from .curriculum_scoring import MIN_GAIN, ablate, has_corrections, score_cohort
from .curriculum_types import Task


class Action(Contract):
    tool: Literal['inspect', 'read', 'profile', 'plan', 'fit', 'validate', 'submit', 'practice', 'investigate']
    run_id: str | None = None
    run_ids: tuple[str, ...] | None = None
    family: model.Family | None = None
    residuals: tuple[str, ...] | None = None
    ridge: FiniteFloat = Field(default=.025, gt=0, le=100)
    artifact_id: str | None = None
    decisions: DecisionPolicy | None = None
    subsystem: Literal['hydraulic', 'thermal', 'electrical'] | None = None
    case_index: int = Field(default=0, ge=0, le=8)
    action: InvestigationAction | None = None


@dataclass(frozen=True)
class Transition:
    observation: dict
    reward: float
    terminated: bool
    truncated: bool


class ConstructionEpisode:
    """A reset creates a new episode. A step receives an action and exposes only public feedback."""

    def __init__(self, task: Task, *, max_steps: int = 30, max_fits: int = 8,
                 reward: TrainingRewards = TrainingRewards(), automated: bool = False, training_feedback: bool = True):
        if (task.level not in range(2, 6) or type(max_steps) is not int or type(max_fits) is not int
                or not 1 <= max_fits <= max_steps):
            raise ValueError('Require curriculum level 2–5 and positive bounds with max_fits <= max_steps.')
        self.task, self.max_steps, self.max_fits = task, max_steps, max_fits
        self.task_digest = digest(asdict(task))
        self.rewards, self.automated = reward, automated
        self.training_feedback = training_feedback
        self.reset()

    def reset(self) -> dict:
        self.session = model.ConstructionSession(self.task)
        self.candidates: dict[str, model.TwinArtifact] = {}
        self.visible: dict[str, dict[str, float]] = {}
        self.steps, self.fits, self.potential = 0, 0, 0.0
        self.trace: list[dict] = []
        self.submission: model.TwinArtifact | None = None
        self.decisions: DecisionPolicy | None = None
        self.assessment = None
        self.construction_metrics = None
        self.investigation = None
        self.practice_cases = ()
        self.practice_access = set()
        self.closed = False
        return self.observation()

    def observation(self) -> dict:
        legal = ('inspect', 'read', 'profile', 'plan')
        if self.fits < self.max_fits:
            legal += ('fit',)
        if self.candidates:
            legal += ('validate',)
        if self.visible:
            legal += ('submit',)
        if self.task.level == 5:
            if self.investigation is None or self.investigation.closed:
                legal += ('practice',)
            else:
                legal = ('investigate',)
        return {
            'level': self.task.level,
            'hybrid_required': self.task.level >= 3,
            'actions_remaining': self.max_steps - self.steps,
            'fits_remaining': self.max_fits - self.fits,
            'legal_tools': () if self.closed else legal,
            'candidate_ids': tuple(self.candidates),
            'validated_ids': tuple(self.visible),
        }

    def _dispatch(self, action: Action) -> dict:
        if action.tool == 'practice':
            if action.subsystem is None:
                raise ValueError('Select a subsystem to investigate.')
            if not self.practice_cases:
                seed = int(digest(['investigation', self.task_digest]), 16)
                self.practice_cases = tuple(case for case in make_cases(5, seed, role='development')
                                            if case.kind != 'counterfactual')
            case = self.practice_cases[action.case_index]
            self.investigation = InvestigationEpisode(case, subsystem=action.subsystem)
            self.practice_access.add(case.case_id)
            return self.investigation.observation()
        if action.tool == 'investigate':
            if action.action is None:
                raise ValueError('Supply a request, wait, rank, conclude or abstain action.')
            return asdict(self.investigation.step(action.action))
        if action.tool == 'inspect':
            result = self.session.inspect()
            return {**result, 'schema': asdict(result['schema']),
                    'devices': tuple(asdict(item) for item in result['devices'])}
        if action.tool in ('read', 'profile', 'plan'):
            if action.run_id is None:
                raise ValueError('Provide a public run_id.')
            result = getattr(self.session, action.tool)(action.run_id)
            return asdict(result) if action.tool == 'read' else result
        if action.tool == 'fit':
            self.fits += 1
            if action.family is None:
                raise ValueError('Choose a model family.')
            artifact = self.session.fit(action.family, residuals=action.residuals, run_ids=action.run_ids,
                                        ridge=action.ridge)
            self.candidates[artifact.artifact_id] = artifact
            return {'artifact_id': artifact.artifact_id, 'family': artifact.payload.family,
                    'residuals': artifact.payload.residuals, 'training_run_ids': artifact.training_run_ids}
        if action.artifact_id not in self.candidates:
            raise ValueError('Choose an artifact created in this episode.')
        artifact = self.candidates[action.artifact_id]
        if action.tool == 'validate':
            errors = self.session.validate(artifact)
            self.visible[artifact.artifact_id] = errors
            return {'nrmse_by_variable': errors,
                    'prediction_utility': utility(self.task.schema, errors)}
        if artifact.artifact_id not in self.visible:
            raise ValueError('Validate this candidate before submission.')
        if action.decisions is not None and self.task.level != 5:
            raise ValueError('Decision policy parameters apply to Level 5.')
        self.submission = self.session.submit(artifact)
        self.decisions = (action.decisions or DecisionPolicy()) if self.task.level == 5 else None
        return {'artifact_id': artifact.artifact_id, 'prediction_utility': utility(self.task.schema, self.visible[artifact.artifact_id])}

    def _assess(self):
        artifact = self.submission
        if self.task.level >= 3 and not has_corrections(artifact):
            return {'accepted': False, 'gated_reward': INELIGIBLE_REWARD,
                    'reason': 'A hybrid with learned corrections is required.'}
        seed = int(self.task_digest, 16)
        cases = make_cases(self.task.level, seed, role='development', public_seed=self.task.public_seed)
        variants = ablate(self.task, artifact) if self.task.level >= 3 else {}
        result = score_cohort(self.task, artifact, self.decisions, cases, variants, self.visible[artifact.artifact_id])
        return {**result['reward'], 'cohort': 'practice',
                'failures': [*result['fidelity']['integrity_errors'], *result['fidelity']['quality_failures'],
                             *result['level_requirement_failures']]}

    def step(self, raw_action: dict) -> Transition:
        if self.closed:
            raise RuntimeError('Reset the episode before taking another step.')
        self.steps += 1
        result, error, action = None, None, None
        try:
            action = Action.model_validate(raw_action)
            if action.tool not in self.observation()['legal_tools']:
                raise ValueError('This action is unavailable in the current episode state.')
            result = self._dispatch(action)
        except (ArithmeticError, KeyError, RuntimeError, TypeError, ValueError) as exc:
            error = 'Invalid action fields.' if isinstance(exc, ValidationError) else str(exc)
        terminated = self.submission is not None
        truncated = not terminated and self.steps == self.max_steps
        self.closed = terminated or truncated
        before, feedback = self.potential, None
        if self.training_feedback and result is not None and action.tool == 'validate':
            metering = self.session.trace()
            feedback = intermediate(self.task.schema, self.visible[action.artifact_id],
                                    elapsed_s=metering['elapsed_seconds'],
                                    runs=metering['fitting_runs_accessed'], config=self.rewards)
            self.potential = feedback['dense_reward']
        if self.closed:
            self.construction_metrics = self.session.trace()
        if terminated and self.training_feedback:
            start = perf_counter()
            self.assessment = self._assess()
            self.assessment['scoring_seconds'] = perf_counter() - start
            self.potential = self.assessment['gated_reward']
        if truncated:
            self.potential = -2.0
        reward = self.potential - before - (0.02 if error else 0.005) if self.training_feedback else 0.
        self.trace.append({'request': action.model_dump(mode='json', exclude_none=True) if action else {},
                           'tool': action.tool if action else None, 'error': error, 'reward': reward,
                           'artifact_id': result.get('artifact_id') if result else None})
        return Transition({**self.observation(), 'result': result, 'error': error, 'training_feedback': feedback,
                           'training_assessment': self.assessment},
                          reward, terminated, truncated)

    def finish(self) -> dict:
        """Serialize measurements even when the policy stops without an artifact."""
        self.closed = True
        metrics = self.construction_metrics or self.session.trace()
        return {
            'task_digest': self.task_digest,
            'training_assessment': self.assessment,
            'limits': {'max_steps': self.max_steps, 'max_fits': self.max_fits},
            'metrics': {**metrics, 'human_interventions': 0 if self.automated else None,
                        'provider_usd': 0.0 if self.automated else None,
                        'historian_runs_available': len(self.task.training),
                        'validation_runs_available': len(self.task.validation),
                        'investigation_cases_accessed': len(self.practice_access),
                        'fitting_attempts': self.fits, 'episode_steps': self.steps},
            'actions': self.trace,
            'artifact': self.submission.model_dump(mode='json') if self.submission is not None else None,
            'public_errors': self.visible[self.submission.artifact_id] if self.submission is not None else None,
            'decision_policy': self.decisions.model_dump(mode='json') if self.decisions is not None else None,
        }


def reference(episode: ConstructionEpisode, family: model.Family) -> None:
    """Exercise the public protocol with deterministic model selection."""
    def action(tool, **fields):
        step = episode.step({'tool': tool, **fields})
        if step.observation['error']:
            raise ValueError(step.observation['error'])
        return step.observation['result']

    action('inspect')

    def candidate(kind, **options):
        artifact_id = action('fit', family=kind, **options)['artifact_id']
        errors = action('validate', artifact_id=artifact_id)['nrmse_by_variable']
        if not all(isfinite(value) for value in errors.values()):
            raise ValueError('Every public target needs a finite error.')
        return artifact_id, errors

    if family == 'hybrid':
        _, physical = candidate('physics')
        best, complete = candidate('hybrid')
        selected = tuple(name for name in model.RELATIONSHIPS if physical[name] - complete[name] > MIN_GAIN)
        if selected != model.RELATIONSHIPS:
            best, _ = candidate('hybrid', residuals=selected)
    else:
        best, _ = candidate(family)
    action('submit', artifact_id=best)
