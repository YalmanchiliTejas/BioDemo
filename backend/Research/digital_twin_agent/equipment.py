"""Explicit scalar implementations of the mechanical equipment reference equations."""

from inspect import signature
import json
from math import copysign, log10, pi, sqrt

from ..rl_environment.equation_library import EQUATIONS, Equation
from .reference import REFERENCE

INDEX = json.loads(REFERENCE.read_text())


def _laminar(Re):
    if Re >= 2300:
        raise ValueError("Require laminar flow with 0 < Re < 2300.")
    return 64 / Re


def _colebrook(D, rough, Re):
    if Re < 4000 or rough >= D:
        raise ValueError("Require turbulent flow with Re >= 4000 and roughness below diameter.")
    # Solve for x = 1/sqrt(f). The residual increases strictly on the positive axis.
    def residual(x):
        return x + 2 * log10(rough / (3.7 * D) + 2.51 * x / Re)

    lo, hi = 0.0, 1.0
    while residual(hi) < 0:
        hi *= 2
    for _ in range(60):
        mid = (lo + hi) / 2
        error = residual(mid)
        if abs(error) < 1e-12:
            return 1 / mid**2
        if error < 0:
            lo = mid
        else:
            hi = mid
    raise ValueError("Colebrook residual failed to converge.")


def _isentropic(T_1, P_2, P_1, gamma):
    if gamma <= 1 or P_2 < P_1:
        raise ValueError("Require gamma > 1 and outlet pressure at least inlet pressure.")
    return T_1 * (P_2 / P_1)**((gamma - 1) / gamma)


def _actual(T_1, T_2s, eta_s):
    if T_2s < T_1:
        raise ValueError("Isentropic outlet temperature must be at least inlet temperature.")
    return T_1 + (T_2s - T_1) / _ratio(eta_s)


def _ratio(x, *, zero=False):
    if x > 1 or x < 0 or (not zero and x == 0):
        raise ValueError("Fraction outside its physical range.")
    return x


def _power(Q, DeltaP):
    if DeltaP < 0:
        raise ValueError("Forward pumping requires nonnegative pressure rise.")
    return Q * DeltaP


def _area(D):
    return pi * D**2 / 4


# Each entry names one output. For compound records, the suffix selects the output.
_LAWS = {
    "pipe.geometry.A": ("A", _area),
    "pipe.geometry.v": ("v", lambda Q, D: Q / _area(D)),
    "pipe.re": ("Re", lambda rho, v, D, mu: rho * abs(v) * D / mu),
    "pipe.laminar": ("f", _laminar),
    "pipe.turbulent": ("f", _colebrook),
    "pipe.pressure_drop": ("DeltaP", lambda f, L, D, K_sum, rho, v, g, Delta_z:
                           (f * L / D + K_sum) * rho * v * abs(v) / 2 + rho * g * Delta_z),
    "pump.head": ("DeltaP", lambda rho, g, H: rho * g * H),
    "pump.power.P_hyd": ("P_hyd", _power),
    "pump.power.P_shaft": ("P_shaft", lambda Q, DeltaP, eta: _power(Q, DeltaP) / _ratio(eta)),
    "pump.affinity.Q": ("Q", lambda Q_ref, N, N_ref: Q_ref * N / N_ref),
    "pump.affinity.H": ("H", lambda H_ref, N, N_ref: H_ref * (N / N_ref)**2),
    "pump.displacement": ("Q", lambda D_rev, N, eta_v: D_rev * N * _ratio(eta_v)),
    "pump.npsh": ("NPSHa", lambda P_suction, P_vap, rho, g, v_s:
                  (P_suction - P_vap) / (rho * g) + v_s**2 / (2 * g)),
    "valve.flow": ("Q", lambda C_d, A_eff, DeltaP, rho:
                   C_d * A_eff * copysign(sqrt(2 * abs(DeltaP) / rho), DeltaP)),
    "valve.actuator": ("dx/dt", lambda u_cmd, x, tau: (_ratio(u_cmd, zero=True) - _ratio(x, zero=True)) / tau),
    "heat_exchanger.hot": ("Q_dot", lambda m_h, cp_h, T_hi, T_ho: m_h * cp_h * (T_hi - T_ho)),
    "heat_exchanger.cold": ("Q_dot", lambda m_c, cp_c, T_co, T_ci: m_c * cp_c * (T_co - T_ci)),
    "heat_exchanger.end_diffs.DT1": ("DT1", lambda T_hi, T_co: T_hi - T_co),
    "heat_exchanger.end_diffs.DT2": ("DT2", lambda T_ho, T_ci: T_ho - T_ci),
    "heat_exchanger.lmtd": ("DTlm", lambda DT1, DT2: EQUATIONS["lmtd"].evaluate(a=DT1, b=DT2)),
    "heat_exchanger.transfer": ("Q_dot", lambda U, A, F_corr, DTlm: U * A * _ratio(F_corr) * DTlm),
    "heat_exchanger.fouling": ("U", lambda U_clean, R_f: 1 / (1 / U_clean + R_f)),
    "heat_exchanger.jacket": ("dT/dt", lambda U, A, T_j, T, H_elec, H_loss, C_th:
                              (U * A * (T_j - T) + H_elec - H_loss) / C_th),
    "compressor.isentropic": ("T_2s", _isentropic),
    "compressor.actual": ("T_2", _actual),
    "compressor.power": ("W_dot", lambda m_dot, cp, T_2, T_1: m_dot * cp * (T_2 - T_1)),
}

