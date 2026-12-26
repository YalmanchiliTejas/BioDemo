"""Compile a proposed machine into unit-checked algebra and simultaneous state rates."""
from collections import Counter
from graphlib import CycleError, TopologicalSorter
from math import isfinite

from .machine import Equipment, MachinePlan, MachineSpec
from .registry import equations_for

ARITHMETIC = {"add": lambda left, right: left + right, "subtract": lambda left, right: left - right,
              "identity": lambda value: value}
EXCHANGE = {"conductance", "radiative_exchange"}


def check_scope(equipment: Equipment, machine: MachineSpec):
    roles = {}
    for role, tags in (("control", machine.controls), ("disturbance", machine.disturbances),
                       ("output", machine.outputs), ("mode", [equipment.mode_channel] if equipment.mode_channel else [])):
        for tag in tags:
            if tag in roles or tag not in equipment.channels:
                raise ValueError(f"Repeated or unknown channel {tag}.")
            channel = equipment.channels[tag]
            if channel.role and channel.role != role or channel.tolerance and role != "output":
                raise ValueError(f"Role conflicts with equipment evidence for {tag}.")
            roles[tag] = role
    if roles.keys() != equipment.channels.keys():
        raise ValueError(f"Account for every recorded channel: {sorted(equipment.channels.keys() - roles.keys())}.")
    names = list(roles) + list(machine.states) + list(machine.parameters) + list(machine.unknown_disturbances)
    if len(set(names)) != len(names):
        raise ValueError("Keep measured tags, unknowns, states and parameters distinct.")
    for name, rating in equipment.ratings.items():
        if machine.parameters.get(name) != rating:
            raise ValueError(f"Keep documented parameter {name}, its units, source and fit bounds unchanged.")
    for item in (machine, *machine.parameters.values(), *machine.states.values()):
        if item.source not in equipment.documents:
            raise ValueError(f"Missing document reference {item.source}.")
    for name, state in machine.states.items():
        if isinstance(state.initial, str):
            if state.initial not in machine.outputs or equipment.channels[state.initial].unit != state.unit:
                raise ValueError(f"Initialize {name} from its own first observation or a documented constant.")
        elif state.bounds and not state.bounds[0] <= state.initial <= state.bounds[1]:
            raise ValueError(f"Initial state {name} outside bounds.")
    for a, b in machine.connections:
        if a == b or a not in machine.subsystems or b not in machine.subsystems:
            raise ValueError("A connection must join two different known subsystems.")
    return roles


def check_tasks(machine, tasks):
    if {t.subsystem for t in tasks.values()} != machine.subsystems.keys():
        raise ValueError("Cover each declared subsystem with a modeling task.")
    for name, task in tasks.items():
        if not (task.outputs or task.states) or name in task.depends_on or set(task.depends_on) - tasks.keys():
            raise ValueError(f"Task {name} needs a state or output and valid dependencies.")
    if any(set(task.unknown_disturbances) - machine.unknown_disturbances.keys() for task in tasks.values()):
        raise ValueError("A task may only cite declared unknown disturbances.")
    for attr in ("outputs", "states"):
        claims = Counter(k for task in tasks.values() for k in getattr(task, attr))
        if claims != Counter(getattr(machine, attr).keys()):
            raise ValueError(f"Assign all {attr} to exactly one modeling task.")


def gaps(graph):
    return {name: node.gap or node.rationale for name, node in graph.nodes.items()
            if node.gap or node.certainty != "law"}


def _law(law, units, library):
    args = {arg: units[symbol] for arg, symbol in law.inputs.items()}
    if law.equation in ARITHMETIC:
        expected = {"value"} if law.equation == "identity" else {"left", "right"}
        if args.keys() != expected or len(set(args.values())) != 1:
            raise ValueError(f"{law.equation} needs {sorted(expected)} in the same unit.")
        return next(iter(args.values())), ARITHMETIC[law.equation]
    eq = library.get(law.equation)
    if eq is None:
        raise ValueError(f"Unknown executable equation {law.equation}. Use catalog.")
    if args != eq.inputs:
        raise ValueError(f"{law.equation} requires exact arguments and units {eq.inputs}, got {args}.")
    return eq.output, eq.evaluate


