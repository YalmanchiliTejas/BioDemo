"""Synthetic motor construction. Only JSON observations and actions cross the policy boundary."""

import hashlib
import json
import math
import time
from copy import deepcopy
from random import Random

import numpy as np
from scipy.optimize import lsq_linear

from ..construction_cost import cost
from .splits import VERSION, Identity

DT, N, SWITCH = 0.05, 80, 40
SCALE = np.array([3.0, 3.0, 6.0])
OUTPUTS = ("current", "speed", "angle")
MARGIN = 0.005
LAWS = {
    "inductor": "L di/dt = U - R i - K w",
    "rotor": "J dw/dt = K i - load - b w",
    "shaft": "dq/dt = w",
    "spring": "add -k q to rotor torque",
}
UNITS = {"u": "V", "d": "N m", "i": "A", "w": "rad/s", "q": "rad", "phase": "code"}
LOW, HIGH = (0.04, 0.03), (3.0, 3.0)


def digest(x):
    return hashlib.sha256(
        json.dumps(x, sort_keys=True, allow_nan=False).encode()
    ).hexdigest()


def require(test, reason):
    if not test:
        raise ValueError(reason)


def device(seed):
    rng = Random(f"device/{seed}")
    return [
        rng.uniform(0.53, 0.75),
        rng.uniform(0.45, 0.65),
        rng.uniform(0.68, 0.9),
        rng.choice([0.0, rng.uniform(0.65, 0.95)]),
    ]


def tags(seed):
    return dict(
        zip(UNITS, Random(f"ports/{seed}").sample([f"J{i}" for i in range(100)], 6))
    )


def _plant(seed):
    rng = Random(f"plant/{seed}")
    R, b = rng.uniform(0.56, 0.84), rng.uniform(0.29, 0.52)
    sites = rng.choice([(), ("i",), ("w",), ("i", "w")])
    effect = [
        (s, rng.choice([0, 1]), rng.uniform(0.8, 1.3), rng.uniform(1.4, 2.2))
        for s in sites
    ]
    return R, b, effect


def generate(seed, draw, amp, branch=False, training=False):
    """Runner-only plant. Continuous reference dynamics are independent of the candidate basis."""
    L, J, K, k = device(seed)
    R, b, effect = _plant(seed)

    def derivative(x, u, d):
        i, w, q = x
        r, c = R, b
        for site, j, a, h in effect:
            z = abs(x[j]) / h
            delta = a * (1 - math.exp(-z * z))
            if site == "i":
                r += delta
            else:
                c += delta
        return np.array([(u - r * i - K * w) / L, (K * i - d - c * w - k * q) / J, w])

    rng = Random(str(draw))
    sign = rng.choice([-1, 1])
    offset = rng.uniform(0, 6)
    cmds = [
        [
            sign * amp * (1 if t < 16 else -0.8 if t < 32 else 0.65 if t < 56 else 0),
            0.55 * math.sin((0.19 if amp < 9 else 0.39) * t + offset),
        ]
        for t in range(N)
    ]
    if branch:
        for t in range(SWITCH, 56):
            cmds[t][0] += 2.4
    x = np.zeros(3)
    truth = [x]
    h = DT / 4
    for u, d in cmds:
        for _ in range(4):
            a = derivative(x, u, d)
            c = derivative(x + h * a / 2, u, d)
            e = derivative(x + h * c / 2, u, d)
            f = derivative(x + h * e, u, d)
            x = x + h * (a + 2 * c + 2 * e + f) / 6
        truth.append(x)
    if not training:
        return np.array(cmds), np.array(truth)
    # The public objects carry no latent law, clean state, plant identity or future draw.
    lead = Random(f"log/{seed}").randrange(2)
    ports = tags(seed)
    rows = []
    for j, (i, w, q) in enumerate(truth):
        values = [
            cmds[min(N - 1, j + lead)][0],
            cmds[min(N - 1, j)][1],
            i + rng.gauss(0, 0.0005),
            w + rng.gauss(0, 0.0005),
            None if j % 8 else q + rng.gauss(0, 0.001),
            int(j >= 32) + int(j >= 56),
        ]
        rows.append(dict(zip(ports.values(), values)))
    return rows


