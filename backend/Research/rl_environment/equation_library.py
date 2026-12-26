"""Source-indexed mathematical primitives. No equipment defaults or process recipes."""

import math
from collections.abc import Callable
from dataclasses import asdict, dataclass

HEAT = "https://web.mit.edu/16.unified/www/FALL/thermodynamics/notes/node131.html"
LUMPED = "https://www.cee.msstate.edu/wp-content/uploads/NCEES-FE-REference-Handbook-9-5.pdf#page=129"
SOLIDS = "https://www.mdpi.com/2227-9717/1/2/67"
DRY = "https://www.mdpi.com/2227-9717/10/1/118"
GOLD = "https://goldbook.iupac.org/terms/view/"


@dataclass(frozen=True)
class Equation:
    expression: str
    inputs: dict[str, str]
    output: str
    assumption: str
    source: str
    function: Callable
    positive: tuple[str, ...] = ()
    nonnegative: tuple[str, ...] = ()

    def describe(self):
        desc = asdict(self)
        del desc["function"]
        return desc

    def measured(self, values, units):
        if units != self.inputs:
            raise ValueError(f"Expected exact input units {self.inputs}")
        return {
            "value": self.evaluate(**values),
            "unit": self.output,
            "source": self.source,
        }

    def evaluate(self, **values):
        if values.keys() != self.inputs.keys():
            raise ValueError(f"Expected named quantities in {self.inputs}")
        if any(
            type(x) not in (float, int) or not math.isfinite(x) for x in values.values()
        ):
            raise ValueError("Expected finite scalar inputs.")
        if any(values[k] <= 0 for k in self.positive) or any(
            values[k] < 0 for k in self.nonnegative
        ):
            raise ValueError("Outside the equation domain.")
        try:
            result = self.function(**values)
        except ArithmeticError as exc:
            raise ValueError("Outside the numerical range of this equation.") from exc
        if not math.isfinite(result):
            raise ValueError("Non-finite result.")
        return result


def _lmtd(a, b):
    if a == b:
        return a
    # Avoid subtracting nearly equal logarithms at matched terminal differences.
    if abs(a - b) < 0.5 * b:
        return (a - b) / math.log1p((a - b) / b)
    return (a - b) / (math.log(a) - math.log(b))


def _kawakita(P, a, b):
    if a > 1:
        raise ValueError("Limiting fractional reduction must be at most one.")
    return a * (1 - 1 / (1 + b * P))


def _page(t, k, n):
    return math.exp(-k * t**n)


