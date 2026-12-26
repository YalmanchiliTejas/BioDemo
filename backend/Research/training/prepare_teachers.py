"""Rebuild policy-visible cold-start actions before reserving accelerators."""
import argparse
from concurrent.futures import ProcessPoolExecutor
import json
from pathlib import Path

from threadpoolctl import threadpool_limits
from ..rl_environment.grpo import EquipmentSplit
from .curriculum import _record, _teacher
from .inputs import Dataset, sha


def replay(row):
    with threadpool_limits(limits=1):
        return _teacher(row, 24)


def prepare(directory, output, workers, *, corrective=False):
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    inventory = EquipmentSplit.model_validate_json((directory/"partitions.json").read_text())
    data = Dataset(directory/"teachers.jsonl.gz", "corrective" if corrective else "cold-start", inventory)
    actions = output/"actions.jsonl"
    rows = list(data.rows())
    count = 0
    with actions.open("x") as stream, ProcessPoolExecutor(max_workers=workers) as pool:
        for i,(row, turns) in enumerate(zip(rows,pool.map(replay,rows),strict=True),1):
            if corrective:
                from .cold_release import _verify
                _verify(row, turns)
            _record(stream,row,turns,row.source)
            count += len(turns)
            if i%50==0:
                print(i,count,flush=True)
    observed = Dataset(actions,"sft",inventory)
    if observed.manifests != data.manifests or observed.count != count:
        raise ValueError("Action replay incomplete.")
    receipt = dict(source=data.receipt(), actions=count, examples_sha256=sha(actions),
                   reviewed_halts=sum(r.reviewed_halt is not None for r in rows))
    (output/"verified.json").write_text(json.dumps(receipt,indent=2))
    print(f"Verified {len(rows)} episodes and {count} actions.")


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory",type=Path)
    parser.add_argument("output",type=Path)
    parser.add_argument("--workers",type=int,default=4)
    parser.add_argument("--corrective", action="store_true")
    args=parser.parse_args()
    prepare(args.directory,args.output,args.workers,corrective=args.corrective)