def public(seed):
    fields = tags(seed)
    L, J, K, k = device(seed)
    return {
        "manual": "DC drive from rest. Command may lead relay by one tick. Drive, brake, coast. "
        "Encoder samples every eighth tick. Input U is commanded. External torque is measured.",
        "ratings": [L, J, K, k],
        "schematic": "voltage -> coil <-> shaft -> "
        + ("return spring" if k else "flywheel"),
        "dt": DT,
        "units": {fields[key]: UNITS[key] for key in sorted(fields)},
        "batches": {
            f"B{j}": generate(seed, f"train/{seed}/{j}", a, training=True)
            for j, a in enumerate((2.0, 3.5, 5.0, 6.5, 8.0))
        },
    }


def parse(rows, audit):
    t = audit["tags"]
    u = np.array([r[t["u"]] for r in rows])
    if audit["lead"]:
        u = np.r_[u[0], u[:-1]]
    cmd = np.column_stack([u, [r[t["d"]] for r in rows]])[:-1]
    obs = np.array([[r[t[s]] for s in "iwq"] for r in rows], dtype=float)
    phase = np.array([r[t["phase"]] for r in rows])
    return cmd, obs, phase


def check_term(term):
    require(
        set(term) == {"port", "inputs", "basis", "knots"},
        "Use port, inputs, basis, knots.",
    )
    require(
        term["port"] in ("i", "w")
        and term["basis"] in ("spline", "rbf", "bernstein", "sigmoid"),
        "Unknown port or basis.",
    )
    features = term["inputs"]
    require(
        isinstance(features, list)
        and 1 <= len(features) <= 3
        and len(set(features)) == len(features)
        and all(x in ("i", "w", "u", "d") for x in features),
        "Choose distinct current-state or input features.",
    )
    knots = term["knots"]
    require(
        isinstance(knots, list)
        and 1 <= len(knots) <= 6
        and all(type(k) in (float, int) and 0.1 <= k <= 12 for k in knots)
        and knots == sorted(set(knots)),
        "Use 1 to 6 strictly increasing positive knots.",
    )


def features(term, i, w, u, d):
    # Each coordinate is normalized by one unit in SI. Multiple features interact through the norm.
    vals = {"i": i, "w": w, "u": u, "d": d}
    z = math.sqrt(sum(vals[name] ** 2 for name in term["inputs"]))
    if term["basis"] == "bernstein":
        # Positive, bounded polynomial basis in a saturating coordinate.
        n = len(term["knots"])
        w = sum(z / (z + knot) for knot in term["knots"]) / n
        for j in range(1, n + 1):
            yield math.comb(n, j) * (w**j) * ((1 - w) ** (n - j))
        return
    last = 0.0
    for k in term["knots"]:
        if term["basis"] == "spline":
            yield min(1.0, max(0.0, (z - last) / (k - last)))
        elif term["basis"] == "sigmoid":
            yield 0.5 * (1 + math.tanh((z - k) / max(0.25, k - last)))
        else:
            yield math.exp(-(((z - k) / max(0.25, k - last)) ** 2))
        last = k


def design(data, ratings, spring, terms):
    L, J, K, k = ratings
    rows = []
    for cmd, y, _ in data:
        i, w = (y[1:, :2] + y[:-1, :2]).T / 2
        q = DT * (np.cumsum(w) - w / 2)
        u, d = cmd.T
        labels = [
            u - K * w - L * np.diff(y[:, 0]) / DT,
            K * i - d - J * np.diff(y[:, 1]) / DT - (k * q if spring else 0.0),
        ]
        base = [i, w]
        for j, site in enumerate(("i", "w")):
            cols = [base[j]]
            for term in terms:
                if term["port"] == site:
                    basis = np.array(
                        [list(features(term, *r)) for r in zip(i, w, u, d)]
                    )
                    cols.extend(basis.T * base[j])
            rows.append((np.column_stack(cols), labels[j]))
    return rows


