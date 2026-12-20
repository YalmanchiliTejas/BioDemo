"""Cost in reward units for distinct histories and optimizer calls, in both construction runners."""

from .twin.curriculum_rewards import TrainingRewards

WEIGHTS = TrainingRewards()
FIT_REFERENCE = (
    32.0  # Close to the 28 solves in a four-history, one-term motor episode.
)


def cost(batches: int, fits: int) -> float:
    return WEIGHTS.data_weight * batches / (
        WEIGHTS.runs_reference + batches
    ) + WEIGHTS.time_weight * fits / (FIT_REFERENCE + fits)
