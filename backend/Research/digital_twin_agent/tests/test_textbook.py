import json

import pytest

from backend.Research.digital_twin_agent import registry


def test_fallback_preserves_every_id_and_exposes_coverage(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "TEXTBOOK", tmp_path / "missing.json")
    rows = [row for name in registry.INDEX["models"] for row in registry.get_textbook_equations(name)]
    assert [row["id"] for row in rows] == list(registry.INDEX["records"])
    assert len(rows) == 146
    assert all(row["origin"] == "bundled_index" for row in rows)
    assert sum(row["coverage"] == "expression" for row in rows) == 22
    assert all("expression" not in row and not row["outputs"] for row in rows
               if row["coverage"] == "metadata_only")


def test_aliases_and_unknown_names():
    rows = registry.get_textbook_equations("  centrifugal Pump ")
    assert rows == registry.get_textbook_equations("pump")
    assert rows[1]["id"] == "pump.power"
    assert rows[1]["outputs"] == ["pump.power.P_hyd", "pump.power.P_shaft"]
    assert len(registry.get_textbook_equations("lyophilization")) == 22
    assert registry.get_textbook_equations("tablet press") == []
    with pytest.raises(ValueError, match="Unknown"):
        registry.get_textbook_equations("not a machine")


def test_explicit_source_never_silently_falls_back(tmp_path):
    path = tmp_path / "library.json"
    with pytest.raises(FileNotFoundError):
        registry.get_textbook_equations("pump", source=path)
    path.write_text(json.dumps(dict(name="changed", status="draft", version="1", sources={},
                                    model_count=0, equation_count=0, models=[])))
    with pytest.raises(ValueError, match="differs"):
        registry.get_textbook_equations("pump", source=path)
