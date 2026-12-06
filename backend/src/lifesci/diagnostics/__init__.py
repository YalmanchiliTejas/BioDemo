"""Deterministic diagnostic workspace."""


def is_scoped_record(kind: str, state: dict | None = None) -> bool:
    """Product-scoped diagnostics are accessed only through their authorized service."""
    signed_kind = (state or {}).get("record_kind")
    return kind.startswith("diagnostic_") or (
        kind == "signature" and isinstance(signed_kind, str) and signed_kind.startswith("diagnostic_")
    )
