"""Look up the shared equation catalog by equipment or process name."""

from copy import deepcopy
from pathlib import Path
import re

from ..rl_environment.equation_library import EQUATIONS, FAMILIES, Equation, catalog
from .equipment import INDEX, LAWS, inventory
from .reference import EQUIPMENT, index

_ALIASES = {
    "vessel": ("bioreactor", "fermenter", "fermentor", "fermentation"),
    "column": ("chromatography",),
    "membrane": ("TFF", "UF/DF", "UFDF", "tangential flow filtration"),
    "freeze_dryer": ("lyophilization", "lyophilisation", "freeze drying", "lyo"),
    "chemical": ("chemical reactor", "crystallizer", "crystallization"),
    "dryer": ("fluidized bed dryer", "fluid bed drying", "FBD"),
    "compaction": ("tablet press", "roller compactor", "tableting", "roller compaction"),
    "pipe": ("pipes", "piping", "transfer line"),
    "pump": ("pumps", "centrifugal pump", "positive displacement pump"),
    "valve": ("valves", "control valve"),
    "compressor": ("compressors", "blower"),
    "heat": ("autoclave", "SIP", "heat exchanger", "heat exchangers"),
}


def _normalize(name: str) -> str:
    return re.sub(r"[\s_/-]+", " ", name.casefold()).strip()


_KEYS = {
    _normalize(name): key
    for key, family in FAMILIES.items()
    for name in (key, family.name, *_ALIASES.get(key, ()))
}


_EXTENSIONS = {("heat" if key == "heat_exchanger" else key): key for key in EQUIPMENT}
for key, model in _EXTENSIONS.items():
    for name in (key, INDEX["models"][model]["name"], *_ALIASES[key]):
        _KEYS[_normalize(name)] = key


def family_key(name: str) -> str:
    try:
        return _KEYS[_normalize(name)]
    except KeyError:
        if name in INDEX["models"]:
            raise ValueError(f"{name!r} is indexed only. Use inventory for coverage.") from None
        raise ValueError(f"Unknown family {name!r}. Choose one of {', '.join(sorted(set(_KEYS.values())))}.") from None


def equations_for(name: str) -> dict[str, Equation]:
    key = family_key(name)
    result = {k: EQUATIONS[k] for k in FAMILIES[key].primitives} if key in FAMILIES else {}
    if key in _EXTENSIONS:
        prefix = _EXTENSIONS[key] + "."
        result.update({k: eq for k, (eq, _) in LAWS.items() if k.startswith(prefix)})
    return result


def describe(name: str) -> dict:
    key = family_key(name)
    if key not in _EXTENSIONS:
        return {"key": key, **catalog(key)}
    base = catalog(key) if key in FAMILIES else {
        "name": INDEX["models"][key]["name"], "reference_only": (),
        "reference": INDEX["sources"]["idaes"]["url"],
    }
    equations = equations_for(key)
    metadata = {k: {**eq.describe(), **(LAWS[k][1] if k in LAWS else {})} for k, eq in equations.items()}
    return {**base, "key": key, "primitives": tuple(equations), "equations": metadata}


TEXTBOOK = Path.home() / "Downloads" / "Sievance_Biomanufacturing_Equation_Library.json"
_GROUPS = {
    "freeze_dryer": ("lyo_freezing", "lyo_primary", "lyo_secondary", "lyo_continuous"),
    "vessel": ("microbial", "cho", "perfusion"),
    "column": ("chromatography",),
    "membrane": ("ufdf",),
    **{family: (model,) for family, model in _EXTENSIONS.items()},
}
_TEXTBOOK_NAMES = {
    alias: _GROUPS[key] for alias, key in _KEYS.items() if key in _GROUPS
}
for _id, _model in INDEX["models"].items():
    _TEXTBOOK_NAMES[_normalize(_id)] = (_id,)
    _TEXTBOOK_NAMES[_normalize(_model["name"])] = (_id,)


def get_textbook_equations(name: str, *, source: Path | None = None) -> list[dict]:
    """Read source records in file order. Unimplemented records have metadata only."""
    models = _TEXTBOOK_NAMES.get(_normalize(name))
    if not models:
        if _normalize(name) in _KEYS:
            return []  # Legacy catalog family with no corresponding textbook model.
        raise ValueError(f"Unknown textbook equipment or process: {name!r}.")

    path = TEXTBOOK if source is None else Path(source)
    if source is None and not path.exists():
        data, origin = INDEX, "bundled_index"
    else:
        data, origin = index(path), "source_json"
        if data != INDEX:
            raise ValueError("Textbook differs from the verified index. Review the source before replay.")

    outputs = inventory()["entries"]
    rows = []
    for model_id in models:
        for record_id in data["models"][model_id]["ids"]:
            record = data["records"][record_id]
            rows.append({
                "id": record_id, "model": model_id, **deepcopy(record),
                "coverage": "expression" if "expression" in record else "metadata_only",
                "outputs": outputs[model_id][record_id], "origin": origin,
            })
    return rows
