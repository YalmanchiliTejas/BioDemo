"""Synthetic release and inert load-cell evidence for the local walkthrough."""
from datetime import datetime, timedelta, timezone

from .causal import MODEL_HASH
from .contracts import ContextOfUse
from .ingestion import BatchIntake, Scope, SiteMappingConfig, TagMapping

SCENARIOS = {
    "lab": "Instrument bias", "material": "New material lot", "unknown": "Unexplained assay result",
    "hardware": "Pressure gauge fault", "equipment": "Equipment check passed",
}
DEMO_TAGS = {
    "TAG_402_PV": ("load_mass", "g"), "TAG_803_TOT": ("inlet_total", "kg"),
    "TAG_127_TOT": ("outlet_total", "kg"), "TAG_214_PV": ("primary_pressure", "Pa"),
    "TAG_215_PV": ("reference_pressure", "kPa"),
}
DEMO_MAPPING = SiteMappingConfig(
    mapping_version="demo-v1", approved_by="fixture", approved_at=datetime(2026, 10, 1, tzinfo=timezone.utc),
    telemetry_tags={tag: TagMapping(channel=channel, input_unit=unit)
                    for tag, (channel, unit) in DEMO_TAGS.items()},
    lims_columns={name: target for name, target in zip(
        ["L_01", "L_05", "L_17", "L_22", "L_29", "L_34"],
        ["sample_id", "assay_type", "value", "unit", "spec_low", "spec_high"])},
    lims_units={"release-assay": "%"},
)


def policy(tenant: str) -> ContextOfUse:
    return ContextOfUse(scope=Scope(tenant_id=tenant, site_id="NF1", product_scope="tablet-demo"),
                        site_label="Northfield demonstration", product_label="Synthetic tablet assay",
                        unit_operations=("DRY-01",), policy_version="demo-v1", synthetic=True)


def fixture(scope: Scope, scenario: str) -> BatchIntake:
    end = datetime(2026, 10, 31, 12, tzinfo=timezone.utc)
    target = {"lab": "QA-241", "material": "QA-242", "unknown": "QA-243", "hardware": "QA-244", "equipment": "QA-245"}[scenario]

    def parent(batch: str, lot: str, timestamp: datetime) -> dict:
        return {"batch_id": batch, "parent_lot_ids": [lot], "equipment_ids": ["EQ-017"], "site_id": scope.site_id,
                "tenant_id": scope.tenant_id, "timestamp": timestamp - timedelta(hours=1),
                "source_uri": f"synthetic://mes/{batch}"}

    def coa(lot: str, moisture: float, timestamp: datetime) -> dict:
        return {"material_lot_id": lot, "supplier_id": "S-18", "purity_pct": 98.2, "moisture_pct": moisture,
                "potency": 99.4, "timestamp": timestamp - timedelta(hours=1), "source_uri": f"synthetic://coa/{lot}"}

    def assay(batch: str, value: float, timestamp: datetime, control: bool = False) -> dict:
        return {"batch_id": batch, "sample_id": "CTRL-11" if control else f"{batch}-A", "assay_type": "release-assay",
                "value": value, "unit": "%", "spec_low": 95.0, "spec_high": 105.0,
                "instrument_id": "LC-12", "analyst_id": "AN-2", "reagent_lot": "R-55", "timestamp": timestamp,
                "calibration_status": "calibrated", "reference_value": 100.0 if control else None,
                "source_uri": f"synthetic://lims/{batch}/{'control' if control else 'release'}"}

    history = []
    for i in range(8):
        batch, lot = f"QA-{i + 200}", f"LOT-{i + 44}"
        timestamp = end - timedelta(days=15 - i)
        history.append({"assay": assay(batch, 99.0 + i % 3, timestamp), "genealogy": parent(batch, lot, timestamp),
                        "coa": coa(lot, 1.85 + (i % 3) * 0.12, timestamp)})
    telemetry = []
    if scenario in {"hardware", "equipment"}:
        for i, minute in enumerate((42, 27, 9)):
            for j, (tag, (_, unit)) in enumerate(DEMO_TAGS.items()):
                telemetry.append({"batch_id": target, "equipment_id": "EQ-017", "unit_op_id": "DRY-01",
                                  "timestamp": end - timedelta(minutes=minute), "tag_id": tag,
                                  "value": [10000 + 4100 * i, 5.0 * i, 0.75 * i, 3200 + 40 * i, 3.2][j], "unit": unit,
                                  "calibration_status": "out_of_calibration" if scenario == "hardware" and j == 3 else "calibrated",
                                  "source_uri": f"synthetic://historian/{target}/{tag}/{i}"})
    return BatchIntake.model_validate({
        "scope": scope, "unit_op_id": "DRY-01", "equipment_id": "EQ-017", "mapping_version": DEMO_MAPPING.mapping_version,
        "expected_model_hash": MODEL_HASH,
        "assay": assay(target, 91.7, end), "genealogy": parent(target, "LOT-NEW", end),
        "controls": [assay(target, 92.1 if scenario == "lab" else 99.9, end - timedelta(minutes=20), control=True)],
        "materials": [coa("LOT-NEW", 5.7 if scenario == "material" else 2.0, end)],
        "telemetry": telemetry, "history": history,
    })