EQUATIONS = {
    "conductance": Equation(
        "Q = UA (Th - Tc)",
        {"UA": "W/K", "Th": "K", "Tc": "K"},
        "W",
        "Signed heat current through a lumped conductance. Temperatures are absolute.",
        HEAT,
        lambda UA, Th, Tc: UA * (Th - Tc),
        ("Th", "Tc"),
        ("UA",),
    ),
    "radiative_exchange": Equation(
        "Q = K_rad (Th^4 - Tc^4)",
        {"K_rad": "W/K^4", "Th": "K", "Tc": "K"},
        "W",
        "Lumped radiative exchange with a constant effective coefficient and absolute temperatures.",
        "https://openstax.org/books/university-physics-volume-2/pages/1-6-mechanisms-of-heat-transfer",
        lambda K_rad, Th, Tc: K_rad * (Th**4 - Tc**4),
        ("Th", "Tc"),
        ("K_rad",),
    ),
    "thermal_storage": Equation(
        "dT/dt = Qnet / C",
        {"Qnet": "W", "C": "J/K"},
        "K/s",
        "Uniform temperature and constant heat capacity.",
        LUMPED,
        lambda Qnet, C: Qnet / C,
        ("C",),
    ),
    "advection_dispersion": Equation(
        "dc/dt = D c_xx - v c_x",
        {"D": "m^2/s", "v": "m/s", "c_x": "mol/m^4", "c_xx": "mol/m^5"},
        "mol/(m^3 s)",
        "Local derivative of a passive scalar in 1-D with constant coefficients. No boundary conditions supplied.",
        "https://courses.ems.psu.edu/ce574/book/export/html/783",
        lambda D, v, c_x, c_xx: D * c_xx - v * c_x,
        nonnegative=("D",),
    ),
    "langmuir": Equation(
        "theta = K p / (1 + K p)",
        {"K": "1/Pa", "p": "Pa"},
        "fraction",
        "Equilibrium surface coverage of a single ideal gas on identical sites.",
        "https://pages.jh.edu/chem/fairbr/teach/BET/lang.html",
        lambda K, p: 1 - 1 / (1 + K * p),
        nonnegative=("K", "p"),
    ),
    "darcy": Equation(
        "v = -permeability grad_p / viscosity",
        {"permeability": "m^2", "grad_p": "Pa/m", "viscosity": "Pa s"},
        "m/s",
        "Pressure-driven single-phase flow in a homogeneous porous solid. No body forces.",
        "https://www.ldeo.columbia.edu/~martins/hydro/darcy.html",
        lambda permeability, grad_p, viscosity: -permeability * grad_p / viscosity,
        ("viscosity",),
        ("permeability",),
    ),
    "arrhenius": Equation(
        "k = A exp(-Ea/(R T))",
        {"A": "1/s", "Ea": "J/mol", "T": "K"},
        "1/s",
        "First-order chemical rate coefficient. R in J/(mol K).",
        GOLD + "A00446",
        lambda A, Ea, T: A * math.exp(-Ea / (8.31446261815324 * T)),
        ("T",),
        ("A",),
    ),
    "population_bin": Equation(
        "dn/dt = (left - right)/width + birth - death",
        {
            "left": "1/(m^3 s)",
            "right": "1/(m^3 s)",
            "width": "m",
            "birth": "1/(m^4 s)",
            "death": "1/(m^4 s)",
        },
        "1/(m^4 s)",
        "Size-bin number density at fixed volume. Adjacent bins must share face fluxes. No growth law assumed.",
        "https://www.mdpi.com/2073-4352/14/3/234",
        lambda left, right, width, birth, death: (left - right) / width + birth - death,
        ("width",),
        ("birth", "death"),
    ),
    "lewis": Equation(
        "MR = exp(-k t)",
        {"t": "s", "k": "1/s"},
        "fraction",
        "Normalized thin-layer moisture ratio under fixed conditions.",
        DRY,
        lambda t, k: _page(t, k, 1),
        nonnegative=("k", "t"),
    ),
    "page": Equation(
        "MR = exp(-k t^n)",
        {"t": "s", "k": "s^(-n)", "n": "1"},
        "fraction",
        "Empirical Page convention. The units of k depend on n.",
        DRY,
        _page,
        ("n",),
        ("k", "t"),
    ),
    "air_solid": Equation(
        "Q_to_solid = h A (Tair - Tsolid)",
        {"h": "W/(m^2 K)", "A": "m^2", "Tair": "K", "Tsolid": "K"},
        "W",
        "Sensible exchange only. The air balance uses the opposite sign. Latent heat is separate.",
        LUMPED,
        lambda h, A, Tair, Tsolid: h * A * (Tair - Tsolid),
        ("Tair", "Tsolid"),
        ("A", "h"),
    ),
    "heckel": Equation(
        "relative_density = 1 - exp(-(K P + A))",
        {"P": "Pa", "K": "1/Pa", "A": "1"},
        "fraction",
        "In-die linear regime only, with nonnegative intercept. Applied pressure is positive in compression.",
        "https://pmc.ncbi.nlm.nih.gov/articles/PMC5551887/",
        lambda K, P, A: -math.expm1(-K * P - A),
        nonnegative=("P", "K", "A"),
    ),
    "kawakita": Equation(
        "fractional_volume_loss = a b P / (1 + b P)",
        {"P": "Pa", "a": "fraction", "b": "1/Pa"},
        "fraction",
        "Empirical fractional reduction from the initial powder volume. Fit range must be specified.",
        SOLIDS,
        _kawakita,
        ("b",),
        ("P", "a"),
    ),
    "equivalent_heat_time": Equation(
        "dt_equivalent = dt 10^((T - Tref) / z)",
        {"dt": "min", "T": "K", "Tref": "K", "z": "K"},
        "min",
        "One isothermal interval. Sum intervals for equivalent thermal exposure. The reference convention must be supplied. This calculation cannot establish sterility.",
        "https://www.mdpi.com/2227-9717/14/1/155",
        lambda dt, T, Tref, z: dt * 10 ** ((T - Tref) / z),
        ("T", "Tref", "z"),
        ("dt",),
    ),
    "lmtd": Equation(
        "delta_lm = (a-b)/ln(a/b)",
        {"a": "K", "b": "K"},
        "K",
        "Positive terminal temperature differences, no crossing. Equal differences use the continuous limit.",
        HEAT,
        _lmtd,
        ("a", "b"),
    ),
    "exchanger": Equation(
        "Q = UA delta_lm",
        {"UA": "W/K", "delta_lm": "K"},
        "W",
        "Steady ideal single-pass exchanger with constant overall conductance.",
        HEAT,
        lambda UA, delta_lm: UA * delta_lm,
        ("delta_lm",),
        ("UA",),
    ),
}


