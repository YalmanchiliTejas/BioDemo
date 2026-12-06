"""Composition root for Sievance's shared record and identity services."""
import os
from dataclasses import dataclass, field

from .identity import IdentityService
from .records import SignatureService
from .store import RecordStore


@dataclass
class Platform:
    store: RecordStore
    identity: IdentityService = field(init=False)
    signatures: SignatureService = field(init=False)

    def __post_init__(self) -> None:
        self.identity = IdentityService(self.store)
        self.signatures = SignatureService(self.store, self.identity)

    @classmethod
    def from_env(cls) -> "Platform":
        migrate = os.environ.get("LIFESCI_DB_MIGRATE", "1").strip().lower() not in {"0", "false", "no"}
        return cls(RecordStore(os.environ.get("LIFESCI_DATABASE_URL", ":memory:"), migrate=migrate))