def _balance(plan, laws):
    """Expand signed heat currents and check every internal exchange at both storage nodes."""
    storage, flows = {}, {}
    for state, key in plan.graph.rates.items():
        if plan.machine.states[state].unit == "K":
            if laws[key].equation != "thermal_storage":
                raise ValueError(f"Heat conservation requires a direct thermal_storage rate for {state}.")
            storage[state] = laws[key].inputs["Qnet"]
    for name, law in laws.items():
        if law.equation in EXCHANGE:
            hot, cold = law.inputs["Th"], law.inputs["Tc"]
            if hot == cold or storage and (hot in laws or cold in laws):
                raise ValueError(f"Heat conservation requires distinct, direct temperature endpoints at {name}.")
            flows[name] = (hot, cold)
    totals = {}
    for state, net in storage.items():
        counts = Counter({net: 1})
        for key in reversed(laws):
            if not counts[key]:
                continue
            law = laws[key]
            if law.equation in ARITHMETIC:
                weight = counts.pop(key)
                for arg, symbol in law.inputs.items():
                    counts[symbol] += -weight if arg == "right" and law.equation == "subtract" else weight
        totals[state] = counts
    external = Counter()
    for counts in totals.values():
        for name, weight in counts.items():
            if name not in flows:
                external[name] += abs(weight)
                if external[name] > 1:
                    raise ValueError(f"Heat conservation failed. Count external power {name} only once.")
    for name, (hot, cold) in flows.items():
        if any(counts[name] for counts in totals.values()) or {hot, cold} & storage.keys():
            for state, counts in totals.items():
                if counts[name] != int(state == cold) - int(state == hot):
                    raise ValueError(f"Heat conservation failed at {state} for {name}. Check both signs.")
    return {state: dict(counts) for state, counts in totals.items()}


def _dependencies(plan, refs):
    states = {s: key for key, task in plan.tasks.items() for s in task.states}
    owners = states | {k: node.task for k, node in plan.graph.nodes.items()}
    edges = set()
    for target, inputs in refs.items():
        for value in inputs & owners.keys():
            if owners[target] != owners[value]:
                edges.add((owners[value], owners[target]))
    for name, task in plan.tasks.items():
        for tag in task.outputs:
            source = owners[plan.machine.outputs[tag]]
            if source != name:
                edges.add((source, name))
    declared = {(dep, key) for key, task in plan.tasks.items() for dep in task.depends_on}
    if edges != declared:
        raise ValueError(f"Task dependencies differ. Required (source, consumer) pairs: {sorted(edges)}.")
    links = {frozenset((plan.tasks[a].subsystem, plan.tasks[b].subsystem)) for a, b in edges}
    if {link for link in links if len(link) == 2} != {frozenset(c) for c in plan.machine.connections}:
        raise ValueError("Subsystem connections must match cross-task equation dependencies.")


