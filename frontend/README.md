# Diagnostic workspace

Four views share the same authenticated screen at `/diagnostics/`: Triage, MSAT sandbox, Data mapping, and Audit & export. Sign-in and password reset are the other public entry points.

```bash
npm ci
npm run dev:local
npm run lint
npm run build
```

Development expects the diagnostic API at `http://127.0.0.1:8100`. For production, set `NEXT_PUBLIC_LIFESCI_API_URL`, `NEXT_PUBLIC_SUPABASE_URL`, and `NEXT_PUBLIC_SUPABASE_ANON_KEY` before building. The static export is written to `dist/`. Serve it as static files with directory indexes and allow its origin on the API.
