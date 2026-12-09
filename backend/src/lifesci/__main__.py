import argparse
import os
from pathlib import Path

import uvicorn

from .api import create_app
from .envfile import load_env_file


def main() -> None:
    parser = argparse.ArgumentParser(description="Serve Sievance document ingestion on localhost.")
    parser.add_argument("--port", type=int, default=5180)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[3]
    load_env_file(os.environ.get("LIFESCI_ENV_FILE", root / ".env"))
    os.environ.setdefault("INGESTION_DB_PATH", str(root / ".cache" / "ingestion.db"))
    uvicorn.run(create_app(), host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
