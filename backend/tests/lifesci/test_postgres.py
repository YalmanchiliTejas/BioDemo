"""Runs the record store against a throwaway local PostgreSQL cluster (skipped if binaries are absent).

Verifies D23/LS-068 at the database layer: a non-owner runtime role is confined by
row-level security even if application code omits or forges a tenant predicate, and
audit/revision tables are append-only.
"""

from __future__ import annotations

import shutil
import socket
import subprocess
import tempfile
import time
from pathlib import Path

import pytest

psycopg = pytest.importorskip("psycopg")

from src.lifesci.store import RecordStore, migrate_postgres  # noqa: E402

pytestmark = pytest.mark.skipif(not shutil.which("initdb") or not shutil.which("pg_ctl"),
                                reason="local PostgreSQL binaries not installed")


def _port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def pg():
    root = Path(tempfile.mkdtemp(prefix="lifesci-pg-"))
    data, port = root / "data", _port()
    subprocess.run(["initdb", "-D", str(data), "-U", "owner", "--auth=trust", "-E", "UTF8", "--locale=C"], check=True,
                   capture_output=True)
    subprocess.run(["pg_ctl", "-D", str(data), "-o", f"-p {port} -k {root} -c listen_addresses=127.0.0.1",
                    "-l", str(root / "log"), "start"], check=True, capture_output=True)
    owner = f"postgresql://owner@127.0.0.1:{port}/postgres"
    for _ in range(50):
        try:
            psycopg.connect(owner).close()
            break
        except psycopg.OperationalError:
            time.sleep(0.1)
    with psycopg.connect(owner, autocommit=True) as c:
        c.execute("CREATE ROLE lifesci_app LOGIN NOSUPERUSER NOBYPASSRLS")
    migrate_postgres(owner, app_role="lifesci_app")
    yield SimpleURLs(owner, f"postgresql://lifesci_app@127.0.0.1:{port}/postgres")
    subprocess.run(["pg_ctl", "-D", str(data), "stop", "-m", "immediate"], capture_output=True)
    shutil.rmtree(root, ignore_errors=True)


class SimpleURLs:
    def __init__(self, owner: str, app: str) -> None:
        self.owner, self.app = owner, app


