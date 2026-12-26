"""Generate a synthetic empty chamber, an example proposal and a sealed offline split."""

import argparse
from datetime import UTC, datetime, timedelta
import json
from math import tanh
from pathlib import Path

from scipy.linalg import expm
from sievance_calibration.data import digest

from .data_preprocessing import prepare_splits
from .machine import Equipment, MachinePlan


def _ratings():
    return {name: dict(value=value, unit=unit, source="ratings") for name, value, unit in (
        ("shelf_c", 500, "J/K"), ("wall_c", 750, "J/K"), ("contact", 4, "W/K"),
        ("passive", 2, "W/K"), ("forced", 4, "W/K"),
    )}


def _goal():
    equipment = Equipment(
        ratings=_ratings(), serial_limits={"contact": 1},
        process="Thermal response of an empty heated shelf and chamber wall with two fan modes.",
        documents={
            "drawing": "Heater acts on shelf. Shelf exchanges heat with wall. Only the wall exchanges "
                       "heat with the room. Each probe reads its own lumped temperature at startup.",
            "ratings": "Shelf and wall capacities are 500 and 750 J/K. Wall to room conductance is "
                       "2 W/K with fan off and 4 W/K with fan on. Shelf to wall conductance is nominally "
                       "4 W/K and may vary by up to 1 W/K with heater power.",
        },
        channels={
            "heater": dict(unit="W", description="Commanded heater power", role="control", bounds=[0, 100]),
            "ambient": dict(unit="K", description="Room temperature", role="disturbance"),
            "fan": dict(unit="1", description="Fan mode code", role="mode"),
            "shelf_probe": dict(unit="K", description="Shelf temperature", role="output", tolerance=0.02),
            "wall_probe": dict(unit="K", description="Wall temperature", role="output", tolerance=0.02),
        },
        modes=["off", "on"], mode_channel="fan", mode_codes={"off": 0, "on": 1}, max_gap_seconds=10,
    )
    return dict(equipment_id="SYN-CHAMBER", equipment_revision="r1", use="machine_twin",
                decision="Assess simultaneous shelf and wall temperature replay", family="freeze_dryer",
                horizon="whole_batch", run_kind="empty_chamber", equipment=equipment.model_dump(
                    mode="json", exclude_none=True))


def structure_key():
    """Independent annotations for the two coupled subsystems of the synthetic chamber."""
    return dict(equipment_id="SYN-CHAMBER", equipment_revision="r1",
                tolerances={"shelf_probe": .02, "wall_probe": .02},
                submodels={
                    "shelf": dict(controls=["heater"], disturbances=[], outputs=["shelf_probe"],
                                  states=[dict(unit="K", measured_by=["shelf_probe"])]),
                    "wall": dict(controls=[], disturbances=["ambient"], outputs=["wall_probe"],
                                 states=[dict(unit="K", measured_by=["wall_probe"])]),
                })


def _plan():
    def node(task, equation, inputs, rationale, source="drawing", **options):
        return dict(task=task, equation=equation, inputs=inputs, rationale=rationale,
                    source=source, certainty="law", **options)

    nodes = {
        "transfer": dict(
            task="shelf_balance", equation="conductance", inputs=dict(UA="contact", Th="shelf_t", Tc="wall_t"),
            certainty="empirical", source="ratings", rationale="Use a nominal lumped thermal contact.",
            gap="Contact conductance may depend on heater power.",
        ),
        "external": node(
            "wall_balance", "conductance", dict(UA="passive", Th="ambient", Tc="wall_t"),
            "The fan changes wall heat loss.", source="ratings",
            modes={"on": dict(equation="conductance", inputs=dict(UA="forced", Th="ambient", Tc="wall_t"))},
        ),
        "net_shelf": node("shelf_balance", "subtract", dict(left="heater", right="transfer"),
                          "Power transferred to the wall leaves the shelf."),
        "net_wall": node("wall_balance", "add", dict(left="transfer", right="external"),
                         "The wall receives that same power plus room exchange."),
        "shelf_rate": node("shelf_balance", "thermal_storage", dict(Qnet="net_shelf", C="shelf_c"),
                           "Heat accumulates in the shelf."),
        "wall_rate": node("wall_balance", "thermal_storage", dict(Qnet="net_wall", C="wall_c"),
                          "Heat accumulates in the wall."),
    }
    plan = MachinePlan(
        machine=dict(
            boundary="Shelf and wall, with room temperature supplied externally", source="drawing",
            subsystems={"shelf": "Heated shelf", "wall": "Chamber wall"},
            connections=[["shelf", "wall"], ["wall", "shelf"]],
            controls=["heater"], disturbances=["ambient"], parameters=_ratings(),
            states={f"{part}_t": dict(unit="K", initial=f"{part}_probe", bounds=[250, 375], source="drawing")
                    for part in ("shelf", "wall")},
            outputs={"shelf_probe": "shelf_t", "wall_probe": "wall_t"},
        ),
        tasks={
            "shelf_balance": dict(subsystem="shelf", purpose="Predict shelf temperature",
                                  outputs=["shelf_probe"], states=["shelf_t"], depends_on=["wall_balance"]),
            "wall_balance": dict(subsystem="wall", purpose="Predict wall temperature",
                                 outputs=["wall_probe"], states=["wall_t"], depends_on=["shelf_balance"]),
        },
        graph=dict(nodes=nodes, rates={"shelf_t": "shelf_rate", "wall_t": "wall_rate"}),
        hybrids={"transfer": dict(architecture="serial", target="UA", features=["heater"], learner="linear",
                                  unit="W/K", limit=1, rationale="Adjust the shared contact within its rating.")},
    )
    return plan.model_dump(mode="json", exclude_none=True, exclude_unset=True)


