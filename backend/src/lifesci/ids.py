from datetime import UTC, datetime
from hashlib import sha256
import json


def utc_now() -> datetime:
    return datetime.now(UTC)


def iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def canonical_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def content_hash(value: object) -> str:
    data = value if isinstance(value, bytes) else canonical_json(value).encode()
    return sha256(data).hexdigest()
