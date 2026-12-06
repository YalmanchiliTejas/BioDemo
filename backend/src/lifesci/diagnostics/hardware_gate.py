"""Cross-check time-aligned, inert instrumentation before estimating any residuals."""
from collections import defaultdict
from datetime import datetime

from .contracts import HardwareGateResult, PhysicalResidual
from .ingestion import CHANNEL_UNITS, BatchIntake, SiteMappingConfig, normalize


def inspect_hardware(intake: BatchIntake, mapping: SiteMappingConfig, references: dict[str, str],
                     limits: dict[str, float]) -> tuple[HardwareGateResult, list[PhysicalResidual]]:
    if not intake.telemetry:
        return HardwareGateResult(state="STATIC_ASSAY_ONLY", issues=[], citation_ids=[]), []

    citations = sorted(references[row.source_uri] for row in intake.telemetry)
    bad = sorted({row.tag_id for row in intake.telemetry if row.calibration_status != "calibrated"})
    if bad:
        return HardwareGateResult(state="HARDWARE_FAULT_DETECTED",
                                  issues=[f"Calibration is unverified for {tag}." for tag in bad],
                                  citation_ids=citations), []

    by_time: dict[datetime, dict] = defaultdict(dict)
    for row in intake.telemetry:
        channel = mapping.telemetry_tags[row.tag_id].channel
        value = normalize(row.value, row.unit, CHANNEL_UNITS[channel])
        if value < 0 or value > 1e9:
            return HardwareGateResult(
                state="HARDWARE_FAULT_DETECTED",
                issues=[f"Absolute reading for {row.tag_id} is outside the supported range."],
                citation_ids=[references[row.source_uri]],
            ), []
        by_time[row.timestamp][channel] = (value, references[row.source_uri])

    mass_channels = {"load_mass", "inlet_total", "outlet_total"}
    pressure_channels = {"primary_pressure", "reference_pressure"}
    points = sorted(by_time.items())
    # Lower-confidence telemetry remains visible without falling through to the static assay path.
    if len(points) < 2 or any(not mass_channels <= row.keys() or
                              (row.keys() & pressure_channels and not pressure_channels <= row.keys())
                              for _, row in points):
        return HardwareGateResult(state="INSUFFICIENT_TELEMETRY",
                                  issues=["Provide at least two time-aligned mass readings and both channels of any pressure pair."],
                                  citation_ids=citations), []

    residuals = []
    issues = []
    for moment, row in points:
        if not pressure_channels <= row.keys():
            continue
        primary, reference = row["primary_pressure"], row["reference_pressure"]
        residual = round(primary[0] - reference[0], 9)
        residuals.append(PhysicalResidual(timestamp=moment, measurement="pressure_agreement", observed=primary[0],
                                         reference=reference[0], residual=residual, unit="kPa",
                                         citation_ids=[primary[1], reference[1]]))
        if abs(residual) > limits["pressure_kpa"]:
            issues.append("Primary and reference pressure disagree beyond the configured model limit.")

    for (_, start), (moment, end) in zip(points, points[1:]):
        observed = end["load_mass"][0] - start["load_mass"][0]
        inlet = end["inlet_total"][0] - start["inlet_total"][0]
        outlet = end["outlet_total"][0] - start["outlet_total"][0]
        expected = inlet - outlet
        residuals.append(PhysicalResidual(timestamp=moment, measurement="mass_balance", observed=round(observed, 9),
                                         reference=round(expected, 9), residual=round(observed - expected, 9), unit="kg",
                                         citation_ids=[r[k][1] for r in (start, end) for k in sorted(mass_channels)]))
        if inlet < 0 or outlet < 0 or abs(observed - expected) > limits["closure_kg"]:
            issues.append("Measured mass does not reconcile with equipment totals or a totalizer reset.")

    state = "HARDWARE_FAULT_DETECTED" if issues else "PASSED"
    return HardwareGateResult(state=state, issues=sorted(set(issues)), citation_ids=citations), sorted(
        residuals, key=lambda row: (row.timestamp, row.measurement)
    )


def simulate_equipment(observed: float, inlet: float, outlet: float, tolerance: float) -> dict:
    reference = round(inlet - outlet, 9)
    residual = round(observed - reference, 9)
    return {
        "execution_mode": "MSAT_SANDBOX", "status": "NON_GMP_SIMULATION",
        "observed_kg": observed, "reference_kg": reference, "residual_kg": residual,
        "tolerance_kg": tolerance, "within_tolerance": abs(residual) <= tolerance,
    }
