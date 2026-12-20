"""Check the catalog contracts using dimensioned synthetic arithmetic, no machine fixtures."""

import json
import math

import pytest

from backend.Research.rl_environment.discovery.bench import Episode
from backend.Research.rl_environment.equation_library import (
    EQUATIONS,
    FAMILIES,
    catalog,
)


def test_source_index_and_policy_view():
    assert len(FAMILIES) == 8
    public = Episode(0)
    seen = set()
    for key in FAMILIES:
        entry = public.step({"tool": "catalog", "family": key})["result"]
        assert entry == catalog(key) and entry["reference_only"]
        for name, spec in entry["equations"].items():
            assert spec["source"].startswith("https://") and spec["assumption"]
            assert spec["inputs"] and spec["output"] and "function" not in spec
            seen.add(name)
        json.dumps(entry, allow_nan=False)
    assert seen == EQUATIONS.keys()
    assert public.step({"tool": "catalog", "family": "unregistered"})["error"]


def test_heat_direction_limits_and_exchange():
    heat = EQUATIONS["conductance"].evaluate(Th=335, Tc=315, UA=6)
    assert heat == 120
    assert EQUATIONS["thermal_storage"].evaluate(C=60, Qnet=-heat) == -2
    assert EQUATIONS["air_solid"].evaluate(h=2, A=3, Tair=315, Tsolid=335) == -heat
    lm = EQUATIONS["lmtd"].evaluate
    assert lm(a=20, b=20) == 20
    assert lm(a=20, b=20 + 1e-12) == pytest.approx(20)
    assert lm(a=30, b=10) == pytest.approx(lm(a=10, b=30))
    assert EQUATIONS["exchanger"].evaluate(
        UA=2, delta_lm=lm(a=30, b=10)
    ) == pytest.approx(40 / math.log(3))


def test_conservative_internal_population_flux():
    f = EQUATIONS["population_bin"].evaluate
    left = f(left=0, right=4, width=0.2, birth=0, death=0)
    right = f(left=4, right=0, width=0.5, birth=0, death=0)
    assert left * 0.2 + right * 0.5 == 0


def test_transport_equilibria_and_conventions():
    assert EQUATIONS["advection_dispersion"].evaluate(D=0.5, v=2, c_x=2, c_xx=4) == -2
    assert EQUATIONS["langmuir"].evaluate(K=0.5, p=2) == 0.5
    assert EQUATIONS["darcy"].evaluate(
        permeability=1e-10, grad_p=-2e4, viscosity=0.001
    ) == pytest.approx(0.002)
    assert EQUATIONS["arrhenius"].evaluate(A=2, Ea=0, T=300) == 2
    assert EQUATIONS["lewis"].evaluate(t=10, k=0.01) == EQUATIONS["page"].evaluate(
        t=10, k=0.01, n=1
    )
    assert EQUATIONS["heckel"].evaluate(K=0.01, P=10, A=0.2) == pytest.approx(
        1 - math.exp(-0.3)
    )
    assert EQUATIONS["kawakita"].evaluate(P=5, b=0.2, a=0.8) == pytest.approx(0.4)


@pytest.mark.parametrize(
    "name,inputs",
    [
        ("arrhenius", {"A": 1, "T": 0, "Ea": 1}),
        ("lmtd", {"a": -1, "b": 3}),
        ("lmtd", {"a": 1, "b": 0}),
        ("darcy", {"permeability": 1, "grad_p": 1, "viscosity": 0}),
        ("page", {"t": -1, "k": 1, "n": 1}),
        ("kawakita", {"a": 1.1, "b": 1, "P": 1}),
        ("conductance", {"UA": math.nan, "Th": 1, "Tc": 1}),
        ("arrhenius", {"A": 1, "T_C": 20, "Ea": 2}),
        ("thermal_storage", {"C": True, "Qnet": 1}),
    ],
)
def test_out_of_domain_or_missing_units(name, inputs):
    with pytest.raises(ValueError):
        EQUATIONS[name].evaluate(**inputs)


def test_equivalent_time_is_additive_and_does_not_guess_a_reference():
    law = EQUATIONS["equivalent_heat_time"]
    assert law.evaluate(dt=7, T=310, Tref=310, z=8) == 7
    assert law.evaluate(dt=1, T=318, Tref=310, z=8) == 10
    with pytest.raises(ValueError):
        law.evaluate(dt=1, T=318, Tref=310, z=0)


def test_policy_calculator_checks_units_and_does_not_apply_equipment_defaults():
    e = Episode(0)
    a = {
        "tool": "calculate",
        "equation": "thermal_storage",
        "units": {"Qnet": "W", "C": "J/K"},
        "values": {"Qnet": 10, "C": 5},
    }
    result = e.step(a)["result"]
    assert result["unit"] == "K/s" and result["value"] == 2
    assert result["source"].startswith("https://")
    a["units"]["Qnet"] = "kW"
    assert e.step(a)["error"]
    a["equation"] = "unregistered"
    assert e.step(a)["error"]
    assert not e.visited and e.model is None
