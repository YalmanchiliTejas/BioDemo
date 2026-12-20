"""Migrate a trusted v1 Figure 4 release without editing the source or its action cache."""
import argparse
from collections import Counter
import gzip
import json
from pathlib import Path
from shutil import copyfile

from ..rl_environment.grpo import EquipmentSplit
from .inputs import Dataset, sha
from .prepare_teachers import prepare
from .preview_order import balanced, proposals


def rebuild(source, dest, cache, workers):
    teachers = source/"teachers.jsonl.gz"
    report = json.loads((source/"report.json").read_text())
    if report["teachers_sha256"] != sha(teachers):
        raise ValueError("Unexpected source teacher hash.")
    inventory = EquipmentSplit.model_validate_json((source/"partitions.json").read_text())
    rows = balanced(Dataset(teachers, "cold-start", inventory).rows())
    dest.mkdir(mode=0o700, parents=True, exist_ok=False)
    copyfile(source/"partitions.json", dest/"partitions.json")
    choices, paired = Counter(), Counter()
    with gzip.open(dest/teachers.name, "xt", encoding="utf8") as stream:
        for row in rows:
            relative = row.clean_file.resolve().relative_to(source.resolve())
            (dest/relative).parent.mkdir(parents=True, exist_ok=True)
            copyfile(row.clean_file, dest/relative)
            if not row.reviewed_halt:
                choice = row.actions[-1]["preview_id"]
                choices[choice] += 1
                if len(proposals(row)) == 2:
                    paired[choice] += 1
            stream.write(row.model_copy(update={"clean_file": relative}).model_dump_json()+"\n")
    if sum(choices.values()) != 500 or not paired or abs(paired[1]-paired[2]) > 1:
        raise ValueError("Unbalanced or incomplete Figure 4 release.")
    prepare(dest, cache, workers)
    report.update(parent_teachers_sha256=report["teachers_sha256"], teachers_sha256=sha(dest/teachers.name),
                  preview_choices=choices, paired_winners=paired, version=2)
    (dest/"report.json").write_text(json.dumps(report, indent=2)+"\n")
    print("Paired winners", paired, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("source", "dest", "cache"):
        parser.add_argument(key, type=Path)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    rebuild(args.source, args.dest, args.cache, args.workers)