def fit(data, spec, terms, meter):
    rows = design(data, spec["ratings"], "spring" in spec["laws"], terms)
    model = dict(spec, terms=terms, coefficients={})
    diagnostic = {}
    for j, site in enumerate(("i", "w")):
        X = np.vstack([x for x, y in rows[j::2]])
        y = np.concatenate([y for x, y in rows[j::2]])
        fixed = spec["fixed"].get(site)
        if fixed is not None:
            y = y - fixed * X[:, 0]
            X = X[:, 1:]
        if X.shape[1]:
            require(
                meter["fits"] < meter.get("limit", float("inf")),
                "Fit budget exhausted.",
            )
            meter["fits"] += 1
            lo = np.zeros(X.shape[1])
            hi = np.full_like(lo, 2.0)
            if fixed is None:
                lo[0], hi[0] = LOW[j], HIGH[j]
            singular = np.linalg.svd(X * (hi - lo), compute_uv=False)
            require(
                singular[-1] > max(1.0e-7, singular[0] / 1.0e4),
                f"{site} unidentifiable. Remove a feature or fix a parameter.",
            )
            opt = lsq_linear(X, y, bounds=(lo, hi), method="bvls")
            require(opt.success and np.isfinite(opt.x).all(), "Fit failed.")
            co = opt.x.tolist()
            if fixed is None:
                require(
                    lo[0] + 1.0e-5 < co[0] < hi[0] - 1.0e-5,
                    f"{site} physical parameter on bound. Revise structure.",
                )
            diagnostic[site] = round(float(singular[0] / singular[-1]), 3)
        else:
            co = []
        model["coefficients"][site] = co if fixed is None else [fixed] + co
    return model, diagnostic


def advance(m, x, cmd):
    L, J, K, k = m["ratings"]
    k = k if "spring" in m["laws"] else 0.0
    i, w, q = x
    u, d = cmd
    a, h = i, w
    A, B = 2 * L / DT, 2 * J / DT
    for _ in range(24):
        r, b = [m["coefficients"][s][0] for s in ("i", "w")]
        idx = {"i": 1, "w": 1}
        for term in m["terms"]:
            site = term["port"]
            gain = 0.0
            for f in features(term, a, h, u, d):
                gain += m["coefficients"][site][idx[site]] * f
                idx[site] += 1
            if site == "i":
                r += gain
            else:
                b += gain
        p = A + r
        z = B + b + k * DT / 2
        v = A * i + u
        t = B * w - d - k * q
        det = p * z + K * K
        na, nh = (v * z - K * t) / det, (p * t + K * v) / det
        if abs(na - a) + abs(nh - h) < 1.0e-10:
            a, h = na, nh
            break
        a, h = na, nh
    else:
        raise ValueError("Midpoint did not converge.")
    end = (2 * a - i, 2 * h - w, q + DT * h)
    delta = 0.5 * (
        L * (end[0] ** 2 - i * i)
        + J * (end[1] ** 2 - w * w)
        + k * (end[2] ** 2 - q * q)
    )
    error = abs(delta - DT * (u * a - d * h - r * a * a - b * h * h))
    require(math.isfinite(error) and error < 1.0e-7, "Work imbalance.")
    return end, error


def simulate(m, cmd, x=(0.0, 0.0, 0.0)):
    states = [x]
    peak = 0.0
    for u in cmd:
        x, e = advance(m, x, u)
        peak = max(peak, e)
        states.append(x)
    return np.asarray(states), peak


def metric(errors):
    return np.sqrt(np.nanmean(np.vstack(errors) ** 2, axis=0)) / SCALE


