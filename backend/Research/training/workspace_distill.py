"""Reconstruct every prompt and score before publishing a portable training release."""

import json
from collections import Counter
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

from sievance_calibration.data import digest

from ..digital_twin_agent import workspace as ws
from . import mistral_client as api
from .inputs import Dataset, Demonstration, sha
from .mistral_cases import load_case, write
from .workspace_teacher import request, rollout


def replay(task, path):
    saved = json.loads(path.read_text())
    original = []

    def sample(step, prompt):
        record = json.loads((path.parent / f"{step:02}.json").read_text())
        response = api.unpack(record["response"])
        # Historic calls predate budget rendering. Verify their exact original wire
        # representation, then export the deterministic replay with its new budget.
        if "\n[BUDGET]\n" not in record["prompt"] and "\n[BUDGET]\n" in prompt:
            prefix, tail = prompt.split("\n[BUDGET]\n", 1)
            prompt = (
                prefix
                + "\n[ALLOWED_ACTIONS]\n"
                + tail.split("\n[ALLOWED_ACTIONS]\n", 1)[1]
            )
        original.append(prompt)
        if (
            record["prompt"] != prompt
            or record["signature"]
            != digest(request(prompt, record.get("request_version", 1)))
            or record["reply"] != response
        ):
            raise ValueError("Snapshot or provider response changed")
        return response

    checked = rollout(task, sample)
    historical = [
        dict(turn, prompt=p) for turn, p in zip(checked["turns"], original, strict=True)
    ]
    if digest(dict(checked, turns=historical)) != digest(saved):
        raise ValueError(f"Replayed trace or grade differs for {path.parent.name}")
    return checked


def examples(result):
    return [
        Demonstration(
            prompt=t["prompt"],
            completion=t["completion"],
            manifest_id=result["manifest_id"],
            equipment_id=result["equipment_id"],
            source=result["model"],
        ).model_dump(mode="json")
        for t in result["turns"]
    ]


def ambiguous_negative(result, rubric):
    """A tiny RMSE ranking difference alone is weak evidence for a negative label."""
    if result["grade"]["failures"] != ["dominated_validation"]:
        return False
    trace = result["trace"]
    rows = {
        row["id"]: row
        for step in trace
        for row in step.get("observation", {}).get("candidates", [])
    }
    selected = rows[trace[-1]["action"]["candidate"]]["val_rmse"]
    scales = rubric.answer_key().tolerances
    for row in rows.values():
        other = row["val_rmse"]
        if row["physics"] != "PASS" or other.keys() != selected.keys():
            continue
        if all(other[k] < v for k, v in selected.items()) and any(
            v - other[k] > rubric.regression_tolerance * scales[k]
            for k, v in selected.items()
        ):
            return False
    return True


def export(source, dest, items):
    target = dest / "release"
    if target.exists():
        raise api.ServiceError("Refusing to replace a published release")
    records, counts = [], Counter()
    with TemporaryDirectory(dir=dest) as tmp:
        folder = Path(tmp) / "release"
        (folder / "sft").mkdir(parents=True)
        (folder / "redi").mkdir()
        copyfile(source / "partitions.json", folder / "partitions.json")
        actions, pairs = folder / "sft/actions.jsonl", folder / "redi/pairs.jsonl"
        with actions.open("x") as sft, pairs.open("x") as redi:
            for item in items:
                task = load_case(source, item)
                outcomes = {"winner": [], "loser": []}
                for path in sorted(
                    (dest / "raw" / f"{item['index']:04}").glob("*/result.json")
                ):
                    saved = json.loads(path.read_text())
                    if saved["outcome"] == "invalid":
                        counts["invalid"] += 1
                        continue
                    result = replay(task, path)
                    if ambiguous_negative(result, task.rubric):
                        counts["ambiguous_negatives"] += 1
                        continue
                    outcomes[result["outcome"]].append((result, path))
                if not outcomes["winner"]:
                    raise api.ServiceError(
                        f"No verified winner for case {item['index']}. No release published."
                    )
                winner, path = max(
                    outcomes["winner"], key=lambda t: t[0]["grade"]["reward"]
                )
                chosen = examples(winner)
                for row in chosen:
                    sft.write(ws.compact(row) + "\n")
                counts["episodes"] += 1
                counts["actions"] += len(chosen)
                receipt = {"manifest_id": task.manifest_id, "winner": sha(path)}
                if outcomes["loser"]:
                    loser, negative = outcomes["loser"][0]
                    rejected = examples(loser)
                    if (
                        chosen[0]["prompt"] != rejected[0]["prompt"]
                        or chosen == rejected
                    ):
                        raise ValueError("Invalid preference pair")
                    redi.write(
                        ws.compact({"chosen": chosen, "rejected": rejected}) + "\n"
                    )
                    receipt["loser"] = sha(negative)
                    counts["pairs"] += 1
                records.append(receipt)
        from .cold_release import INVENTORY

        data = Dataset(actions, "sft", INVENTORY)
        if data.manifests != {item["manifest"] for item in items}:
            raise ValueError("Unexpected manifest set")
        if counts["pairs"]:
            Dataset(pairs, "redi", INVENTORY)
        write(
            folder / "verified.json",
            {
                "version": ws.VERSION,
                "model": api.MODEL,
                "counts": counts,
                "normalization": "sum completion log probabilities / total completion tokens per trajectory",
                "inventory": sha(folder / "partitions.json"),
                "sft": sha(actions),
                "redi": sha(pairs),
                "records": records,
            },
        )
        folder.rename(target)
    print(dict(counts))