_POSITIVE = set("D rho mu Re g eta N_ref D_rev eta_v P_suction tau cp_h cp_c T_hi T_ho T_co T_ci "
                "DT1 DT2 DTlm U A F_corr U_clean C_th T_j T P_1 P_2 T_1 T_2 T_2s gamma eta_s cp".split())
_NONNEGATIVE = set("rough f L K_sum N Q_ref H_ref H P_vap C_d A_eff m_h m_c R_f m_dot".split())
_RATES = {"dx/dt": "1/s", "dT/dt": "K/s"}


def _make(name, output, function):
    model, record, *_ = name.split(".")
    source_id = f"{model}.{record}"
    row = INDEX["records"][source_id]
    units = INDEX["models"][model]["units"]
    inputs = {key: units[key] for key in signature(function).parameters}
    nonnegative = _NONNEGATIVE | ({"Q"} if model == "pump" else set())
    equation = Equation(
        expression=row["expression"], inputs=inputs,
        output=_RATES[output] if output in _RATES else units[output],
        assumption=row["conditions"], source=INDEX["sources"]["idaes"]["url"],
        function=function, positive=tuple(k for k in inputs if k in _POSITIVE),
        nonnegative=tuple(k for k in inputs if k in nonnegative),
    )
    provenance = {"source_id": source_id, "output_symbol": output, "reference_ids": row["reference_ids"],
                  "requires_calibration": row["requires_calibration"], "source_sha256": INDEX["sha256"],
                  "source_version": INDEX["version"], "source_status": INDEX["status"]}
    return equation, provenance


LAWS = {name: _make(name, *spec) for name, spec in _LAWS.items()}


def inventory():
    implemented = {}
    for name, (_, meta) in LAWS.items():
        implemented.setdefault(meta["source_id"], []).append(name)
    return {
        "name": INDEX["name"], "version": INDEX["version"], "status": INDEX["status"],
        "sha256": INDEX["sha256"], "models": len(INDEX["models"]), "records": len(INDEX["records"]),
        "implemented_records": len(implemented), "scalar_outputs": len(LAWS),
        "entries": {key: {name: implemented.get(name, []) for name in model["ids"]}
                    for key, model in INDEX["models"].items()},
    }
