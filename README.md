# BioDemo

## Digital twin pilot

Use the [Mistral quickstart](backend/Research/digital_twin_agent/HOSTED.md) to build and audit a candidate on a synthetic chamber. The pilot runs from the command line or Python. It needs a Mistral API key and makes billable calls only when you explicitly select the hosted provider.

The model proposes actions from an equipment brief, signal summaries and tool observations. The local harness validates proposals, fits the equations, compares candidates and freezes the result. A separate evaluator checks the frozen model against held-out readings. A passing replay still requires engineering review.

For a local model or a supplied plan, see the [harness guide](backend/Research/digital_twin_agent/README.md). For the offline dataset format, see [split preparation](backend/Research/digital_twin_agent/data_preprocessing/README.md). Keep confidential data and run outputs outside Git.

## Diagnostic API

The [existing service](backend/README.md) provides diagnostic intake, review and scoped tool access. The twin pilot runs separately. Read the service guide before configuring identity, permissions or persistent storage.

From the repository root with Python 3.11–3.13, create an environment and run the API locally.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e './backend[test]'
(cd backend && python -m src.lifesci serve)
```

## Verification

Run the following from the root with the environment activated. The twin tests use synthetic equipment and stub provider calls. The API integration tests use PostgreSQL test binaries.

```sh
python -m pip install './calibration[test]' -r backend/Research/digital_twin_agent/requirements.txt
python -m pytest -q calibration/tests backend/Research/digital_twin_agent/tests backend/Research/rl_environment/tests
python -m pytest -q -c backend/pytest.ini backend/tests
```

The root paths `benchmarks`, `results`, `runs`, `.cache` and `.prime` are compatibility links into `backend/` for historical artifacts.
