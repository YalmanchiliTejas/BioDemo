# Sievance diagnostic core changes

Implemented on `refactor/sievance-core-engine`.

Sievance has a dedicated [OOS and deviation triage workspace](frontend/app/(app)/diagnostics/page.tsx) for release assays and inert equipment measurements. A reviewer can generate an evidence packet, inspect the observations that support the draft, review the physical check with the highest expected information gain, and record a signed review or a verified outcome. The workspace labels synthetic evaluations and site qualification requirements. Existing quality systems retain batch disposition authority.

## What shipped

| Area | Changes |
| --- | --- |
| Intake and mappings | Added strict telemetry, LIMS assay, CoA, and batch genealogy records. Validated declared dimensions and units, tag and column allowlists, timestamps, duplicate observations, and genealogy scope. Added a parser for site LIMS columns and a QA approval workflow for mapping revisions. [Intake](backend/src/lifesci/diagnostics/ingestion.py) |
| Equipment diagnostics | Added time-aligned load-cell and totalizer closure, primary/reference pressure comparison, and calibration checks. Hardware faults and incomplete telemetry prevent attribution. Static assays take a separate path. The MSAT workspace simulates inert equipment balances under an explicit non-GMP label. [Equipment checks](backend/src/lifesci/diagnostics/hardware_gate.py) |
| Attribution | Added a versioned Bayesian model that uses reference control deviations and continuous certificate measurements. Historical in-spec batches inform a pooled certificate baseline. The model produces an unknown-cause posterior, abstains for missing or ambiguous evidence, and ranks candidate checks by expected information gain. [Attribution](backend/src/lifesci/diagnostics/causal.py), [frozen artifact](backend/src/lifesci/diagnostics/frozen_assay_model.json) |
| Evidence and draft | Added `EvidencePacketV1` with exact submitted rows, timestamps, per-record hashes, the policy and mapping hashes, equipment findings, and model results. The default investigation draft is generated and verified deterministically. The optional hosted narrator can reorder approved claim names using a pinned snapshot and a separately configured ZDR-approved project. The application renders the sentences and citation bindings locally. A malformed or off-snapshot response falls back to the verified draft. [Contract](backend/src/lifesci/diagnostics/contracts.py), [verifier](backend/src/lifesci/diagnostics/narrator.py), [hosted adapter](backend/src/lifesci/diagnostics/hosted_narrator.py) |
| QA and history | Added distinct review, physical-check observation, and QA verification records. Signatures bind to a record revision. The service retrieves matching, earlier, QA-verified precedents for the equipment and failure signature. Precedents are marked non-binding and leave the frozen model's scores unchanged. [Commands and access checks](backend/src/lifesci/diagnostics/service.py) |
| Audit and tools | Added a SHA-256 chain for each tenant, site, and product scope using the existing transaction and append-only revision controls. Added JSON export with selected evidence, policy, mapping and model material, and a PDF review copy. Added authenticated REST and MCP tool calls with scoped, expiring on-behalf-of credentials. Restricted diagnostic records and signatures to their scoped services. Regenerated the Supabase record lookup indexes. [Audit](backend/src/lifesci/diagnostics/audit.py), [REST](backend/src/lifesci/diagnostics/api.py), [MCP](backend/src/lifesci/diagnostics/mcp_server.py) |
| Frontend | Added four views within the existing app shell, linked from navigation and Quality. Triage shows saved packets, the equipment gate, model estimates, observed versus reference equipment readings, ranked checks, source inspection, and QA forms. Mapping shows the source tags, fields, units and approval state. Audit supports event filtering and both export formats. [Workspace](frontend/components/diagnostics/DiagnosticWorkspace.tsx) |
| Repository cleanup | Removed 275 tracked generated Next.js files, 86 in `frontend/dist-incident/` and 189 in the generated prototype export under `frontend/private/var/folders/`. Ignored both outputs. The platform's active entry points and historical benchmark sources remain available under the governing product direction. [Migration inventory](MIGRATION_PLAN.md) |

## Run locally

From the repository root, install the runtime and test dependencies in the project environment.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e 'backend[lifesci-platform,manufacturing-data]' pytest httpx
npm --prefix frontend ci
```

In one terminal, start the backend and the co-hosted MCP server on loopback with the local synthetic tenant.

```bash
cd backend
LIFESCI_ENV_FILE=/dev/null LIFESCI_AUTH_MODE=development \
LIFESCI_DATABASE_URL=sqlite:///.cache/lifesci-diagnostics.db \
../.venv/bin/python -m src.lifesci serve --seed-demo --port 8100
```

In a second terminal, start the frontend. Open [OOS triage](http://127.0.0.1:5180/diagnostics/) and use the local QA account `qa@sievance.local` with the seeded local password `sievance-local`.

```bash
cd frontend
NEXT_PUBLIC_LIFESCI_API_URL=http://127.0.0.1:8100 npm run dev:local
```

MCP uses the same backend at `http://127.0.0.1:8100/v1/diagnostics/mcp`. Obtain a 15-minute diagnostic bearer token through REST, then send a Streamable HTTP initialization request. The header-based session in this example is for local development.

