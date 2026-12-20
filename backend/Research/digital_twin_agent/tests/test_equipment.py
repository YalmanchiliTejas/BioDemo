"""Independent numerical examples for the mechanical equipment equations."""

from math import pi

import pytest

from backend.Research.digital_twin_agent.registry import equations_for


def evaluate(equation_id, **inputs):
    family = equation_id.split(".", 1)[0]
    return equations_for(family)[equation_id].evaluate(**inputs)


@pytest.mark.parametrize(
    "equation_id, inputs, expected",
    [
        ("pipe.geometry.A", dict(D=2), pi),
        ("pipe.geometry.v", dict(Q=pi, D=1), 4),
        ("pipe.re", dict(rho=1000, v=-2, D=0.1, mu=0.01), 20000),
        ("pipe.laminar", dict(Re=1600), 0.04),
        # At f = 1/36 both terms in the Colebrook logarithm equal 0.0005.
        ("pipe.turbulent", dict(D=1, rough=0.00185, Re=30120), 1 / 36),
        (
            "pipe.pressure_drop",
            dict(f=0.02, L=10, D=0.1, K_sum=1, rho=1000, v=-2, g=9.81, Delta_z=1),
            3810,
        ),
        ("pump.head", dict(rho=1000, g=9.81, H=10), 98100),
        ("pump.power.P_hyd", dict(Q=0.01, DeltaP=90000), 900),
        ("pump.power.P_shaft", dict(Q=0.01, DeltaP=90000, eta=0.75), 1200),
        ("pump.affinity.Q", dict(Q_ref=0.04, N=15, N_ref=30), 0.02),
        ("pump.affinity.H", dict(H_ref=12, N=15, N_ref=30), 3),
        ("pump.displacement", dict(D_rev=0.001, N=10, eta_v=0.9), 0.009),
        ("pump.npsh", dict(P_suction=100000, P_vap=5000, rho=1000, g=10, v_s=2), 9.7),
        ("valve.flow", dict(C_d=0.6, A_eff=0.01, DeltaP=-2000, rho=1000), -0.012),
        ("valve.actuator", dict(tau=4, u_cmd=0.2, x=0.8), -0.15),
        ("heat_exchanger.hot", dict(m_h=3, cp_h=2000, T_hi=360, T_ho=320), 240000),
        ("heat_exchanger.cold", dict(m_c=2, cp_c=4000, T_co=330, T_ci=300), 240000),
        ("heat_exchanger.end_diffs.DT1", dict(T_hi=360, T_co=330), 30),
        ("heat_exchanger.end_diffs.DT2", dict(T_ho=320, T_ci=300), 20),
        ("heat_exchanger.lmtd", dict(DT1=30, DT2=20), 24.66303462),
        ("heat_exchanger.lmtd", dict(DT1=20, DT2=20), 20),
        ("heat_exchanger.transfer", dict(U=500, A=2, F_corr=0.9, DTlm=20), 18000),
        ("heat_exchanger.fouling", dict(U_clean=1000, R_f=0.003), 250),
        (
            "heat_exchanger.jacket",
            dict(C_th=10000, U=50, A=2, T_j=300, T=310, H_elec=200, H_loss=100),
            -0.09,
        ),
        ("compressor.isentropic", dict(T_1=300, P_1=100000, P_2=800000, gamma=1.5), 600),
        ("compressor.actual", dict(T_1=300, T_2s=600, eta_s=0.75), 700),
        ("compressor.power", dict(m_dot=2, cp=1000, T_2=700, T_1=300), 800000),
    ],
)
def test_equipment_value(equation_id, inputs, expected):
    assert evaluate(equation_id, **inputs) == pytest.approx(expected)


@pytest.mark.parametrize(
    "equation_id, inputs",
    [
        ("pipe.geometry.v", dict(Q=1, D=0)),
        ("pipe.laminar", dict(Re=0)),
        ("pipe.laminar", dict(Re=3000)),
        ("pipe.turbulent", dict(D=1, rough=0.001, Re=3000)),
        ("pump.power.P_shaft", dict(Q=0.01, DeltaP=90000, eta=0)),
        ("pump.affinity.Q", dict(Q_ref=0.04, N=15, N_ref=0)),
        ("valve.actuator", dict(tau=4, u_cmd=1.1, x=0.5)),
        ("valve.actuator", dict(tau=4, u_cmd=0.5, x=-0.1)),
        ("heat_exchanger.lmtd", dict(DT1=-10, DT2=-10)),
        ("heat_exchanger.lmtd", dict(DT1=20, DT2=0)),
        ("compressor.isentropic", dict(T_1=300, P_1=200000, P_2=100000, gamma=1.4)),
        ("compressor.actual", dict(T_1=300, T_2s=600, eta_s=1.1)),
    ],
)
def test_equipment_invalid_domain(equation_id, inputs):
    with pytest.raises(ValueError):
        evaluate(equation_id, **inputs)
