"""Optional HTTP-only AWS Lambda adapter for the diagnostic API."""
import os

from .api import create_app
from .container import Platform


def handler(event, context):
    from mangum import Mangum

    if not os.environ.get("LIFESCI_DATABASE_URL", "").startswith(("postgresql://", "postgres://")):
        raise RuntimeError("Lambda requires a persistent PostgreSQL runtime URL")
    if os.environ.get("LIFESCI_DB_MIGRATE") != "0":
        raise RuntimeError("Set LIFESCI_DB_MIGRATE=0 and migrate as a separate database owner")
    platform = Platform.from_env()
    try:
        app = Mangum(create_app(platform), lifespan="off")
        return app(event, context)
    finally:
        platform.store.release_connections()
