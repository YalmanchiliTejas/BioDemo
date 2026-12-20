"""Read external JSONL with one equipment inventory shared across all stages."""
import gzip
import hashlib
import json
from pathlib import Path

from pydantic import Field
from sievance_calibration.data import Digest, Contract, Identifier, digest

from ..digital_twin_agent.harness import MachineGoal
from ..rl_environment.grpo import EquipmentSplit
from ..rl_environment.machine_grpo import Rubric


class Demonstration(Contract):
    equipment_id: Identifier
    manifest_id: Digest
    prompt: str = Field(min_length=1)
    completion: str = Field(min_length=1)
    source: Identifier


class Practice(Contract):
    manifest_id: Digest
    clean_file: Path
    rubric: Rubric


class Evaluation(Contract):
    manifest_id: Digest
    clean_file: Path
    final_file: Path
    goal: MachineGoal


def sha(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


class Dataset:
    def __init__(self, path, stage, inventory):
        self.path = Path(path)
        self.stage = stage
        self.inventory = inventory
        self.sha256 = sha(self.path)
        self.manifests = set()
        self.count = 0
        for item in self.rows():
            if stage != "sft" and item.manifest_id in self.manifests:
                raise ValueError("Repeated task manifest in one stage.")
            self.manifests.add(item.manifest_id)
            self.count += 1
        if not self.count:
            raise ValueError(f"Empty {stage} dataset.")

    def rows(self):
        if sha(self.path) != self.sha256:
            raise ValueError(f"{self.stage} dataset changed after preflight.")
        read = gzip.open if self.path.suffix == ".gz" else open
        cls = {"sft": Demonstration, "grpo": Practice}.get(self.stage, Evaluation)
        allowed = getattr(self.inventory, "train" if cls != Evaluation else self.stage)
        with read(self.path, "rt", encoding="utf8") as stream:
            for n, line in enumerate(stream, 1):
                item = cls.model_validate_json(line)
                if cls == Demonstration:
                    equipment = item.equipment_id
                    action = json.loads(item.completion)
                    if not isinstance(action, dict) or not isinstance(action.get("tool"), str):
                        raise ValueError(f"Invalid demonstration action at line {n}.")
                    json.dumps(action, allow_nan=False)
                else:
                    if cls == Practice and item.rubric.partitions != self.inventory:
                        raise ValueError("Inconsistent practice inventory.")
                    equipment = (item.rubric.goal if cls == Practice else item.goal).equipment_id
                    fields = ("clean_file",) if cls == Practice else ("clean_file", "final_file")
                    item = item.model_copy(update={k: self.path.parent / getattr(item, k) for k in fields})
                if equipment not in allowed:
                    raise ValueError(f"Equipment outside {self.stage} partition at line {n}.")
                yield item

    def receipt(self):
        return dict(stage=self.stage, sha256=self.sha256, rows=self.count,
                    manifests=sorted(self.manifests), inventory=digest(self.inventory.model_dump(mode="json")))


def load_inputs(args, stages):
    inventory = EquipmentSplit.model_validate_json(Path(args.partitions).read_text())
    datasets = [Dataset(row["data_path"], row["stage"], inventory) for row in stages]
    seen = set()
    for data in datasets:
        if seen.intersection(data.manifests):
            raise ValueError("Use separate SFT and GRPO manifests to protect practice batches.")
        seen.update(data.manifests)
    return datasets
