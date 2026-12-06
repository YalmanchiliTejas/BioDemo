from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json

import pytest
from fastapi.testclient import TestClient

from src.lifesci.api import create_app
from src.lifesci.container import Platform
from src.lifesci.devaccounts import TENANT
from src.lifesci.diagnostics import audit, demo
from src.lifesci.diagnostics.causal import MODEL_HASH
from src.lifesci.diagnostics.contracts import ContextOfUse, EvidencePacketV1
from src.lifesci.diagnostics.hosted_narrator import order_draft
from src.lifesci.diagnostics.ingestion import Scope, normalize
from src.lifesci.diagnostics.narrator import verify_draft
from src.lifesci.diagnostics.service import scope_key
from src.lifesci.ids import canonical_json, content_hash, use_clock
from src.lifesci.store import RecordStore

BASE = "/v1/diagnostics"
SCOPE = demo.policy(TENANT).scope.model_dump()


def headers(tenant=TENANT, actor="qa"):
    return {"X-Tenant-Id": tenant, "X-Actor-Id": actor}


@pytest.fixture
def platform(monkeypatch):
    monkeypatch.setenv("LIFESCI_AUTH_MODE", "development")
    monkeypatch.delenv("SIEVANCE_DIAGNOSTIC_SCOPE_FILE", raising=False)
    store = Platform(RecordStore())
    store.identity.assign_role(TENANT, "qa", "qa", site_id="NF1")
    store.identity.assign_role(TENANT, "other-site", "qa", site_id="NF2")
    return store


@pytest.fixture
def client(platform):
    return TestClient(create_app(platform))


def run(client, scenario):
    response = client.post(BASE + "/demo", headers=headers(), json={"scope": SCOPE, "scenario": scenario})
    assert response.status_code == 200, response.text
    return response.json()


def tool(client, token, name, args):
    return client.post(BASE + "/mcp", headers={"Authorization": f"Bearer {token}", "MCP-Protocol-Version": "2025-06-18"},
                       json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                             "params": {"name": name, "arguments": args}})


def test_hardware_fault_stops_estimation_and_pressure_disagreement_is_detected(client):
    packet = run(client, "hardware")
    assert packet["decision_state"] == "HARDWARE_FAULT_DETECTED"
    assert packet["causal_posteriors"] is None
    assert packet["physical_residuals"] == []
    assert packet["eig_recommended_tests"][0]["test_id"] == "instrument_check"
    assert any("TAG_214_PV" in item for item in packet["hardware_gate_result"]["issues"])
    passed = run(client, "equipment")
    assert passed["hardware_gate_result"]["state"] == "PASSED"
    mass = next(r for r in passed["physical_residuals"] if r["measurement"] == "mass_balance")
    assert mass["reference"] == 4.25 and mass["observed"] == 4.1 and mass["residual"] == -0.15

    data = demo.fixture(demo.policy(TENANT).scope, "equipment").model_dump(mode="json")
    for row in data["telemetry"]:
        if row["tag_id"] == "TAG_214_PV":
            row["value"] += 2200
    mismatch = client.post(BASE + "/triage", headers=headers(), json=data)
    assert mismatch.status_code == 200, mismatch.text
    assert mismatch.json()["hardware_gate_result"]["state"] == "HARDWARE_FAULT_DETECTED"
    assert mismatch.json()["causal_posteriors"] is None


def test_small_batch_attribution_uses_coa_measurements_and_control_bias(client):
    lab, material = run(client, "lab"), run(client, "material")
    for packet, hypothesis, test in [(lab, "phase_i_lab", "alternate_assay"),
                                     (material, "phase_ii_process_material", "certificate_recheck")]:
        assert packet["decision_state"] == "QA_REVIEW_REQUIRED"
        assert packet["physics_bypassed"] and packet["physical_residuals"] == []
        estimates = {key: packet["causal_posteriors"][key] for key in ("phase_i_lab", "phase_ii_process_material", "unmodeled")}
        assert max(estimates, key=estimates.get) == hypothesis
        assert sum(estimates.values()) == pytest.approx(1)
        assert packet["eig_recommended_tests"][0]["test_id"] == test
        assert len([c for c in packet["source_citations"] if c["source_uri"].startswith("synthetic://coa/")]) == 9
    data = demo.fixture(demo.policy(TENANT).scope, "material").model_dump(mode="json")
    data["materials"][0]["material_lot_id"] = "COMPLETELY-NEW-LOT"
    data["genealogy"]["parent_lot_ids"] = ["COMPLETELY-NEW-LOT"]
    response = client.post(BASE + "/triage", headers=headers(), json=data)
    assert response.status_code == 200, response.text
    assert response.json()["causal_posteriors"]["phase_ii_process_material"] == material["causal_posteriors"]["phase_ii_process_material"]


