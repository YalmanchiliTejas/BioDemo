"""Read external JSONL with one equipment inventory shared across all stages."""
import gzip
import hashlib
import json
from pathlib import Path

from pydantic import Field, model_validator
from sievance_calibration.data import Digest, Contract, Identifier, digest

from ..digital_twin_agent.harness import MachineGoal
from ..digital_twin_agent.structure import StructureKey
from ..rl_environment.grpo import EquipmentSplit
from ..rl_environment.machine_grpo import Rubric


class Demonstration(Contract):
    equipment_id: Identifier
    manifest_id: Digest
    prompt: str = Field(min_length=1)
    completion: str = Field(min_length=1)
    source: Identifier

    @model_validator(mode="after")
    def public_observations(self):
        # Older teacher traces serialized the equipment's scoring labels into prompts.
        for line in self.prompt.splitlines():
            if not line.startswith("Observation "):
                continue
            try:
                payload = json.loads(line.removeprefix("Observation "))
            except ValueError:
                continue
            if not isinstance(payload, dict):
                continue
            channels = payload.get("channels")
            if isinstance(channels, dict) and any(
                isinstance(channel, dict) and (channel.get("role") or channel.get("tolerance") is not None)
                for channel in channels.values()
            ):
                raise ValueError("Regenerate this demonstration without private channel labels.")
        return self


class Preference(Contract):
    chosen: list[Demonstration] = Field(min_length=1, max_length=32)
    rejected: list[Demonstration] = Field(min_length=1, max_length=32)

    @property
    def manifest_id(self):
        return self.chosen[0].manifest_id

    @property
    def equipment_id(self):
        return self.chosen[0].equipment_id

    @model_validator(mode="after")
    def same_task(self):
        from ..digital_twin_agent import workspace as ws
        if self.chosen[0].prompt != self.rejected[0].prompt or self.chosen == self.rejected:
            raise ValueError("Require distinct attempts from the same initial workspace.")
        for trajectory in (self.chosen, self.rejected):
            for i, row in enumerate(trajectory):
                phase = "formulation" if i == 0 else "refinement"
                if (row.manifest_id != self.manifest_id or row.equipment_id != self.equipment_id
                        or not row.prompt.startswith(f"{ws.VERSION} {phase}\n")):
                    raise ValueError("Mixed tasks or workspace phases.")
                _, action = ws.parse(row.completion, row.prompt)
                if (action.op in ("submit", "halt")) != (i == len(trajectory)-1):
                    raise ValueError("Require one terminal decision per trajectory.")
        return self


class Practice(Contract):
    manifest_id: Digest
    clean_file: Path
    rubric: Rubric


class TeacherEpisode(Practice):
    """Trusted actions only. Reconstruct prompts and observations through the harness."""
    source: Identifier
    actions: list[dict] = Field(min_length=2, max_length=32)
    reviewed_halt: str | None = None

    @model_validator(mode="after")
    def terminal_action(self):
        tools = [a.get("tool") for a in self.actions]
        if not all(isinstance(t, str) for t in tools) or tools[0] != "get_training_validation_test_data":
            raise ValueError("Start each teacher trajectory with the split reader.")
        if any(t in {"submit", "stop", "halt_with_reason"} for t in tools[:-1]):
            raise ValueError("Actions after a terminal decision.")
        if self.reviewed_halt is not None:
            if not ({"inspect_equipment", "profile_signals", "lobo_summary"} & set(tools)):
                raise ValueError("Inspect evidence before halting.")
            if (not self.reviewed_halt.strip() or self.actions[-1] !=
                    {"tool": "halt_with_reason", "reason": self.reviewed_halt}):
                raise ValueError("Expected the reviewed halt reason.")
        elif tools[-1] != "submit":
            raise ValueError("Require a submission or a reviewed halt.")
        return self


class Evaluation(Contract):
    manifest_id: Digest
    clean_file: Path
    final_file: Path
    goal: MachineGoal
    structure: StructureKey

    @model_validator(mode="after")
    def validate_key(self):
        self.structure.checked_equipment(self.goal)
        return self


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
        halts = summaries = 0
        for item in self.rows():
            if stage != "sft" and item.manifest_id in self.manifests:
                raise ValueError("Repeated task manifest in one stage.")
            if stage in ("cold-start", "corrective"):
                halts += int(item.reviewed_halt is not None)
                summaries += int({"tool": "lobo_summary"} in item.actions and item.reviewed_halt is None)
            self.manifests.add(item.manifest_id)
            self.count += 1
        if stage in ("cold-start", "corrective"):
            if stage == "corrective" and not 200 <= self.count <= 300:
                raise ValueError("Corrective replay needs 200–300 distinct verified trajectories.")
            if stage == "cold-start" and not 300 <= self.count <= 1000:
                raise ValueError("Cold-start SFT needs 300–1,000 distinct verified trajectories.")
            if not halts or not summaries:
                raise ValueError("Include reviewed halts and successful LOBO trajectories.")
        if not self.count:
            raise ValueError(f"Empty {stage} dataset.")

    def rows(self):
        if sha(self.path) != self.sha256:
            raise ValueError(f"{self.stage} dataset changed after preflight.")
        read = gzip.open if self.path.suffix == ".gz" else open
        cls = {"redi": Preference, "corrective": TeacherEpisode, "sft": Demonstration, "grpo": Practice, "bridge": Practice, "cold-start": TeacherEpisode}.get(self.stage, Evaluation)
        allowed = getattr(self.inventory, "train" if cls != Evaluation else self.stage)
        with read(self.path, "rt", encoding="utf8") as stream:
            for n, line in enumerate(stream, 1):
                item = cls.model_validate_json(line)
                if cls == Demonstration:
                    equipment = item.equipment_id
                    if item.prompt.startswith("workspace-v1 "):
                        from ..digital_twin_agent.workspace import parse
                        parse(item.completion, item.prompt)
                        if equipment not in allowed:
                            raise ValueError("Equipment outside training partition.")
                        yield item
                        continue
                    action = json.loads(item.completion)
                    if not isinstance(action, dict) or not isinstance(action.get("tool"), str):
                        raise ValueError(f"Invalid demonstration action at line {n}.")
                    json.dumps(action, allow_nan=False)
                elif cls == Preference:
                    equipment = item.equipment_id
                else:
                    if issubclass(cls, Practice) and item.rubric.partitions != self.inventory:
                        raise ValueError("Inconsistent practice inventory.")
                    equipment = (item.rubric.goal if issubclass(cls, Practice) else item.goal).equipment_id
                    fields = ("clean_file",) if issubclass(cls, Practice) else ("clean_file", "final_file")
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
            raise ValueError("Use separate cold-start, SFT, bridge and GRPO manifests to protect practice batches.")
        seen.update(data.manifests)
    return datasets
