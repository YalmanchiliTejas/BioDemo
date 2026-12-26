"""Freeze 500 winning SSA episodes while local collection continues, then export verified SFT data."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import time
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

VERSION = "ssa-react-v1"
MIN_WINNERS = 500


def read(path: Path) -> dict:
    return json.loads(path.read_text())


def ready(progress: dict, minimum: int = MIN_WINNERS) -> bool:
    return minimum <= progress["winners"] <= progress["processed"] <= progress["target"]


def freeze(archive: Path, destination: Path, progress: dict, items: list[dict], *, minimum: int = MIN_WINNERS) -> None:
    """Copy verified winning SSA episodes into an immutable snapshot folder before replay/export."""
    if not ready(progress, minimum):
        raise ValueError(f"Wait for at least {minimum} winning episodes")
    with TemporaryDirectory(dir=destination.parent) as tmp:
        stage = Path(tmp) / "frozen"
        stage.mkdir()
        winners: set[str] = set()
        for item in items:
            index = item["index"]
            group = archive / "raw" / f"{index:04}"
            for path in sorted(group.glob("*/result.json")):
                result = read(path)
                if result["outcome"] != "winner":
                    continue
                mid = result["manifest_id"]
                if mid != item["manifest"] or result["version"] != VERSION:
                    raise ValueError(f"Invalid SSA winner at {path}")
                if mid in winners:
                    continue
                winners.add(mid)
                dst = stage / path.parent.relative_to(archive)
                dst.mkdir(parents=True)
                for src in [path, *path.parent.glob("[0-9][0-9].json")]:
                    copyfile(src, dst / src.name)
        if len(winners) < minimum:
            raise ValueError(f"Saved winners ({len(winners)}) below threshold ({minimum})")
        copyfile(archive / "config.json", stage / "config.json")
        stamp = {"captured_at": time.time(), "progress": progress, "winners": sorted(winners)}
        (stage / "snapshot.json").write_text(json.dumps(stamp, indent=2))
        stage.rename(destination)
        print("Frozen winning SSA episodes", len(winners), flush=True)


def verify_snapshot(archive: Path, winners: set[str], ids: list[str], *, minimum: int = MIN_WINNERS) -> None:
    """Require real, unique, in-inventory SSA winners before a partial sweep may launch on Modal."""
    stamp = read(archive / "snapshot.json")
    if (
        not ready(stamp["progress"], minimum)
        or len(winners) < minimum
        or not winners <= set(ids)
        or sorted(winners) != stamp["winners"]
    ):
        raise ValueError(f"Snapshot does not prove {minimum} unique winning SSA episodes")


def main():
    from .episode_data import prepare
    from .mistral_cases import DEFAULT, inventory

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--min-winners", type=int, default=MIN_WINNERS)
    args = parser.parse_args()
    os.umask(0o077)
    root = args.destination.parent
    root.mkdir(parents=True, exist_ok=True)
    with (root / "threshold.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        previous = None
        while not args.destination.exists():
            if (root / "threshold.pause").exists() or (root / "submission").exists():
                raise SystemExit("Threshold launch stopped or already submitted")
            progress_path = args.archive / "progress.json"
            if progress_path.is_file():
                progress = read(progress_path)
                if progress["winners"] != previous:
                    previous = progress["winners"]
                    print(time.ctime(), previous, "winners of", args.min_winners, "needed", flush=True)
                if ready(progress, args.min_winners):
                    freeze(args.archive, args.destination, progress, inventory(DEFAULT), minimum=args.min_winners)
                    break
                if progress["processed"] >= progress["target"] and progress.get("state") in ("completed", "stopped"):
                    raise SystemExit("Collection finished below the winner threshold")
            time.sleep(20)
        exports = args.destination / "exports"
        if not exports.exists():
            print("Replaying frozen SSA train and validation episodes", flush=True)
            prepare(exports, archive=args.destination, profile=VERSION)


if __name__ == "__main__":
    main()