def test_unmodeled_confounder_abstains_and_returns_ranked_checks(client):
    packet = run(client, "unknown")
    assert packet["decision_state"] == "ABSTAIN_EVIDENCE_AMBIGUOUS"
    assert packet["h_u_score"] > 0.7
    scores = [candidate["expected_information_bits"] for candidate in packet["eig_recommended_tests"]]
    assert scores == sorted(scores, reverse=True)
    assert all(test["requires_qa_authorization"] for test in packet["eig_recommended_tests"])


def test_gmp_packet_replays_identically_in_five_concurrent_requests(client):
    with ThreadPoolExecutor(max_workers=5) as pool:
        packets = list(pool.map(lambda _: run(client, "equipment"), range(5)))
    assert len({canonical_json(packet) for packet in packets}) == 1
    for citation in packets[0]["source_citations"]:
        assert citation["record_hash"] == content_hash(citation["exact_value"])
    assert packets[0]["model_artifact_hashes"]["diagnostic_scm"] == MODEL_HASH
    response = client.get(BASE + "/audit", headers=headers(), params=SCOPE)
    assert [e["action"] for e in response.json()["audit_chain"]["entries"]] == ["TRIAGE_RECORDED"]
    request = demo.fixture(demo.policy(TENANT).scope, "equipment").model_dump(mode="json")
    request["expected_model_hash"] = "f" * 64
    assert client.post(BASE + "/triage", headers=headers(), json=request).status_code == 400


def test_citation_verifier_rejects_number_citation_and_entity_substitution(client):
    packet = EvidencePacketV1.model_validate(run(client, "equipment"))
    assert verify_draft(packet, packet.draft) == packet.draft
    for replacement in [
        {"text": packet.draft[0].text.replace("91.7", "98.7")},
        {"text": packet.draft[0].text.replace("QA-245", "QA-246")},
        {"citation_ids": ["S1"]},
        {"citation_ids": []},
    ]:
        with pytest.raises(ValueError, match="differs"):
            verify_draft(packet, [packet.draft[0].model_copy(update=replacement), *packet.draft[1:]])
    residual = next(line for line in packet.draft if line.claim_id == "mass_balance")
    swapped = [line if line != residual else line.model_copy(update={"text": "Largest mass balance residual: 0.18 kg."})
               for line in packet.draft]
    with pytest.raises(ValueError, match="differs"):
        verify_draft(packet, swapped)


