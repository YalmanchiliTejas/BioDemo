"""Authenticated HTTP entry points for document extraction."""
from importlib.resources import files
import json
from urllib.parse import quote

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from ..container import Platform
from ..identity import AccessContext
from .gemini import GeminiExtractor, PageExtraction
from .service import DocumentExtraction, ReviewRequest
from .source import MAX_BYTES, MAX_PAGES

PREFIX = "/v1/document-extraction"


def install_document_extraction(app: FastAPI, platform: Platform, resolver, *, development: bool) -> None:
    service = DocumentExtraction(platform, GeminiExtractor.from_env())
    access = Depends(resolver)

    @app.get(PREFIX)
    def list_documents(ctx: AccessContext = access):
        return {**service.list(ctx), "demo_available": development, "max_bytes": MAX_BYTES, "max_pages": MAX_PAGES}

    @app.post(PREFIX)
    async def upload(
        request: Request, filename: str = Query(min_length=1, max_length=240),
        site: str | None = Query(default=None, max_length=160), ctx: AccessContext = access,
    ):
        if site not in await run_in_threadpool(service.upload_sites, ctx):
            raise PermissionError("You do not have permission to upload documents for this site.")
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > MAX_BYTES:
                raise HTTPException(413, "Select a document of at most 12 MiB.")
            data.extend(chunk)
        doc = await run_in_threadpool(service.upload, ctx, bytes(data), filename, site)
        return await run_in_threadpool(service.summary, ctx, doc)

    if development:
        @app.post(f"{PREFIX}/demo")
        def demo(ctx: AccessContext = access):
            fixture = files(__package__)
            pages = [PageExtraction.model_validate(page) for page in
                     json.loads(fixture.joinpath("calibration-example.json").read_text(encoding="utf-8"))]
            doc = service.upload(ctx, fixture.joinpath("calibration-example.pdf").read_bytes(),
                                 "CAL-1247 — Calibration Verification Log.pdf", None, demo=pages)
            return service.summary(ctx, doc)

    @app.get(f"{PREFIX}/{{doc_id}}/source")
    def original(doc_id: str, ctx: AccessContext = access):
        doc = service.authorize(ctx, platform.store.read(), doc_id)
        filename = quote(doc.state["filename"], safe="")
        return Response(content=service.source(doc), media_type=doc.state["mime"], headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{filename}", "X-Content-Type-Options": "nosniff",
        })

    @app.get(f"{PREFIX}/{{doc_id}}/pages/{{number}}")
    def detail(doc_id: str, number: int, ctx: AccessContext = access):
        return service.detail(ctx, doc_id, number)

    @app.get(f"{PREFIX}/{{doc_id}}/pages/{{number}}/image")
    def preview(doc_id: str, number: int, ctx: AccessContext = access):
        return Response(content=service.image(ctx, doc_id, number), media_type="image/png",
                        headers={"X-Content-Type-Options": "nosniff"})

    @app.post(f"{PREFIX}/{{doc_id}}/pages/{{number}}/extract")
    def extract(doc_id: str, number: int, ctx: AccessContext = access):
        return service.extract(ctx, doc_id, number)

    @app.post(f"{PREFIX}/{{doc_id}}/pages/{{number}}/manual")
    def manual(doc_id: str, number: int, ctx: AccessContext = access):
        return service.extract(ctx, doc_id, number, manual=True)

    @app.post(f"{PREFIX}/{{doc_id}}/pages/{{number}}/review")
    def review(doc_id: str, number: int, decision: ReviewRequest, ctx: AccessContext = access):
        return service.review(ctx, doc_id, number, decision)

    @app.get(f"{PREFIX}/{{doc_id}}/export")
    def export(doc_id: str, ctx: AccessContext = access):
        return service.export(ctx, doc_id)
