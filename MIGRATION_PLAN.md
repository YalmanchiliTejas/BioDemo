# Sievance diagnostic architecture migration

Work takes place on `refactor/sievance-core-engine`. The downloaded rewrite brief is the diagnostic workspace specification. [Main_Culture_andETHOS.md](Main_Culture_andETHOS.md) governs product-wide scope. The two existing edited draw.io files belong to the working tree and are outside this migration.

## Job and decision

A QA reviewer with an out-of-specification result needs to inspect the underlying observations, see whether an instrument fault prevents attribution, decide which verification check to review first, and record what was learned. MSAT needs a way to inspect equipment behavior with synthetic inputs. The source QMS and LIMS retain official records and disposition authority.

| Pillar | Implementation decision | Observable measure |
| --- | --- | --- |
| Easy to Start | Keep existing sign-in. Give the demo one-click cases and real intake a versioned mapping with errors on unknown tags and incompatible units. | Manual steps to a first packet and count of corrected source fields. |
| Easy to Trust | Pin source rows, scopes, mapping and deterministic model hashes. Distinguish measurements, model estimates, missing evidence, and reviewer decisions. | Time to trace a draft line to a row, hash replay, and abstention on ambiguous examples. |
| Easy to Act | Rank physical checks by expected information gain under declared assumptions. Capture an observed result before QA can review and reuse it. | Steps from a ranked check to a signed, source-linked observation. |
| Easy to Adopt | Extend the existing API and stored record system. Use a scoped tool endpoint and portable exports. | New infrastructure required, retention and scope checks, and CSV/JSON handoff effort. |

A change confined to an existing quality screen would ship faster but leave model, mapping, and audit decisions implicit. A product-wide replacement would force migrations for active workflows and would conflict with the governing direction and the proposed record-ownership and versioning ADRs. The selected design gives the diagnostic path a small interface and a focused workspace inside the current platform. Its first scope covers static assays and equipment measurements. Synthetic evaluations are separated from site qualification.

## Inventory and disposition

The pre-change tracked tree contains 2,747 entries, including 59 Next.js page entry points, 251 life-sciences route decorators, 22 life-sciences Python files referencing prompts, and 563 tracked entries under the simulation, benchmark, and experiment roots. The inventory covers the source roots, generated frontend output, deploy entry points, and documented record ownership.

| Existing surface | Disposition |
| --- | --- |
| `backend/src/lifesci/{api,container,identity,supabase_auth,store,records}.py`, deploy and database setup | Keep the application and startup interface, verified sessions, persisted roles, grants, audit history, signatures, revision controls and transaction fencing. Register the diagnostic routes through the existing application. |
| `backend/src/lifesci/{evidence,quality_evidence,quality_workflow,lab,investigations,suite_api}.py` and their pages | Keep original evidence and quality record ownership and prior investigations. Add a focused deterministic diagnostic route with its own evidence contract and explicit sign-off. |
| `backend/src/{manufacturing_data,lifesci/connectors.py,lifesci/connector_products.py}`, source onboarding, CDMO delivery and settings pages | Keep existing adapters, permissions and source review. Scope tag and unit validation to the diagnostic intake interface. |
| `backend/src/lifesci/{process_engineering,gateway,missions,triage.py,workspace_tasks.py}`, `backend/src/prime_runtime`, Assistant, Signals, Saved work | These are active platform paths for manufacturing work, including persistent responsibilities. Keep them outside deterministic diagnostics. The diagnostic endpoints can be called independently of the model gateway or agent runs. |
| Existing simulation engines, `backend/benchmark/`, `backend/benchmarks/`, `experiments/` | Retain reproducibility and existing supported simulation workflows. The diagnostic engine has a separate, bounded equipment simulation. |
| Auth, public, operator, dashboard, workbench, export and quality pages | Keep existing user entry points and links. Surface a four-view diagnostic workspace from Quality and sidebar navigation. |
| `frontend/dist-incident/` and `frontend/private/var/folders/.../opencode/lp-build/` | Remove tracked generated Next.js outputs. Neither directory is a source or a build/deploy input. Ignore regenerated copies. |
| Repository architecture diagrams and historic reports | Preserve evidence and the in-progress edits. |

The route inventory is reproducible through `git ls-files 'frontend/app/**/page.tsx'` and the backend's `/v1/openapi.json`. Prompt and model ownership is traceable via `rg -n -i '\bprompt\b' backend/src/lifesci` and the benchmark directories above. Implementation changes and measured verification are recorded in [SIEVANCE_ARCHITECTURE_CHANGES.md](SIEVANCE_ARCHITECTURE_CHANGES.md).

### Pre-migration route inventory

| Backend route owner | Registered decorators by method |
| --- | --- |
| [`alerts.py`](backend/src/lifesci/alerts.py) | GET 3, POST 4 |
| [`api.py`](backend/src/lifesci/api.py) | GET 30, POST 33 |
| [`cmo_datasets.py`](backend/src/lifesci/cmo_datasets.py) | GET 3, POST 3 |
| [`demo.py`](backend/src/lifesci/demo.py) | GET 2, POST 2 |
| [`edge.py`](backend/src/lifesci/edge.py) | POST 2 |
| [`fermentation/api.py`](backend/src/lifesci/fermentation/api.py) | GET 2, POST 3 |
| [`lyophilization/api.py`](backend/src/lifesci/lyophilization/api.py) | GET 1, POST 3 |
| [`organization_api.py`](backend/src/lifesci/organization_api.py) | GET 3, POST 4 |
| [`process_engineering/api.py`](backend/src/lifesci/process_engineering/api.py) | GET 11, POST 16 |
| [`quality_workflow_api.py`](backend/src/lifesci/quality_workflow_api.py) | GET 7, POST 8 |
| [`signals.py`](backend/src/lifesci/signals.py) | GET 3, POST 4 |
| [`suite_api.py`](backend/src/lifesci/suite_api.py) | GET 8, POST 34 |
| [`triage.py`](backend/src/lifesci/triage.py) | GET 1, POST 1 |
| [`workflow_api.py`](backend/src/lifesci/workflow_api.py) | GET 5, POST 21 |
| [`worklist.py`](backend/src/lifesci/worklist.py) | GET 2 |
| [`workspace_tasks_api.py`](backend/src/lifesci/workspace_tasks_api.py) | GET 11, POST 20 |

| Frontend route group | Pages |
| --- | --- |
| `(app)` | 40 |
| `(auth)` | 4 |
| `(marketing)` | 4 |
| `(onboarding)` | 3 |
| `(operator)` | 3 |
| `(public)` | 5 |
