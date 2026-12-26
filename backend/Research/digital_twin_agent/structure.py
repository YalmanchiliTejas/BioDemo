"""Machine structure inferred from the submitted graph and checked against private evidence."""
from collections import Counter

from pydantic import Field, model_validator
from sievance_calibration.data import Contract, Identifier

from .machine import Equipment, MachinePlan, Positive


def unlabeled(equipment: Equipment):
    """Mode codes are acquisition metadata. Neither classes nor scoring limits are public."""
    return equipment.model_copy(update={"channels": {
        k: v.model_copy(update={"role": None, "tolerance": None})
        for k, v in equipment.channels.items()
    }})


class StateLabel(Contract):
    unit: Identifier
    measured_by: tuple[Identifier, ...] = ()
    latent: Identifier | None = None

    @model_validator(mode="after")
    def anchor(self):
        if bool(self.measured_by) == bool(self.latent) or len(set(self.measured_by)) != len(self.measured_by):
            raise ValueError("Identify a state by measured tags or a latent quantity ID.")
        return self

    def signature(self):
        return self.unit, tuple(sorted(self.measured_by)), self.latent


class Submodel(Contract):
    controls: tuple[Identifier, ...]
    disturbances: tuple[Identifier, ...]
    states: tuple[StateLabel, ...]
    outputs: tuple[Identifier, ...]
    unknown_disturbances: tuple[Identifier, ...] = ()

    @model_validator(mode="after")
    def unique(self):
        for tags in (self.controls, self.disturbances, self.outputs, self.unknown_disturbances):
            if len(set(tags)) != len(tags):
                raise ValueError("Duplicate submodel tag.")
        if not self.states and not self.outputs:
            raise ValueError("A submodel needs a state or output.")
        return self


def describe_structure(plan: MachinePlan):
    """Compute direct dependencies at each boundary from laws, mode overrides and learned terms."""
    m = plan.machine
    parts = {}
    for part in m.subsystems:
        owners = {k for k, task in plan.tasks.items() if task.subsystem == part}
        outputs = [tag for k in owners for tag in plan.tasks[k].outputs]
        unknown = {tag for k in owners for tag in plan.tasks[k].unknown_disturbances}
        inputs = set()
        for key, node in plan.graph.nodes.items():
            if node.task in owners:
                for law in (node, *node.modes.values()):
                    inputs.update(law.inputs.values())
                if key in plan.hybrids:
                    inputs.update(plan.hybrids[key].features)
        states = []
        for name in sorted(s for k in owners for s in plan.tasks[k].states):
            probes = []
            for tag, symbol in m.outputs.items():
                # An unmodified identity observation is equivalent to a direct state binding.
                seen = set()
                while symbol in plan.graph.nodes and symbol not in seen:
                    seen.add(symbol)
                    node = plan.graph.nodes[symbol]
                    if node.equation != "identity" or node.modes:
                        break
                    symbol = node.inputs["value"]
                if symbol == name:
                    probes.append(tag)
            states.append(StateLabel(unit=m.states[name].unit, measured_by=sorted(probes),
                                     latent=None if probes else name))
        parts[part] = Submodel(controls=sorted(inputs.intersection(m.controls)),
                               disturbances=sorted(inputs.intersection(m.disturbances)),
                               states=states, outputs=sorted(outputs), unknown_disturbances=sorted(unknown))
    return parts


class StructureKey(Contract):
    """Trusted dataset annotation. Never place this object in a tool observation."""
    equipment_id: Identifier
    equipment_revision: Identifier
    submodels: dict[Identifier, Submodel] = Field(min_length=1)
    tolerances: dict[Identifier, Positive] = Field(min_length=1)

    def checked_equipment(self, goal):
        if (self.equipment_id, self.equipment_revision) != (goal.equipment_id, goal.equipment_revision):
            raise ValueError("Structure key belongs to another equipment identity or revision.")
        equipment = goal.equipment
        roles = {equipment.mode_channel: "mode"} if equipment.mode_channel else {}
        probes, latent, unknown = set(), set(), set()
        for part in self.submodels.values():
            for role, tags in (("control", part.controls), ("disturbance", part.disturbances),
                               ("output", part.outputs)):
                for tag in tags:
                    if tag in roles and (role == "output" or roles[tag] != role):
                        raise ValueError("Conflicting roles or duplicate output ownership.")
                    roles[tag] = role
            unknown.update(part.unknown_disturbances)
            for state in part.states:
                if state.latent:
                    if state.latent in latent:
                        raise ValueError("Duplicate latent state.")
                    latent.add(state.latent)
                for tag in state.measured_by:
                    if (tag in probes or tag not in self.tolerances or tag not in equipment.channels
                            or equipment.channels[tag].unit != state.unit):
                        raise ValueError("Bad state measurement or unit in structure key.")
                    probes.add(tag)
        if (roles.keys() != equipment.channels.keys() or (latent | unknown) & roles.keys() or unknown & latent
                or self.tolerances.keys() != {k for k, role in roles.items() if role == "output"}):
            raise ValueError("Cover all measured tags and supply exactly the output tolerances.")
        channels = {}
        for tag, channel in equipment.channels.items():
            if (channel.role and channel.role != roles[tag] or
                    channel.tolerance is not None and channel.tolerance != self.tolerances.get(tag)):
                raise ValueError("Legacy inventory and private structure key disagree.")
            channels[tag] = channel.model_copy(update={"role": roles[tag], "tolerance": self.tolerances.get(tag)})
        return equipment.model_copy(update={"channels": channels})

    def compare(self, plan):
        actual = describe_structure(plan)
        expected = list(self.submodels.values())
        machine = plan.machine
        checks = dict(
            controls=set(machine.controls) == {k for p in expected for k in p.controls},
            disturbances=(set(machine.disturbances) == {k for p in expected for k in p.disturbances}
                          and set(machine.unknown_disturbances) == {k for p in expected for k in p.unknown_disturbances}),
            outputs=machine.outputs.keys() == self.tolerances.keys(),
            states=Counter(s.signature() for p in actual.values() for s in p.states) ==
                   Counter(s.signature() for p in expected for s in p.states))
        details = {}
        # Match by sensor ownership so renaming a task, observed state or subsystem is harmless.
        remaining = dict(actual)
        for name, part in self.submodels.items():
            match = next((k for k, p in remaining.items() if set(p.outputs) == set(part.outputs)
                          and (p.outputs or k == name)), None)
            proposed = remaining.pop(match) if match is not None else None
            details[name] = dict(
                controls=bool(proposed and set(part.controls) == set(proposed.controls)),
                disturbances=bool(proposed and set(part.disturbances) == set(proposed.disturbances)
                                  and set(part.unknown_disturbances) == set(proposed.unknown_disturbances)),
                outputs=proposed is not None,
                states=bool(proposed and Counter(s.signature() for s in part.states) ==
                            Counter(s.signature() for s in proposed.states)))
        for k in checks:
            checks[k] = checks[k] and not remaining and all(row[k] for row in details.values())
        return dict(passed=all(checks.values()), groups=checks, submodels=details)
