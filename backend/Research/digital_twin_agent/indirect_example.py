"""Generate a synthetic meter with separate development and sealed failure events."""
import argparse
from datetime import UTC, datetime, timedelta
import json
from math import sin
from pathlib import Path

from sievance_calibration.data import digest

from .data_preprocessing import prepare_splits
from .data_preprocessing.pipeline import CLEAN


def curve(x):
    return 2 * sin(x / 6)


def bench(path, discrepancy=curve, fault_offset=6, learner="auto", *, sealed_shift=0, include_idle=False):
    path = path/"split"
    channels = {"command": dict(description="Commanded power", unit="W", role="control"),
                "meter": dict(description="Measured power", unit="W", role="output", tolerance=.25)}
    goal = dict(equipment_id="bench", equipment_revision="v1", family="heat", use="machine_twin",
                equipment=dict(process="Synthetic power meter", documents={"sheet": "Nominal unity gain"},
                               modes=["run"], channels=channels))
    machine = dict(source="sheet", boundary="Power stage", subsystems={"driver": "Power driver"},
                   controls=["command"], outputs={"meter": "power"})
    tasks = {"drive": dict(purpose="Predict delivered power", outputs=["meter"], subsystem="driver")}
    graph = dict(nodes={"power": dict(equation="identity", inputs={"value": "command"},
                                       source="sheet", task="drive", certainty="empirical",
                                       rationale="Nominal delivery", gap="Uncertain load dependence.")})
    hybrid = dict(architecture="parallel", features=["command"], unit="W", learner=learner,
                  limit=3, rationale="Test a repeatable meter discrepancy after checking unit gain and timing.")
    plan = dict(machine=machine, tasks=tasks, graph=graph, hybrids={"power": hybrid})
    rows, qms, cmms = [], [], []
    for i in range(32):
        ids = dict(equipment_id="bench", batch_id=f"batch-{i}")
        day = datetime(2025, 1, 1, tzinfo=UTC) + timedelta(days=i)
        fault = {2: "development-event", 31: "sealed-event"}.get(i)
        qms.append(dict(ids, source="release", status="confirmed_fault" if fault else "released", fault_id=fault))
        cmms.append(dict(ids, source="calibration", equipment_revision="v1", calibration="pass"))
        for tick in range(20):
            x = 0. if include_idle and tick == 0 else 10 + tick * 4 + i*.002
            y = x + discrepancy(x) + (fault_offset if fault else 0.) + (sealed_shift if i >= 25 else 0.)
            for tag, value in (("command", x), ("meter", y)):
                rows.append(dict(ids, timestamp=(day+timedelta(seconds=tick)).isoformat(), channel=tag,
                                 quality="good", unit="W", value=value,
                                 source=[dict(document_id="h", line=20*i+tick+1, column=tag)]))
    history = dict(schema="sievance.historian_snapshot.v1", synthetic=True, observations=rows,
                   counts={"observations": len(rows)}, sources=[dict(document_id="h", sha256=digest(rows))])
    spec = dict(equipment_revision="v1", channels={k: dict(unit="W") for k in channels},
                development_fault_ids=["development-event"])
    manifest = prepare_splits("bench", spec, evidence=dict(historian=history, qms=qms, cmms=cmms), output=path)
    return goal, plan, dict(manifest_id=manifest, clean_file=path/CLEAN)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    goal, plan, inputs = bench(args.directory)
    for name, obj in (("goal", goal), ("plan", plan)):
        with (args.directory/f"{name}.json").open("x") as stream:
            json.dump(obj, stream, indent=2)
    print(inputs["manifest_id"])
