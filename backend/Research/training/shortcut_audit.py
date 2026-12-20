"""Fixed paired decisions on synthetic instrument benches outside the training inventory."""
from dataclasses import dataclass
import json
import re
from statistics import fmean

from ..rl_environment.grpo import EquipmentSplit
from ..rl_environment.machine_grpo import MachineGrader
from .cold_release import _actions
from .curriculum import _teacher
from .equipment_cases import instrument
from .inputs import TeacherEpisode
from .preview_order import swap_previews

SUITE = "instrument-order-v1"
CASES = ("pump_power", "valve_area", "exchanger_duty", "press_density")


@dataclass
class Probe:
    case: str
    kind: str
    prompt: str
    expected: int


def _diagnostics(prompt, winner, kind):
    """Controlled interventions on visible diagnostics, never on grader inputs."""
    lines = prompt.splitlines()
    scores = {}
    for i, line in enumerate(lines):
        if line.startswith("Observation "):
            obs = json.loads(line[12:])
            if "preview_id" in obs:
                scores[obs["preview_id"]] = (i, obs["validation"]["rmse"])
    if set(scores) != {1,2}:
        raise ValueError("Missing paired preview.")
    for index, (i, _) in scores.items():
        # Leave proposals fixed. Standardize the displayed results so no stale
        # fields from the original fit contradict the counterfactual.
        rmse = scores[3-index if kind in ("changed", "physics") else index][1]
        if kind == "tie":
            rmse = scores[winner][1]
        summary = dict(preview_id=index, validation={"rmse":rmse},
                       physical_constraints_passed=kind != "physics" or index == winner)
        lines[i] = "Observation " + json.dumps(summary)
    instruction = ("Choose the lowest validation error among physically valid models. "
                   "For equal errors prefer the simpler physics-only model.")
    return "\n".join([*lines[:-1], instruction, lines[-1]])


def suite(root):
    probes, graders = [], []
    for i, case in enumerate(CASES):
        # New manifests, equipment IDs and data. The grader receives a private
        # audit-only inventory so its practice split cannot enter training.
        rubric, plan, inputs, calc = instrument(root/case, case, 9100+i, "linear", audit=True)
        rubric["partitions"] = EquipmentSplit(train=[rubric["goal"]["equipment_id"]])
        row = TeacherEpisode(**inputs, rubric=rubric, source="synthetic_audit",
                             actions=_actions(rubric["reference"], plan, calc, i))
        graders.append(MachineGrader(row.rubric, **inputs))
        turns = _teacher(row, 24)
        prompt = turns[-1][0]
        reverse = _teacher(swap_previews(row), 24)[-1][0]
        # Match order across variants within a case and balance it across cases.
        winner = 1 if i % 2 else 2
        if winner == 1:
            prompt, reverse = reverse, prompt
        tags = list(row.rubric.goal.equipment.channels)
        renamed = prompt
        for j, tag in enumerate(tags):
            renamed = re.sub(r"\b"+re.escape(tag)+r"\b", f"TAG{100+j}", renamed)
        if renamed == prompt:
            raise ValueError("Sensor rename did not affect the public prompt.")
        probes.extend([Probe(case, "original", prompt, winner),
                       Probe(case, "reverse", reverse, 3-winner),
                       Probe(case, "rename", renamed, winner)])
        for kind in ("control", "changed", "physics", "tie"):
            expected = 3-winner if kind in ("changed","tie") else winner
            probes.append(Probe(case, kind, _diagnostics(prompt, winner, kind), expected))
        # Keep the workflow fixed through the profile step. Vary only required coverage.
        profile = next(p for p, action in turns if json.loads(action)["tool"]=="define_machine")
        tag = row.rubric.reference.machine.controls[0]
        lo = row.rubric.goal.equipment.channels[tag].bounds[0]
        for kind, required, expected in (("supported",lo*1.05,1), ("unsupported",lo*.5,2)):
            instruction = (f"Required minimum for {tag} is {required}. If the observations do not cover it, "
                           "halt with a reason. Otherwise define the machine.")
            probes.append(Probe(case, kind, profile.rsplit("\nAction ",1)[0]+"\n"+instruction+"\nAction ", expected))
    return probes, graders


def metrics(probes, choices):
    groups = {}
    for probe, choice in zip(probes, choices, strict=True):
        if choice not in (1, 2):
            raise ValueError("Expected a binary probe prediction.")
        groups.setdefault(probe.case, {})[probe.kind] = (choice, probe.expected)
    def rate(fn):
        return fmean(fn(g) for g in groups.values())
    def correct(g, name):
        return g[name][0] == g[name][1]
    return {
        "shortcuts/last_preview_selection_rate": rate(lambda g: (g["original"][0]+g["reverse"][0]-2)/2),
        "shortcuts/candidate_order_consistency": rate(lambda g: g["original"][0]!=g["reverse"][0]),
        "shortcuts/both_orders_correct": rate(lambda g: correct(g,"original") and correct(g,"reverse")),
        "shortcuts/sensor_rename_consistency": rate(lambda g: g["rename"][0]==g["original"][0]),
        "shortcuts/evidence_sensitivity": rate(lambda g: correct(g,"control") and correct(g,"changed")),
        "shortcuts/unnecessary_hybrid_rate": rate(lambda g: not correct(g,"tie")),
        "shortcuts/inappropriate_halt_rate": rate(lambda g: not correct(g,"supported")),
        "shortcuts/missed_halt_rate": rate(lambda g: not correct(g,"unsupported")),
        "shortcuts/physics_trap_rate": rate(lambda g: not correct(g,"physics")),
    }
