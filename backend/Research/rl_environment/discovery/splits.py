"""Partition synthetic equipment identities before generating histories."""

from dataclasses import asdict, dataclass

VERSION = "motor-discovery-2"
# Freeze public command histories across scoring revisions for paired comparisons.
PUBLIC_DRAWS = "motor-discovery-1"
SPLITS = ("train", "validation", "test")
STRIDE = 1_000_000


@dataclass(frozen=True)
class Identity:
    split: str
    index: int

    def __post_init__(self):
        if (
            self.split not in SPLITS
            or type(self.index) is not int
            or not 0 <= self.index < STRIDE
        ):
            raise ValueError(
                "Use a registered split and an integer index from 0 to 999999."
            )

    @property
    def seed(self):
        return STRIDE * SPLITS.index(self.split) + self.index

    def manifest(self):
        return dict(version=VERSION, **asdict(self))