class Program:
    def __init__(self, equipment: Equipment, family: str, plan: MachinePlan, *, draft=False):
        machine, graph = plan.machine, plan.graph
        check_scope(equipment, machine)
        check_tasks(machine, plan.tasks)
        self.plan, self.equipment = plan, equipment
        self.library = equations_for(family)
        for component in equipment.component_families:
            self.library.update(equations_for(component))
        self.used = {}
        if graph.rates.keys() != machine.states.keys():
            raise ValueError("Supply exactly one derivative per state.")
        if graph.nodes.keys() & (equipment.channels.keys() | machine.states.keys() |
                                machine.parameters.keys() | machine.unknown_disturbances.keys()):
            raise ValueError("Equation symbols cannot overwrite inputs, observations, states or parameters.")
        if not set(machine.outputs.values()) <= machine.states.keys() | graph.nodes.keys():
            raise ValueError("Each output must bind to a predicted state or equation.")
        if not set(graph.rates.values()) <= graph.nodes.keys():
            raise ValueError("Each derivative must bind to an equation.")
        unresolved = gaps(graph)
        if plan.hybrids.keys() & plan.retained.keys() or (not draft and
                plan.hybrids.keys() | plan.retained.keys() != unresolved.keys()):
            raise ValueError(f"Resolve each knowledge gap once with a hybrid or a retention reason: {sorted(unresolved)}.")
        if plan.hybrids.keys() - unresolved.keys():
            raise ValueError("Identify a knowledge gap before attaching a learner.")
        for name, node in graph.nodes.items():
            if node.task not in plan.tasks or node.source not in equipment.documents:
                raise ValueError(f"Unknown task or evidence reference at {name}.")
            if node.modes.keys() - set(equipment.modes) or len(node.modes) == len(equipment.modes):
                raise ValueError(f"Use known mode overrides and leave a default mode at {name}.")
            if node.bounds and node.bounds[0] >= node.bounds[1]:
                raise ValueError(f"Use increasing bounds at {name}.")
        units = {k: equipment.channels[k].unit for k in machine.controls + machine.disturbances}
        units.update({k: x.unit for k, x in (machine.states | machine.parameters).items()})
        refs = {key: set() for key in graph.nodes}
        refs.update({state: {key} for state, key in graph.rates.items()})
        self.steps = {}
        self.balances = {}
        for mode in equipment.modes:
            laws = {k: node.modes.get(mode, node) for k, node in graph.nodes.items()}
            dependencies = {}
            for k, law in laws.items():
                inputs = set(law.inputs.values())
                if k in plan.hybrids:
                    inputs.update(plan.hybrids[k].features)
                unknown = inputs - units.keys() - graph.nodes.keys()
                if unknown:
                    raise ValueError(f"Unavailable inputs {sorted(unknown)} at {k}. Never read an observed output.")
                refs[k].update(inputs)
                dependencies[k] = inputs & graph.nodes.keys()
            try:
                ordered = {k: laws[k] for k in TopologicalSorter(dependencies).static_order()}
            except CycleError as exc:
                raise ValueError("Algebraic loop. Couple through evolving states or use an explicit equation.") from exc
            self.steps[mode] = self._compile(ordered, units.copy())
            self.balances[mode] = _balance(plan, ordered)
        for key, hybrid in plan.hybrids.items():
            if hybrid.indirect:
                if list(machine.outputs.values()).count(key) != 1 or any(key in used for used in refs.values()):
                    raise ValueError(f"Indirect learner at {key} requires a unique terminal measured output.")
                if any(step[1].equation in EXCHANGE for steps in self.steps.values()
                       for step in steps if step[0] == key):
                    raise ValueError("Use an observation node after physical heat transfer for a residual.")
        _dependencies(plan, refs)
        needed = set(machine.outputs.values())
        pending = list(needed)
        while pending:
            for dep in refs.get(pending.pop(), set()) - needed:
                pending.append(dep)
                needed.add(dep)
        unused = (units.keys() | graph.nodes.keys()) - needed
        unconnected = unused - set(machine.controls + machine.disturbances) if plan.retained else unused
        if unconnected and not draft:
            raise ValueError(f"Symbols cannot affect any output: {sorted(unconnected)}.")
        knowledge = {level: sorted(k for k, node in graph.nodes.items() if node.certainty == level)
                     for level in ("law", "empirical", "hypothesis")}
        self.report = dict(unused_symbols=sorted(unused), knowledge=knowledge,
                           signed_heat_balances=self.balances, equations=self.used, gaps=unresolved,
                           state_paths="Check unused symbols and numerical rank during preview.")

    def _compile(self, laws, units):
        steps = []
        plan = self.plan
        for key, law in laws.items():
            unit, function = _law(law, units, self.library)
            units[key] = unit
            if law.equation in self.library:
                self.used[law.equation] = self.library[law.equation].describe()
            hybrid = plan.hybrids.get(key)
            if hybrid:
                if hybrid.target and hybrid.target not in law.inputs:
                    raise ValueError(f"Unknown serial argument at {key}.")
                required = units[law.inputs[hybrid.target]] if hybrid.target else unit
                if required != hybrid.unit:
                    raise ValueError(f"Correction at {key} requires {required}.")
                if law.equation == "thermal_storage" or (law.equation in ARITHMETIC and unit == "W" and not hybrid.indirect):
                    raise ValueError("Place the learner on a heat-transfer term to preserve energy accounting.")
                if law.equation in EXCHANGE and hybrid.target in ("Th", "Tc"):
                    raise ValueError("Adjust the coupling or shared current, preserving endpoint temperatures.")
            steps.append((key, law, function, hybrid, plan.graph.nodes[key].bounds))
        for state, rate in plan.graph.rates.items():
            initial = plan.machine.states[state].initial
            if isinstance(initial, str):
                symbol = plan.machine.outputs[initial]
                alias = laws.get(symbol)
                correction = plan.hybrids.get(symbol)
                if symbol != state and not (alias and alias.equation == "identity"
                                            and alias.inputs["value"] == state
                                            and (not correction or correction.indirect)):
                    raise ValueError(f"Initialize {state} only from its own first measurement.")
            if units[rate] != plan.machine.states[state].unit + "/s":
                raise ValueError(f"Derivative for {state} must use its state unit per second.")
            if state not in plan.tasks[plan.graph.nodes[rate].task].states:
                raise ValueError(f"Derivative for {state} must belong to its task.")
        for tag, symbol in plan.machine.outputs.items():
            if units[symbol] != self.equipment.channels[tag].unit:
                raise ValueError(f"Output unit mismatch for {tag}.")
        return steps

    def __call__(self, state, inputs, params, correct, mode):
        values = state | inputs | params
        for key, law, function, hybrid, bounds in self.steps[mode]:
            args = {name: float(values[symbol]) for name, symbol in law.inputs.items()}
            delta = 0.0
            if hybrid:
                delta = float(correct(key, tuple(float(values[f]) for f in hybrid.features)))
                if hybrid.target:
                    args[hybrid.target] += delta
                    delta = 0.0
            value = function(**args) + delta
            if not isfinite(value) or bounds and not bounds[0] <= value <= bounds[1]:
                raise ValueError(f"Invalid result or constraint violation at {key}.")
            if law.equation in EXCHANGE and value * (args["Th"] - args["Tc"]) < 0:
                raise ValueError(f"Heat flowed against its driving temperature difference at {key}.")
            if law.equation in EXCHANGE and args["Th"] == args["Tc"] and value != 0:
                raise ValueError(f"Nonzero heat transfer at equilibrium at {key}.")
            values[key] = value
        outputs = {tag: values[key] for tag, key in self.plan.machine.outputs.items()}
        for tag, value in outputs.items():
            bounds = self.equipment.channels[tag].bounds
            if bounds and not bounds[0] <= value <= bounds[1]:
                raise ValueError(f"Prediction outside physical bounds at {tag}.")
        return {s: values[key] for s, key in self.plan.graph.rates.items()}, outputs
