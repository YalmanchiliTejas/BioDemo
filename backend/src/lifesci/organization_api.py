"""Account membership discovery and local synthetic sign-in."""
import os

from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from . import devaccounts
from .organizations import OrganizationService


class DevSessionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=200)


def install_organization_api(app, platform, resolver, *, development: bool) -> None:
    deployment_tenant = os.environ.get("DEPLOYMENT_TENANT", "")
    service = OrganizationService(platform.store, platform.identity, deployment_tenant)
    verifier = getattr(resolver, "verifier", None)

    def account_actor(request: Request) -> str:
        if verifier is None:
            return resolver(request).actor_id
        claims = verifier.verify(request.headers.get("authorization"))
        if claims.get("is_anonymous") is True:
            raise HTTPException(403, "Sign in with an organization account")
        return claims["sub"]

    @app.get("/v1/account")
    def account(actor=Depends(account_actor)):
        organizations = [org for org in service.organizations(actor) if not org["id"].startswith("demo_")]
        if not development and deployment_tenant and os.environ.get("LIFESCI_MULTI_TENANT") != "1":
            organizations = [org for org in organizations if org["id"] == deployment_tenant]
        return {"organizations": [{"id": org["id"], "name": org["name"]} for org in organizations]}

    if development:
        @app.get("/v1/dev/accounts")
        def local_accounts():
            return {"accounts": devaccounts.listing(), "password_env": "LIFESCI_DEV_PASSWORD",
                    "default_password": devaccounts.password() == devaccounts.DEFAULT_PASSWORD}

        @app.post("/v1/dev/session")
        def local_session(body: DevSessionIn):
            account = devaccounts.authenticate(body.email, body.password)
            if account is None:
                raise HTTPException(401, "Email or password is incorrect")
            devaccounts.ensure_seeded(platform, service)
            return devaccounts.session(account)
