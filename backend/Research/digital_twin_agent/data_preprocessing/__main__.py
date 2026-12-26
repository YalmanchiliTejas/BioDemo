"""Prepare one authorized equipment snapshot and print its manifest ID."""
import argparse
import json
from pathlib import Path

from . import prepare_splits


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--asset", required=True)
    parser.add_argument("--spec", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        manifest = prepare_splits(args.asset, json.loads(args.spec.read_text()),
                                  evidence=json.loads(args.evidence.read_text()), output=args.output)
        print(manifest)
    except (ValueError, KeyError, TypeError, ArithmeticError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
