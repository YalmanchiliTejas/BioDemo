"""Regression checks for the user-facing extraction and verification boundary."""
from importlib.resources import files
import json

from fastapi import Request
from fastapi.testclient import TestClient
import pytest

from src.lifesci.api import create_app
from src.lifesci.container import Platform
from src.lifesci.document_extraction.gemini import ExtractionError, GeminiExtractor, PageExtraction
from src.lifesci.ids import content_hash
from src.lifesci.store import RecordStore

ROOT = "/v1/document-extraction"
SCOPE = "calibration"
FIXTURE = files("src.lifesci.document_extraction")
SOURCE = FIXTURE.joinpath("calibration-example.pdf").read_bytes()


def actor(name, tenant=SCOPE):
    return {"X-Tenant-Id": tenant, "X-Actor-Id": name}


def scoped_resolver(platform):
    def resolve(request: Request):
        return platform.identity.context_for(
            request.headers["X-Tenant-Id"], request.headers["X-Actor-Id"],
            actor_kind="agent" if request.headers["X-Actor-Id"] == "assistant" else "person",
        )
    return resolve


@pytest.fixture
def api(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    platform = Platform(RecordStore())
    platform.identity.assign_role(SCOPE, "qa", "qa")
    platform.identity.assign_role(SCOPE, "operator", "operator", site_id="SITE-A")
    platform.identity.assign_role("another", "qa", "qa")
    with TestClient(create_app(platform, scoped_resolver(platform))) as client:
        yield client, platform


def test_upload_scope_integrity_and_manual_review(api):
    client, _ = api
    assert client.post(ROOT, params={"filename": "source.pdf"}, content=SOURCE, headers=actor("operator")).status_code == 403
    response = client.post(ROOT, params={"filename": "source.pdf", "site": "SITE-A"}, content=SOURCE, headers=actor("operator"))
    assert response.status_code == 200, response.text
    doc = response.json()
    path = f"{ROOT}/{doc['id']}"
    assert doc["source_sha256"] == content_hash(SOURCE)
    assert client.get(f"{path}/source", headers=actor("qa")).content == SOURCE
    assert client.get(f"{path}/source", headers=actor("qa", "another")).status_code == 404
    assert client.get(f"{path}/pages/1/image", headers=actor("qa")).content.startswith(b"\x89PNG")
    assert client.get(f"{path}/pages/3/image", headers=actor("qa")).status_code == 404
    assert client.post(f"{path}/pages/1/extract", headers=actor("qa")).status_code == 400
    assert client.post(f"{path}/pages/1/manual", headers=actor("operator")).status_code == 200
    revision = client.get(f"{path}/pages/1", headers=actor("operator")).json()["revision"]
    decision = {"expected_revision": revision, "decisions": [], "reason": "Checked the printed equipment ID.",
                "additions": [{"field": "Equipment ID", "value": "PIT-042", "unit": "",
                               "section": "Record details", "row_label": ""}]}
    assert client.post(f"{path}/pages/1/review", headers=actor("operator"), json=decision).status_code == 403
    assert client.post(f"{path}/pages/1/review", headers=actor("assistant"), json=decision).status_code == 403
    assert client.post(f"{path}/pages/1/review", headers=actor("qa"), json=decision).status_code == 200
    assert client.post(f"{path}/pages/1/review", headers=actor("qa"), json=decision).status_code == 409
    assert client.get(f"{path}/export", headers=actor("qa")).status_code == 409


def test_extraction_retry_and_verified_export(api, monkeypatch):
    _, platform = api
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    model_results = iter(json.loads(FIXTURE.joinpath("calibration-example.json").read_text()))
    previews = []

    def transcribe(extractor, image):
        assert extractor.model == "gemini-3.8-flash"
        assert image.startswith(b"\x89PNG")
        previews.append(image)
        if len(previews) == 1:
            raise ExtractionError("Retry this page.")
        return PageExtraction.model_validate(next(model_results)), "gemini-3.8-flash-test"

    monkeypatch.setattr(GeminiExtractor, "extract", transcribe)
    with TestClient(create_app(platform, scoped_resolver(platform))) as client:
        doc = client.post(ROOT, params={"filename": "source.pdf"}, content=SOURCE, headers=actor("qa")).json()
        path = f"{ROOT}/{doc['id']}"
        first = f"{path}/pages/1"
        assert client.post(f"{first}/extract", headers=actor("qa")).json()["pages"][0]["status"] == "failed"
        assert client.post(f"{first}/extract", headers=actor("qa")).json()["pages"][0]["status"] == "needs_review"
        assert client.post(f"{first}/extract", headers=actor("qa")).status_code == 200
        assert len(previews) == 2 and previews[0] == previews[1]
        assert client.post(f"{path}/pages/2/extract", headers=actor("qa")).status_code == 200
        for number in (1, 2):
            page = f"{path}/pages/{number}"
            result = client.get(page, headers=actor("qa")).json()
            assert result["model"] == "gemini-3.8-flash-test"
            decision = {"expected_revision": result["revision"], "decisions": [], "additions": [],
                        "reason": "Checked all fields against the corresponding page."}
            assert client.post(f"{page}/review", json=decision, headers=actor("qa")).status_code == 400
            for entry in result["entries"]:
                if entry["status"] == "ambiguous":
                    correction = {name: entry[name] for name in ("field", "section", "row_label", "unit")}
                    decision["decisions"].append({"id": entry["id"], "decision": "correct",
                                                  "correction": {**correction, "value": "0.48"}})
                else:
                    decision["decisions"].append({"id": entry["id"], "decision": "accept"})
            response = client.post(f"{page}/review", json=decision, headers=actor("qa"))
            assert response.status_code == 200, response.text
        export = client.get(f"{path}/export", headers=actor("qa")).json()
        assert export["source"]["sha256"] == content_hash(SOURCE)
        assert export["synthetic"] is False  # Ordinary upload path; only the development endpoint labels its fixture.
        page1 = export["pages"][0]
        assert page1["number"] == 1 and page1["review"]["actor_id"] == "qa"
        corrected = next(field for field in page1["review"]["fields"] if field["decision"] == "correct")
        assert corrected["fields"]["value"] == "0.48" and len(corrected["box"]) == 4
        audit = platform.store.read().audit(SCOPE, "extraction_page", f"{doc['id']}:1")
        assert audit[0]["action"] == "verify_page" and audit[0]["actor_id"] == "qa"


def test_local_session_and_scoped_review(monkeypatch):
    monkeypatch.delenv("INGESTION_QA_PASSWORD", raising=False)
    monkeypatch.delenv("INGESTION_OPERATOR_PASSWORD", raising=False)
    platform = Platform(RecordStore())
    with TestClient(create_app(platform)) as client:
        assert client.get(ROOT, headers=actor("dev-qa")).status_code == 401
        qa = {"email": "qa@sievance.local", "password": "sievance-local"}
        assert client.post("/v1/session", json=qa, headers={"Origin": "http://localhost:9999"}).status_code == 403
        assert client.post("/v1/session", json={**qa, "password": "incorrect"}).status_code == 401
        assert client.post("/v1/session", json=qa).status_code == 200
        assert client.post(f"{ROOT}/demo").status_code == 200
        assert client.post("/v1/session/end").status_code == 204
        assert client.get(ROOT).status_code == 401
        operator = {"email": "operator@sievance.local", "password": "sievance-operator-local"}
        assert client.post("/v1/session", json=operator).status_code == 200
        workspace = client.get(ROOT).json()
        assert workspace["documents"] == [] and workspace["upload_sites"] == ["NF1"]