def test_audit_chain_tenant_and_site_isolation_in_workspace_and_mcp(client, platform):
    packet = run(client, "lab")
    platform.identity.assign_role("tenant-b", "qa", "qa", site_id="NF1")
    path = BASE + "/packets/" + packet["packet_id"]
    assert client.get(path, headers=headers("tenant-b"), params=SCOPE).status_code == 403
    assert client.get(path, headers=headers(actor="other-site"), params=SCOPE).status_code == 403
    for generic_path in ["/v1/records/diagnostic_evidence_packet", "/v1/records/diagnostic_evidence_packet/" + packet["packet_id"]]:
        assert client.get(generic_path, headers=headers(actor="other-site")).status_code == 404
    assert client.get(path, headers=headers(), params={**SCOPE, "site_id": "NF2"}).status_code == 403
    auth = client.post(BASE + "/tool-access", headers=headers(), json={"scope": SCOPE})
    assert auth.status_code == 200, auth.text
    token = auth.json()["access_token"]
    args = {"scope": SCOPE, "packet_id": packet["packet_id"]}
    started = client.post(BASE + "/mcp", headers={"Authorization": f"Bearer {token}"},
                          json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}})
    assert started.json()["result"]["protocolVersion"] == "2025-06-18"
    assert tool(client, token, "get_evidence_packet", args).json()["result"]["structuredContent"] == packet
    for delta in [{"tenant_id": "tenant-b"}, {"site_id": "NF2"}, {"product_scope": "elsewhere"}]:
        assert tool(client, token, "get_evidence_packet", {**args, "scope": {**SCOPE, **delta}}).status_code == 403
    assert client.get(path, headers={"Authorization": f"Bearer {token}"}, params=SCOPE).status_code == 401
    exported = client.get(BASE + "/audit", headers=headers(), params=SCOPE).json()["audit_chain"]
    assert exported["integrity"] == "VERIFIED"
    for index, entry in enumerate(exported["entries"]):
        assert entry["sequence"] == index + 1
        assert entry["prev_entry_hash"] == (audit.GENESIS if index == 0 else exported["entries"][index - 1]["entry_sha256"])
        assert entry["entry_sha256"] == content_hash({key: val for key, val in entry.items() if key != "entry_sha256"})
    key = scope_key(Scope.model_validate(SCOPE))
    # Simulate a privileged replacement of the current view of a stored entry.
    with platform.store.transaction() as tx:
        old = tx.require(TENANT, audit.KIND, f"{key}.000000000001")
        tx.put(TENANT, old.kind, old.id, {**old.state, "action": "CHANGED"}, expected_revision=old.revision, action="test_corruption")
    assert client.get(BASE + "/audit", headers=headers(), params=SCOPE).json()["audit_chain"]["integrity"] == "FAILED"
    platform.identity.revoke_role(TENANT, "qa", "qa", site_id="NF1")
    assert tool(client, token, "get_evidence_packet", args).status_code == 403


def test_site_mapping_requires_qa_approval_scope_grant_and_exact_units(platform, monkeypatch, tmp_path):
    policy = ContextOfUse(scope=Scope(tenant_id="site-org", site_id="S1", product_scope="tablets"),
                          site_label="Packaging site", product_label="Tablets", unit_operations=("DRY-01",),
                          policy_version="release-v1")
    scope_file = tmp_path / "scopes.json"
    scope_file.write_text(json.dumps([policy.model_dump(mode="json")]))
    monkeypatch.setenv("SIEVANCE_DIAGNOSTIC_SCOPE_FILE", str(scope_file))
    client = TestClient(create_app(platform))
    scope = policy.scope.model_dump()
    for actor, role in [("data-owner", "admin"), ("qa", "qa")]:
        platform.identity.assign_role("site-org", actor, role, site_id="S1")
    qa = headers("site-org")
    admin = headers("site-org", "data-owner")
    assert client.get(BASE + "/mappings", headers=qa, params=scope).status_code == 403
    for actor in ["data-owner", "qa"]:
        platform.identity.grant("site-org", grantee_id=actor, resource_kind="diagnostic_product",
                                resource_id="tablets", actions=["read"], site_id="S1")
    definition = demo.DEMO_MAPPING.model_dump(mode="json", exclude={"approved_at", "approved_by"})
    body = {"scope": scope, "definition": {**definition, "mapping_version": "site-v1"}}
    assert client.post(BASE + "/mappings", headers=admin, json=body).json()["status"] == "PENDING_QA"
    approval = {"scope": scope, "mapping_version": "site-v1"}
    assert client.post(BASE + "/mappings/approve", headers=admin, json=approval).status_code == 403
    assert client.post(BASE + "/mappings/approve", headers=qa, json=approval).json()["status"] == "APPROVED"
    data = demo.fixture(policy.scope, "lab").model_dump(mode="json")
    data["mapping_version"] = "site-v1"
    for row in [data["assay"], data["genealogy"], *data["controls"], *data["materials"],
                *(item[key] for item in data["history"] for key in ["assay", "genealogy", "coa"])]:
        row["source_uri"] = "https://plant.example/" + row["source_uri"].removeprefix("synthetic://")
    row = data["assay"]
    columns = {source: row[target] for source, target in definition["lims_columns"].items()}
    metadata = {key: value for key, value in row.items() if key not in definition["lims_columns"].values()}
    parse_request = {**approval, "columns": columns, "metadata": metadata}
    parsed = client.post(BASE + "/lims/parse", json=parse_request, headers=qa)
    assert parsed.status_code == 200 and parsed.json() == row
    assert client.post(BASE + "/lims/parse", json={**parse_request, "columns": {**columns, "unused": 1}},
                       headers=qa).status_code in {400, 422}
    result = client.post(BASE + "/triage", json=data, headers=qa)
    assert result.status_code == 200, result.text
    assert result.json()["qualification_status"] == "SITE_QUALIFICATION_REQUIRED"
    data["assay"]["unit"] = "kPa"
    assert client.post(BASE + "/triage", json=data, headers=qa).status_code == 400
    data["assay"]["mistyped_field"] = True
    assert client.post(BASE + "/triage", json=data, headers=qa).status_code == 422
    assert normalize(1000, "g", "kg") == 1
    assert normalize(250, "mg/L", "mg/mL") == 0.25
    with pytest.raises(ValueError, match="incompatible"):
        normalize(1, "kPa", "kg")


