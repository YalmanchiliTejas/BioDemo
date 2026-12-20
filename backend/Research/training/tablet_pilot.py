"""Rehearse evidence stops on two real tablet press records from import_tablets.py."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from sievance_calibration.data import digest

from ..digital_twin_agent import react
from ..digital_twin_agent.harness import MachineGoal
from ..digital_twin_agent.machine_actions import MachineActions
from ..rl_environment.grpo import EquipmentSplit
from .inputs import Dataset, Demonstration


# This groups the entire collection in training without guessing the identity of a press.
COLLECTION = "figshare-16676320"
CASES = (("1", "26"), ("13", "188"))


def _audit(db, code, batch):
    manifest = json.loads(db.execute("SELECT manifest FROM provenance").fetchone()[0])
    source = next(item for item in manifest if item["name"] == "Process.zip")
    if source["doi"] != "10.6084/m9.figshare.16676320.v1":
        raise ValueError("Expected the v1 production process archive.")
    rows = db.execute("""
        SELECT member, CAST(line AS INTEGER), timestamp, main_comp, pre_comp
        FROM observations WHERE code=? AND batch=? ORDER BY member, CAST(line AS INTEGER)
    """, (code, batch)).fetchall()
    if not rows or len({r[0] for r in rows}) != 1 or len({r[1] for r in rows}) != len(rows):
        raise ValueError("Expected one traceable source member with unique lines.")
    summary = dict(doi=source["doi"], archive_md5=source["computed_md5"], member=rows[0][0],
                   code=code, batch=batch, first_line=rows[0][1], last_line=rows[-1][1],
                   samples=len(rows), distinct_times=len({r[2] for r in rows}),
                   selected_rows_sha256=digest(rows))
    summary["channels"] = {}
    for i, name in enumerate(("main_comp", "pre_comp"), 3):
        values = [float(row[i]) for row in rows if row[i] not in (None, "")]
        summary["channels"][name] = dict(min=min(values), max=max(values), samples=len(values))
    return summary


def _replay(audit):
    manifest = digest(audit)
    channels = {tag: dict(description=f"Raw {tag} column", unit="unverified") for tag in audit["channels"]}
    equipment = dict(process="Recorded tablet press operation", channels=channels, modes=["unresolved"],
                     documents={"record_audit": json.dumps(audit, allow_nan=False)})
    goal = MachineGoal(equipment_id=COLLECTION, equipment_revision="unknown", equipment=equipment,
                       family="compaction", use="machine_twin")
    # There is no verified revision, unit mapping or labeled split. Only inspect the public record.
    def inspect():
        status = dict(manifest_id=manifest, screen="unassigned", training_runs=0, selection_runs=0,
                      task="Assess support for compaction replay before admitting this record.")
        return status, MachineActions({}, goal, None)

    collisions = audit["samples"] - audit["distinct_times"]
    steps = [dict(tool="get_training_validation_test_data"), dict(tool="inspect_equipment")]
    if collisions:
        reason = (f"{audit['samples']} rows share {audit['distinct_times']} distinct timestamps. "
                  "Obtain the original acquisition times before fitting dynamics.")
    else:
        steps.append(dict(tool="catalog"))
        reason = ("Both compaction equations require pressure in Pa. The supplied columns have "
                  "unverified units. Obtain a calibrated pressure signal or verified conversion.")
    steps.append(dict(tool="halt_with_reason", reason=reason))
    turns = []

    def teacher(prompt):
        action = steps[len(turns)]
        turns.append(Demonstration(equipment_id=COLLECTION, manifest_id=manifest,
                                   prompt=prompt, completion=json.dumps(action, separators=(",", ":")),
                                   source="scripted_record_audit"))
        return action

    try:
        react.run("Requested replay: machine_twin", family=goal.family, machine=True,
                  load_split=inspect, planner={"source": "demonstration"}, demonstration=teacher)
    except react.EvidenceHalt as halt:
        observations = [item["observation"] for item in halt.trace]
        if halt.reason != reason or len(turns) != len(steps) or any("error" in o for o in observations):
            raise ValueError("Expected a complete evidence halt.") from halt
        if json.loads(observations[1]["documents"]["record_audit"]) != audit:
            raise ValueError("The inspected record changed.")
        if not collisions:
            equations = observations[2]["equations"]
            if len(equations) != 2 or any(eq["inputs"].get("P") != "Pa" for eq in equations.values()):
                raise ValueError("Recheck the pressure requirement against the current catalog.")
        return turns, dict(audit, manifest_id=manifest, reason=reason)
    raise ValueError("A record audit cannot submit a candidate.")


def export(database: Path, directory: Path):
    if database.stat().st_size >= 5_000_000_000:
        raise ValueError("Use the remote workspace for large datasets.")
    inventory = EquipmentSplit(train=[COLLECTION])
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        episodes = [_replay(_audit(db, *case)) for case in CASES]
    directory.mkdir(mode=0o700, parents=True, exist_ok=False)
    (directory/"partitions.json").write_text(inventory.model_dump_json(indent=2) + "\n")
    public = directory/"actions.jsonl"
    with public.open("x") as stream:
        for turns, _ in episodes:
            for item in turns:
                stream.write(item.model_dump_json() + "\n")
    report = dict(scope="Scripted ReAct evidence checks on unassigned real records. "
                        "No private rubric, fitted model, human approval or policy training. "
                        "Keep the whole collection in one partition.",
                  actions=Dataset(public, "sft", inventory).receipt(),
                  evidence_halts=len(episodes), results=[audit for _, audit in episodes])
    (directory/"report.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("directory", type=Path, help="New pilot directory")
    args = parser.parse_args()
    print(json.dumps(export(args.database, args.directory), indent=2))
