"""Build and replay a versioned motor pilot from the trusted discovery runner."""

import argparse
import gzip
import hashlib
import json
import platform
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy
import scipy

from .bench import Episode, digest, require
from .dialogue import INSTRUCTIONS, encode, prompt
from .episodes import rollout
from .splits import VERSION, Identity

# Fixed pilot cohorts. Retain failures in the denominator, with no replacement draws.
SFT = range(20000, 20256)
RL = range(30000, 30512)
VALIDATION = range(40000, 40128)
TEST = range(50000, 50128)


def examples(steps):
    """Only successful actions are targets. Preserve earlier failed attempts as context."""
    history = prompt(steps[0]["observation"])
    for step in steps:
        text = encode(step["action"])
        response = step["transition"]
        if response["error"] is None and not (
            step["action"]["tool"] == "learn" and response["stage"] != "ready"
        ):
            yield {"prompt": history, "completion": text + "\n"}
        if not response["done"]:
            history = prompt(response, history + text)


def demonstrations(indices, counts, audit):
    for index in indices:
        env, steps = rollout(index, split="train")
        final = steps[-1]["transition"]
        accepted = bool(env.frozen and final["result"]["practice"]["accepted"])
        targets = list(examples(steps)) if accepted else []
        audit.append({
            "identity": env.identity.manifest(),
            "public_sha256": digest(env.pub),
            "accepted": accepted,
            "targets": len(targets),
            "attempts": len(steps),
        })
        if accepted:
            counts["accepted"] += 1
            counts[f"terms_{len(env.model['terms'])}"] += 1
            counts["revised"] += int(len(targets) < len(steps))
            yield from targets


def tasks(indices, split):
    for index in indices:
        env = Episode(index, split=split)
        # Full batch pages belong to the trusted runner, never the initial prompt.
        yield {"identity": env.identity.manifest(), "public": env.pub}


def training_episodes(root):
    """Trusted online RL worker. Only the public dialogue crosses into the policy."""
    root = Path(root)
    manifest = json.loads((root / "manifest.json").read_text())
    require(manifest["version"] == VERSION and manifest["instructions_sha256"] == digest(INSTRUCTIONS),
            "Dataset version or instructions differ.")
    path = root / "train/rl.jsonl.gz"
    require(checksum(path) == manifest["files"]["train/rl.jsonl.gz"]["sha256"],
            "Training archive changed.")
    with gzip.open(path, "rt") as stream:
        for index, line in zip(RL, stream, strict=True):
            task = json.loads(line)
            env = Episode(index, split="train")
            require(task == {"identity": env.identity.manifest(), "public": env.pub},
                    "Unexpected training identity or history.")
            yield env


def checksum(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def materialize(root):
    files = {}
    counts = Counter()
    audit = []

    def save(name, rows):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        size = 0
        with path.open("xb") as target, gzip.GzipFile(
            filename="", fileobj=target, mode="wb", mtime=0, compresslevel=6
        ) as stream:
            for record in rows:
                stream.write((encode(record) + "\n").encode())
                size += 1
        files[name] = {"rows": size, "sha256": checksum(path)}

    save("train/sft.jsonl.gz", demonstrations(SFT, counts, audit))
    require(counts["accepted"] > 0, "No accepted demonstrations.")
    save("audit/demonstrations.jsonl.gz", audit)
    save("train/rl.jsonl.gz", tasks(RL, "train"))
    save("evaluation/validation.jsonl.gz", tasks(VALIDATION, "validation"))
    # Reserve unseen test identities without producing draws, labels or keys.
    save("evaluation/test.jsonl.gz", (Identity("test", i).manifest() for i in TEST))
    return {
        "version": VERSION,
        "source": "synthetic DC motor",
        "instructions_sha256": digest(INSTRUCTIONS),
        "runtime": {"python": platform.python_version(), "numpy": numpy.__version__,
                    "scipy": scipy.__version__},
        "cohorts": {
            role: {"split": split, "start": indices.start, "count": len(indices)}
            for role, split, indices in (
                ("sft", "train", SFT), ("rl", "train", RL),
                ("validation", "validation", VALIDATION), ("test", "test", TEST)
            )
        },
        "demonstrations": dict(counts),
        "files": files,
    }


def run(root, *, verify=False):
    root = Path(root)
    require(not set(SFT).intersection(RL), "Overlapping training identities.")
    if not verify:
        require(not root.exists(), "Use a new destination or verify the existing dataset.")
        root.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=None if verify else root.parent) as work:
        staged = Path(work) / "dataset"
        expected = materialize(staged)
        if verify:
            require(json.loads((root / "manifest.json").read_text()) == expected,
                    "Manifest differs from fresh replay.")
            for name, info in expected["files"].items():
                require(checksum(root / name) == info["sha256"], f"Mismatch in {name}.")
        else:
            (staged / "manifest.json").write_text(json.dumps(expected, indent=2) + "\n")
            staged.rename(root)
    return expected


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    print(json.dumps(run(args.destination, verify=args.verify), indent=2))
