# Sievance document ingestion

Upload a scanned PDF, PNG, or JPEG, extract fields with Gemini 3.8 Flash, then verify them against the original page. Reviewers can confirm or correct an OCR reading, exclude a field, or add a missed value. Each page requires an attributed review before the document can be exported as structured JSON.

## Run on localhost

From the repository root, with Python 3.11+ and Node.js installed:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e 'backend[test]'
npm --prefix web ci
npm --prefix web run build
.venv/bin/python -m src.lifesci
```

Open [Document extraction](http://127.0.0.1:5180/document-extraction/). Sign in as `qa@sievance.local` with `sievance-local` and choose **Open sample** to review the synthetic calibration log. The site-scoped operator can upload and transcribe at NF1 using `operator@sievance.local` and `sievance-operator-local`. Verification and export require the QA account.

Copy `.env.example` to `.env` and set `GEMINI_API_KEY` when ready. `LIFESCI_ENV_FILE` can point to a different file. Restart the server after configuration changes. For local use with real records, set separate `INGESTION_QA_PASSWORD` and `INGESTION_OPERATOR_PASSWORD` values. The server binds to loopback and uses local sessions. The sample and manual transcription work without a key.

## Data and review

- PDFs up to 30 pages and files up to 12 MiB are accepted. An explicit extraction action sends a rendered page to Gemini. Completed pages are checkpointed and failed pages can be retried individually.
- SQLite stores originals by SHA-256, immutable revisions, page coordinates, OCR drafts, and reviewer decisions. The default database is `.cache/ingestion.db`. Set `INGESTION_DB_PATH` to point to a local database.
- The export schema is `sievance.verified_document_extraction.v1`. It records the source hash and page links, model version, field decisions, reviewer, and review reason.
- FastAPI serves the API and the bundled review UI from the same origin. Node.js is used to build the UI. The running app uses one local SQLite store and one server process.

## Checks

```sh
.venv/bin/python -m pytest -q backend/tests
npm --prefix web run typecheck
npm --prefix web run build
```

For a real-document pilot, measure time to the first reviewable page, verification time per page, and corrections, exclusions, additions, and retries. Live extraction requires a configured Gemini account.
