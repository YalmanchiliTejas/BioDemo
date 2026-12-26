"""Freeze case membership before replay. Only public demonstrations reach the tokenizer."""

import argparse
import json
import os
from collections import Counter
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

from threadpoolctl import threadpool_limits

from ..digital_twin_agent import workspace as ws
from ..digital_twin_agent import optimized_protocol as opt
from ..digital_twin_agent import ssa_protocol as ssa
from .inputs import Demonstration, Practice, sha
from .mistral_cases import DEFAULT, inventory, load_case, write

DEFAULT_OUT = DEFAULT.parent / "workspace-flash-v3"

PROFILE = "workspace-episode-v1"


def prepare(output, *, initial=False, source=DEFAULT, archive=DEFAULT_OUT, prefix=None,
            profile=PROFILE):
    from .workspace_distill import examples

    if profile == PROFILE:
        from .workspace_distill import replay
    elif profile == opt.VERSION and not initial and prefix is None:
        from .optimized_teacher import replay
    elif profile == ssa.VERSION and not initial and prefix is None:
        from .ssa_teacher import replay
    else:
        raise ValueError("Unsupported release profile or mixed training stages")

    if output.exists():
        raise FileExistsError(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    items = inventory(source)
    counts = Counter()
    with TemporaryDirectory(dir=output.parent) as tmp, threadpool_limits(limits=1):
        base = Path(tmp) / "exports"
        (base / "private").mkdir(parents=True)
        splits = {s: [] for s in ("train", "val", "test", "grpo")}
        skipped, provenance = [], {}
        files = {s: base / f"sft_{s}.jsonl" for s in ("train", "val")}
        for path in files.values():
            path.touch()
        for item in items[:100] if initial else items:
            i = item["index"]
            task = load_case(source, item)
            equipment = task.rubric.goal.equipment_id
            counts[equipment] += 1
            # The first two independent scenarios per design are never trained on.
            split = {1: "val", 2: "test"}.get(
                counts[equipment], "grpo" if i >= 650 else "train"
            )
            manifest = task.manifest_id
            splits[split].append(manifest)
            if split != "train":
                clean = base / "private" / (manifest + ".json")
                copyfile(task.clean_file, clean)
                practice = task.model_copy(
                    update={"clean_file": clean.relative_to(base)}
                )
                (base / "private" / (manifest + ".task")).write_text(
                    practice.model_dump_json()
                )
            if split not in files:
                continue
            if prefix and i < 100:
                provenance[manifest] = prefix.info["sources"].get(manifest)
                if provenance[manifest] is None:
                    skipped.append(i)
                    del provenance[manifest]
                else:
                    with files[split].open("a") as stream:
                        for row in prefix.rows[split].get(manifest, []):
                            stream.write(ws.compact(row.model_dump(mode="json")) + "\n")
                continue
            group = archive / "raw" / f"{i:04}"
            winners = []
            for path in sorted(group.glob("*/result.json")):
                record = json.loads(path.read_text())
                if record["outcome"] == "winner":
                    winners.append((record["grade"]["reward"], path))
            if not winners:
                skipped.append(i)
                continue
            path = max(winners, key=lambda x: x[0])[1]
            verified = replay(task, path)
            if verified["outcome"] != "winner" or verified["manifest_id"] != manifest:
                raise ValueError(f"Replay failed for {i}")
            provenance[manifest] = {
                "index": i,
                "sha256": sha(path),
                "attempt": path.parent.name,
            }
            with files[split].open("a") as stream:
                for row in examples(verified):
                    stream.write(ws.compact(row) + "\n")
        receipt = {
            "version": profile,
            "initial": initial,
            "splits": splits,
            "sources": provenance,
            "inventory": sha(source / "cases.json"),
            "skipped": skipped,
            "hashes": {
                str(p.relative_to(base)): sha(p)
                for p in sorted(base.rglob("*"))
                if p.is_file()
            },
        }
        write(base / "receipt.json", receipt)
        data = Release(base)
        if prefix:
            data.check_prefix(prefix)
        print(
            {k: len(v) for k, v in splits.items()},
            "verified",
            len(provenance),
            "rows",
            {k: sum(map(len, v.values())) for k, v in data.rows.items()},
            "missing",
            skipped,
            flush=True,
        )
        base.rename(output)


class Release:
    def __init__(self, root):
        self.root = Path(root)
        self.info = json.loads((self.root / "receipt.json").read_text())
        self.identity = sha(self.root / "receipt.json")
        self.splits = self.info["splits"]
        ids = [m for part in self.splits.values() for m in part]
        self.optimized = self.info["version"] == opt.VERSION
        self.ssa = self.info["version"] == ssa.VERSION
        if self.info["version"] not in (PROFILE, opt.VERSION, ssa.VERSION) or len(ids) != len(set(ids)):
            raise ValueError("Invalid release or overlapping episode IDs")
        if (self.optimized or self.ssa) and self.info["initial"]:
            raise ValueError("Optimized/SSA ReAct requires a full release")
        for name, checksum in self.info["hashes"].items():
            if sha(self.root / name) != checksum:
                raise ValueError(f"Modified data file {name}")
        self.rows = {}
        for part in ("train", "val"):
            episodes = {}
            for line in (self.root / f"sft_{part}.jsonl").read_text().splitlines():
                row = Demonstration.model_validate_json(line)
                if row.manifest_id not in self.splits[part]:
                    raise ValueError("Split contamination")
                episodes.setdefault(row.manifest_id, []).append(row)
            if not episodes:
                raise ValueError(f"Empty {part} demonstrations")
            for rows in episodes.values():
                if self.ssa:
                    history = ssa.HEADER
                    for i, row in enumerate(rows):
                        if not row.prompt.startswith(history):
                            raise ValueError("SSA ReAct history changed")
                        history = row.prompt.rsplit("\nNEXT ", 1)[0] + "\nAction "
                        action = ssa.parse(row.completion, row.prompt)
                        if (action["tool"] in {"submit", "halt"}) != (i == len(rows) - 1):
                            raise ValueError("Incomplete SSA trajectory")
                    continue
                if self.optimized:
                    history = opt.HEADER
                    for i, row in enumerate(rows):
                        if not row.prompt.startswith(history):
                            raise ValueError("Optimized ReAct history changed")
                        history = row.prompt.rsplit("\nNEXT ", 1)[0] + "\nAction "
                        action = opt.parse(row.completion, row.prompt)
                        if (action["tool"] in {"submit", "halt_with_reason"}) != (i == len(rows) - 1):
                            raise ValueError("Incomplete optimized trajectory")
                    continue
                for i, row in enumerate(rows):
                    phase = "refinement" if i else "formulation"
                    if not row.prompt.startswith(
                        f"{ws.VERSION} {phase}\n"
                    ) or row.prompt.count("\n[BUDGET]\n") != int(i > 0):
                        raise ValueError("Stale workspace schema")
                    op = ws.parse(row.completion, row.prompt)[1].op
                    if (op in {"submit", "halt"}) != (i == len(rows) - 1):
                        raise ValueError("Incomplete teacher trajectory")
            self.rows[part] = episodes
        if set(self.info["sources"]) != set(self.rows["train"]) | set(self.rows["val"]):
            raise ValueError("Missing provenance")

    def check_prefix(self, other):
        if (
            self.optimized or self.ssa or not other.info["initial"]
            or self.info["inventory"] != other.info["inventory"]
        ):
            raise ValueError("Wrong prefix inventory")
        for key, ids in other.splits.items():
            if self.splits[key][: len(ids)] != ids:
                raise ValueError("Split reassignment")
        for part, rows in other.rows.items():
            for mid, episode in rows.items():
                if self.rows[part].get(mid) != episode:
                    raise ValueError("Prefix changed")

    def task(self, part, mid):
        if part not in ("grpo", "val", "test") or mid not in self.splits[part]:
            raise ValueError("Task outside split")
        task = Practice.model_validate_json(
            (self.root / "private" / (mid + ".task")).read_text()
        )
        if task.manifest_id != mid or task.clean_file != Path("private") / (
            mid + ".json"
        ):
            raise ValueError("Wrong evaluation evidence")
        return task.model_copy(update={"clean_file": self.root / task.clean_file})


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--initial", action="store_true")
    parser.add_argument("--prefix", type=Path)
    args = parser.parse_args()
    prepare(
        args.output,
        initial=args.initial,
        prefix=Release(args.prefix) if args.prefix else None,
    )
