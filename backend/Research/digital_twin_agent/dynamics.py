"""Fit all components against one causal trajectory per run. Time is in seconds."""
from __future__ import annotations

from collections import defaultdict
from math import isfinite, sqrt, tanh
from statistics import fmean
from typing import Annotated

import numpy as np
from pydantic import Field, FiniteFloat
from scipy.integrate import solve_ivp
from scipy.optimize import least_squares
from sievance_calibration.data import Contract, Identifier

from .fit_meter import metered

from .machine import MachinePlan, Series
from .residuals import ResidualModel


class Correction(Contract):
    center: tuple[FiniteFloat, ...]
    scale: tuple[Annotated[FiniteFloat, Field(gt=0)], ...]
    weights: tuple[FiniteFloat, ...]

    def predict(self, hybrid, features):
        z = tuple((x - c) / s for x, c, s in zip(features, self.center, self.scale, strict=True))
        if hybrid.learner == "quadratic":
            z += tuple(x*x for x in z)
        elif hybrid.learner == "tanh":
            z = tuple(map(tanh, z))
        value = sum(w*x for w, x in zip(self.weights, (1., *z), strict=True))
        if not isfinite(value):
            raise ValueError("Non-finite hybrid correction.")
        return hybrid.limit * tanh(value) if hybrid.limit is not None else value

    def predict_with_uncertainty(self, hybrid, features):
        return self.predict(hybrid, features), None

    def serialize_bounds(self, hybrid):
        return dict(unit=hybrid.unit, limit=hybrid.limit, lower=-hybrid.limit if hybrid.limit else None,
                    upper=hybrid.limit, uncertainty="unavailable")


class Fitted(Contract):
    parameters: dict[Identifier, FiniteFloat]
    corrections: dict[Identifier, Correction | ResidualModel]

    def check(self, plan):
        if self.parameters.keys() != plan.machine.parameters.keys() or self.corrections.keys() != plan.hybrids.keys():
            raise ValueError("Frozen parameter or correction names differ from the plan.")
        for name, value in self.parameters.items():
            spec = plan.machine.parameters[name]
            lo, hi = spec.fit_bounds or (spec.value, spec.value)
            if not lo <= value <= hi:
                raise ValueError(f"Frozen value for {name} violates the parameter specification.")
        for node, correction in self.corrections.items():
            hybrid = plan.hybrids[node]
            n = len(hybrid.features)
            if hybrid.indirect != isinstance(correction, ResidualModel):
                raise ValueError("Frozen correction training route differs from the design.")
            if hybrid.indirect:
                if (hybrid.learner != correction.family or hybrid.limit != correction.limit
                        or hybrid.unit != correction.unit or len(correction.center) != n):
                    raise ValueError("Frozen residual model differs from the selected design.")
                continue
            if (len(correction.center) != n or len(correction.scale) != n
                    or len(correction.weights) != _width(hybrid)):
                raise ValueError(f"Frozen correction for {node} differs from the proposed learner.")


def _width(hybrid):
    return 1 + len(hybrid.features) * (2 if hybrid.learner == "quadratic" else 1)


def _initial(machine, run):
    return {name: run.values[s.initial][0] if isinstance(s.initial, str) else s.initial
            for name, s in machine.states.items()}


def _trajectory(machine, program, run, params, correct, *, initial=None, record=None):
    """Sample sensors at each tick and hold exogenous signals through the next interval."""
    state = _initial(machine, run) if initial is None else initial
    keys = tuple(machine.states)
    outputs = {tag: [] for tag in machine.outputs}

    def check(values):
        for name, value in values.items():
            bounds = machine.states[name].bounds
            if not isfinite(value) or (bounds and not bounds[0] <= value <= bounds[1]):
                raise ValueError(f"State {name} outside its physical bounds.")

    for i, time in enumerate(run.times):
        check(state)
        inputs = {tag: run.values[tag][i] for tag in (*machine.controls, *machine.disturbances)}
        mode = run.modes[i]
        _, predicted = program(state, inputs, params, record or correct, mode)
        for tag in outputs:
            if not isfinite(predicted[tag]):
                raise ValueError(f"Non-finite prediction for {tag}.")
            outputs[tag].append(predicted[tag])
        if not keys or i == len(run.times) - 1:
            continue

        calls = 0

        def rhs(_, vector):
            nonlocal calls
            calls += 1
            if calls > 2000:
                raise ValueError("Integration budget exceeded. Check time units and stiffness.")
            current = dict(zip(keys, vector.tolist(), strict=True))
            rates, _ = program(current, inputs, params, correct, mode)
            if not all(isfinite(rates[k]) for k in keys):
                raise ValueError("Non-finite state derivative.")
            return [rates[k] for k in keys]

        solution = solve_ivp(rhs, (time, run.times[i+1]), [state[k] for k in keys], rtol=1e-8, atol=1e-10)
        if not solution.success:
            raise ValueError("Coupled integration failed. Check equation domains and time scales.")
        for column in solution.y.T[1:]:
            state = dict(zip(keys, column.tolist(), strict=True))
            check(state)
    return outputs


