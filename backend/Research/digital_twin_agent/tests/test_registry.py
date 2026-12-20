import pytest

from backend.Research.digital_twin_agent.registry import describe, equations_for, family_key
from backend.Research.rl_environment.equation_library import FAMILIES, catalog


@pytest.mark.parametrize("key", FAMILIES)
def test_catalog_by_key_and_display_name(key):
    assert family_key(key) == key
    current = describe(FAMILIES[key].name)
    assert current["key"] == key
    assert current["reference_only"] == FAMILIES[key].reference_only
    assert current["equations"].items() >= catalog(key)["equations"].items()
    assert tuple(equations_for(key)) == current["primitives"]


@pytest.mark.parametrize(("name", "key"), [
    ("bioreactor", "vessel"),
    ("chromatography", "column"),
    ("UF-DF", "membrane"),
    ("lyophilization", "freeze_dryer"),
    ("  FREEZE  dryer ", "freeze_dryer"),
    ("crystallizer", "chemical"),
    ("fluidized-bed dryer", "dryer"),
    ("tablet press", "compaction"),
    ("heat_exchanger", "heat"),
])
def test_aliases(name, key):
    assert family_key(name) == key


def test_equations_keep_units_and_source():
    equation = equations_for("freeze dryer")["conductance"]
    values = {"UA": 2, "Th": 300, "Tc": 290}
    result = equation.measured(values, {"UA": "W/K", "Th": "K", "Tc": "K"})
    source = describe("lyophilization")["equations"]["conductance"]["source"]
    assert result == {"value": 20, "unit": "W", "source": source}
    with pytest.raises(ValueError):
        equation.measured(values, {"UA": "W/K", "Th": "K", "Tc": "C"})


@pytest.mark.parametrize("lookup", [family_key, describe, equations_for])
def test_unknown_name(lookup):
    with pytest.raises(ValueError):
        lookup("unknown")
