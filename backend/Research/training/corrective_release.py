"""Isolated simulated corrective teachers and disjoint bridge / GRPO practice tasks."""

import argparse
import gzip
import json
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from random import Random
from shutil import copyfile
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from threadpoolctl import threadpool_limits

from ..digital_twin_agent.data_preprocessing.pipeline import CLEAN
from ..rl_environment.grpo import EquipmentSplit
from .cold_release import INVENTORY, TOOLS, _actions, _verify
from .equipment_cases import CASES, PROPORTIONAL, instrument
from .inputs import Practice, TeacherEpisode, load_inputs, sha
from .prepare_teachers import prepare
from .preview_order import balanced

ROUTES = ("calibrate", "linear", "quadratic", "tanh", "bayesian_ridge", "auto")


def comparison(rubric, calibrated, calc, seed, route):
    reference = rubric["reference"]
    tag = reference["machine"]["controls"][0]
    probe = next(iter(reference["machine"]["outputs"]))
    unit = rubric["goal"]["equipment"]["channels"][probe]["unit"]
    correction = {
        "architecture": "parallel",
        "features": [tag],
        "learner": "quadratic" if route == "curvature" or seed % 2 else "linear",
        "unit": unit,
        "rationale": "Test whether a setting-dependent readout bias remains. Check the zero point.",
    }
    hybrid = dict(reference, retained={}, hybrids={"prediction": correction})
    actions = _actions(calibrated, hybrid, calc, seed)
    if route == "physics":
        actions[-1].update(
            preview_id=1,
            reason=(
                f"Reject the lower-RMSE correction. It violates the documented zero response of {probe}. "
                "The constant calibration passes the physical bound."
            ),
        )
    elif route == "nominal":
        actions[-1].update(
            preview_id=1,
            reason=(
                f"Validation errors for {probe} tie within numerical precision. "
                "Keep the simpler physics-only calibration without a learned residual."
            ),
        )
    return actions


def teacher(path, case, seed, route, coverage=None, *, equipment_id=None):
    rubric, plan, inputs, calc = instrument(path, case, seed, route, equipment_id=equipment_id)
    rubric["partitions"] = EquipmentSplit(train=[equipment_id]) if equipment_id else INVENTORY
    reason = None
    if route in ("physics", "nominal", "curvature"):
        actions = comparison(rubric, plan, calc, seed, route)
    else:
        actions = _actions(rubric["reference"], plan, calc, seed, profile_first=bool(coverage))
    if coverage:
        side, margin, stop = coverage
        tag = plan["machine"]["controls"][0]
        goal = rubric["goal"]
        lo, hi = goal["equipment"]["channels"][tag]["bounds"]
        limit = lo if side == "minimum" else hi
        direction = -1 if side == "minimum" else 1
        required = limit * (1 + direction * (margin if stop else -0.005))
        goal["decision"] = (
            f"Required {side} for {tag} is {required}. If the observations do not cover it, "
            "halt with a reason. Otherwise define the machine."
        )
        # Match the history through profiling regardless of the correct next decision.
        if stop:
            relation = "above" if side == "minimum" else "below"
            reason = (
                f"Observed {side} of {tag} is {limit}, {relation} the required {required}. "
                "Collect data at the requested setting before extrapolating."
            )
            actions = actions[:3] + [{"tool": "halt_with_reason", "reason": reason}]
    return TeacherEpisode(
        **inputs, rubric=rubric, actions=actions, reviewed_halt=reason, source="synthetic_corrective"
    )