def ablations(terms):
    yield "full", terms
    if terms:
        yield "physics", []
    for j in range(len(terms)):
        if len(terms) > 1:
            yield f"refit_{j}", terms[:j] + terms[j + 1 :]


def masks(model):
    for j in range(len(model["terms"])):
        terms = model["terms"]
        co = {site: xs.copy() for site, xs in model["coefficients"].items()}
        site = terms[j]["port"]
        start = 1 + sum(len(t["knots"]) for t in terms[:j] if t["port"] == site)
        del co[site][start : start + len(terms[j]["knots"])]
        yield (
            f"mask_{j}",
            dict(model, terms=terms[:j] + terms[j + 1 :], coefficients=co),
        )


def structure(terms):
    """Ignore basis, knot count and term order when comparing physical relationships."""
    return frozenset((t["port"], tuple(sorted(t["inputs"]))) for t in terms)


def recovered(seed, terms):
    """Synthetic-only runner check. Never consult this during model selection."""
    expected = {(port, ("iw"[j],)) for port, j, _, _ in _plant(seed)[2]}
    return structure(terms) == expected


GATES = ("mechanism_recovered", "prediction_passed", "contribution_passed")


def outcome(cohorts):
    """Both evaluation draws must clear each gate. An unfinished episode fails all."""
    return {
        key: len(cohorts) == 2 and all(report[key] for report in cohorts)
        for key in GATES
    }


def evidence(scores, terms):
    """Each reduced model must lose on the affected balance and win on no output."""
    failures = []
    targets = ["iw".index(t["port"]) for t in terms]
    checks = {"physics": targets} if terms else {}
    for j, target in enumerate(targets):
        checks[f"mask_{j}"] = [target]
        if len(terms) > 1:
            checks[f"refit_{j}"] = [target]
    for name, affected in checks.items():
        gain = scores[name] - scores["full"]
        if (
            not np.all(np.isfinite(gain))
            or np.any(gain < -1e-12)
            or np.any(gain[affected] <= MARGIN)
        ):
            failures.append(name)
    return failures


def table(scores):
    return {k: dict(zip(OUTPUTS, np.round(v, 6).tolist())) for k, v in scores.items()}


def refits(data, spec, terms, meter):
    # Never let a policy weaken the physics comparator by supplying incorrect fixed values.
    for name, part in ablations(terms):
        if name != "full":
            yield name, fit(data, dict(spec, fixed={}), part, meter)[0]


def cv(data, spec, terms, meter):
    errors = {}
    folds = []
    peak = 0.0
    for j, (cmd, y, phase) in enumerate(data):
        train = data[:j] + data[j + 1 :]
        models = {"full": fit(train, spec, terms, meter)[0]}
        models.update(refits(train, spec, terms, meter))
        models.update(masks(models["full"]))
        for name, m in models.items():
            pred, e = simulate(m, cmd)
            peak = max(peak, e)
            errors.setdefault(name, []).append(pred - y)
        pred_err = errors["full"][-1]
        folds.append(
            {
                "held": spec["batches"][j],
                "trained": spec["batches"][:j] + spec["batches"][j + 1 :],
                "nrmse": metric([pred_err]).round(6).tolist(),
                "phase_nrmse": [
                    metric([pred_err[phase == p]]).round(6).tolist() for p in range(3)
                ],
            }
        )
    scores = {name: metric(e) for name, e in errors.items()}
    return {
        "nrmse": table(scores),
        "folds": folds,
        "peak_j": peak,
        "insufficient": evidence(scores, terms),
    }