@dataclass(frozen=True)
class Family:
    name: str
    primitives: tuple[str, ...]
    reference_only: tuple[str, ...]
    reference: str


FAMILIES = {
    "vessel": Family(
        "Bioreactor / fermenter",
        ("conductance", "thermal_storage"),
        ("Monod growth", "oxygen transfer (kLa)"),
        GOLD + "B00662",
    ),
    "column": Family(
        "Chromatography column",
        ("advection_dispersion", "langmuir"),
        ("SMA binding", "coupled column transport"),
        GOLD + "C01075",
    ),
    "membrane": Family(
        "TFF / UF-DF skid",
        ("darcy",),
        ("membrane and fouling resistances (Rm, Rf)", "film and gel polarization"),
        GOLD + "U06548",
    ),
    "freeze_dryer": Family(
        "Lyophilizer",
        ("conductance", "radiative_exchange", "thermal_storage"),
        (
            "freezing",
            "primary sublimation (Rp)",
            "vial transfer (Kv)",
            "secondary drying",
        ),
        GOLD + "S06069",
    ),
    "chemical": Family(
        "Chemical reactor / crystallizer",
        ("arrhenius", "population_bin", "thermal_storage"),
        ("material-specific kinetics and growth law",),
        EQUATIONS["population_bin"].source,
    ),
    "dryer": Family(
        "Fluid bed dryer",
        ("lewis", "page", "air_solid", "thermal_storage"),
        ("bed hydrodynamics and evaporation closure",),
        DRY,
    ),
    "compaction": Family(
        "Tablet press / roller compactor",
        ("heckel", "kawakita"),
        ("machine force to local pressure mapping",),
        SOLIDS,
    ),
    "heat": Family(
        "Autoclave / SIP and heat exchangers",
        ("lmtd", "exchanger", "thermal_storage", "equivalent_heat_time"),
        ("F0 steam lethality and cycle qualification",),
        "https://www.ema.europa.eu/system/files/documents/scientific-guideline/sterilisation_guideline_adopted_en.pdf#page=21",
    ),
}


def catalog(family=None):
    if family is None:
        return {key: asdict(item) for key, item in FAMILIES.items()}
    if family not in FAMILIES:
        raise ValueError("Choose a catalog family.")
    entry = FAMILIES[family]
    return {
        **asdict(entry),
        "equations": {key: EQUATIONS[key].describe() for key in entry.primitives},
    }
