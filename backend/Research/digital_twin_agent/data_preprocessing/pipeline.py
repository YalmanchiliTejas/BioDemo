"""Prepare one immutable, offline split before giving the agent its development view."""
from __future__ import annotations

import json
from math import isfinite
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from sievance_calibration.data import digest
from sievance_calibration.physics import DEFAULT_PHYSICS

from ..registry import equations_for
from .evidence import Spec, join
from .physics import screen, shelf_screen

CLEAN = "development/clean.json"
FINAL = "evaluator/final_test.json"
TRASH = "restricted/trash.json"
REVIEW = "restricted/engineer_review.json"


def _split(clean):
    # Round cumulative cutoffs to nearest whole run, preserving three nonempty sets.
    n = len(clean)
    if n < 3:
        return clean, [], []
    a = min(n - 2, (65*n + 50) // 100)
    b = min(n - 1, max(a + 1, (80*n + 50) // 100))
    return clean[:a], clean[a:b], clean[b:]


def _export(history, sources, asset, spec, runs, *, alias=None):
    observations, segments, docs = [], [], set()
    for index, run in enumerate(runs):
        key = f"{alias}-{index+1}" if alias else run.batch_id
        method = "verified_batch_window" if run.window else "historian_batch_id"
        segments.append(dict(batch_id=key, equipment_id=asset, method=method,
                             equipment_revision=spec.equipment_revision))
        if spec.run_kind:
            segments[-1]["run_kind"] = spec.run_kind
        for stamp in sorted(run.grid):
            for tag in sorted(spec.channels):
                row = run.grid[stamp][tag]
                docs.update(ref["document_id"] for ref in row["source"])
                observations.append(dict(row, batch_id=key))
    return {
        "schema": "sievance.simulation_dataset.v1", "ready": bool(runs),
        "site_id": history.get("site_id"), "evidence_scope": history.get("evidence_scope"),
        "synthetic": history["synthetic"], "counts": {"observations": len(observations)},
        "observations": observations, "segments": segments,
        "sources": [dict(document_id=d, sha256=sources[d]) for d in sorted(docs)],
    }


def _screen(train, plan):
    equation = equations_for(plan.family)[plan.equation]
    inputs, fixed = plan.inputs, plan.parameters
    if (not inputs or inputs.keys() & fixed.keys() or inputs.keys() | fixed.keys() != equation.inputs.keys()
            or len(set(inputs.values())) != len(inputs) or plan.target in inputs.values()):
        raise ValueError("Bind each input once and keep the target separate.")
    units = {k: v.unit for k, v in fixed.items()}
    constants = {k: v.value for k, v in fixed.items()}
    residuals = {}
    for run in train:
        errors = residuals[run.batch_id] = []
        for stamp in sorted(run.grid):
            sample = run.grid[stamp]
            if sample[plan.target]["unit"] != equation.output:
                raise ValueError("Target unit differs from equation output.")
            values = {arg: sample[tag]["value"] for arg, tag in inputs.items()}
            units.update({arg: sample[tag]["unit"] for arg, tag in inputs.items()})
            predicted = equation.measured(values | constants, units)["value"]
            errors.append(sample[plan.target]["value"] - predicted)
    return dict(screen(residuals, tolerance=plan.tolerance), equation=plan.equation,
                equation_sha256=digest(equation.describe()), unit=equation.output)


def _partition_faults(runs, requested, sealed):
    faults = sorted((r for r in runs if r.route == "fault"), key=lambda r: r.start)
    if not requested:
        return [], faults
    selected = set(requested)
    found = set()
    for run in runs:
        for disposition in run.records.get("qms", ()):
            key = disposition.get("fault_id")
            if isinstance(key, str) and key.strip() in selected:
                if key not in selected or run.route != "fault":
                    raise ValueError("Every batch of a development fault must be confirmed and reliable.")
                found.add(key)
    if selected != found:
        raise ValueError("Unknown development fault ID for this equipment.")
    challenge, final = [], []
    for run in faults:
        key = run.records["qms"][0]["fault_id"]
        if key in selected:
            if not sealed or run.end > sealed[0].start or max(run.grid) >= sealed[0].start:
                raise ValueError("Development faults must precede the sealed normal test window.")
            challenge.append(run)
        else:
            final.append(run)
    if not final:
        raise ValueError("Leave an independent confirmed fault for the sealed evaluator.")
    aliases = {f"challenge-{i+1}" for i in range(len(challenge))}
    aliases.update(f"sealed-{i+1}" for i in range(len(sealed)))
    if aliases.intersection(r.batch_id for r in runs):
        raise ValueError("Batch IDs conflict with fault challenge or sealed aliases.")
    return challenge, final


def _package(asset, spec, snapshot):
    runs, sources = join(asset, spec, snapshot)
    history = snapshot["historian"]

    def check(training):
        if spec.screen.equation == DEFAULT_PHYSICS:
            return shelf_screen(_export(history, sources, asset, spec, training), asset, spec)
        return _screen(training, spec.screen)

    clean = sorted((r for r in runs if r.route == "clean"), key=lambda r: r.start)
    train, selection, sealed = _split(clean)
    challenge, faults = _partition_faults(runs, spec.development_fault_ids, sealed)
    if not sealed:
        result = {"status": "halt", "reason": "insufficient_clean_runs"}
    elif spec.screen:
        result = check(train)
        if result["status"] == "quarantine":
            for run in train:
                if run.batch_id in result["outliers"]:
                    run.review.add("physics_outlier")
            train = [r for r in train if r.route == "clean"]
            followup = check(train)
            result["after_quarantine"] = followup
            if followup["status"] in {"halt", "quarantine"}:
                result.update(status="halt", reason="unstable_after_quarantine")
    else:
        result = {"status": "not_requested"}
    development = _export(history, sources, asset, spec, train + selection)
    test = _export(history, sources, asset, spec, sealed, alias="sealed")
    split = dict(train=[r.batch_id for r in train], selection=[r.batch_id for r in selection],
                 reserved=[s["batch_id"] for s in test["segments"]], suspected_faults=[])
    if spec.run_kind:
        split["run_kind"] = spec.run_kind
    if set(split["reserved"]) & set(split["train"] + split["selection"]):
        raise ValueError("Batch IDs conflict with sealed aliases.")
    development["ready"] = result["status"] != "halt"
    development.update(asset_id=asset, equipment_revision=spec.equipment_revision,
                       split=split, physics_screen=result)
    # Arbitrary maintenance notes can refer to other batches, including sealed faults.
    development["joins"] = {r.batch_id: digest(dict(r.records)) for r in train + selection}
    fault_export = _export(history, sources, asset, spec, faults)
    if not development["ready"]:
        test["ready"] = fault_export["ready"] = False
    final = dict(sealed_eval=test, fault_library=fault_export, ready=development["ready"],
                 assignment=split | dict(equipment_id=asset, equipment_revision=spec.equipment_revision),
                 sealed_evidence={key: run.evidence() for key, run in zip(split["reserved"], sealed)},
                 fault_evidence={r.batch_id: r.evidence() for r in faults})
    trash = dict(invalid=[r.evidence() for r in runs if r.route == "trash"],
                 prior_revision=[r.evidence() for r in runs if r.route == "prior_revision"])
    review = dict(queue=[r.evidence() for r in runs if r.route == "review"],
                  development_lineage={r.batch_id: dict(r.records) for r in train + selection},
                  overhauls=[e for e in snapshot.get("overhauls", []) if e["equipment_id"] == asset])
    if challenge:
        cases = _export(history, sources, asset, spec, challenge, alias="challenge")
        cases["ready"] = development["ready"]
        development["fault_challenge"] = cases
        review["challenge_lineage"] = {s["batch_id"]: r.evidence()
                                       for s, r in zip(cases["segments"], challenge, strict=True)}
    return {CLEAN: development, FINAL: final, TRASH: trash, REVIEW: review}


def _write(root, files):
    # Publish a complete directory in one rename. A concurrent winner is immutable.
    root.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=root.parent) as stage:
        temp = Path(stage) / "split"
        temp.mkdir(mode=0o700)
        for name, payload in files.items():
            path = temp / name
            path.parent.mkdir(mode=0o700, exist_ok=True)
            path.write_text(json.dumps(payload, allow_nan=False, sort_keys=True), encoding="utf-8")
            path.chmod(0o400)
        try:
            os.rename(temp, root)
        except OSError:
            if not root.is_dir():
                raise
            for name, payload in files.items():
                if digest(json.loads((root / name).read_text())) != digest(payload):
                    raise ValueError("Output already locked to different evidence or settings.") from None


def _serializable(value):
    """Preserve nonfinite instrument tokens in rejected evidence as tagged values."""
    if isinstance(value, float) and not isfinite(value):
        return {"invalid_number": str(value)}
    if isinstance(value, list):
        return [_serializable(item) for item in value]
    if isinstance(value, dict):
        return {k: _serializable(v) for k, v in value.items()}
    return value


def prepare_splits(asset_id: str, task_spec: dict, *, evidence: dict, output: Path) -> str:
    """Trusted process only. Return an ID, never paths or evaluator contents."""
    spec = Spec.model_validate(task_spec)
    evidence = _serializable(evidence)
    settings = spec.model_dump(mode="json")
    if not spec.development_fault_ids:
        del settings["development_fault_ids"]  # Preserve existing v1 manifest IDs.
    identity = dict(version=1, asset_id=asset_id, evidence_sha256=digest(evidence), spec_sha256=digest(settings))
    root = Path(output)
    if root.exists():
        locked = json.loads((root/CLEAN).read_text())
        receipt = locked["receipt"]
        if any(receipt.get(k) != v for k, v in identity.items()):
            raise ValueError("Output already locked to different evidence or settings.")
        for name in (CLEAN, FINAL, TRASH, REVIEW):
            _read(root/name, name, locked["manifest_id"])
        return locked["manifest_id"]
    files = _package(asset_id, spec, evidence)
    files[CLEAN]["split_lock"] = digest(identity)
    files[CLEAN]["sealed_sha256"] = digest(files[FINAL]["sealed_eval"])
    files[FINAL]["development_sha256"] = digest(files[CLEAN])
    receipt = identity | {"files": {name: digest(payload) for name, payload in files.items()}}
    manifest_id = digest(receipt)
    for payload in files.values():
        payload.update(manifest_id=manifest_id, receipt=receipt)
    _write(root, files)
    return manifest_id


def _read(path, name, manifest_id):
    data = json.loads(Path(path).read_text())
    receipt = data.pop("receipt")
    if (data.pop("manifest_id") != manifest_id or digest(receipt) != manifest_id
            or digest(data) != receipt["files"][name]):
        raise ValueError("Dataset does not match the locked manifest.")
    return data


def run_physics_screen(manifest_id, eq_id, *, clean_file):
    """Return the TRAIN-only result computed at preparation, including the one allowed recheck."""
    report = _read(clean_file, CLEAN, manifest_id)["physics_screen"]
    if not eq_id or report.get("equation") != eq_id:
        raise ValueError("Only the predeclared screening equation is available.")
    return report


def development(manifest_id, *, clean_file):
    """Read on the development side with only clean.json mounted."""
    data = _read(clean_file, CLEAN, manifest_id)
    if not data["ready"]:
        raise ValueError(f"Split halted: {data['physics_screen']['reason']}")
    return data, data["split"] | dict(equipment_id=data["asset_id"], equipment_revision=data["equipment_revision"])


def evaluator(manifest_id, *, final_file):
    """Independent evaluator only. Keep faults separate from normal replay."""
    data = _read(final_file, FINAL, manifest_id)
    if not data["ready"]:
        raise ValueError("Split halted before evaluation.")
    return data["sealed_eval"], data["fault_library"]
