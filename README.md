# Sievance Diagnostics

Sievance helps QA teams review out-of-specification assays and equipment deviations. The workspace provides triage, a non-GMP equipment sandbox, site mapping, and audit export. A review binds to the evidence packet the reviewer saw. The site's quality system owns disposition.

## Run locally

Use Python 3.11 or newer and Node.js 22 or newer. From the repository root:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e 'backend[test]'
npm --prefix frontend ci
```

Run the API from one terminal. REST and MCP use the same host.

```bash
cd backend
LIFESCI_ENV_FILE=/dev/null LIFESCI_AUTH_MODE=development \
  ../.venv/bin/python -m src.lifesci serve --seed-demo
```

Run the frontend from a second terminal.

```bash
npm --prefix frontend run dev:local
```

Open [Diagnostics](http://127.0.0.1:5180/diagnostics/) and sign in as `qa@sievance.local` with the local test password `sievance-local`. This account and the example cases are synthetic. Use the **Local test accounts** disclosure to see the other development accounts.

## Verify

```bash
.venv/bin/python -m pytest -q -c backend/pytest.ini backend/tests
npm --prefix frontend run lint
npm --prefix frontend run build
```

The PostgreSQL tests use temporary local clusters when `initdb` and `pg_ctl` are available. The Docker Compose configuration also runs the local diagnostic demo against PostgreSQL.

## Operate and audit

- [Backend setup, product access and MCP](backend/README.md)
- [Frontend setup](frontend/README.md)
- [Pruning inventory and verification](MIGRATION_PLAN.md)
- [Diagnostic architecture and model notes](SIEVANCE_ARCHITECTURE_CHANGES.md)
- [Governing product principles](Main_Culture_andETHOS.md)

The supported model covers static assays and inert equipment. Site qualification is still required for manufacturing use.