def _samples(run):
    """Integrate the affine balance exactly between ticks, independently of the candidate solver."""
    shelf, wall = 298 + run, 287 + run / 2
    for tick in range(14):
        heater = 15 + (tick * 23 + run * 17) % 80
        ambient = 291 + (run + tick // 3) % 5
        fan = (tick // 4 + run) % 2
        yield dict(heater=heater, ambient=ambient, fan=fan,
                   shelf_probe=round(float(shelf), 8), wall_probe=round(float(wall), 8))
        k = 4 + tanh((heater - 50) / 35)
        h = 4 if fan else 2
        transition = expm([
            [-10*k/500, 10*k/500, 10*heater/500],
            [10*k/750, -10*(k+h)/750, 10*h*ambient/750],
            [0, 0, 0],
        ])
        shelf, wall, _ = transition @ [shelf, wall, 1]


def _snapshot(goal, runs=8):
    rows, quality, maintenance = [], [], []
    for run in range(runs):
        ids = dict(equipment_id=goal["equipment_id"], batch_id=f"trial-{run}")
        quality.append(dict(ids, source=f"release-{run}", status="released"))
        maintenance.append(dict(ids, source=f"check-{run}", calibration="pass",
                                equipment_revision=goal["equipment_revision"]))
        start = datetime(2025, 1, 1, tzinfo=UTC) + timedelta(days=run)
        for tick, sample in enumerate(_samples(run)):
            stamp = (start + timedelta(seconds=10*tick)).isoformat()
            for tag, value in sample.items():
                rows.append(dict(ids, timestamp=stamp, quality="good", channel=tag, value=value,
                                 unit=goal["equipment"]["channels"][tag]["unit"],
                                 source=[dict(document_id="history", line=14*run+tick+1, column=tag)]))
    history = dict(schema="sievance.historian_snapshot.v1", synthetic=True, site_id="example",
                   evidence_scope="offline", counts={"observations": len(rows)}, observations=rows,
                   sources=[dict(document_id="history", sha256=digest(rows))])
    return dict(historian=history, qms=quality, cmms=maintenance)


def example(output: Path, *, runs=8) -> tuple[dict, dict, str]:
    """Create reusable goal and plan files beside the split and return the trusted manifest ID."""
    goal, plan = _goal(), _plan()
    equipment = goal["equipment"]
    spec = dict(equipment_revision=goal["equipment_revision"], run_kind=goal["run_kind"],
                max_gap_seconds=equipment["max_gap_seconds"],
                channels={tag: {"unit": c["unit"]} for tag, c in equipment["channels"].items()})
    manifest = prepare_splits(goal["equipment_id"], spec, evidence=_snapshot(goal, runs), output=output/"split")
    for name, payload in (("goal.json", goal), ("plan.json", plan)):
        path = output/name
        if path.exists() and json.loads(path.read_text()) == payload:
            continue
        with path.open("x") as stream:
            json.dump(payload, stream, indent=2)
            stream.write("\n")
    return goal, plan, manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    print(example(parser.parse_args().directory)[2])