def _zero(node, features):
    return 0.


def _predict(plan, program, run, fitted, **options):
    def correct(node, features):
        return fitted.corrections[node].predict(plan.hybrids[node], features)

    return _trajectory(plan.machine, program, run, fitted.parameters, correct, **options)


def _start(machine, tag):
    return int(any(state.initial == tag for state in machine.states.values()))


def _summarize(machine, runs, predict):
    # A long batch must not outvote a short one. Average per-run statistics within each mode.
    metrics = defaultdict(lambda: defaultdict(list))
    for run in runs:
        predictions = predict(run)
        for tag in machine.outputs:
            errors = defaultdict(list)
            for i in range(_start(machine, tag), len(run.times)):
                residual = predictions[tag][i] - run.values[tag][i]
                errors[None].append(residual)
                interval = i-1 if i and machine.outputs[tag] in machine.states else i
                errors[run.modes[interval]].append(residual)
            for mode, values in errors.items():
                rmse = sqrt(fmean(e*e for e in values))
                if not isfinite(rmse):
                    raise ValueError("Non-finite prediction error.")
                metrics[mode][tag].append((rmse, fmean(values)))

    def aggregate(by_tag):
        return {key: {tag: fmean(pair[i] for pair in pairs) for tag, pairs in by_tag.items()}
                for i, key in enumerate(("rmse", "bias"))}

    by_output = metrics.pop(None)
    total = aggregate(by_output)
    total["batch_rmse"] = {tag: [pair[0] for pair in scores] for tag, scores in by_output.items()}
    total["by_mode"] = {mode: aggregate(scores) for mode, scores in metrics.items()}
    total["interval_modes"] = sorted({mode for run in runs for mode in run.modes[:-1]})
    return total


def score_machine(plan: MachinePlan, program, runs: list[Series], fitted: Fitted) -> dict:
    """Replay the frozen model. For hybrids isolate the effect of disabling learned terms."""
    fitted.check(plan)
    report = _summarize(plan.machine, runs, lambda run: _predict(plan, program, run, fitted))
    if plan.hybrids:
        baseline = _summarize(plan.machine, runs, lambda run: _trajectory(
            plan.machine, program, run, fitted.parameters, _zero))
        report["physics_rmse"] = baseline["rmse"]
    return report


def _normalization(plan, program, training, params):
    # Fit feature transforms once on the nominal training trajectory, including predicted states.
    samples = defaultdict(list)

    def collect(node, features):
        samples[node].append(features)
        return 0.

    if plan.hybrids:
        for run in training:
            _trajectory(plan.machine, program, run, params, _zero, record=collect)
    result = {}
    for node, hybrid in plan.hybrids.items():
        if not samples[node]:
            raise ValueError(f"No training support for {node}.")
        x = np.asarray(samples[node], dtype=float)
        center, scale = x.mean(axis=0), x.std(axis=0)
        if np.any(scale <= np.finfo(float).eps * np.maximum(1, abs(center))):
            raise ValueError(f"No training variation for a feature of {node}.")
        result[node] = Correction(center=center, scale=scale, weights=(0.,)*_width(hybrid))
    return result


def _rank(matrix, label):
    if not np.isfinite(matrix).all():
        raise ValueError(f"Invalid {label} sensitivities.")
    norms = np.linalg.norm(matrix, axis=0)
    normalized = matrix / np.where(norms > 0, norms, 1)
    singular = np.linalg.svd(normalized, compute_uv=False)
    # Local numerical check only. Differences below solver precision cannot establish independence.
    rank = int(np.sum(singular > singular[0] * 1e-6))
    if rank < len(norms):
        raise ValueError(f"Rank-deficient {label} on training runs ({rank}/{len(norms)}).")
    return dict(rank=rank, columns=len(norms), condition_number=float(singular[0] / singular[-1]))


