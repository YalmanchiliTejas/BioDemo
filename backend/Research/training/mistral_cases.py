"""Build private, solvable tasks. Never export the scripted feasibility checks as teacher data."""

import json
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from random import Random
from shutil import copyfile
from tempfile import TemporaryDirectory

from threadpoolctl import threadpool_limits

from ..digital_twin_agent.data_preprocessing.pipeline import CLEAN
from .chamber_cases import make_case
from .cold_release import INVENTORY, _actions, _verify
from .corrective_release import ROUTES, teacher
from .equipment_cases import CASES, PROPORTIONAL
from .inputs import Practice, TeacherEpisode, sha

ROOT = Path("backend/Research/datasets")
DEFAULT = ROOT / "mistral-5-flash-v1"
INVENTORY_FILE = ROOT / "fig4-500-v1/partitions.json"
COUNT = 750


def schedule():
    """Interleave challenges. A prefix makes a reasonably varied pilot."""
    cases = list(CASES)
    jobs = []
    for i in range(30):
        block = []
        for j in range(4):
            n = 4 * i + j
            side = ("minimum", "maximum")[n % 2]
            for stop in (True, False):
                block.append(
                    (
                        cases[n % len(cases)],
                        "linear",
                        (side, 0.05 + 0.45 * (n // 2 % 20) / 19, stop),
                    )
                )
        for route, count in (("physics", 5), ("nominal", 3), ("curvature", 2)):
            for j in range(count):
                block.append(
                    (PROPORTIONAL[(count * i + j) % len(PROPORTIONAL)], route, None)
                )
        for j in range(5):
            n = 5 * i + j
            block.append(
                (
                    cases[n % len(cases)],
                    ROUTES[(n + n // len(cases)) % len(ROUTES)],
                    None,
                )
            )
        block.extend([("chamber", "coupled", None)] * 2)
        Random(100 + i).shuffle(block)
        jobs.extend(block)
    return jobs


def fixture(path, case, seed, route, coverage):
    if case != "chamber":
        return teacher(path, case, seed, route, coverage)
    rubric, plan, inputs = make_case(path, seed)
    rubric["partitions"] = INVENTORY
    calc = {
        "tool": "calculate",
        "equation": "conductance",
        "values": {
            "Th": 302,
            "Tc": 292,
            "UA": plan["machine"]["parameters"]["contact"]["value"],
        },
        "units": {"Th": "K", "Tc": "K", "UA": "W/K"},
    }
    return TeacherEpisode(
        **inputs,
        rubric=rubric,
        source="private_check",
        actions=_actions(rubric["reference"], plan, calc, seed),
    )


def write(path, record):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(record, allow_nan=False, indent=2) + "\n")
    tmp.replace(path)


def build_one(job):
    dest, index, (case, route, coverage) = job
    folder = dest / "private" / f"{index:04d}"
    folder.mkdir(parents=True, exist_ok=True)
    record = folder / "task.json"
    if record.exists():
        data = json.loads(record.read_text())
        if (
            data["index"] != index
            or data["case"] != case
            or data["route"] != route
            or data["coverage"] != (list(coverage) if coverage else None)
            or data["clean_sha256"] != sha(folder / CLEAN)
        ):
            raise ValueError(f"Stale case {index}")
        return data["task"]["manifest_id"]
    errors = []
    for attempt in range(40):
        seed = 1000000 + COUNT * attempt + index
        try:
            with TemporaryDirectory() as temp, threadpool_limits(limits=1):
                row = fixture(Path(temp), case, seed, route, coverage)
                kind = _verify(row)["result"]
                expected = (
                    "halt"
                    if coverage and coverage[2]
                    else {"nominal": "tie"}.get(route, "submit")
                )
                if route == "physics":
                    expected = "physics"
                if kind != expected:
                    raise ValueError("Unexpected benchmark outcome")
                task = Practice(
                    manifest_id=row.manifest_id, clean_file=CLEAN, rubric=row.rubric
                )
                (folder / CLEAN).parent.mkdir(exist_ok=True)
                copyfile(row.clean_file, folder / CLEAN)
                write(
                    record,
                    {
                        "index": index,
                        "case": case,
                        "seed": seed,
                        "route": route,
                        "coverage": coverage,
                        "clean_sha256": sha(folder / CLEAN),
                        "task": task.model_dump(mode="json"),
                    },
                )
                return row.manifest_id
        except (ValueError, ArithmeticError) as exc:
            errors.append(str(exc)[:170])
    raise ValueError(f"Could not verify case {index}, {case}, {route}. {errors[-3:]}")


def prepare(dest, workers):
    dest.mkdir(mode=0o700, parents=True, exist_ok=True)
    if json.loads(INVENTORY_FILE.read_text()) != INVENTORY.model_dump(mode="json"):
        raise ValueError("Cold-start inventory changed")
    partition = dest / "partitions.json"
    if partition.exists() and sha(partition) != sha(INVENTORY_FILE):
        raise ValueError("Inventory mismatch")
    copyfile(INVENTORY_FILE, partition)
    jobs = schedule()
    records = []
    seen = set()
    with ProcessPoolExecutor(max_workers=workers) as pool:
        manifests = pool.map(build_one, ((dest, i, job) for i, job in enumerate(jobs)))
        for i, manifest in enumerate(manifests):
            if manifest in seen:
                raise ValueError("Duplicate manifest")
            seen.add(manifest)
            path = dest / "private" / f"{i:04d}" / "task.json"
            records.append({"index": i, "manifest": manifest, "sha256": sha(path)})
            if len(records) % 25 == 0:
                print(
                    f"Verified {len(records)}/{len(jobs)} simulated inputs", flush=True
                )
    write(
        dest / "cases.json",
        {
            "partitions": sha(partition),
            "cases": records,
            "routes": Counter(job[1] for job in jobs),
        },
    )


def load_case(dest, item):
    folder = dest / "private" / f"{item['index']:04d}"
    path = folder / "task.json"
    if sha(path) != item["sha256"]:
        raise ValueError("Private task changed")
    data = json.loads(path.read_text())
    task = Practice.model_validate(data["task"])
    if (
        task.rubric.partitions != INVENTORY
        or task.manifest_id != item["manifest"]
        or task.clean_file != Path(CLEAN)
        or data["clean_sha256"] != sha(folder / CLEAN)
    ):
        raise ValueError("Invalid training task or changed evidence")
    return task.model_copy(update={"clean_file": folder / CLEAN})


def inventory(dest):
    data = json.loads((dest / "cases.json").read_text())
    items = data["cases"]
    if (
        len(items) != COUNT
        or [i["index"] for i in items] != list(range(COUNT))
        or len({i["manifest"] for i in items}) != COUNT
        or sha(dest / "partitions.json") != data["partitions"]
        or sha(INVENTORY_FILE) != data["partitions"]
    ):
        raise ValueError("Expected a complete, disjoint case inventory")
    return items
