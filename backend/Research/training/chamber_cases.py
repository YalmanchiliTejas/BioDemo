"""Seeded, synthetic thermal cases for an empty chamber. No biological material."""

from datetime import UTC, datetime, timedelta
from math import tanh
from pathlib import Path
from random import Random

from scipy.linalg import expm
from sievance_calibration.data import digest

from ..digital_twin_agent.data_preprocessing import prepare_splits
from ..digital_twin_agent.data_preprocessing.pipeline import CLEAN
from ..digital_twin_agent.machine import Equipment
from ..digital_twin_agent.machine_example import _goal, _plan, structure_key
from ..digital_twin_agent.structure import unlabeled


def _history(goal, rng, slope, midpoint, curvature, limit):
    """Exact piecewise-constant affine propagation independent of the fitted ODE solver."""
    equipment = goal["equipment"]
    p = {name: spec["value"] for name, spec in equipment["ratings"].items()}
    c, w = p["shelf_c"], p["wall_c"]
    rows, releases, checks = [], [], []
    # 22 runs yield 14 training, 3 public validation, 1 private practice and 4 sealed.
    for run in range(22):
        ids = dict(equipment_id=goal["equipment_id"], batch_id=f"trial-{run}")
        releases.append(dict(ids, source=f"release-{run}", status="released"))
        checks.append(dict(ids, source=f"check-{run}", calibration="pass",
                           equipment_revision=goal["equipment_revision"]))
        start = datetime(2025, 1, 1, tzinfo=UTC) + timedelta(days=run)
        room = rng.randint(289, 298)
        shelf, wall = room + rng.randint(12, 23), room - rng.randint(1, 6)
        levels = [rng.randint(5 + 15*i, 19 + 15*i) for i in range(6)]
        rng.shuffle(levels)
        for tick, power in enumerate(levels):
            fan = (run + tick // 2) % 2
            ambient = room + rng.randint(-2, 2)
            readings = dict(heater=power, ambient=ambient, fan=fan,
                            shelf_probe=round(float(shelf), 8), wall_probe=round(float(wall), 8))
            stamp = (start + timedelta(seconds=10*tick)).isoformat()
            for tag, value in readings.items():
                rows.append(dict(ids, timestamp=stamp, quality="good", channel=tag, value=value,
                                 unit=equipment["channels"][tag]["unit"],
                                 source=[dict(document_id="history", line=6*run+tick+1, column=tag)]))
            z = (power - midpoint) / 35
            k = p["contact"] + limit * tanh(slope*z + curvature*z*z)
            h = p["forced" if fan else "passive"]
            transition = expm([[-10*k/c, 10*k/c, 10*power/c],
                               [10*k/w, -10*(k+h)/w, 10*h*ambient/w], [0, 0, 0]])
            shelf, wall, _ = transition @ [shelf, wall, 1]
    history = dict(schema="sievance.historian_snapshot.v1", synthetic=True, site_id="example",
                   evidence_scope="offline", counts={"observations": len(rows)}, observations=rows,
                   sources=[dict(document_id="history", sha256=digest(rows))])
    return dict(historian=history, qms=releases, cmms=checks)


def make_case(path: Path, seed: int, *, equipment_id=None):
    """Return a private rubric, a scripted design and prepared data paths for one revision."""
    rng = Random(seed)
    goal, plan, key = _goal(), _plan(), structure_key()
    if equipment_id:
        goal["equipment_id"] = key["equipment_id"] = equipment_id
    goal["equipment_revision"] = key["equipment_revision"] = f"synthetic-{seed}"
    equipment = goal["equipment"]
    c, w = rng.randrange(420, 621, 10), rng.randrange(650, 881, 10)
    passive, forced = rng.choice((1.5, 2, 2.5)), rng.choice((3.5, 4, 4.5))
    contact, limit = rng.choice((3.5, 4, 4.5, 5)), rng.choice((0.8, 1, 1.2))
    slope = rng.choice((-1, 1)) * rng.uniform(.7, 1.1)
    midpoint = rng.randint(38, 58)
    curvature = rng.choice((-.35, .35)) if seed % 2 else 0
    for name, value in dict(shelf_c=c, wall_c=w, passive=passive, forced=forced, contact=contact).items():
        equipment["ratings"][name]["value"] = value
        plan["machine"]["parameters"][name]["value"] = value
    equipment["documents"]["ratings"] = (
        f"Shelf and wall capacities are {c} and {w} J/K. Wall to room conductance is "
        f"{passive} W/K with fan off and {forced} W/K with fan on. Shelf to wall conductance is "
        f"nominally {contact} W/K and may vary by up to {limit} W/K with heater power.")
    plan["hybrids"]["transfer"].update(limit=limit, learner="quadratic" if curvature else "linear")
    spec = dict(equipment_revision=goal["equipment_revision"], run_kind=goal["run_kind"],
                max_gap_seconds=equipment["max_gap_seconds"],
                channels={tag: {"unit": ch["unit"]} for tag, ch in equipment["channels"].items()})
    evidence = _history(goal, rng, slope, midpoint, curvature, limit)
    manifest = prepare_splits(goal["equipment_id"], spec, evidence=evidence, output=path/"split")
    goal["equipment"] = unlabeled(Equipment.model_validate(equipment)).model_dump(mode="json", exclude_none=True)
    reference = dict(plan, hybrids={}, retained={"transfer": "Use nominal contact."})
    rule = dict(name="unpowered", rates={"shelf_probe": c, "wall_probe": w},
                lower=-150, upper=150, set_controls={"heater": 0})
    rubric = dict(goal=goal, structure=key, reference=reference, archetype="thermal_coupling", rules=[rule])
    return rubric, plan, dict(manifest_id=manifest, clean_file=path/"split"/CLEAN)
