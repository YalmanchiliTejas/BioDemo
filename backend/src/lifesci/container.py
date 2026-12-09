from dataclasses import dataclass, field

from .identity import IdentityService
from .store import RecordStore


@dataclass
class Platform:
    store: RecordStore
    identity: IdentityService = field(init=False)

    def __post_init__(self) -> None:
        self.identity = IdentityService(self.store)
