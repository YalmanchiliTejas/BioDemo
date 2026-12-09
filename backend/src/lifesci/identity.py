"""Local reviewer and operator permissions, scoped to saved tenant/site assignments."""
from dataclasses import dataclass

from .store import RecordStore

POLICY = {
    "qa": frozenset({"read", "propose", "approve", "export"}),
    "qa_reviewer": frozenset({"read", "approve", "export"}),
    "operator": frozenset({"read", "propose"}),
}


@dataclass(frozen=True)
class AccessContext:
    tenant_id: str
    actor_id: str
    role_scopes: tuple[tuple[str, str | None], ...]
    actor_kind: str = "person"


class IdentityService:
    def __init__(self, store: RecordStore):
        self.store = store

    def assign_role(self, tenant_id: str, actor_id: str, role: str, *, site_id: str | None = None) -> None:
        role_id = f"{actor_id}:{role}:{site_id or '*'}"
        with self.store.transaction("local-setup") as tx:
            if tx.get(tenant_id, "role_assignment", role_id) is None:
                tx.put(tenant_id, "role_assignment", role_id, {
                    "actor_id": actor_id, "role": role, "site_id": site_id, "revoked_at": None,
                }, expected_revision=None, action="assign_role")

    def context_for(self, tenant_id: str, actor_id: str, *, actor_kind: str = "person") -> AccessContext:
        roles = self.store.read().list(tenant_id, "role_assignment")
        scopes = tuple((item.state["role"], item.get("site_id")) for item in roles
                       if item.get("actor_id") == actor_id and not item.get("revoked_at"))
        return AccessContext(tenant_id, actor_id, scopes, actor_kind)

    def check(self, ctx: AccessContext, action: str, *, site_id: str | None) -> bool:
        return ctx.actor_kind == "person" and any(
            action in POLICY.get(role, ()) and (scope is None or scope == site_id)
            for role, scope in ctx.role_scopes
        )

    def require(self, ctx: AccessContext, action: str, *, site_id: str | None) -> None:
        if not self.check(ctx, action, site_id=site_id):
            raise PermissionError(f"This account lacks permission to {action} the document at this site.")
