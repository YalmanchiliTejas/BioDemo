"""Serve Sievance diagnostics and administer its versioned record store."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

DEV_DB = "sqlite:///.cache/lifesci-dev.db"
DEFAULT_ENV_FILE = Path(__file__).resolve().parents[2] / ".env.local"


def _load_env() -> None:
    from .envfile import load_env_file

    path = Path(os.environ.get("LIFESCI_ENV_FILE", DEFAULT_ENV_FILE)).expanduser()
    loaded = load_env_file(path)
    if loaded:
        print(f"Loaded {len(loaded)} setting(s) from {path}", file=sys.stderr)


def _app_role_and_password(runtime_url: str | None, explicit_role: str | None) -> tuple[str, str]:
    if not runtime_url or not runtime_url.startswith(("postgresql://", "postgres://")):
        raise SystemExit("LIFESCI_DATABASE_URL must be the PostgreSQL runtime URL to create the app role")
    parts = urlsplit(runtime_url)
    role = explicit_role or unquote(parts.username or "")
    password = unquote(parts.password or "")
    if not role or not password:
        raise SystemExit("the runtime URL must contain the application role and its password")
    return role, password


def _migrate(args: argparse.Namespace) -> None:
    owner_url = args.owner_url or os.environ.get("LIFESCI_MIGRATION_DATABASE_URL")
    if not owner_url:
        raise SystemExit("set LIFESCI_MIGRATION_DATABASE_URL (schema owner) or pass --owner-url")
    if not owner_url.startswith(("postgresql://", "postgres://")):
        raise SystemExit("db-migrate needs a PostgreSQL owner URL")
    runtime_url = os.environ.get("LIFESCI_DATABASE_URL")
    role, password = _app_role_and_password(runtime_url, args.app_role or os.environ.get("LIFESCI_APP_ROLE"))

    from .store import ensure_postgres_role, migrate_postgres, verify_postgres_role

    try:
        ensure_postgres_role(owner_url, role, password)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    migrate_postgres(owner_url, app_role=role)
    print(f"Schema applied. Runtime role {role!r} has no superuser, createdb, createrole or bypassrls.")
    if runtime_url:
        who = verify_postgres_role(runtime_url)
        print(f"Runtime connection verified as {who!r}; unbound sessions see no tenant rows.")


def _roles(args: argparse.Namespace, platform) -> None:  # noqa: ANN001
    import uuid

    from .identity import DEFAULT_ROLE_POLICY

    tenant = args.tenant or os.environ.get("DEPLOYMENT_TENANT", "").strip()
    if not tenant:
        raise SystemExit("set DEPLOYMENT_TENANT or pass --tenant")
    print(f"Tenant {tenant!r} in the {platform.store.backend} store", file=sys.stderr)
    if args.cmd == "list-roles":
        rows = sorted(platform.store.read().list(tenant, "role_assignment"), key=lambda r: r.id)
        items = [r.state for r in rows if args.all or not r.state.get("revoked_at")]
        print(json.dumps(items, indent=2))
        return
    if args.cmd == "revoke-product":
        grant = platform.store.read().get(tenant, "grant", args.grant_id)
        if grant is None or grant.state.get("resource_kind") != "diagnostic_product":
            raise SystemExit("No diagnostic product grant matches that ID in this tenant")
        platform.identity.revoke_grant(tenant, args.grant_id, by=args.by or "operator-cli", reason=args.reason)
        return
    if getattr(args, "role", None) is not None and args.role not in DEFAULT_ROLE_POLICY:
        raise SystemExit(f"unknown role {args.role!r}; choose one of: {', '.join(sorted(DEFAULT_ROLE_POLICY))}")
    if args.email:
        from .supabase_auth import lookup_user_id_by_email
        try:
            user_id = lookup_user_id_by_email(args.email)
        except (LookupError, RuntimeError, ValueError, OSError) as exc:
            raise SystemExit(str(exc)) from exc
    else:
        try:
            user_id = str(uuid.UUID(args.user_id))
        except ValueError as exc:
            raise SystemExit(f"--user-id must be the Supabase user UUID; got {args.user_id!r}") from exc
    by = args.by or os.environ.get("USER") or "operator-cli"
    who = f"{args.email} ({user_id})" if args.email else user_id
    scope = f"site {args.site}" if args.site else "all sites"
    if args.cmd == "grant-product":
        from pydantic import TypeAdapter
        from .diagnostics.ingestion import Key

        adapter = TypeAdapter(Key)
        site = adapter.validate_python(args.site)
        product = adapter.validate_python(args.product)
        grant_id = platform.identity.grant(tenant, grantee_id=user_id, resource_kind="diagnostic_product",
                                          resource_id=product, actions=["read"], site_id=site, by=by,
                                          purpose=args.reason)
        print(grant_id)
        return
    if args.cmd == "grant-role":
        state = platform.identity.assign_role(tenant, user_id, args.role, site_id=args.site, by=by, reason=args.reason)
        from .organizations import OrganizationService
        OrganizationService(platform.store, platform.identity).remember(user_id, tenant)
        print(f"Assigned {args.role!r} for {scope} to {who} in tenant {tenant!r} (since {state['assigned_at']})")
        return
    from .store import NotFoundError
    try:
        platform.identity.revoke_role(tenant, user_id, args.role, site_id=args.site, by=by, reason=args.reason)
    except NotFoundError as exc:
        raise SystemExit(f"{who} has no {args.role!r} assignment for {scope} in tenant {tenant!r}") from exc
    print(f"Revoked {args.role!r} for {scope} from {who} in tenant {tenant!r}")


def main() -> None:
    _load_env()
    parser = argparse.ArgumentParser(prog="python -m src.lifesci")
    sub = parser.add_subparsers(dest="cmd", required=True)
    serve = sub.add_parser("serve")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8100)
    serve.add_argument("--seed-demo", action="store_true")
    sub.add_parser("seed-demo")
    migrate = sub.add_parser("db-migrate")
    migrate.add_argument("--owner-url")
    migrate.add_argument("--app-role")
    sub.add_parser("supabase-sql")
    listing = sub.add_parser("list-roles")
    listing.add_argument("--tenant")
    listing.add_argument("--all", action="store_true")
    for command in ("grant-role", "revoke-role", "grant-product", "revoke-product"):
        edit = sub.add_parser(command)
        edit.add_argument("--tenant")
        edit.add_argument("--by")
        edit.add_argument("--reason")
        if command == "revoke-product":
            edit.add_argument("--grant-id", required=True)
            continue
        who = edit.add_mutually_exclusive_group(required=True)
        who.add_argument("--email")
        who.add_argument("--user-id")
        edit.add_argument("--site", required=command == "grant-product")
        if command in {"grant-role", "revoke-role"}:
            edit.add_argument("--role", required=True)
        else:
            edit.add_argument("--product", required=True)
    args = parser.parse_args()

    if args.cmd == "db-migrate":
        _migrate(args)
        return
    if args.cmd == "supabase-sql":
        from .supabase_sql import write
        for path in write():
            print(path)
        return

    from .container import Platform

    os.environ.setdefault("LIFESCI_DATABASE_URL", DEV_DB)
    if args.cmd == "seed-demo" or getattr(args, "seed_demo", False):
        from .api import configured_auth_mode
        if configured_auth_mode() != "development_headers":
            raise SystemExit("Synthetic account seeding requires development authentication")
    platform = Platform.from_env()
    try:
        if args.cmd == "seed-demo" or getattr(args, "seed_demo", False):
            from .devaccounts import TENANT, ensure_seeded
            from .organizations import OrganizationService
            ensure_seeded(platform, OrganizationService(platform.store, platform.identity))
            print(f"Seeded local synthetic tenant {TENANT}.")
        if args.cmd == "serve":
            import uvicorn
            from .api import create_app
            uvicorn.run(create_app(platform), host=args.host, port=args.port)
        elif args.cmd != "seed-demo":
            _roles(args, platform)
    finally:
        platform.store.release_connections()


if __name__ == "__main__":
    main()
