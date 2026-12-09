"""Persist document provenance, per-page OCR checkpoints, and review decisions."""
from __future__ import annotations

from datetime import timedelta
from pathlib import PurePosixPath
from typing import Annotated, Literal
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict, Field

from ..container import Platform
from ..identity import AccessContext
from ..ids import content_hash, iso, utc_now
from ..store import ConflictError, NotFoundError, Record, Transaction
from .gemini import ExtractionError, FieldValue, GeminiExtractor, PageExtraction, PROMPT_VERSION, ValueText
from .source import inspect_source, render_page

DOCUMENT = "extraction_document"
PAGE = "extraction_page"
RETRY_SECONDS = 150


class FieldDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    decision: Literal["accept", "correct", "exclude"]
    correction: FieldValue | None = None


class ReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: Annotated[int, Field(ge=1)]
    decisions: Annotated[list[FieldDecision], Field(max_length=200)]
    additions: Annotated[list[FieldValue], Field(max_length=200)]
    reason: ValueText


class DocumentExtraction:
    def __init__(self, platform: Platform, extractor: GeminiExtractor) -> None:
        self.identity = platform.identity
        self.store = platform.store
        self.extractor = extractor

    def allowed(self, ctx: AccessContext, action: str, document: Record) -> bool:
        return self.identity.check(ctx, action, site_id=document.get("site_id"))

    def authorize(self, ctx: AccessContext, tx: Transaction, doc_id: str, action: str = "read") -> Record:
        doc = tx.require(ctx.tenant_id, DOCUMENT, doc_id)
        if not self.allowed(ctx, "read", doc):
            raise NotFoundError(f"{DOCUMENT}:{doc_id}")
        self.identity.require(ctx, action, site_id=doc.get("site_id"))
        return doc

    def upload_sites(self, ctx: AccessContext) -> list[str | None]:
        if ctx.actor_kind != "person":
            return []
        sites = {r.get("site_id") for r in self.store.read().list(ctx.tenant_id, "role_assignment")
                 if r.get("site_id") and not r.get("revoked_at")}
        return [site for site in [None, *sorted(sites)] if
                self.identity.check(ctx, "propose", site_id=site)
                and self.identity.check(ctx, "read", site_id=site)]

    def summary(self, ctx: AccessContext, doc: Record) -> dict:
        return {
            "id": doc.id, **doc.state, "revision": doc.revision,
            "can_extract": ctx.actor_kind == "person" and self.allowed(ctx, "propose", doc),
            "can_review": ctx.actor_kind == "person" and self.allowed(ctx, "approve", doc),
            "can_export": self.allowed(ctx, "export", doc),
        }

    def list(self, ctx: AccessContext) -> dict:
        docs = self.store.read().list(ctx.tenant_id, DOCUMENT)
        visible = [self.summary(ctx, doc) for doc in reversed(docs) if self.allowed(ctx, "read", doc)]
        return {
            "documents": visible, "upload_sites": self.upload_sites(ctx),
            "gemini": {"available": self.extractor.available, "model": self.extractor.model},
        }

    def upload(self, ctx: AccessContext, data: bytes, filename: str, site: str | None,
               *, demo: list[PageExtraction] | None = None) -> Record:
        if site not in self.upload_sites(ctx):
            raise PermissionError("You do not have permission to upload documents for this site.")
        name = PurePosixPath(filename.replace("\\", "/")).name.strip()
        if not name or len(name) > 240 or any(ord(ch) < 32 for ch in name):
            raise ValueError("Enter a valid source filename.")
        mime, count = inspect_source(data)
        digest = content_hash(data)
        doc_id = "doc_" + content_hash([site, digest, demo is not None])
        tenant = ctx.tenant_id
        with self.store.transaction(ctx.actor_id) as tx:
            if existing := tx.get(tenant, DOCUMENT, doc_id):
                return self.authorize(ctx, tx, existing.id)
            tx.put_blob(tenant, data, mime)
            doc = tx.put(tenant, DOCUMENT, doc_id, {
                "filename": name, "source_sha256": digest, "size_bytes": len(data), "mime": mime,
                "site_id": site, "uploaded_at": iso(utc_now()), "uploaded_by": ctx.actor_id,
                "demo": demo is not None, "pages": [{"number": number, "status": "uploaded"}
                                                  for number in range(1, count + 1)],
            }, expected_revision=None, action="upload_source")
            if demo is not None:
                for number, extraction in enumerate(demo, 1):
                    doc, _ = self.save_page(tx, doc, number, self.extraction_state(extraction, "demonstration", "fixture"),
                                            action="load_fixture")
            return doc

    @staticmethod
    def page_id(doc_id: str, number: int) -> str:
        return f"{doc_id}:{number}"

    def page_record(self, tx: Transaction, doc: Record, number: int) -> Record | None:
        if not 1 <= number <= len(doc.state["pages"]):
            raise NotFoundError(f"Page {number}")
        return tx.get(doc.tenant_id, PAGE, self.page_id(doc.id, number))

    def detail(self, ctx: AccessContext, doc_id: str, number: int) -> dict:
        tx = self.store.read()
        doc = self.authorize(ctx, tx, doc_id)
        page = self.page_record(tx, doc, number)
        return {**page.state, "revision": page.revision} if page else {"status": "uploaded"}

    def source(self, doc: Record) -> bytes:
        data = self.store.read().get_blob(doc.tenant_id, doc.state["source_sha256"])
        if data is None:
            raise NotFoundError("Original source file")
        return data

    def image(self, ctx: AccessContext, doc_id: str, number: int) -> bytes:
        tx = self.store.read()
        doc = self.authorize(ctx, tx, doc_id)
        self.page_record(tx, doc, number)
        return render_page(self.source(doc), doc.state["mime"], number)

    def save_page(self, tx: Transaction, doc: Record, number: int, state: dict, *,
                  action: str, reason: str | None = None) -> tuple[Record, Record]:
        current = self.page_record(tx, doc, number)
        page = tx.put(doc.tenant_id, PAGE, self.page_id(doc.id, number), state,
                      expected_revision=current.revision if current else None, action=action, reason=reason,
                      details={"source_sha256": doc.state["source_sha256"], "page": number})
        pages = list(doc.state["pages"])
        pages[number - 1] = {
            "number": number, "revision": page.revision, "status": state["status"], "retry_at": state.get("retry_at"),
            "field_count": len(state.get("entries", [])),
            "attention": sum(entry["status"] != "legible" or entry["box"] is None
                             for entry in state.get("entries", [])),
        }
        doc = tx.put(doc.tenant_id, DOCUMENT, doc.id, {**doc.state, "pages": pages},
                     expected_revision=doc.revision, action=action, details={"page": number})
        return doc, page

    @staticmethod
    def extraction_state(result: PageExtraction, method: str, version: str) -> dict:
        return {
            "status": "needs_review", "method": method, "model": version,
            "prompt_version": PROMPT_VERSION if method == "gemini" else None,
            "extracted_at": iso(utc_now()),
            "entries": [{"id": idx, **entry.model_dump()} for idx, entry in enumerate(result.entries, 1)],
            "issues": result.issues,
        }

    def extract(self, ctx: AccessContext, doc_id: str, number: int, *, manual: bool = False) -> dict:
        if ctx.actor_kind != "person":
            raise PermissionError("A person must start document extraction.")
        tenant = ctx.tenant_id
        with self.store.transaction(ctx.actor_id) as tx:
            doc = self.authorize(ctx, tx, doc_id, "propose")
            page = self.page_record(tx, doc, number)
            if page and page.get("status") in {"needs_review", "verified"}:
                return self.summary(ctx, doc)
            if page and page.get("status") == "processing" and page.get("retry_at") > iso(utc_now()):
                raise ConflictError("This page is already extracting. Wait for it to finish or retry after it times out.")
            if manual:
                state = self.extraction_state(PageExtraction(entries=[], issues=[]), "manual", "")
                doc, _ = self.save_page(tx, doc, number, state, action="start_manual_transcription")
                return self.summary(ctx, doc)
            if not self.extractor.available:
                raise ValueError("Set GEMINI_API_KEY in the backend environment and restart the API.")
            doc, started = self.save_page(tx, doc, number, {
                "status": "processing", "retry_at": iso(utc_now() + timedelta(seconds=RETRY_SECONDS)),
                "method": "gemini", "model": self.extractor.model, "prompt_version": PROMPT_VERSION,
            }, action="start_ocr")

        # No database transaction remains open during rendering or the provider call.
        try:
            preview = render_page(self.source(doc), doc.state["mime"], number)
        except (ValueError, RuntimeError, OSError):
            state = {**started.state, "status": "failed", "retry_at": None,
                     "error": "Could not render this source page. Check the original file."}
        else:
            try:
                result, version = self.extractor.extract(preview)
                state = self.extraction_state(result, "gemini", version)
            except ExtractionError as exc:
                state = {**started.state, "status": "failed", "retry_at": None, "error": str(exc)}

        with self.store.transaction(ctx.actor_id) as tx:
            doc = tx.require(tenant, DOCUMENT, doc_id)
            current = self.page_record(tx, doc, number)
            if current is None or current.revision != started.revision:
                raise ConflictError("This attempt expired. Reload to see the current page.")
            doc, _ = self.save_page(tx, doc, number, state, action="complete_ocr" if state["status"] == "needs_review"
                                    else "fail_ocr")
        return self.summary(ctx, doc)

    def review(self, ctx: AccessContext, doc_id: str, number: int, request: ReviewRequest) -> dict:
        if ctx.actor_kind != "person":
            raise PermissionError("A human reviewer must verify the source page.")
        with self.store.transaction(ctx.actor_id) as tx:
            doc = self.authorize(ctx, tx, doc_id, "approve")
            page = self.page_record(tx, doc, number)
            if not page or page.revision != request.expected_revision or page.get("status") != "needs_review":
                raise ConflictError("This page changed since you opened it. Reload it before reviewing.")
            proposed = {entry["id"]: entry for entry in page.state["entries"]}
            decisions = {decision.id: decision for decision in request.decisions}
            if set(proposed) != set(decisions) or len(decisions) != len(request.decisions):
                raise ValueError("Review every extracted field exactly once.")
            final = []
            for entry_id, entry in proposed.items():
                choice = decisions[entry_id]
                if choice.decision == "correct":
                    if not choice.correction or not choice.correction.value:
                        raise ValueError("Enter a readable value for each correction.")
                    values = choice.correction.model_dump()
                elif choice.correction is not None:
                    raise ValueError("Corrections require a correct decision.")
                elif choice.decision == "accept":
                    if not entry["value"]:
                        raise ValueError("Unreadable values must be corrected or excluded.")
                    values = FieldValue.model_validate(entry).model_dump()
                else:
                    values = None
                final.append({"id": entry_id, "decision": choice.decision, "fields": values, "box": entry["box"]})
            for index, addition in enumerate(request.additions, len(proposed) + 1):
                if not addition.value:
                    raise ValueError("Enter a source value for each manually added field.")
                final.append({"id": index, "decision": "add", "fields": addition.model_dump(), "box": None})
            if not request.reason:
                raise ValueError("Record what you checked and explain any corrections, exclusions, or gaps.")
            review = {"actor_id": ctx.actor_id, "at": iso(utc_now()), "reason": request.reason,
                      "basis_revision": page.revision, "fields": final}
            doc, _ = self.save_page(tx, doc, number, {**page.state, "status": "verified", "review": review},
                                    action="verify_page", reason=request.reason)
            return self.summary(ctx, doc)

    def export(self, ctx: AccessContext, doc_id: str) -> dict:
        tx = self.store.read()
        doc = self.authorize(ctx, tx, doc_id, "export")
        if any(page["status"] != "verified" for page in doc.state["pages"]):
            raise ConflictError("Verify every source page before exporting.")
        pages = []
        for number in range(1, len(doc.state["pages"]) + 1):
            page = self.page_record(tx, doc, number)
            if page is None or page.get("status") != "verified":
                raise ConflictError("A verified page could not be loaded.")
            pages.append({
                "number": number, "revision": page.revision, "method": page.get("method"), "model": page.get("model"),
                "prompt_version": page.get("prompt_version"), "extracted_at": page.get("extracted_at"),
                "issues": page.get("issues"), "review": page.get("review"),
            })
        return {
            "schema": "sievance.verified_document_extraction.v1", "document_id": doc.id,
            "document_revision": doc.revision, "site_id": doc.get("site_id"), "synthetic": doc.get("demo"),
            "source": {"filename": doc.get("filename"), "sha256": doc.get("source_sha256"), "mime": doc.get("mime"),
                       "uploaded_at": doc.get("uploaded_at"), "uploaded_by": doc.get("uploaded_by"),
                       "path": f"/v1/document-extraction/{quote(doc.id)}/source"},
            "pages": pages,
        }