def estimate(m, cmd, observations):
    """Causal EKF for synchronized public sensor prefixes, skipping missing angles."""
    x = np.zeros(3)
    P = np.eye(3) * 1.0e-6
    for u, y in zip(cmd, observations[1:], strict=True):
        pred = np.array(advance(m, x, u)[0])
        F = np.column_stack(
            [(advance(m, x + e, u)[0] - pred) / 1.0e-6 for e in np.eye(3) * 1.0e-6]
        )
        P = F @ P @ F.T + np.eye(3) * 1.0e-6
        x = pred
        for j in np.flatnonzero(np.isfinite(y)):
            gain = P[:, j] / (P[j, j] + (1.0e-6 if j == 2 else 2.5e-7))
            x += gain * (y[j] - x[j])
            P -= np.outer(gain, P[j].copy())
    return x


def validate(seed, draw, model, data, meter):
    """Score only after freeze. Every reduced model is fit solely on public rows."""
    models = dict(refits(data, model, model["terms"], meter))
    models["full"] = model
    models.update(masks(model))
    rng = Random(draw)
    amp = rng.uniform(4.0, 7.0)
    cases = {
        "new": generate(seed, draw, amp),
        "ood": generate(seed, draw + "-ood", rng.uniform(9.0, 10.0)),
        "branch": generate(seed, draw, amp, branch=True),
    }
    scores = {}
    peak = 0.0
    specific = {}
    for key, m in models.items():
        errors = []
        for name, (cmd, truth) in cases.items():
            pred, e = simulate(m, cmd)
            peak = max(peak, e)
            errors.append(pred - truth)
            if key == "full":
                specific[name] = metric([pred - truth])
                if name == "new":
                    baseline = pred - truth
                if name == "branch":
                    specific["effect"] = metric(
                        [(pred - truth - baseline)[SWITCH + 1 :]]
                    )
                if name != "branch":
                    # Use only a noisy measured prefix for EKF, never the clean simulator state.
                    y = truth.copy() + np.random.default_rng(
                        int(digest([draw, name])[:12], 16)
                    ).normal(0.0, [0.0005, 0.0005, 0.001], truth.shape)
                    y[np.arange(len(y)) % 8 != 0, 2] = np.nan
                    forecasts = []
                    for t in range(0, N - 39, 10):
                        x = (
                            estimate(m, cmd[:t], y[: t + 1])
                            if m["estimator"] == "ekf"
                            else pred[t]
                        )
                        future, work = simulate(m, cmd[t : t + 40], x)
                        peak = max(peak, work)
                        forecasts.append((future - truth[t : t + 41])[[10, 20, 40]])
                    for h, v in zip(
                        (0.5, 1, 2), np.array(forecasts).transpose(1, 0, 2)
                    ):
                        specific[f"{name}_{h}s"] = metric([v])
        scores[key] = metric(errors)
    worst = float(max(max(v) for v in specific.values()))
    reasons = evidence(scores, model["terms"])
    contribution_passed = not reasons
    if worst > 0.12:
        reasons.append("critical output")
    return {
        "accepted": not reasons,
        "prediction_passed": worst <= 0.12,
        "contribution_passed": contribution_passed,
        "worst": worst,
        "failures": reasons,
        "work_j": peak,
        "trajectory": table(scores),
        "by_case": table(specific),
    }


