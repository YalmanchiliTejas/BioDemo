"""HTTP host for the diagnostic workspace and its authentication boundary."""
import os
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import replace

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from .container import Platform
from .diagnostics.api import ROOT, install_diagnostics
from .identity import AccessContext, Authentication
from .organization_api import install_organization_api
from .store import ConflictError, NotFoundError
from .supabase_auth import supabase_resolver

IdentityResolver = Callable[[Request], AccessContext]
LOCAL_CLIENTS = frozenset({"127.0.0.1", "::1", "localhost", "testclient"})
AUTH_MODES = {"supabase", "oidc", "development", "development_headers"}


def configured_auth_mode() -> str:
    mode = os.environ.get("LIFESCI_AUTH_MODE", "").strip().lower() or (
        "oidc" if os.environ.get("OIDC_ISSUER") else "development"
    )
    if mode not in AUTH_MODES:
        raise RuntimeError("LIFESCI_AUTH_MODE must be development, supabase, or oidc")
    return "development_headers" if mode == "development" else mode


def dev_header_resolver(platform: Platform) -> IdentityResolver:
    def resolve(request: Request) -> AccessContext:
        host = request.client.host if request.client else None
        if host not in LOCAL_CLIENTS and os.environ.get("LIFESCI_DEV_AUTH_ALLOW_REMOTE") != "1":
            raise HTTPException(401, "Development sign-in accepts only local requests")
        tenant = request.headers.get("x-tenant-id")
        actor = request.headers.get("x-actor-id")
        if not tenant or not actor:
            raise HTTPException(401, "Sign in to access the workspace")
        kind = "agent" if request.headers.get("x-actor-kind") == "agent" else "person"
        return platform.identity.context_for(tenant, actor, actor_kind=kind)

    return resolve


def oidc_resolver(platform: Platform) -> IdentityResolver:
    from .oidc_auth import Verifier

    verifier = Verifier(os.environ["OIDC_ISSUER"], os.environ["OIDC_AUDIENCE"],
                        os.environ["OIDC_JWKS_URL"], os.environ["DEPLOYMENT_TENANT"])

    def resolve(request: Request) -> AccessContext:
        identity = verifier.verify(request.headers.get("authorization"))
        return replace(platform.identity.context_for(identity.tenant, identity.subject),
                       authentication=Authentication("oidc"))

    return resolve


def create_app(platform: Platform | None = None, resolver: IdentityResolver | None = None) -> FastAPI:
    mode = configured_auth_mode()
    development = mode == "development_headers"
    if development and os.environ.get("AWS_LAMBDA_FUNCTION_NAME"):
        raise RuntimeError("Development headers cannot authenticate an AWS Lambda deployment")
    platform = platform or Platform.from_env()
    if resolver is None:
        resolver = {"development_headers": dev_header_resolver, "supabase": supabase_resolver,
                    "oidc": oidc_resolver}[mode](platform)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        try:
            yield
        finally:
            platform.store.release_connections()

    app = FastAPI(title="Sievance Diagnostics", version="1.0", lifespan=lifespan, openapi_url="/v1/openapi.json",
                  docs_url="/v1/docs" if development else None, redoc_url=None)
    origins = os.environ.get("LIFESCI_CORS_ORIGINS",
                             "http://127.0.0.1:5180,http://localhost:5180" if development else "")
    if origins:
        app.add_middleware(CORSMiddleware, allow_origins=origins.split(","), allow_methods=["GET", "POST"],
                           allow_headers=["Authorization", "Content-Type", "X-Tenant-Id", "X-Actor-Id",
                                          "X-Organization-Id"])

    @app.middleware("http")
    async def private_responses(request: Request, call_next):
        if (
            development and request.url.path.startswith("/v1/dev/")
            and (request.client is None or request.client.host not in LOCAL_CLIENTS)
            and os.environ.get("LIFESCI_DEV_AUTH_ALLOW_REMOTE") != "1"
        ):
            return JSONResponse({"detail": "Development sign-in accepts only local requests"}, status_code=401)
        response = await call_next(request)
        if request.url.path.startswith((ROOT + "/", "/v1/account", "/v1/dev/")):
            response.headers["Cache-Control"] = "private, no-store"
        return response

    def ctx_dep(request: Request) -> AccessContext:
        return resolver(request)

    @app.exception_handler(PermissionError)
    async def forbidden(_: Request, exc: PermissionError):
        return JSONResponse({"error": "forbidden", "detail": str(exc)}, status_code=403)

    @app.exception_handler(NotFoundError)
    async def missing(_: Request, exc: NotFoundError):
        return JSONResponse({"error": "not_found", "detail": str(exc)}, status_code=404)

    @app.exception_handler(ConflictError)
    async def conflict(_: Request, exc: ConflictError):
        return JSONResponse({"error": "conflict", "detail": str(exc)}, status_code=409)

    @app.exception_handler(ValueError)
    async def invalid(_: Request, exc: ValueError):
        return JSONResponse({"error": "invalid", "detail": str(exc)}, status_code=400)

    @app.get("/v1/health")
    def health():
        return {"status": "ok", "service": "sievance-diagnostics"}

    install_organization_api(app, platform, resolver, development=development)
    install_diagnostics(app, platform, ctx_dep, development=development)
    return app