```bash
diagnostic_token="$(
  curl -fsS http://127.0.0.1:8100/v1/diagnostics/tool-access \
    -H 'Content-Type: application/json' \
    -H 'X-Tenant-Id: demo-northfield' -H 'X-Actor-Id: dev-qa' \
    -d '{"scope":{"tenant_id":"demo-northfield","site_id":"NF1","product_scope":"tablet-demo"}}' |
  .venv/bin/python -c 'import json, sys; print(json.load(sys.stdin)["access_token"])'
)"
curl -fsS http://127.0.0.1:8100/v1/diagnostics/mcp \
  -H "Authorization: Bearer $diagnostic_token" \
  -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"local-smoke-test","version":"1"}}}'
curl -fsS http://127.0.0.1:8100/v1/diagnostics/mcp \
  -H "Authorization: Bearer $diagnostic_token" \
  -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
  -H 'MCP-Protocol-Version: 2025-06-18' \
  -d '{"jsonrpc":"2.0","id":2,"method":"tools/list"}'
unset diagnostic_token
```

The registered tools are `run_gmp_triage`, `get_evidence_packet`, and `log_physical_check_outcome`. Each checks the tenant, site and product granted by the token, along with the delegating user's current permissions. QA sign-off uses the directly authenticated REST session.

## Site configuration and qualification

- Deployments can set `SIEVANCE_DIAGNOSTIC_SCOPE_FILE` to a JSON array of `ContextOfUse` policies. An entry names the tenant, site and product in `scope`, their display labels, `unit_operations`, `policy_version`, and optionally `allowed_modes`. Enroll only inert equipment and release assay use cases. Site and product grants use resource kind `diagnostic_product`, the enrolled product scope as the resource ID, the enrolled site ID, and the `read` action. Current site roles govern the available operations.
- Upload canonical JSON at Triage or call `POST /v1/diagnostics/triage`. Supply an approved mapping version, the matching unit operation and equipment, and the typed records described in `BatchIntake`. `POST /v1/diagnostics/lims/parse` translates mapped assay columns to the canonical row. Plant connector jobs still need to supply the scoped intake. Source links in uploaded data are attestations by the submitter, and the packet hashes capture the submitted values.
- The default narrator runs locally. To enable hosted claim ordering, configure `SIEVANCE_NARRATOR_MODEL_SNAPSHOT`, `SIEVANCE_NARRATOR_OPENAI_PROJECT`, `SIEVANCE_NARRATOR_OPENAI_API_KEY`, and `SIEVANCE_NARRATOR_ZDR_APPROVAL_REF`. Use an independently approved project. The approval reference is a deployment attestation. `store: false` is a request setting, and the deployment owner verifies the provider's retention agreement. [OpenAI data controls](https://platform.openai.com/docs/guides/your-data)
- The exercise data establishes reproducibility under the tested runtime and synthetic assumptions. The numerical posterior and EIG require site calibration and qualification. The append-only store and hash chain support audit review. Production controls such as independent audit anchoring, access review, retention qualification, and validation of e-signatures require deployment evidence. [FDA OOS guidance](https://www.fda.gov/media/158416/download), [European Commission Annex 22 consultation](https://health.ec.europa.eu/consultations/stakeholders-consultation-eudralex-volume-4-good-manufacturing-practice-guidelines-chapter-4-annex_en)
- The delivered sandbox covers inert equipment checks. Live physics–neural bioprocess training, biological scale-up, and promotion of trained UDE weights are outside this implementation. There is no vendor-specific OAuth token exchange or live enterprise connector certification.

## Verification

Run the diagnostic verification suite from the repository root.

```bash
.venv/bin/python -m pytest -q -c backend/pytest.ini backend/tests/lifesci/test_diagnostics.py
npm --prefix frontend run lint
```

| Requested verification | Observed result |
| --- | --- |
| Hardware fault | Out-of-calibration and disagreeing gauge readings stopped attribution. A calibrated case produced the expected load-cell residual. |
| Eight-run separation | Reference control bias ranked Phase I highest and selected independent retain-sample re-assay. High CoA moisture ranked Phase II highest with a newly substituted lot ID. |
| Hidden cause | Unexplained evidence resulted in abstention and a ranked verification list. |
| Determinism | Five concurrent identical requests produced identical canonical packets with one audit event. All source hashes recomputed and a wrong artifact pin was rejected. |
| Citation rejection | The verifier blocked substituted numbers, a substituted batch ID, missing citations and wrong references. An invalid hosted response returned the deterministic draft. |
| Audit and access isolation | Hashes and sequence verified. A modified entry failed integrity verification. REST and MCP denied cross-tenant and cross-site reads, and generic records could not expose the packet. Delegated access expired and applied current role revocations. |

The diagnostic suite passed all 10 tests. Additional checks exercised site mapping approval and unit errors, verified physical-check outcomes, QA signature binding, PDF generation, and sandbox separation.

### Build and regression results

- The frontend TypeScript check and production static build passed. The build included `/diagnostics/`.
- A local QA browser session exercised sign-in, the synthetic investigation, source inspection, signing a review, recording and verifying a physical check, and viewing the verified audit chain. The equipment sandbox and tag mapping worked against the running backend. The desktop and 390-pixel mobile views fit their viewports. A synthetic audit PDF was extracted and visually checked.
- The full backend repository run finished with 1,928 passed, 35 skipped, 35 failed and 42 setup errors. The initial run could not bind local fixture sockets. Archived benchmark checks also reported unavailable replay outputs or differing historical artifacts, including the recorded CHO pilot. The targeted rerun below exercised the diagnostic changes along with the local fixture servers and PostgreSQL.
- The focused backend regression run passed 116 tests, including diagnostics, schema generation, assurance, API, connector and PostgreSQL checks.