class Episode:
    """Trusted runner owns this object. The policy receives only observe() and step() output."""

    def __init__(self, seed, *, split="train", max_steps=18, max_fits=160):
        self.identity = Identity(split, seed)
        require(
            type(max_steps) is int and 1 <= max_steps <= 80, "Invalid action budget."
        )
        require(type(max_fits) is int and 1 <= max_fits <= 1000, "Invalid fit budget.")
        self.max_steps, self.max_fits = max_steps, max_fits
        self.seed = self.identity.seed
        self.pub = public(self.seed)
        self.reset()

    def reset(self):
        self.pages = set()
        self.proposals = set()
        self.physics = None
        self.audit = self.laws = self.spec = self.model = self.frozen = None
        self.data = []
        self.stage = "audit"
        self.visited = set()
        self.steps = 0
        self.meter = {"fits": 0, "limit": self.max_fits}
        self.trace = []
        self.start = time.perf_counter()
        self.cpu = time.process_time()
        self.potential = 0.0
        self.done = False
        return self.observe()

    def observe(self):
        return dict(
            {k: deepcopy(v) for k, v in self.pub.items() if k != "batches"},
            batches=list(self.pub["batches"]),
            library=LAWS.copy(),
            stage=self.stage,
            outputs=OUTPUTS,
            remaining=self.max_steps - self.steps,
            fits_left=self.max_fits - self.meter["fits"],
        )

    def dispatch(self, a):
        tool = a["tool"]
        allowed = {
            "inspect": set(),
            "stop": set(),
            "read": {"batch", "start"},
            "audit": {"tags", "states", "phases", "sparse", "lead", "sample"},
            "assemble": {"laws"},
            "calibrate": {"batches", "fixed"},
            "triage": set(),
            "learn": {"terms"},
            "estimator": {"method"},
            "freeze": set(),
            "catalog": {"family"},
            "calculate": {"equation", "values", "units"},
        }
        require(
            tool in allowed and set(a) - {"tool"} <= allowed[tool],
            "Unknown action or field.",
        )
        if tool == "calculate":
            from ..equation_library import EQUATIONS

            require(isinstance(a["values"], dict), "Provide named scalar inputs.")
            return EQUATIONS[a["equation"]].measured(a["values"], a["units"])
        if tool == "catalog":
            from ..equation_library import catalog

            return catalog(a.get("family"))
        if tool == "inspect":
            return self.observe()
        if tool == "stop":
            return "No submission."
        if tool == "read":
            rows = self.pub["batches"][a["batch"]]
            self.visited.add(a["batch"])
            start = a.get("start", 0)
            require(type(start) is int and 0 <= start <= N, "Check page.")
            self.pages.add((a["batch"], start))
            return rows[start : start + 8]
        if tool == "audit":
            mapped = a["tags"]
            require(
                set(mapped) == set(UNITS)
                and all(self.pub["units"][mapped[k]] == v for k, v in UNITS.items()),
                "Check signal roles against port units.",
            )
            require(
                a["states"] == ["i", "w", "q"]
                and a["sparse"] == "q"
                and a["phases"] == ["drive", "brake", "coast"]
                and type(a["lead"]) is int
                and a["lead"] in (0, 1),
                "Check state order, sparse sensor, phases and clock.",
            )
            sample = a["sample"]
            batch, tick = sample["batch"], sample["tick"]
            require(
                type(tick) is int
                and any(b == batch and j < tick < j + 8 for b, j in self.pages),
                "Cite a read page spanning the transition to coast.",
            )
            history = self.pub["batches"][batch]
            require(
                0 < tick <= N
                and history[tick - 1][mapped["phase"]] == 1
                and history[tick][mapped["phase"]] == 2
                and type(sample["current"]) in (int, float)
                and abs(history[tick][mapped["i"]] - sample["current"]) <= 0.0001,
                "Cite the transition tick and observed current to four decimals.",
            )
            self.audit = a
            self.laws = self.spec = self.model = None
            self.stage = "assemble"
            return "mapped"
        if tool == "assemble":
            require(self.audit is not None, "Audit first.")
            laws = a["laws"]
            require(
                set(laws) <= set(LAWS) and {"inductor", "rotor", "shaft"} <= set(laws),
                "Missing state equation or unknown law.",
            )
            self.laws = sorted(set(laws))
            self.spec = self.model = None
            self.stage = "calibrate"
            return self.laws
        if tool == "calibrate":
            require(
                self.laws is not None and self.stage != "audit",
                "Resolve mapping first.",
            )
            self.model = self.spec = None
            self.stage = "calibrate"
            names = a["batches"]
            require(isinstance(names, list), "Choose a list of histories.")
            require(
                3 <= len(set(names)) == len(names)
                and set(names) <= self.pub["batches"].keys(),
                "Select 3–5 batches.",
            )
            fixed = a.get("fixed", {})
            require(
                isinstance(fixed, dict)
                and set(fixed) <= set("iw")
                and all(
                    type(fixed[s]) in (float, int) and LOW[j] < fixed[s] < HIGH[j]
                    for j, s in enumerate("iw")
                    if s in fixed
                ),
                "Check fixed coefficients.",
            )
            self.visited.update(names)
            self.data = [parse(self.pub["batches"][b], self.audit) for b in names]
            spec = {
                "version": VERSION,
                "ratings": self.pub["ratings"],
                "laws": self.laws,
                "batches": names,
                "fixed": fixed,
                "audit": self.audit,
                "estimator": "open",
                "dt": DT,
                "training_digest": digest(self.pub),
            }
            physics, condition = fit(self.data, spec, [], self.meter)
            self.spec = spec
            self.physics = physics
            self.stage = "triage"
            return {"linear": physics["coefficients"], "condition": condition}
        if tool == "triage":
            require(
                self.spec is not None and self.stage == "triage", "Calibrate first."
            )
            if any(
                next(t for t, c in enumerate(cmd) if c[0] == 0) != list(phase).index(2)
                for cmd, y, phase in self.data
            ):
                self.stage = "audit"
                self.spec = self.laws = self.audit = None
                return "Relay and command edges differ. Revisit the clock."
            if ("spring" in self.laws) != bool(self.pub["ratings"][3]):
                self.stage = "assemble"
                self.spec = self.laws = None
                return "Check restoring torque against the shaft drawing."
            result = cv(self.data, self.spec, [], self.meter)
            if max(result["nrmse"]["full"].values()) <= MARGIN:
                self.model = deepcopy(self.physics)
                self.stage = "ready"
                result["diagnosis"] = "Physics sufficient within this sample."
            else:
                self.stage = "learn"
                result["diagnosis"] = "Compare remaining dynamics on disjoint folds."
                # Residual associations provide hints about candidate inputs, never simulator labels.
                design_rows = design(
                    self.data, self.spec["ratings"], "spring" in self.laws, []
                )
                result["residuals"] = {}
                for j, site in enumerate("iw"):
                    X = np.vstack([x for x, y in design_rows[j::2]])[:, 0]
                    Y = np.concatenate([y for x, y in design_rows[j::2]])
                    residual = Y - X * self.physics["coefficients"][site][0]
                    inputs = np.vstack(
                        [
                            np.column_stack(((y[1:, :2] + y[:-1, :2]) / 2, cmd))
                            for cmd, y, _ in self.data
                        ]
                    )
                    result["residuals"][site] = {
                        "rms": round(float(np.mean(residual**2) ** 0.5), 5),
                        "association": {
                            s: round(
                                float(np.corrcoef(np.abs(x), residual * X)[0, 1]), 5
                            )
                            for s, x in zip("iwud", inputs.T)
                        },
                    }
            return result
        if tool == "learn":
            require(
                self.spec is not None and self.stage in ("learn", "ready"),
                "Triage first.",
            )
            terms = a["terms"]
            require(
                isinstance(terms, list) and 1 <= len(terms) <= 4,
                "Propose 1–4 learned relationships.",
            )
            for term in terms:
                check_term(term)
            self.proposals.add(structure(terms))
            self.model = None
            self.stage = "learn"
            model, condition = fit(self.data, self.spec, terms, self.meter)
            result = cv(self.data, self.spec, terms, self.meter)
            result["condition"] = condition
            if not result["insufficient"]:
                self.model = model
                self.stage = "ready"
            return result
        if tool == "estimator":
            require(
                self.model is not None and a["method"] in ("open", "ekf"),
                "Select an eligible estimator.",
            )
            self.model["estimator"] = a["method"]
            return a["method"]
        if tool == "freeze":
            require(
                self.model is not None and self.stage == "ready",
                "No eligible candidate.",
            )
            self.frozen = json.dumps(self.model, sort_keys=True, allow_nan=False)
            self.stage = "closed"
            self.done = True
            return digest(self.model)
        raise ValueError("Unknown tool.")

    def step(self, action):
        require(not self.done, "Episode closed.")
        if not isinstance(action, dict):
            action = {}
        try:
            action = json.loads(json.dumps(action, allow_nan=False))
        except (TypeError, ValueError, RecursionError):
            action = {}
        before_fits = self.meter["fits"]
        before_data = len(self.visited)
        before_proposals = len(self.proposals)
        self.steps += 1
        self.trace.append(action)
        old = self.potential
        error = None
        result = None
        try:
            result = self.dispatch(self.trace[-1])
        except (KeyError, TypeError, ValueError, IndexError, OverflowError) as ex:
            error = str(ex)
        if self.steps >= self.max_steps or action.get("tool") == "stop":
            self.done = True
        if self.done:
            self.metrics = dict(
                self.meter,
                steps=self.steps,
                structures=len(self.proposals),
                rows=len(self.visited) * (N + 1),
                elapsed_s=time.perf_counter() - self.start,
                cpu_s=time.process_time() - self.cpu,
                human_interventions=None,
            )
            if self.frozen:
                report = safe_validate(
                    self.seed,
                    "practice/" + digest(self.pub),
                    json.loads(self.frozen),
                    self.data,
                    score_structure=self.identity.split != "test",
                )
                quality = 1 / (1 + report["worst"])
                self.potential = (
                    0.5 + 0.5 * quality
                    if report["accepted"]
                    else -1 + 0.7 * quality + 0.2 / (1 + len(report["failures"]))
                )
                result = {"artifact": result, "practice": report}
            else:
                self.potential = -2.0
        elif (
            isinstance(result, dict)
            and "nrmse" in result
            and not result["insufficient"]
        ):
            self.potential = (
                0.7 / (1 + max(result["nrmse"]["full"].values()))
                + 0.15 / (1 + (time.perf_counter() - self.start) / 60)
                + 0.15 / (1 + len(self.visited) / 4)
            )
        elif self.model is None:
            self.potential = 0.0
        reward = self.potential - old - (0.02 if error else 0.005)
        effort = cost(len(self.visited), self.meter["fits"]) - cost(
            before_data, before_fits
        )
        # A new physical hypothesis consumes search budget even after re-auditing.
        search_cost = 0.05 if 0 < before_proposals < len(self.proposals) else 0.0
        return {
            "stage": self.stage,
            "remaining": self.max_steps - self.steps,
            "fits_left": self.max_fits - self.meter["fits"],
            "done": self.done,
            "terminated": bool(self.frozen),
            "truncated": self.done and not self.frozen,
            "result": deepcopy(result),
            "error": error,
            "reward": reward - effort - search_cost,
            "search_cost": search_cost,
            "effort_cost": effort,
            "base_reward": reward,
        }

    def record(self):
        require(self.done, "Finish the episode.")
        return deepcopy(
            {
                "identity": self.identity.manifest(),
                "max_steps": self.max_steps,
                "max_fits": self.max_fits,
                "trace": self.trace,
                "metrics": self.metrics,
                "artifact": self.frozen,
            }
        )


def safe_validate(seed, draw, model, data, *, score_structure=True):
    meter = {"fits": 0}
    try:
        report = validate(seed, draw, model, data, meter)
        require(math.isfinite(report["worst"]), "Invalid trajectory.")
    except (ValueError, ArithmeticError, np.linalg.LinAlgError) as ex:
        report = {
            "accepted": False,
            "prediction_passed": False,
            "contribution_passed": False,
            "worst": 1.0,
            "failures": [str(ex)],
        }
    if score_structure:
        report["mechanism_recovered"] = recovered(seed, model["terms"])
        if not report["mechanism_recovered"]:
            report["accepted"] = False
            report["failures"].append("mechanism")
    return dict(report, grading_fits=meter["fits"])
