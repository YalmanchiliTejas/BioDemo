"""Append-only diagnostic audit events alongside the owning transaction."""
from ..ids import content_hash, iso, utc_now

KIND = "diagnostic_audit_event"
HEAD = "diagnostic_audit_head"
GENESIS = "0" * 64


def append(tx, ctx, policy, scope_key: str, action: str, details: dict) -> None:
    tenant = ctx.tenant_id
    head = tx.get(tenant, HEAD, scope_key)
    sequence = head.state["sequence"] + 1 if head else 1
    state = {
        "sequence": sequence, "prev_entry_hash": head.state["entry_sha256"] if head else GENESIS,
        "timestamp_utc": iso(utc_now()), "user_id": ctx.delegated_from or ctx.actor_id,
        "actor_kind": ctx.actor_kind, "obo_rbac_scope": policy.scope.model_dump(),
        "authorization_version": ctx.authorization_version, "tenant_id": tenant,
        "scope_key": scope_key, "action": action,
        "cou_policy_version": policy.policy_version, **details,
    }
    state["entry_sha256"] = content_hash(state)
    tx.put(tenant, KIND, f"{scope_key}.{sequence:012d}", state, expected_revision=None, action="append_diagnostic_audit")
    tx.put(tenant, HEAD, scope_key, {"sequence": sequence, "entry_sha256": state["entry_sha256"]},
           expected_revision=head.revision if head else None, action="advance_diagnostic_audit")


def export(tx, tenant: str, key: str) -> dict:
    head = tx.get(tenant, HEAD, key)
    # The scope lock in the caller gives these reads a consistent snapshot.
    entries = [row.state for row in tx.find(tenant, KIND, "scope_key", key)]
    entries.sort(key=lambda entry: entry["sequence"])
    previous = GENESIS
    for sequence, entry in enumerate(entries, 1):
        body = {k: v for k, v in entry.items() if k != "entry_sha256"}
        if (entry["sequence"] != sequence or entry["prev_entry_hash"] != previous
                or content_hash(body) != entry["entry_sha256"]):
            return {"integrity": "FAILED", "entries": entries}
        previous = entry["entry_sha256"]
    expected = {"sequence": len(entries), "entry_sha256": previous}
    valid = (head is None and not entries) or (head is not None and head.state == expected)
    return {"integrity": "VERIFIED" if valid else "FAILED", "entries": entries}