def test_review_outcome_is_explicit_signed_and_reused_only_as_historical(client, platform):
    beginning = datetime(2026, 11, 4, tzinfo=timezone.utc)
    packet = run(client, "lab")
    body = {"scope": SCOPE, "packet_id": packet["packet_id"]}
    review = {**body, "decision": "REVIEWED", "reason": "Reviewed the assay and independent control."}
    assert client.post(BASE + "/review", headers=headers(actor="other-site"), json=review).status_code == 403
    first = client.post(BASE + "/review", headers=headers(), json=review)
    assert first.status_code == 200 and first.json()["decision"] == "REVIEWED"
    assert client.post(BASE + "/review", headers=headers(), json=review).json() == first.json()
    outcome = {**body, "test_id": "alternate_assay", "outcome": "CONFIRMED_LAB_ERROR",
               "source_uri": "synthetic://verification/lab", "observed_at": beginning.isoformat()}
    response = client.post(BASE + "/outcomes", headers=headers(), json=outcome)
    assert response.status_code == 200, response.text
    submitted = response.json()
    assert submitted["status"] == "PENDING_QA"
    verification = {**body, "outcome_id": submitted["outcome_id"], "reason": "Independent check recorded and verified."}
    approved = client.post(BASE + "/outcomes/approve", headers=headers(), json=verification)
    assert approved.status_code == 200 and approved.json()["status"] == "QA_VERIFIED"
    assert run(client, "lab") == packet
    data = demo.fixture(demo.policy(TENANT).scope, "lab").model_dump(mode="json")
    for row in [data["assay"], data["genealogy"], *data["controls"]]:
        row["batch_id"] = "QA-310"
        row["source_uri"] = row["source_uri"].replace("QA-241", "QA-310")
        row["timestamp"] = "2026-11-05T12:00:00+00:00"
    future = client.post(BASE + "/triage", json=data, headers=headers())
    assert future.status_code == 200, future.text
    precedent, = future.json()["sme_precedents"]
    assert precedent["status"] == "NON_BINDING"
    assert future.json()["causal_posteriors"]["phase_i_lab"] == packet["causal_posteriors"]["phase_i_lab"]
    package = client.get(BASE + "/audit", headers=headers(), params={**SCOPE, "packet_id": packet["packet_id"]}).json()
    signature = next(e["e_signature"] for e in package["audit_chain"]["entries"] if e["action"] == "QA_REVIEW_RECORDED")
    assert platform.signatures.verify(TENANT, signature["signature_id"])["binding_intact"]
    assert client.get("/v1/records/signature/" + signature["signature_id"], headers=headers(actor="other-site")).status_code == 404
    pdf = client.get(BASE + "/audit.pdf", headers=headers(), params={**SCOPE, "packet_id": packet["packet_id"]})
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF-")


