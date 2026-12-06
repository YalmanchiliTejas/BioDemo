"""Permission checks and durable commands shared by the diagnostic interfaces."""
from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
import os
import re
from pathlib import Path
from secrets import token_urlsafe

from pydantic import TypeAdapter

from ..ids import content_hash, iso, parse_iso, utc_now
from ..store import ConflictError
from . import audit, demo, engine
from .causal import MODEL, MODEL_HASH
from .contracts import ContextOfUse, EvidencePacketV1, SMEPrecedentRecord
from .hardware_gate import simulate_equipment
from .hosted_narrator import order_draft
from .ingestion import Scope, SiteMappingConfig, parse_lims_columns

PACKET = "diagnostic_evidence_packet"
MAPPING = "diagnostic_site_mapping"
PRECEDENT = "diagnostic_sme_precedent"
OUTCOME = "diagnostic_check_outcome"
REVIEW = "diagnostic_qa_review"
TOKEN = "diagnostic_delegation"
PRODUCT_ACCESS = "diagnostic_product"
OFFLINE_DEMO_TENANT = "demo-northfield"


class DiagnosticService:
    def __init__(self, platform, *, development: bool, policies: tuple[ContextOfUse, ...] = ()):
        self.platform = platform
        self.development = development
        self.policies = {scope_key(policy.scope): policy for policy in policies}
        if len(self.policies) != len(policies):
            raise ValueError("duplicate diagnostic scope")

    @classmethod
    def from_env(cls, platform, *, development: bool):
        file = os.environ.get("SIEVANCE_DIAGNOSTIC_SCOPE_FILE")
        policies = TypeAdapter(tuple[ContextOfUse, ...]).validate_json(Path(file).read_bytes()) if file else ()
        return cls(platform, development=development, policies=policies)

    def _demo_allowed(self, ctx) -> bool:
        if self.development and ctx.tenant_id == OFFLINE_DEMO_TENANT:
            return True
        # Public demos receive their own tenant and no site's real records.
        return ctx.tenant_id.startswith("demo_") and bool(ctx.roles)

    def require_active_demo(self, tenant: str) -> None:
        # Lookup the demo registry outside transactions bound to a demo's own tenant.
        if tenant.startswith("demo_"):
            provider = self.platform.demo
            if provider.view(tenant)["status"] != "active":
                raise PermissionError("this demonstration has expired")

    def _authorize(self, ctx, scope: Scope, action: str = "read", kind: str = PACKET, tx=None) -> ContextOfUse:
        if ctx.tenant_id != scope.tenant_id or (ctx.site_ids and scope.site_id not in ctx.site_ids):
            raise PermissionError("diagnostic scope is outside your tenant or site")
        if ctx.actor_kind != "person" and (ctx.actor_kind != "agent" or not ctx.delegated_from):
            raise PermissionError("diagnostics require an individual user or delegated authority")
        policy = self.policies.get(scope_key(scope))
        if policy is None and self._demo_allowed(ctx):
            sample = demo.policy(ctx.tenant_id)
            if sample.scope == scope:
                policy = sample
        if policy is None:
            raise PermissionError("diagnostics are unavailable for this product scope")
        tx = tx or self.platform.store.read()
        if not policy.synthetic and not any(
                grant["resource_kind"] == PRODUCT_ACCESS and grant["resource_id"] == scope.product_scope
                and grant["site_id"] == scope.site_id and "read" in grant["actions"]
                for grant in self.platform.identity.live_grants(ctx.tenant_id, ctx.delegated_from or ctx.actor_id, tx)):
            raise PermissionError("this product scope requires a current site and product grant")
        self.platform.identity.require(ctx, action, kind, scope_key(scope), site_id=scope.site_id, tx=tx)
        return policy

    def _qa(self, ctx, scope, kind, tx):
        if ctx.actor_kind != "person" or ctx.delegated_from or not ctx.roles.intersection({"qa", "qa_reviewer"}):
            raise PermissionError("a QA reviewer must record this decision")
        if ctx.role_scopes is not None and not any(role in {"qa", "qa_reviewer"} and site in {None, scope.site_id}
                                                  for role, site in ctx.role_scopes):
            raise PermissionError("QA review is outside your assigned site")
        if not self.development and ctx.authentication is None:
            raise PermissionError("sign in to record a QA decision")
        return self._authorize(ctx, scope, "sign", kind, tx)

    def _sign(self, ctx, scope, kind, record, reason, meaning):
        return self.platform.signatures.sign(ctx, kind, record.id, expected_revision=record.revision,
                                             meaning=meaning, reason=reason, site_id=scope.site_id,
                                             authentication={"method": "development"} if self.development else None)

    def list_scopes(self, ctx):
        scopes = [policy.scope for policy in self.policies.values() if policy.scope.tenant_id == ctx.tenant_id]
        if self._demo_allowed(ctx):
            scopes.append(demo.policy(ctx.tenant_id).scope)
        result = []
        for scope, choice in {scope_key(item): item for item in scopes}.items():
            try:
                policy = self._authorize(ctx, choice)
            except PermissionError:
                continue
            caps = {}
            for name, action, kind in (
                ("run", "comment", PACKET), ("log_outcome", "comment", OUTCOME),
                ("export", "export", PACKET), ("propose_mapping", "configure", MAPPING),
            ):
                caps[name] = self.platform.identity.check(ctx, action, kind, scope, site_id=choice.site_id).allowed
            caps["run"] &= "GMP_TRIAGE" in policy.allowed_modes
            caps["qa_review"] = (ctx.actor_kind == "person" and not ctx.delegated_from
                                 and bool(ctx.roles.intersection({"qa", "qa_reviewer"}))
                                 and (ctx.role_scopes is None or any(role in {"qa", "qa_reviewer"}
                                      and site in {None, choice.site_id} for role, site in ctx.role_scopes)))
            result.append({**policy.model_dump(mode="json"), "capabilities": caps})
        return {"scopes": result, "model_artifact_hash": MODEL_HASH,
                "scenarios": [{"key": key, "label": value} for key, value in demo.SCENARIOS.items()]}

    def _mapping(self, tx, policy, version):
        if policy.synthetic and version == demo.DEMO_MAPPING.mapping_version:
            return demo.DEMO_MAPPING
        row = tx.get(policy.scope.tenant_id, MAPPING, scoped_key(policy.scope, version))
        if row is None or row.state["status"] != "APPROVED":
            raise ValueError("approve this mapping version before running triage")
        return SiteMappingConfig.model_validate(row.state["mapping"])

    def list_mappings(self, ctx, scope):
        policy = self._authorize(ctx, scope, kind=MAPPING)
        records = self.platform.store.read().find(ctx.tenant_id, MAPPING, "scope_key", scope_key(scope))
        entries = [{"status": row.state["status"], "mapping": row.state["mapping"]} for row in records]
        if policy.synthetic:
            entries.insert(0, {"status": "APPROVED_FIXTURE", "mapping": demo.DEMO_MAPPING.model_dump(mode="json")})
        return {"mappings": entries}

    def propose_mapping(self, ctx, scope, definition):
        key = scope_key(scope)
        rid = scoped_key(scope, definition.mapping_version)
        with self.platform.store.transaction(ctx.actor_id) as tx:
            tx.lock_command(ctx.tenant_id, key)
            policy = self._authorize(ctx, scope, "configure", MAPPING, tx)
            if policy.synthetic:
                raise ValueError("the demonstration uses its fixed fixture mapping")
            proposed = {"scope_key": key, "status": "PENDING_QA", "mapping": definition.model_dump(mode="json")}
            existing = tx.get(ctx.tenant_id, MAPPING, rid)
            if existing:
                if existing.state == proposed:
                    return existing.state
                raise ConflictError("choose a new mapping version for revised mappings")
            tx.put(ctx.tenant_id, MAPPING, rid, proposed, expected_revision=None, action="propose_diagnostic_mapping")
            audit.append(tx, ctx, policy, key, "MAPPING_PROPOSED", {"mapping_hash": content_hash(proposed["mapping"])})
        return proposed

    def approve_mapping(self, ctx, scope, version):
        key = scope_key(scope)
        rid = scoped_key(scope, version)
        with self.platform.store.transaction(ctx.actor_id) as tx:
            tx.lock_command(ctx.tenant_id, key)
            policy = self._qa(ctx, scope, MAPPING, tx)
            prior = tx.require(ctx.tenant_id, MAPPING, rid)
            if prior.state["status"] == "APPROVED":
                return prior.state
            approved = SiteMappingConfig(**prior.state["mapping"], approved_at=utc_now(),
                                         approved_by=content_hash(ctx.actor_id)).model_dump(mode="json")
            state = {**prior.state, "status": "APPROVED", "mapping": approved}
            record = tx.put(ctx.tenant_id, MAPPING, rid, state, expected_revision=prior.revision,
                            action="approve_diagnostic_mapping")
            sig = self._sign(ctx, scope, MAPPING, record, "Approved diagnostic tag and LIMS mapping", "approved")
            audit.append(tx, ctx, policy, key, "MAPPING_APPROVED",
                         {"mapping_hash": content_hash(approved), "e_signature": sig.to_dict()})
        return state

    def parse_lims(self, ctx, scope, version, columns, metadata):
        policy = self._authorize(ctx, scope)
        mapping = self._mapping(self.platform.store.read(), policy, version)
        assay = parse_lims_columns(mapping, columns, metadata)
        if mapping.lims_units.get(assay.assay_type) != assay.unit:
            raise ValueError("assay method or unit is outside the approved mapping")
        return assay

    def run_demo(self, ctx, scope, scenario):
        policy = self._authorize(ctx, scope)
        if not policy.synthetic or scenario not in demo.SCENARIOS:
            raise ValueError("demonstration case is unavailable")
        return self.run(ctx, demo.fixture(scope, scenario))

    def run(self, ctx, intake):
        scope = intake.scope
        key = scope_key(scope)
        with self.platform.store.transaction(ctx.actor_id) as tx:
            tx.lock_command(ctx.tenant_id, key)
            policy = self._authorize(ctx, scope, "comment", PACKET, tx)
            if "GMP_TRIAGE" not in policy.allowed_modes:
                raise PermissionError("triage is outside the context-of-use policy")
            mapping = self._mapping(tx, policy, intake.mapping_version)
            draft = engine.analyze(intake, policy, mapping, [])
            # Retrieve only QA-signed, distinct historical cases matching the same equipment and failure signature.
            family = content_hash([key, intake.unit_op_id, intake.equipment_id, draft.decision_state,
                                   draft.eig_recommended_tests[0].test_id if draft.eig_recommended_tests else None])
            prior = tx.find(ctx.tenant_id, PRECEDENT, "family", family)
            precedents = [SMEPrecedentRecord.model_validate(row.state["precedent"]) for row in sorted(
                prior, key=lambda row: (row.state["precedent"]["observed_at"], row.id), reverse=True
            ) if row.state["batch_label"] != draft.batch_label and
                parse_iso(row.state["precedent"]["observed_at"]) < intake.assay.timestamp][:3]
            if precedents:
                packet = engine.attach_precedents(draft, precedents)
            else:
                packet = draft
            if tx.get(ctx.tenant_id, PACKET, packet.packet_id) is None:
                state = {"scope_key": key, "family": family, "packet": packet.model_dump(mode="json"),
                         "basis": {"policy": policy.model_dump(mode="json"), "mapping": mapping.model_dump(mode="json"),
                                   "model": MODEL}}
                record = tx.put(ctx.tenant_id, PACKET, packet.packet_id, state,
                                expected_revision=None, action="record_diagnostic_packet")
                audit.append(tx, ctx, policy, key, "TRIAGE_RECORDED", {
                    "packet_id": packet.packet_id, "packet_hash": record.content_hash,
                    "input_data_hashes": [c.record_hash for c in packet.source_citations],
                    "mapping_hash": packet.mapping_hash, "scm_artifact_hash": MODEL_HASH,
                    "ude_artifact_hash": None, "llm_model_snapshot": None, "prompt_hash": None,
                    "response_hash": content_hash(state["packet"]["draft"]), "verifier_pass": True,
                })
        return packet

    def _packet(self, ctx, scope, packet_id, tx):
        row = tx.require(ctx.tenant_id, PACKET, packet_id)
        if row.state["scope_key"] != scope_key(scope):
            raise PermissionError("evidence packet is outside the requested scope")
        return row

    def read(self, ctx, scope, packet_id):
        self._authorize(ctx, scope)
        tx = self.platform.store.read()
        return EvidencePacketV1.model_validate(self._packet(ctx, scope, packet_id, tx).state["packet"])

    def list_packets(self, ctx, scope):
        self._authorize(ctx, scope)
        rows = self.platform.store.read().select(ctx.tenant_id, PACKET, (
            "packet.batch_label", "packet.decision_state"
        ), where={"scope_key": [scope_key(scope)]}, limit=30)
        return [{"packet_id": row["id"], "batch_label": row["packet.batch_label"], "recorded_at": row["updated_at"],
                 "decision_state": row["packet.decision_state"]} for row in rows]

    def log_outcome(self, ctx, data):
        scope = data.scope
        key = scope_key(scope)
        if data.observed_at > utc_now():
            raise ValueError("the observation time must be in the past")
        with self.platform.store.transaction(ctx.actor_id) as tx:
            tx.lock_command(ctx.tenant_id, key)
            policy = self._authorize(ctx, scope, "comment", OUTCOME, tx)
            row = self._packet(ctx, scope, data.packet_id, tx)
            packet = row.state["packet"]
            if not any(test["test_id"] == data.test_id for test in packet["eig_recommended_tests"]):
                raise ValueError("choose a check from this evidence packet")
            issued_at = max(parse_iso(source["timestamp"]) for source in packet["source_citations"])
            if data.observed_at < issued_at:
                raise ValueError("the observation must follow the diagnostic evidence")
            if data.source_uri.startswith("synthetic:") != policy.synthetic:
                raise ValueError("the observation source must match the site or demonstration context")
            if any(c["source_uri"] == data.source_uri for c in packet["source_citations"]):
                raise ValueError("provide a source for the independent physical check")
            result = data.model_dump(mode="json", exclude={"scope"})
            rid = content_hash([data.packet_id, data.test_id, data.source_uri])
            prior = tx.get(ctx.tenant_id, OUTCOME, rid)
            if prior:
                if any(prior.state[k] != value for k, value in result.items()):
                    raise ConflictError("this check already has an outcome for the supplied source")
                return prior.state
            state = {**result, "outcome_id": rid, "status": "PENDING_QA"}
            record = tx.put(ctx.tenant_id, OUTCOME, rid, state, expected_revision=None, action="log_diagnostic_outcome")
            audit.append(tx, ctx, policy, key, "CHECK_OUTCOME_RECORDED",
                         {"packet_id": data.packet_id, "outcome_hash": record.content_hash})
        return state

    def approve_outcome(self, ctx, data):
        scope, key = data.scope, scope_key(data.scope)
        with self.platform.store.transaction(ctx.actor_id) as tx:
            tx.lock_command(ctx.tenant_id, key)
            policy = self._qa(ctx, scope, OUTCOME, tx)
            packet = self._packet(ctx, scope, data.packet_id, tx)
            row = tx.require(ctx.tenant_id, OUTCOME, data.outcome_id)
            old = row.state
            if old["packet_id"] != data.packet_id:
                raise PermissionError("outcome does not belong to this packet")
            if old["status"] == "QA_VERIFIED":
                return old
            state = {**old, "status": "QA_VERIFIED"}
            record = tx.put(ctx.tenant_id, OUTCOME, row.id, state, expected_revision=row.revision, action="verify_diagnostic_outcome")
            sig = self._sign(ctx, scope, OUTCOME, record, data.reason, "verified")
            precedent = SMEPrecedentRecord(outcome=old["outcome"], observed_at=old["observed_at"], evidence_uri=old["source_uri"])
            tx.put(ctx.tenant_id, PRECEDENT, row.id, {
                "family": packet.state["family"], "batch_label": packet.state["packet"]["batch_label"],
                "packet_id": data.packet_id, "signature_id": sig.signature_id, "precedent": precedent.model_dump(mode="json")
            }, expected_revision=None, action="record_non_binding_precedent")
            audit.append(tx, ctx, policy, key, "CHECK_OUTCOME_QA_VERIFIED", {
                "packet_id": data.packet_id, "outcome_hash": record.content_hash, "e_signature": sig.to_dict()
            })
        return state

    def review(self, ctx, data):
        scope, key = data.scope, scope_key(data.scope)
        rid = content_hash([data.packet_id, ctx.actor_id, data.decision, data.reason])
        with self.platform.store.transaction(ctx.actor_id) as tx:
            tx.lock_command(ctx.tenant_id, key)
            policy = self._qa(ctx, scope, REVIEW, tx)
            packet = self._packet(ctx, scope, data.packet_id, tx)
            prior = tx.get(ctx.tenant_id, REVIEW, rid)
            if prior:
                return prior.state
            state = {"packet_id": data.packet_id, "packet_hash": packet.content_hash,
                     "decision": data.decision, "reason": data.reason, "signed_at": iso(utc_now())}
            record = tx.put(ctx.tenant_id, REVIEW, rid, state, expected_revision=None, action="review_diagnostic_packet")
            sig = self._sign(ctx, scope, REVIEW, record, data.reason, "reviewed")
            audit.append(tx, ctx, policy, key, "QA_REVIEW_RECORDED", {
                "packet_id": data.packet_id, "qa_human_disposition": data.decision, "e_signature": sig.to_dict()
            })
        return state

    def reviews(self, ctx, scope, packet_id):
        self._authorize(ctx, scope)
        tx = self.platform.store.read()
        self._packet(ctx, scope, packet_id, tx)
        return {"reviews": [row.state for row in tx.find(ctx.tenant_id, REVIEW, "packet_id", packet_id)],
                "outcomes": [row.state for row in tx.find(ctx.tenant_id, OUTCOME, "packet_id", packet_id)]}

    def audit_export(self, ctx, scope, packet_id=None):
        key = scope_key(scope)
        with self.platform.store.transaction(ctx.actor_id) as tx:
            tx.lock_command(ctx.tenant_id, key)
            policy = self._authorize(ctx, scope, "export", PACKET, tx)
            record = self._packet(ctx, scope, packet_id, tx).state if packet_id else None
            chain = audit.export(tx, ctx.tenant_id, key)
            return {"package_version": "1", "policy": policy.model_dump(mode="json"),
                    "evidence_packet": record["packet"] if record else None,
                    "packet_basis": record.get("basis") if record else None, "audit_chain": chain}

    def narrate(self, ctx, scope, packet_id):
        packet = self.read(ctx, scope, packet_id)
        draft, details = order_draft(packet)
        if details["narrator_status"] != "DETERMINISTIC":
            key = scope_key(scope)
            with self.platform.store.transaction(ctx.actor_id) as tx:
                tx.lock_command(ctx.tenant_id, key)
                policy = self._authorize(ctx, scope, tx=tx)
                audit.append(tx, ctx, policy, key, "NARRATION_VERIFIED",
                             {"packet_id": packet_id, **details})
        return {"draft": draft, "status": details["narrator_status"]}

    def sandbox(self, ctx, data):
        policy = self._authorize(ctx, data.scope)
        if "MSAT_SANDBOX" not in policy.allowed_modes:
            raise PermissionError("equipment simulation is outside the context-of-use policy")
        return simulate_equipment(data.observed_change_kg, data.inlet_change_kg, data.outlet_change_kg, data.tolerance_kg)

    def issue_token(self, ctx, scope):
        if ctx.actor_kind != "person" or ctx.delegated_from or (not self.development and ctx.authentication is None):
            raise PermissionError("sign in directly to grant diagnostic tool access")
        expires = utc_now() + timedelta(minutes=15)
        token = f"{ctx.tenant_id}.{token_urlsafe(32)}"
        key = scope_key(scope)
        with self.platform.store.transaction(ctx.actor_id) as tx:
            tx.lock_command(ctx.tenant_id, key)
            policy = self._authorize(ctx, scope, tx=tx)
            can_log = self.platform.identity.check(ctx, "comment", OUTCOME, key, site_id=scope.site_id, tx=tx).allowed
            tx.put(ctx.tenant_id, TOKEN, content_hash(token), {
                "owner": ctx.actor_id, "scope": scope.model_dump(), "expires_at": iso(expires), "can_log": can_log
            }, expected_revision=None, action="issue_diagnostic_delegation")
            audit.append(tx, ctx, policy, key, "TOOL_ACCESS_GRANTED", {"expires_at": iso(expires), "can_log": can_log})
        return {"access_token": token, "token_type": "Bearer", "expires_at": iso(expires)}

    def authenticate_tool(self, authorization):
        if not authorization or not authorization.startswith("Bearer ") or len(authorization) > 150:
            raise PermissionError("use a scoped diagnostic bearer token")
        token = authorization[7:]
        tenant, separator, secret = token.rpartition(".")
        if not separator or not secret or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", tenant):
            raise PermissionError("use a scoped diagnostic bearer token")
        row = self.platform.store.read().get(tenant, TOKEN, content_hash(token))
        if row is None or parse_iso(row.state["expires_at"]) <= utc_now():
            raise PermissionError("diagnostic bearer token is invalid or expired")
        state = row.state
        self.require_active_demo(tenant)
        owner = self.platform.identity.context_for(tenant, state["owner"])
        # Keep only the owner's current permissions and force the delegated actor to the token scope.
        ctx = replace(owner, actor_kind="agent", delegated_from=owner.actor_id)
        scope = Scope.model_validate(state["scope"])
        self._authorize(ctx, scope)
        return ctx, scope, state["can_log"]


def scope_key(scope: Scope) -> str:
    return content_hash(scope.model_dump())


def scoped_key(scope: Scope, resource: str) -> str:
    return content_hash([scope_key(scope), resource])