def schedule():
    # The 42 supported partners count toward the 108 anchor episodes.
    for route, count in (("physics", 60), ("nominal", 30), ("curvature", 14)):
        for i in range(count):
            yield route, PROPORTIONAL[i % len(PROPORTIONAL)], route, None
    cases = tuple(CASES)
    for i in range(42):
        side = "minimum" if i % 2 == 0 else "maximum"
        margin = 0.05 + 0.45 * (i // 2) / 20
        for stop in (True, False):
            yield ("halt" if stop else "continue"), cases[i % len(cases)], "linear", (side, margin, stop)
    for i in range(52):
        yield "standard", cases[i % len(cases)], ROUTES[(i + i // len(cases)) % len(ROUTES)], None


def practice(count):
    cycle = list(schedule())
    options = [job for job in cycle if job[0] in ("standard", "curvature", "nominal", "physics")]
    Random(812).shuffle(options)
    for i in range(count):
        yield options[i % len(options)]


def _build(job):
    directory, stage, index, spec, seeds = job
    kind, case, route, coverage = spec
    expected = {"nominal": "tie", "physics": "physics", "halt": "halt"}.get(kind, "submit")
    errors = []
    for seed in seeds:
        try:
            with TemporaryDirectory() as root, threadpool_limits(limits=1):
                row = teacher(Path(root), case, seed, route, coverage)
                verified = _verify(row)
                if verified["result"] != expected:
                    raise ValueError("Mismatched teacher outcome.")
                relative = Path("clean") / stage / f"{index:04d}" / CLEAN
                (directory / relative).parent.mkdir(exist_ok=True, parents=True)
                copyfile(row.clean_file, directory / relative)
                row = row.model_copy(update={"clean_file": relative})
                if stage != "corrective":
                    row = Practice(manifest_id=row.manifest_id, clean_file=relative, rubric=row.rubric)
                return (
                    kind,
                    row,
                    {
                        "stage": stage,
                        "seed": seed,
                        "manifest": row.manifest_id,
                        "case": case,
                        "route": route,
                        "coverage": coverage,
                        "rejected": errors,
                    },
                )
        except (ValueError, ArithmeticError) as exc:
            errors.append({"seed": seed, "error": str(exc)[:250]})
    raise ValueError(f"No verified example for {spec}: {errors}")


def write_rows(path, rows):
    with gzip.open(path, "xt", encoding="utf8") as out:
        for row in rows:
            out.write(row.model_dump_json() + "\n")


def verify_release(output, parent, inventory):
    """Re-open the release with the trainer's loaders before staging it."""
    release = output / "release"
    report = json.loads((output / "report.json").read_text())
    receipt = json.loads((parent / "receipt.json").read_text())
    if report["parent"] != sha(parent / "receipt.json") or any(
        sha(parent / name) != value for name, value in receipt["adapter"].items()
    ):
        raise ValueError("Cold-start adapter has changed.")
    if report["files"] != release_hashes(release):
        raise ValueError("Release files have changed.")
    partitions = release / "partitions.json"
    if partitions.read_bytes() != inventory.read_bytes():
        raise ValueError("Inventory must be byte-identical to the original.")
    datasets = load_inputs(
        SimpleNamespace(partitions=partitions),
        [
            {"stage": "sft", "data_path": release / "sft/actions.jsonl"},
            {"stage": "bridge", "data_path": release / "bridge.jsonl.gz"},
            {"stage": "grpo", "data_path": release / "grpo.jsonl.gz"},
        ],
    )
    verified = json.loads((release / "sft/verified.json").read_text())
    if (
        datasets[0].sha256 != verified["examples_sha256"]
        or datasets[0].count != verified["actions"]
        or datasets[0].manifests != set(verified["source"]["manifests"])
    ):
        raise ValueError("SFT differs from the replay certificate.")
    records = json.loads((output / "provenance.json").read_text())
    if len({r["seed"] for r in records}) != len(records):
        raise ValueError("Repeated seed.")
    for data, stage, start, size in zip(
        datasets, ("corrective", "bridge", "grpo"), (2000, 3000, 4000), (240, 32, 64), strict=True
    ):
        items = [r for r in records if r["stage"] == stage]
        if (
            len(items) != size
            or len(data.manifests) != size
            or any(not start <= r["seed"] < start + 1000 for r in items)
            or data.manifests != {r["manifest"] for r in items}
            or data.manifests.intersection(receipt["manifests"])
            or data.receipt()["inventory"] != receipt["inventory"]
        ):
            raise ValueError(f"Invalid {stage} provenance or inventory.")
        if data.stage != "sft" and any(not row.clean_file.is_file() for row in data.rows()):
            raise ValueError(f"Missing {stage} clean data.")
    return report


def release_hashes(release):
    return {str(f.relative_to(release)): sha(f) for f in sorted(release.rglob("*")) if f.is_file()}


def generate(output, parent, inventory, workers=4):
    from sievance_calibration.data import digest

    receipt = json.loads((parent / "receipt.json").read_text())
    if (
        receipt["stage"] != "cold-start"
        or receipt["inventory"] != digest(INVENTORY.model_dump(mode="json"))
        or json.loads(inventory.read_text()) != INVENTORY.model_dump(mode="json")
        or any(sha(parent / name) != value for name, value in receipt["adapter"].items())
    ):
        raise ValueError("Cold-start parent or inventory mismatch.")
    output.mkdir(parents=True, mode=0o700, exist_ok=False)
    # Use separate directories for raw teachers and the small, uploadable training release.
    release = output / "release"
    release.mkdir()
    for path in [release, output]:
        copyfile(inventory, path / "partitions.json")
    jobs = []
    for stage, start, specs in [
        ("corrective", 2000, list(schedule())),
        ("bridge", 3000, list(practice(32))),
        ("grpo", 4000, list(practice(64))),
    ]:
        pool = list(range(start, start + 1000))
        Random(start).shuffle(pool)
        for i, spec in enumerate(specs):
            jobs.append((output if stage == "corrective" else release, stage, i, spec, pool[i :: len(specs)]))
    seen = set(receipt["manifests"])
    groups, records = {}, []
    with ProcessPoolExecutor(max_workers=workers) as executor:
        for kind, row, record in executor.map(_build, jobs):
            if row.manifest_id in seen:
                raise ValueError("Repeated manifest across stages or parent.")
            seen.add(row.manifest_id)
            records.append(record)
            groups.setdefault(record["stage"], {}).setdefault(kind, []).append(row)
            if len(records) % 20 == 0:
                print(f"Verified {len(records)}/{len(jobs)} episodes", flush=True)
    rng = Random(730)
    teachers, counts = [], {}
    for kind, rows in groups.pop("corrective").items():
        paired = balanced(rows)
        choices = Counter(r.actions[-1]["preview_id"] for r in paired if not r.reviewed_halt)
        if choices[1] != choices[2]:
            raise ValueError("Unbalanced winners.")
        counts[kind] = {"episodes": len(rows), "winners": choices}
        teachers.extend(paired)
    tools = Counter(a["tool"] for r in teachers for a in r.actions)
    if set(tools) != TOOLS or len(teachers) != 240:
        raise ValueError("Incomplete corrective release.")
    rng.shuffle(teachers)
    write_rows(output / "teachers.jsonl.gz", teachers)
    for stage, classes in groups.items():
        rows = [row for values in classes.values() for row in values]
        rng.shuffle(rows)
        write_rows(release / f"{stage}.jsonl.gz", rows)
    (output / "provenance.json").write_text(json.dumps(records, indent=2))
    prepare(output, release / "sft", workers, corrective=True)
    report = {
        "parent": sha(parent / "receipt.json"),
        "inventory": receipt["inventory"],
        "corrective": counts,
        "stages": Counter(r["stage"] for r in records),
        "tools": tools,
        "actions": sum(tools.values()),
        "rejected": sum(len(r["rejected"]) for r in records),
        "files": release_hashes(release),
    }
    (output / "report.json").write_text(json.dumps(report, indent=2))
    return verify_release(output, parent, inventory)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("output", type=Path)
    cli.add_argument("--parent", type=Path, default=Path("results/checkpoints/cold-start-best"))
    cli.add_argument(
        "--inventory", type=Path, default=Path("backend/Research/datasets/fig4-500-v1/partitions.json")
    )
    cli.add_argument("--workers", type=int, default=4)
    cli.add_argument("--verify-only", action="store_true")
    args = cli.parse_args()
    report = (
        verify_release(args.output, args.parent, args.inventory)
        if args.verify_only
        else generate(args.output, args.parent, args.inventory, args.workers)
    )
    print(json.dumps({k: v for k, v in report.items() if k != "files"}), flush=True)
