"""Serve the local document workspace and its same-origin API."""
from contextlib import asynccontextmanager
from dataclasses import dataclass
from hmac import compare_digest
import os
from pathlib import Path
from secrets import token_urlsafe
from threading import Lock
from time import monotonic

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .container import Platform
from .document_extraction.api import install_document_extraction
from .store import ConflictError, NotFoundError, RecordStore

TENANT = "demo-northfield"
COOKIE = "sievance_ingestion_session"
SESSION_SECONDS = 8 * 60 * 60
LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1", "testclient", "testserver")
WEB_ROOT = Path(__file__).resolve().parents[3] / "web"


@dataclass(frozen=True)
class Account:
    email: str
    actor_id: str
    label: str
    role: str
    password: str
    site: str | None = None

    def public(self) -> dict:
        return {"email": self.email, "label": self.label}


class Credentials(BaseModel):
    email: str = Field(max_length=128)
    password: str = Field(max_length=512)


def install_local_sign_in(app: FastAPI, platform: Platform):
    qa = Account("qa@sievance.local", "dev-qa", "QA reviewer", "qa",
                 os.environ.get("INGESTION_QA_PASSWORD") or "sievance-local")
    operator = Account("operator@sievance.local", "dev-operator", "Site NF1 operator", "operator",
                       os.environ.get("INGESTION_OPERATOR_PASSWORD") or "sievance-operator-local", "NF1")
    accounts = {account.email: account for account in (qa, operator)}
    for account in accounts.values():
        platform.identity.assign_role(TENANT, account.actor_id, account.role, site_id=account.site)
    sessions: dict[str, tuple[Account, float]] = {}
    lock = Lock()

    def current(request: Request) -> Account:
        with lock:
            session = sessions.get(request.cookies.get(COOKIE, ""))
        if session is None or session[1] <= monotonic():
            raise HTTPException(401, "Sign in to access document ingestion.")
        return session[0]

    def resolve(request: Request):
        return platform.identity.context_for(TENANT, current(request).actor_id)

    @app.get("/v1/session")
    def session(request: Request):
        return current(request).public()

    @app.post("/v1/session")
    def sign_in(credentials: Credentials, request: Request, response: Response):
        account = accounts.get(credentials.email.strip().casefold())
        expected = account.password if account else qa.password
        if not compare_digest(credentials.password.encode(), expected.encode()) or account is None:
            raise HTTPException(401, "Email or password is incorrect.")
        now = monotonic()
        token = token_urlsafe(32)
        with lock:
            sessions.pop(request.cookies.get(COOKIE, ""), None)
            for expired in [key for key, (_, expiry) in sessions.items() if expiry <= now]:
                del sessions[expired]
            sessions[token] = (account, now + SESSION_SECONDS)
        response.set_cookie(COOKIE, token, httponly=True, samesite="strict", max_age=SESSION_SECONDS)
        return account.public()

    @app.post("/v1/session/end", status_code=204)
    def sign_out(request: Request, response: Response):
        with lock:
            sessions.pop(request.cookies.get(COOKIE, ""), None)
        response.delete_cookie(COOKIE, httponly=True, samesite="strict")

    return resolve


def create_app(platform: Platform | None = None, resolver=None, *, web_root: Path = WEB_ROOT) -> FastAPI:
    owns_store = platform is None
    platform = platform or Platform(RecordStore(os.environ.get("INGESTION_DB_PATH", ".cache/ingestion.db")))

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        try:
            yield
        finally:
            if owns_store:
                platform.store.close()

    app = FastAPI(title="Sievance Document Ingestion", docs_url=None, redoc_url=None,
                  openapi_url="/v1/openapi.json", lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])

    @app.middleware("http")
    async def local_requests(request: Request, call_next):
        if request.client is None or request.client.host not in LOCAL_HOSTS:
            return JSONResponse({"detail": "This workspace accepts only local connections."}, status_code=403)
        origin = request.headers.get("origin")
        if request.method not in {"GET", "HEAD", "OPTIONS"} and origin and origin != f"{request.url.scheme}://{request.url.netloc}":
            return JSONResponse({"detail": "Use the workspace origin to submit changes."}, status_code=403)
        response = await call_next(request)
        if request.url.path.startswith("/v1/"):
            response.headers["Cache-Control"] = "private, no-store"
        return response

    @app.exception_handler(PermissionError)
    async def forbidden(_: Request, exc: PermissionError):
        return JSONResponse({"detail": str(exc)}, status_code=403)

    @app.exception_handler(NotFoundError)
    async def missing(_: Request, exc: NotFoundError):
        return JSONResponse({"detail": str(exc)}, status_code=404)

    @app.exception_handler(ConflictError)
    async def conflict(_: Request, exc: ConflictError):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(ValueError)
    async def invalid(_: Request, exc: ValueError):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.get("/v1/health")
    def health():
        return {"status": "ok", "service": "sievance-document-ingestion"}

    install_document_extraction(app, platform, resolver or install_local_sign_in(app, platform), development=True)
    app.mount("/assets", StaticFiles(directory=web_root / "dist", check_dir=False), name="assets")

    @app.get("/", include_in_schema=False)
    def start():
        return RedirectResponse("/document-extraction/")

    @app.get("/document-extraction/", include_in_schema=False)
    def workspace():
        if not (web_root / "dist" / "app.js").is_file():
            raise HTTPException(503, "Build the document workspace with npm ci and npm run build in web/.")
        return FileResponse(web_root / "index.html", headers={"Cache-Control": "no-cache"})

    return app