def _jacobian(residuals, vector, limits):
    """Take one-sided differences at physical boundaries. A penalty isn't evidence of sensitivity."""
    columns = []
    for i, (lo, hi) in enumerate(limits):
        x = vector[i]
        step = min(np.cbrt(np.finfo(float).eps) * max(1., abs(x)), (hi-lo)/3)
        probes = []
        for value in (x-step, x+step):
            if lo <= value <= hi and value != x:
                trial = vector.copy()
                trial[i] = value
                try:
                    probes.append((value, residuals(trial)))
                except (ArithmeticError, ValueError):
                    continue
        if not probes:
            raise ValueError("Cannot probe sensitivity inside the physical domain. Review the bounds.")
        if len(probes) == 1:
            probes.append((x, residuals(vector)))
        (a, first), (b, second) = probes
        columns.append((second-first)/(b-a))
    return np.column_stack(columns)


def _observability(plan, program, training, fitted, scales):
    """Perturb each initial state independently. Ask whether later measurements distinguish it."""
    machine = plan.machine
    if not machine.states:
        return {"rank": 0, "columns": 0}
    limits = [state.bounds or (-np.inf, np.inf) for state in machine.states.values()]
    sensitivities = []
    for run in training:
        def readings(vector):
            state = dict(zip(machine.states, vector.tolist(), strict=True))
            predicted = _predict(plan, program, run, fitted, initial=state)
            return np.array([y/scales[tag] for tag in machine.outputs for y in predicted[tag][_start(machine, tag):]])

        initial = np.array(list(_initial(machine, run).values()), dtype=float)
        sensitivities.append(_jacobian(readings, initial, limits))
    return _rank(np.vstack(sensitivities), "initial-state observability")


@metered
def fit_machine(plan: MachinePlan, program, training: list[Series], scales: dict[str, float]) -> tuple[Fitted, dict]:
    """Jointly estimate variable physical parameters and all learned corrections from training only."""
    machine = plan.machine
    if any(h.indirect for h in plan.hybrids.values()):
        raise ValueError("Use the validation-gated selection path for indirect corrections.")
    if set(scales) != set(machine.outputs) or not all(isfinite(v) and v > 0 for v in scales.values()):
        raise ValueError("Require a positive training loss scale per output.")
    params = {k: p.value for k, p in machine.parameters.items()}
    free = {k: p.fit_bounds for k, p in machine.parameters.items() if p.fit_bounds}
    normal = _normalization(plan, program, training, params)
    initial = [params[k] for k in free]
    limits = list(free.values())
    for c in normal.values():
        initial.extend(c.weights)
        limits.extend([(-1e6, 1e6)] * len(c.weights))

    def unpack(vector):
        adjusted = params | dict(zip(free, vector[:len(free)], strict=True))
        start = len(free)
        corrections = {}
        for k, c in normal.items():
            end = start + len(c.weights)
            corrections[k] = Correction(center=c.center, scale=c.scale, weights=vector[start:end])
            start = end
        return Fitted(parameters=adjusted, corrections=corrections)

    def residuals(vector):
        model = unpack(vector)
        result = []
        for run in training:
            predictions = _predict(plan, program, run, model)
            for tag, predicted in predictions.items():
                start = _start(machine, tag)
                weight = 1 / (scales[tag] * sqrt(len(run.times)-start))
                observed = run.values[tag][start:]
                result.extend((a-b)*weight for a, b in zip(predicted[start:], observed, strict=True))
        return np.asarray(result)

    fitted = unpack(initial)
    identification = {"rank": 0, "columns": 0}
    if initial:
        base = residuals(initial)
        if len(base) < len(initial):
            raise ValueError("Too few training observations for the proposed model.")

        def objective(vector):
            try:
                return residuals(vector)
            except (ArithmeticError, ValueError):
                # A trial step can leave the domain even when the final solution is feasible.
                return np.full_like(base, 1e6 * max(1., float(np.max(abs(base)))))

        solution = least_squares(objective, initial, bounds=tuple(zip(*limits)),
                                 jac=lambda x: _jacobian(residuals, x, limits),
                                 x_scale="jac", max_nfev=100)
        if not solution.success:
            raise ValueError("Coupled fit did not converge.")
        fitted = unpack(solution.x)
        identification = _rank(solution.jac, "joint fit")
        identification["at_bound"] = [k for k, flag in zip(free, solution.active_mask) if flag]
    return fitted, dict(identifiability=identification,
                        observability=_observability(plan, program, training, fitted, scales),
                        training=score_machine(plan, program, training, fitted))
