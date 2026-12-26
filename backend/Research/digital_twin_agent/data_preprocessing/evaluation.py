"""Independent offline evaluation. Keep this entry point on the evaluator side."""
from collections import defaultdict

from sievance_calibration.data import digest

from ..harness import EquationCandidate, MachineCandidate, audit
from .pipeline import FINAL, _read


def verified_final(bundle, manifest_id, *, final_file):
    """Check the frozen development evidence and assignment before opening either test set."""
    final = _read(final_file, FINAL, manifest_id)
    candidate = bundle.intact().candidate
    if isinstance(candidate, MachineCandidate):
        evidence = candidate.evidence
    elif isinstance(candidate, EquationCandidate):
        evidence = candidate.training.evidence + candidate.selection.evidence
    else:
        model = candidate.artifact.model
        evidence = model.training + model.selection
    if (not final["ready"] or candidate.planner.get("manifest_id", manifest_id) != manifest_id
            or any(not batch.origin or batch.origin.dataset_sha256 != final["development_sha256"]
                   for batch in evidence)):
        raise ValueError("Require a candidate bound to a ready split.")
    task = candidate.task
    fields = {name: getattr(task, name) for name in final["assignment"]}
    if digest(fields) != digest(final["assignment"]):
        raise ValueError("Candidate changed the locked assignment.")
    return final


def evaluate_candidate(bundle, manifest_id, *, final_file, detect, detector_id):
    """Run a trusted, frozen detector on each run without supplying adjudications."""
    final = verified_final(bundle, manifest_id, final_file=final_file)
    if not isinstance(detector_id, str) or not detector_id.strip():
        raise ValueError("Identify the frozen detector version.")
    replay = audit(bundle, final["sealed_eval"])
    outcomes = {"normal": {}, "fault": {}}
    cases = []
    for label, export in (("normal", final["sealed_eval"]), ("fault", final["fault_library"])):
        runs = defaultdict(list)
        for row in export["observations"]:
            runs[row["batch_id"]].append({k: row[k] for k in ("timestamp", "channel", "value", "unit")})
        for batch_id, readings in runs.items():
            cases.append((digest(readings), label, batch_id, readings))
    for _, label, batch_id, readings in sorted(cases):
        alert = detect(bundle, readings)
        if type(alert) is not bool:
            raise ValueError("Detector must return one boolean per whole run.")
        outcomes[label][batch_id] = alert
    bundle.intact()
    normal, faults = outcomes["normal"], outcomes["fault"]
    hits = sum(faults.values())
    return dict(manifest_id=manifest_id, detector_id=detector_id, replay=replay, alerts=outcomes,
                known_faults=len(faults), detected=hits, missed=len(faults)-hits,
                sensitivity=hits/len(faults) if faults else None,
                false_alarms=sum(normal.values()), normal_runs=len(normal),
                false_alarm_rate=sum(normal.values())/len(normal))
