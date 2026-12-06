# Sievance diagnostic architecture

The active application is the diagnostic core. Open the [pruning inventory](MIGRATION_PLAN.md) for the archived platform scope, checkout size, and verification. For local startup, follow the [repository guide](README.md). For production settings and MCP, see the [backend guide](backend/README.md).

| Boundary | Implementation |
| --- | --- |
| Intake and mapping | Typed telemetry, assay, CoA and genealogy. Tag and unit checks, a LIMS column parser, and QA-approved mapping revisions. [Intake](backend/src/lifesci/diagnostics/ingestion.py) |
| Equipment gate and sandbox | Load-cell and totalizer closure, primary/reference pressure comparison, calibration flags, and static-assay bypass. The sandbox simulates inert equipment balances separately. [Equipment](backend/src/lifesci/diagnostics/hardware_gate.py) |
| Model | `inert-release-assay-v1`, algorithm version 2, is a fixed Bayesian evidence model. It combines laboratory control and material certificate signals, estimates an unknown-cause posterior, and ranks checks by expected information gain. Historical in-spec certificates inform the pooled baseline. [Code](backend/src/lifesci/diagnostics/causal.py), [frozen artifact](backend/src/lifesci/diagnostics/frozen_assay_model.json) |
| Evidence and draft | `EvidencePacketV1` binds source values, timestamps and hashes to model outputs. The deterministic narrator verifies the claim text and citation identifiers. The optional hosted adapter receives only claim names for ordering. Its approved model snapshot and ZDR project are deployment settings. [Contract](backend/src/lifesci/diagnostics/contracts.py), [verifier](backend/src/lifesci/diagnostics/narrator.py), [adapter](backend/src/lifesci/diagnostics/hosted_narrator.py) |
| QA, memory and audit | Signed packet reviews, separately verified physical outcomes, non-binding historical precedents, and a SHA-256 chain per tenant, site and product. JSON includes the chain and selected evidence. The PDF is a readable review copy. [Commands](backend/src/lifesci/diagnostics/service.py), [chain](backend/src/lifesci/diagnostics/audit.py) |
| Access and entry points | The web workspace, REST, and MCP resolve authority from verified identities, live assignments, product grants and short-lived delegation. [Application host](backend/src/lifesci/api.py), [REST](backend/src/lifesci/diagnostics/api.py), [MCP](backend/src/lifesci/diagnostics/mcp_server.py), [UI](frontend/components/diagnostics/DiagnosticWorkspace.tsx) |

The implemented operating scope is static assays and inert equipment checks. The model's parameters are synthetic assumptions. Site qualification, live UDE training and scale-up, and vendor token exchange remain outside this release.
