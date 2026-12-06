"""Organization membership discovery; role assignments remain authoritative.

The private directory is a projection for discovering a person's organizations.
Every access rechecks live roles in the destination tenant. It never grants access.
"""
from __future__ import annotations
from typing import Any
from .identity import IdentityService
from .store import RecordStore

DIRECTORY = '__identity_directory__'


class OrganizationService:
    def __init__(self, store: RecordStore, identity: IdentityService, legacy_tenant: str = ''):
        self.store, self.identity, self.legacy_tenant = store, identity, legacy_tenant

    def remember(self, actor: str, tenant: str) -> None:
        with self.store.transaction(actor) as tx:
            tx.lock_command(DIRECTORY, actor)
            rec = tx.get(DIRECTORY, 'account_organizations', actor)
            ids = list(rec.state['tenant_ids']) if rec else []
            if tenant in ids:
                return
            tx.put(DIRECTORY, 'account_organizations', actor, {'tenant_ids': [*ids, tenant]},
                   expected_revision=rec.revision if rec else None, action='index_membership')

    def organizations(self, actor: str) -> list[dict[str, Any]]:
        rec = self.store.read().get(DIRECTORY, 'account_organizations', actor)
        ids = list(rec.state['tenant_ids']) if rec else []
        if self.legacy_tenant and self.legacy_tenant not in ids:
            ids.append(self.legacy_tenant)
        out = []
        for tenant in ids:
            ctx = self.identity.context_for(tenant, actor)
            if not ctx.roles:
                continue
            org = self.store.read().get(tenant, 'organization', tenant)
            out.append({'id': tenant, 'name': org.state['name'] if org else tenant,
                        'roles': sorted(ctx.roles), 'site_ids': sorted(ctx.site_ids)})
        return out
