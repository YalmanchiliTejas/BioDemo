"""Reorder complete proposals and keep the same winning design in a fresh release."""
from collections import defaultdict
from hashlib import sha256


def proposals(row):
    return [a for a in row.actions if a["tool"] == "propose_hybrid"]


def swap_previews(row):
    actions = row.model_copy(deep=True).actions
    if len(proposals(row)) != 2 or actions[-1]["tool"] != "submit":
        raise ValueError("Expected a pair of model proposals.")
    # A constant calibration changes the machine itself. Move its declaration,
    # tasks and graph with it. Preserve the positions of diagnostics and tools.
    for tool in ("define_machine", "define_modeling_tasks", "propose_equations", "propose_hybrid"):
        indexes = [i for i, a in enumerate(actions) if a["tool"] == tool]
        if len(indexes) == 2:
            i, j = indexes
            actions[i], actions[j] = actions[j], actions[i]
        elif len(indexes) != 1:
            raise ValueError("Unexpected teacher workflow.")
    actions[-1]["preview_id"] = 3 - actions[-1]["preview_id"]
    return row.model_copy(update={"actions": actions})


def balanced(rows):
    """Keep order, count, and manifests fixed. Balance paired wins within each stratum."""
    groups = defaultdict(list)
    result = list(rows)
    for index, row in enumerate(result):
        plans = proposals(row)
        if len(plans) == 2:
            winner = plans[row.actions[-1]["preview_id"] - 1]
            kind = tuple(sorted(h["learner"] for h in winner["hybrids"].values()))
            groups[(row.rubric.archetype, kind)].append(index)
    position = 1
    for key in sorted(groups):
        for index in sorted(groups[key], key=lambda i: sha256(result[i].manifest_id.encode()).digest()):
            if result[index].actions[-1]["preview_id"] != position:
                result[index] = swap_previews(result[index])
            position = 3 - position
    return result