def test_sandbox_is_separate_and_hosted_draft_returns_only_verified_lines(client, monkeypatch):
    payload = {"scope": SCOPE, "observed_change_kg": 4.1, "inlet_change_kg": 5,
               "outlet_change_kg": 0.75, "tolerance_kg": 0.5}
    sandbox = client.post(BASE + "/sandbox", json=payload, headers=headers()).json()
    assert sandbox["status"] == "NON_GMP_SIMULATION" and sandbox["residual_kg"] == -0.15
    assert client.get(BASE + "/packets", headers=headers(), params=SCOPE).json() == []

    packet = EvidencePacketV1.model_validate(run(client, "equipment"))
    model = "fixture-2026-01-01"
    for setting, value in {"MODEL_SNAPSHOT": model, "OPENAI_PROJECT": "fixture", "OPENAI_API_KEY": "fixture"}.items():
        monkeypatch.setenv("SIEVANCE_NARRATOR_" + setting, value)
    monkeypatch.delenv("SIEVANCE_NARRATOR_ZDR_APPROVAL_REF", raising=False)
    assert order_draft(packet, lambda *_: pytest.fail("provider called without ZDR"))[1]["narrator_status"] == "DETERMINISTIC"
    monkeypatch.setenv("SIEVANCE_NARRATOR_ZDR_APPROVAL_REF", "fixture")

    def respond(order):
        def submit(sent, request_headers):
            assert sent["store"] is False
            assert request_headers["OpenAI-Project"] == "fixture"
            assert packet.batch_label not in canonical_json(sent)
            return canonical_json({"status": "completed", "model": model, "output": [
                {"type": "message", "content": [{"type": "output_text", "text": canonical_json({"order": order})}]}
            ]}).encode()
        return submit

    ranked = [line.claim_id for line in reversed(packet.draft)]
    result, audit_fields = order_draft(packet, respond(ranked))
    assert result == list(reversed(packet.draft))
    assert audit_fields["verifier_pass"]
    result, audit_fields = order_draft(packet, respond([*ranked[:-1], "The mass was 18.2%."]))
    assert result == packet.draft and not audit_fields["verifier_pass"]


def test_delegated_token_expires_and_never_signs(client):
    at_issuance = datetime(2026, 11, 5, 12, tzinfo=timezone.utc)
    packet = run(client, "lab")
    with use_clock(lambda: at_issuance):
        issued = client.post(BASE + "/tool-access", headers=headers(), json={"scope": SCOPE}).json()
    args = {"scope": SCOPE, "packet_id": packet["packet_id"]}
    token = issued["access_token"]
    with use_clock(lambda: at_issuance):
        forbidden = tool(client, token, "review", args)
        assert forbidden.json()["error"]["code"] == -32602
    with use_clock(lambda: at_issuance.replace(minute=16)):
        denied = tool(client, token, "get_evidence_packet", args)
        assert denied.status_code == 403


def test_slim_application_only_exposes_diagnostic_and_account_interfaces(client):
    paths = set(client.get("/v1/openapi.json").json()["paths"])
    assert "/v1/diagnostics/mcp" in paths and "/v1/diagnostics/triage" in paths
    assert paths - {path for path in paths if path.startswith("/v1/diagnostics/")} == {
        "/v1/health", "/v1/account", "/v1/dev/accounts", "/v1/dev/session",
    }
    for retired_route in ("/v1/missions", "/v1/investigation-runs", "/v1/tasks", "/v1/records/evidence"):
        assert client.get(retired_route, headers=headers()).status_code == 404


def test_seeded_qa_account_can_enter_the_reduced_workspace(client, monkeypatch):
    monkeypatch.delenv("LIFESCI_DEV_PASSWORD", raising=False)
    response = client.post("/v1/dev/session", json={"email": "qa@sievance.local", "password": "sievance-local"})
    assert response.status_code == 200, response.text
    account = response.json()
    identity = headers(account["tenant_id"], account["actor_id"])
    assert client.get("/v1/account", headers=identity).json()["organizations"][0]["id"] == account["tenant_id"]
    scope = client.get(BASE + "/scopes", headers=identity).json()["scopes"][0]
    assert scope["capabilities"]["qa_review"]
    assert client.post(BASE + "/demo", headers=identity, json={"scope": scope["scope"], "scenario": "lab"}).status_code == 200