def test_diagnostic_packet_serializes_across_postgres_connections(pg, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from fastapi.testclient import TestClient
    from src.lifesci.api import create_app
    from src.lifesci.container import Platform
    from src.lifesci.diagnostics.demo import policy

    monkeypatch.setenv("LIFESCI_AUTH_MODE", "development")
    tenant = "demo-northfield"
    scope = policy(tenant).scope.model_dump()
    platforms = [Platform(RecordStore(pg.app, migrate=False)) for _ in range(2)]
    platforms[0].identity.assign_role(tenant, "pg-qa", "qa", site_id="NF1")
    headers = {"X-Tenant-Id": tenant, "X-Actor-Id": "pg-qa"}
    clients = [TestClient(create_app(platform)) for platform in platforms]
    barrier = Barrier(2, timeout=10)

    def post(client):
        barrier.wait()
        return client.post("/v1/diagnostics/demo", headers=headers, json={"scope": scope, "scenario": "lab"})

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = list(pool.map(post, clients))
        assert first.status_code == second.status_code == 200, (first.text, second.text)
        assert first.json() == second.json()
        audit = clients[0].get("/v1/diagnostics/audit", headers=headers, params=scope).json()["audit_chain"]
        assert audit["integrity"] == "VERIFIED" and len(audit["entries"]) == 1
    finally:
        for platform in platforms:
            platform.store.release_connections()


def test_LS068_rls_blocks_cross_tenant_reads_and_writes(pg):
    a = RecordStore(pg.app, migrate=False)
    with a.transaction("x") as tx:
        tx.put("tenant-1", "secret", "s", {"v": "tenant-1 data"}, expected_revision=None, action="c")
    conn = psycopg.connect(pg.app, autocommit=True)
    conn.execute("SELECT set_config('app.tenant_id', 'tenant-2', false)")
    # application predicate deliberately omitted: RLS must still hide other tenants' rows
    assert conn.execute("SELECT count(*) FROM aggregates WHERE kind='secret'").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM audit WHERE aggregate_kind='secret'").fetchone()[0] == 0
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute("INSERT INTO aggregate_revisions (tenant_id, kind, id, revision, state, content_hash, recorded_at) "
                     "VALUES ('tenant-1','secret','forged',1,'{}','h','now')")
    conn.execute("SELECT set_config('app.tenant_id', '', false)")
    assert conn.execute("SELECT count(*) FROM aggregates").fetchone()[0] == 0  # unbound session sees nothing
    conn.close()


def test_audit_and_revisions_append_only(pg):
    s = RecordStore(pg.app, migrate=False)
    with s.transaction("x") as tx:
        tx.put("tenant-3", "thing", "t", {"v": 1}, expected_revision=None, action="c")
    owner = psycopg.connect(pg.owner, autocommit=True)  # even the owner hits the triggers
    owner.execute("SELECT set_config('app.tenant_id', 'tenant-3', false)")
    with pytest.raises(psycopg.errors.RaiseException):
        owner.execute("UPDATE audit SET actor_id='forged' WHERE tenant_id='tenant-3'")
    with pytest.raises(psycopg.errors.RaiseException):
        owner.execute("DELETE FROM aggregate_revisions WHERE tenant_id='tenant-3'")
    owner.close()


def test_ensure_runtime_role_is_unprivileged_and_migrated(pg):
    from src.lifesci.store import ensure_postgres_role, verify_postgres_role

    runtime_url = pg.app.replace("lifesci_app", "lifesci_pw_app")
    ensure_postgres_role(pg.owner, "lifesci_pw_app", "correct horse battery staple")
    migrate_postgres(pg.owner, app_role="lifesci_pw_app")
    assert verify_postgres_role(runtime_url) == "lifesci_pw_app"
    with psycopg.connect(pg.owner, autocommit=True) as conn:
        attrs = conn.execute(
            "SELECT rolsuper, rolcreatedb, rolcreaterole, rolbypassrls FROM pg_roles WHERE rolname = 'lifesci_pw_app'"
        ).fetchone()
    assert attrs == (False, False, False, False)


def test_upgrade_from_denormalized_schema_keeps_every_record(pg):
    """A database created before normalization is upgraded in place without losing records."""
    from src.lifesci.store import _PG_UPGRADE

    legacy = pg.owner.rsplit("/", 1)[0] + "/legacy"
    with psycopg.connect(pg.owner, autocommit=True) as c:
        c.execute("DROP DATABASE IF EXISTS legacy")
        c.execute("CREATE DATABASE legacy")
    with psycopg.connect(legacy, autocommit=True) as c:
        c.execute("CREATE TABLE aggregate_revisions (tenant_id TEXT NOT NULL, kind TEXT NOT NULL, id TEXT NOT NULL, "
                  "revision INTEGER NOT NULL, state TEXT NOT NULL, content_hash TEXT NOT NULL, recorded_at TEXT NOT NULL, "
                  "PRIMARY KEY (tenant_id, kind, id, revision))")
        c.execute("CREATE TABLE aggregates (tenant_id TEXT NOT NULL, kind TEXT NOT NULL, id TEXT NOT NULL, revision INTEGER NOT NULL, "
                  "state TEXT NOT NULL, content_hash TEXT NOT NULL, updated_at TEXT NOT NULL, PRIMARY KEY (tenant_id, kind, id))")
        c.execute("CREATE TABLE idx (tenant_id TEXT, kind TEXT, field TEXT, value TEXT, id TEXT)")
        c.execute("CREATE TABLE audit (seq BIGSERIAL PRIMARY KEY, tenant_id TEXT NOT NULL)")
        for rev, state in [(1, '{"proposal_id":"P1","v":1}'), (2, '{"proposal_id":"P1","v":2}')]:
            c.execute("INSERT INTO aggregate_revisions VALUES ('t','approval','A',%s,%s,%s,'2026-01-0%sT00:00:00')",
                      (rev, state, f"h{rev}", rev))
        c.execute("""INSERT INTO aggregates VALUES ('t','approval','A',2,'{"proposal_id":"P1","v":2}','h2','2026-01-02T00:00:00')""")
        c.execute(_PG_UPGRADE)
        c.execute(_PG_UPGRADE)  # idempotent
        assert c.execute("SELECT column_name FROM information_schema.columns WHERE table_name='aggregates' "
                         "ORDER BY ordinal_position").fetchall() == [("tenant_id",), ("kind",), ("id",), ("revision",)]
        assert c.execute("SELECT to_regclass('idx')").fetchone()[0] is None
        with pytest.raises(psycopg.errors.ForeignKeyViolation):  # the pointer must name a recorded revision
            c.execute("UPDATE aggregates SET revision=3")
    with psycopg.connect(pg.owner, autocommit=True) as c:
        c.execute("DROP DATABASE legacy")


def test_upgrade_refuses_when_current_copy_differs(pg):
    from src.lifesci.store import _PG_UPGRADE

    drifted = pg.owner.rsplit("/", 1)[0] + "/drifted"
    with psycopg.connect(pg.owner, autocommit=True) as c:
        c.execute("DROP DATABASE IF EXISTS drifted")
        c.execute("CREATE DATABASE drifted")
    with psycopg.connect(drifted, autocommit=True) as c:
        c.execute("CREATE TABLE aggregate_revisions (tenant_id TEXT, kind TEXT, id TEXT, revision INTEGER, state TEXT, "
                  "content_hash TEXT, recorded_at TEXT, PRIMARY KEY (tenant_id, kind, id, revision))")
        c.execute("CREATE TABLE aggregates (tenant_id TEXT, kind TEXT, id TEXT, revision INTEGER, state TEXT, "
                  "content_hash TEXT, updated_at TEXT, PRIMARY KEY (tenant_id, kind, id))")
        c.execute("CREATE TABLE audit (seq BIGSERIAL PRIMARY KEY)")
        c.execute("INSERT INTO aggregate_revisions VALUES ('t','k','A',1,'{\"v\":1}','h1','now')")
        c.execute("INSERT INTO aggregates VALUES ('t','k','A',1,'{\"v\":\"edited\"}','h1','now')")
        with pytest.raises(psycopg.errors.RaiseException, match="differ"):
            c.execute(_PG_UPGRADE)
        assert c.execute("SELECT state FROM aggregates").fetchone()[0] == '{"v":"edited"}'
    with psycopg.connect(pg.owner, autocommit=True) as c:
        c.execute("DROP DATABASE drifted")


def test_find_uses_current_revision_content(pg):
    s = RecordStore(pg.app, migrate=False)
    with s.transaction("x") as tx:
        tx.put("tenant-4", "approval", "A1", {"proposal_id": "P1"}, expected_revision=None, action="c")
        tx.put("tenant-4", "approval", "A1", {"proposal_id": "P2"}, expected_revision=1, action="u")
    tx = s.read()
    assert [r.id for r in tx.find("tenant-4", "approval", "proposal_id", "P2")] == ["A1"]
    assert tx.find("tenant-4", "approval", "proposal_id", "P1") == []  # earlier revisions are history, not matches


@pytest.fixture
def cmo_service(pg, tmp_path, monkeypatch):
    pytest.importorskip("polars")
    for name in ["OPENAI_API_KEY", "CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_AUTH_TOKEN", "SUPABASE_URL", "CMO_API_TOKEN"]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CMO_DATABASE_URL", pg.app)
    from src.manufacturing_data.cmo.pipeline import IngestionService
    return IngestionService(tmp_path / "runtime")
