"""Build a reproducible reference index. The registry never interprets mathematical text."""

from hashlib import sha256
import json
from pathlib import Path

REFERENCE = Path(__file__).with_name("reference.json")
EQUIPMENT = ("pipe", "pump", "valve", "heat_exchanger", "compressor")


def index(path: Path) -> dict:
    raw = path.read_bytes()
    data = json.loads(raw)
    models, records = {}, {}
    for model in data["models"]:
        key = model["id"]
        if not key or key in models:
            raise ValueError(f"Invalid or duplicate model {key!r}.")
        ids = []
        for eq in model["equations"]:
            name = eq["id"]
            if name in records or not name.startswith(key + "."):
                raise ValueError(f"Invalid or duplicate equation {name!r}.")
            if set(eq["reference_ids"]) - data["sources"].keys():
                raise ValueError(f"Unresolved reference for {name}.")
            ids.append(name)
            records[name] = {k: eq[k] for k in ("kind", "reference_ids", "requires_calibration")}
            if key in EQUIPMENT:
                records[name].update(expression=eq["expression"], conditions=eq["conditions"])
        models[key] = {"name": model["equipment"], "ids": ids}
        if key in EQUIPMENT:
            models[key]["units"] = {s: info["unit"] for s, info in model["symbols"].items()}
    if (len(models), len(records)) != (data["model_count"], data["equation_count"]):
        raise ValueError("Source counts disagree with model or equation IDs.")
    return {"name": data["name"], "version": data["version"], "status": data["status"],
            "sha256": sha256(raw).hexdigest(), "sources": data["sources"],
            "models": models, "records": records}


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    snapshot = index(args.source)
    if args.output:
        with args.output.open("x") as stream:
            json.dump(snapshot, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
    elif snapshot != json.loads(REFERENCE.read_text()):
        parser.error("Source differs from the bundled reference index.")
    print(f"{len(snapshot['models'])} models, {len(snapshot['records'])} equations, {snapshot['sha256']}")
