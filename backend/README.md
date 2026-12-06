# Diagnostic API

The FastAPI entry point is `python -m src.lifesci serve`. It serves the diagnostic REST API under `/v1/diagnostics`, co-hosted MCP at `/v1/diagnostics/mcp`, and authenticated account membership at `/v1/account`. `/v1/openapi.json` lists the REST contracts.

## Scope and authorization

- Set `LIFESCI_AUTH_MODE=supabase`, `SUPABASE_URL`, and `DEPLOYMENT_TENANT` for organization access. Set `LIFESCI_MULTI_TENANT=1` to enable selection among stored memberships. A granted site role and a product grant are both required for site diagnostics. Supabase QA signing requires a recent verified sign-in.
- An API deployment using the existing OIDC integration can set `LIFESCI_AUTH_MODE=oidc`, `OIDC_ISSUER`, `OIDC_AUDIENCE`, `OIDC_JWKS_URL`, and `DEPLOYMENT_TENANT`. The web sign-in uses Supabase. The existing OIDC access token format lacks a verified sign-in timestamp for QA signing.
- Point `SIEVANCE_DIAGNOSTIC_SCOPE_FILE` at a JSON array of policy entries. Each entry has a `scope` object with `tenant_id`, `site_id`, and `product_scope`, plus `site_label`, `product_label`, `unit_operations`, and `policy_version`. A policy may restrict `allowed_modes`. Site policies enroll inert equipment and release assay review.
- Use `LIFESCI_CORS_ORIGINS` to allow the frontend origin. Serve development-header authentication on loopback only.

An administrator can enroll an existing identity using the operator CLI. Set the deployment environment and runtime database before running these commands. The first command also registers the organization in the user's membership directory.

```bash
python -m src.lifesci grant-role --tenant plant --site site-1 --role qa --user-id USER_UUID
python -m src.lifesci grant-product --tenant plant --site site-1 --product tablets --user-id USER_UUID
python -m src.lifesci list-roles --tenant plant
```

`grant-product` prints a grant ID that can be revoked with `revoke-product --tenant plant --grant-id GRANT_ID`. Account enrollment can use `--email` with the Supabase admin lookup configured.

## Intake and review

Submit a mapping version, obtain QA approval, and use `POST /v1/diagnostics/lims/parse` or submit typed intake to `POST /v1/diagnostics/triage`. The JSON intake preserves source URIs and submitted values. It accepts canonical records prepared by your source systems. Existing diagnostic packets and audit entries retain their stored identifiers and signature bindings.

## MCP

Create a scoped tool token via `POST /v1/diagnostics/tool-access` with a direct user session. Initialize the same API at `/v1/diagnostics/mcp` using the returned bearer token and MCP revision `2025-06-18`. Run `tools/list` to discover `run_gmp_triage`, `get_evidence_packet`, and `log_physical_check_outcome`. Delegation expires after 15 minutes and checks current access. Signing uses a directly authenticated QA session.

## Storage and deployment

The local runtime uses SQLite unless `LIFESCI_DATABASE_URL` specifies PostgreSQL. For PostgreSQL, run `python -m src.lifesci db-migrate` with a schema-owner URL in `LIFESCI_MIGRATION_DATABASE_URL` and the desired runtime role and password in `LIFESCI_DATABASE_URL`. Set `LIFESCI_DB_MIGRATE=0` on the application. [Supabase migration](deploy/supabase/README.md)

Build the core container from the repository root.

```bash
docker build -f backend/deploy/lifesci/Dockerfile backend
```

The local [Compose configuration](deploy/lifesci/compose.yml) starts the demo on loopback with a temporary PostgreSQL installation. Provide URL-safe `POSTGRES_PASSWORD` and `LIFESCI_APP_PASSWORD` values. An optional [HTTP-only Lambda image](deploy/aws/Dockerfile) uses the same application and requires an existing PostgreSQL store. Push and deployment procedures are owned by the deployment operator.

### Optional hosted ordering

The deterministic narrator works with no provider configuration. To enable hosted ordering, set `SIEVANCE_NARRATOR_MODEL_SNAPSHOT`, `SIEVANCE_NARRATOR_OPENAI_PROJECT`, `SIEVANCE_NARRATOR_OPENAI_API_KEY`, and `SIEVANCE_NARRATOR_ZDR_APPROVAL_REF`. Confirm the approved retention policy with the provider. The adapter sends only fixed claim names, and the host verifies the returned ordering before rendering the sentences and source references.
