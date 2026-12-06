"""A frozen, small Bayesian evidence model with an explicit unknown category."""
from importlib.resources import files
import json
from math import log2
from statistics import mean, pstdev

from .contracts import CausalPosteriors, RecommendedTest
from .ingestion import BatchIntake
from ..ids import content_hash

# The release pins the canonical JSON digest. Editing the artifact requires a new pin.
MODEL_HASH = "104b45952c102eb61a6797047876a81b6eda4f750a175b63e1bcdadd8a8591b1"
MODEL = json.loads(files(__package__).joinpath("frozen_assay_model.json").read_bytes())
if content_hash(MODEL) != MODEL_HASH:
    raise RuntimeError("diagnostic model artifact failed its SHA-256 check")


def entropy(probabilities: list[float]) -> float:
    return -sum(p * log2(p) for p in probabilities if p > 0)


def expected_information(probabilities: list[float], positive: list[float]) -> float:
    total = sum(p * hit for p, hit in zip(probabilities, positive))
    return entropy([total, 1 - total]) - sum(p * entropy([hit, 1 - hit]) for p, hit in zip(probabilities, positive))


TESTS = {
    "alternate_assay": ("Review an independent retain-sample re-assay",
                        "Compare an approved alternate instrument result with the original assay under the site procedure."),
    "certificate_recheck": ("Review retained material against the certificate",
                            "Compare an approved check of the unusual certificate measurement with the original certificate."),
    "independent_record_check": ("Reconcile the original sample and batch records",
                                 "Check the original sample identity and associated records for an unexplained discrepancy."),
}


def infer(intake: BatchIntake, references: dict[str, str], hardware_refs: list[str],
          out_of_spec: bool) -> tuple[CausalPosteriors | None, list[RecommendedTest], bool]:
    if not out_of_spec:
        return None, [], False
    target = intake.assay
    # Group identifiers define comparability, while effect evidence comes from reference measurements.
    controls = [c for c in intake.controls if (c.instrument_id == target.instrument_id or
                c.analyst_id == target.analyst_id or c.reagent_lot == target.reagent_lot)]
    usable_controls = [c for c in controls if c.calibration_status == "calibrated"]
    lab_positive = target.calibration_status == "out_of_calibration" or any(
        c.calibration_status == "out_of_calibration" for c in controls
    ) or any(
        abs(c.value - c.reference_value) > MODEL["control_spec_fraction"] * (target.spec_high - target.spec_low)
        for c in usable_controls
    )
    lab = True if lab_positive else False if usable_controls and target.calibration_status == "calibrated" else None
    history = [h for h in intake.history if h.coa and h.assay.calibration_status == "calibrated"
               and h.assay.spec_low <= h.assay.value <= h.assay.spec_high]
    material = None
    if intake.materials and len(history) >= MODEL["min_history"]:
        material = False
        for field, prior_mean in MODEL["platform_coa_mean"].items():
            reference = [getattr(h.coa, field) for h in history]
            center = mean([*reference, *([prior_mean] * MODEL["platform_coa_prior_records"])])
            limit = max(3 * pstdev(reference), MODEL["signal_floor_pct"])
            material |= any(abs(getattr(coa, field) - center) > limit for coa in intake.materials)
    source_rows = [target, intake.genealogy, *controls, *intake.materials]
    for batch in history:
        source_rows.extend((batch.assay, batch.genealogy, batch.coa))
    citations = sorted({references[row.source_uri] for row in source_rows} | set(hardware_refs))
    weights = MODEL["prior"].copy()
    for key, present in (("lab", lab), ("material", material)):
        if present is not None:
            weights = [p * (hit if present else 1 - hit) for p, hit in zip(weights, MODEL["signals"][key])]
    posterior = [weight / sum(weights) for weight in weights]
    uncertainty = entropy(posterior)
    first, second, _ = sorted(posterior, reverse=True)
    ambiguous = (lab is None or material is None or uncertainty > MODEL["max_entropy_bits"]
                 or first - second < MODEL["min_gap"] or posterior[2] > MODEL["max_unknown"])
    scores = {key: round(expected_information(posterior, likelihoods), 9)
              for key, likelihoods in MODEL["test_positive"].items()}
    # Exact EIG ranking can favor checking a competing explanation when one hypothesis dominates.
    # List all approved candidate checks in score order and keep their scores inspectable.
    ranked = [
        RecommendedTest(test_id=key, title=TESTS[key][0], rationale=TESTS[key][1], owner="QA",
                        expected_information_bits=scores[key], citation_ids=citations)
        for key in sorted(scores, key=lambda key: (-scores[key], key))
    ]
    return CausalPosteriors(phase_i_lab=round(posterior[0], 9), phase_ii_process_material=round(posterior[1], 9),
                            unmodeled=round(posterior[2], 9), entropy_bits=round(uncertainty, 9),
                            citation_ids=citations), ranked, ambiguous
