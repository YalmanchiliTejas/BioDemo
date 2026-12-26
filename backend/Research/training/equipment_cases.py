"""Synthetic non-biological instrument benches. Every curve and history is simulated."""
from datetime import UTC, datetime, timedelta
from math import exp, pi, sin, sqrt, tanh
from random import Random

from sievance_calibration.data import digest

from ..digital_twin_agent.data_preprocessing import prepare_splits
from ..digital_twin_agent.data_preprocessing.pipeline import CLEAN
from ..digital_twin_agent.registry import equations_for

# Family, equation, applied input, operating range, constants, adjustable term,
# observed quantity, independent nominal response and measurement domain.
CASES = {
    "press_density": ("compaction", "heckel", "P", (1e7, 1.8e8), dict(K=7e-9, A=.4), "A",
                      "relative density", lambda P,K,A: 1-exp(-K*P-A), (0,1)),
    "press_volume": ("compaction", "kawakita", "P", (1e7, 1.6e8), dict(a=.57, b=2e-8), "a",
                     "volume reduction", lambda P,a,b: a*b*P/(1+b*P), (0,1)),
    "dryer_curve": ("dryer", "lewis", "t", (15., 360.), dict(k=.004), "k",
                    "remaining moisture ratio", lambda t,k: exp(-k*t), (0,1)),
    "dryer_contact": ("dryer", "air_solid", "Tair", (320., 366.), dict(h=14., A=.8, Tsolid=300.), "h",
                      "heat input", lambda h,A,Tair,Tsolid: h*A*(Tair-Tsolid), (0,1500)),
    "transfer_velocity": ("pipe", "pipe.geometry.v", "Q", (.0002,.0016), dict(D=.032), "D",
                          "axial velocity", lambda Q,D: 4*Q/(pi*D**2), (0,5)),
    "transfer_head": ("pipe", "pipe.pressure_drop", "v", (.55, 2.5),
                      dict(f=.025,L=12.,D=.05,K_sum=4.,rho=998.,g=9.81,Delta_z=1.), "K_sum",
                      "differential pressure", lambda f,L,D,K_sum,rho,v,g,Delta_z:
                      (f*L/D+K_sum)*rho*v**2/2+rho*g*Delta_z, (0,90000)),
    "pump_power": ("pump","pump.power.P_shaft","Q", (.0005,.003), dict(DeltaP=120000.,eta=.74), "eta",
                   "shaft power", lambda Q,DeltaP,eta: Q*DeltaP/eta, (0,1000)),
    "pump_head": ("pump","pump.affinity.H","N", (15.,55.), dict(H_ref=15.,N_ref=40.), "H_ref",
                  "delivery head", lambda N,H_ref,N_ref: H_ref*N**2/N_ref**2, (0,65)),
    "pump_delivery": ("pump","pump.displacement","N", (10.,50.), dict(D_rev=.0003,eta_v=.83), "eta_v",
                      "delivered flow", lambda D_rev,N,eta_v: D_rev*N*eta_v, (0,.03)),
    "valve_area": ("valve","valve.flow","A_eff", (.00002,.00021), dict(DeltaP=85000.,C_d=.62,rho=996.), "C_d",
                   "valve flow", lambda A_eff,DeltaP,C_d,rho: C_d*A_eff*sqrt(2*DeltaP/rho), (0,.005)),
    "valve_drop": ("valve","valve.flow","DeltaP", (15000.,180000.), dict(A_eff=.00013,C_d=.62,rho=996.), "C_d",
                   "valve flow", lambda A_eff,DeltaP,C_d,rho: C_d*A_eff*sqrt(2*DeltaP/rho), (0,.005)),
    "compressor_work": ("compressor","compressor.power","m_dot", (.04,.25),
                        dict(cp=1005.,T_2=362.,T_1=296.), "cp", "shaft work rate",
                        lambda m_dot,cp,T_2,T_1: m_dot*cp*(T_2-T_1), (0,30000)),
    "compressor_temp": ("compressor","compressor.actual","T_2s", (325.,399.), dict(T_1=290.,eta_s=.76), "eta_s",
                        "discharge temperature", lambda T_1,T_2s,eta_s: T_1+(T_2s-T_1)/eta_s, (290,500)),
    "exchanger_duty": ("heat","exchanger","delta_lm",(5.,38.),dict(UA=180.),"UA",
                       "thermal duty", lambda delta_lm,UA: UA*delta_lm, (0,15000)),
    "exchanger_hot": ("heat","heat_exchanger.hot","m_h",(.04,.36),dict(cp_h=4100.,T_hi=337.,T_ho=319.),"cp_h",
                      "heat loss", lambda m_h,cp_h,T_hi,T_ho: m_h*cp_h*(T_hi-T_ho), (0,50000)),
}


# These equations have a documented zero point inside their evaluation domain.
PROPORTIONAL = ("pump_power", "pump_delivery", "transfer_velocity", "valve_area",
                "exchanger_hot", "compressor_work", "dryer_contact")


def _history(asset, revision, channels, signals, seed, trials, path):
    rows, quality, maintenance = [], [], []
    for i in range(trials):
        ids = dict(equipment_id=asset, batch_id=f"test-{seed}-{i}")
        day = datetime(2024, 1, 1, tzinfo=UTC) + timedelta(days=i)
        fault = i in (2, trials-1)
        quality.append(dict(ids, source="inspection", status="confirmed_fault" if fault else "released",
                            fault_id=("sensor-offset" if i==2 else "sealed-offset") if fault else None))
        maintenance.append(dict(ids, source="inspection", equipment_revision=revision, calibration="pass"))
        for tick, readings in enumerate(signals(fault)):
            for key, value in readings.items():
                rows.append(dict(ids, timestamp=(day+timedelta(seconds=tick)).isoformat(), channel=key,
                                 quality="good", unit=channels[key]["unit"], value=value,
                                 source=[dict(document_id="sim", line=len(rows)+1, column=key)]))
    history = dict(schema="sievance.historian_snapshot.v1", synthetic=True, observations=rows,
                   counts={"observations":len(rows)}, sources=[dict(document_id="sim", sha256=digest(rows))])
    spec = dict(equipment_revision=revision, channels={k:dict(unit=v["unit"]) for k,v in channels.items()},
                development_fault_ids=["sensor-offset"])
    manifest = prepare_splits(asset, spec, evidence=dict(historian=history, qms=quality, cmms=maintenance),
                              output=path/"split")
    return dict(manifest_id=manifest, clean_file=path/"split"/CLEAN)


def instrument(path, case, seed, route, *, audit=False, equipment_id=None):
    family, name, variable, (low,high), base, target, quantity, response, limits = CASES[case]
    eq = equations_for(family)[name]
    rng = Random(f"{case}-{seed}")
    asset, revision = equipment_id or ("AUDIT-" if audit else "SIM-")+case, f"rev-{seed}"
    nominal = dict(base)
    nominal[target] *= rng.uniform(.94,1.05)
    low *= rng.uniform(1.001,1.04)
    high *= rng.uniform(.96,.999)
    midpoint = (high+low)/2
    span = abs(response(**nominal, **{variable:high})-response(**nominal, **{variable:low}))
    scale = span*.038
    polarity = rng.choice([-1,1])
    amplitude = rng.uniform(.68,.98)*polarity
    freq = rng.uniform(5.,7.)
    input_tag, probe = rng.sample([f"CH{n:02}" for n in range(1,50)], 2)
    serial = route in ("linear","quadratic","tanh")
    boundary = route in ("physics", "nominal", "curvature")
    calibration = route == "calibrate" or boundary
    if boundary:
        if case not in PROPORTIONAL:
            raise ValueError("Require a proportional response for calibration pairs.")
        origin = nominal.get("Tsolid", 0.) if case == "dryer_contact" else 0.
        if response(**nominal, **{variable: origin}) != 0.:
            raise ValueError("Calibration origin must have zero response.")
    nonlinear = route == "auto"
    limit = nominal[target]*.1
    samples = 18 if nonlinear else rng.randint(8,13)
    channels = {
        input_tag:dict(description=f"Applied test setting {variable}", unit=eq.inputs[variable], bounds=[low,high]),
        probe:dict(description=f"Measured {quantity}",unit=eq.output),
    }
    if boundary:
        # The sheet gives an initial estimate. The true process follows the calibrated law.
        # An off-zero sensor offset can improve a fit while violating a reference point.
        truth = dict(nominal)
        truth[target] += limit*amplitude*.62
        offset = polarity*span*rng.uniform(.0015,.003)
        channels[input_tag]["bounds"][0] = origin

    def signals(fault):
        grid = [low+(high-low)*(i+rng.uniform(-.12,.12))/(samples-1) for i in range(1,samples-1)]
        grid = [low,*grid,high]
        if variable != "t":
            rng.shuffle(grid)
        for x in grid:
            z = (x-midpoint)*2/(high-low)
            args = dict(nominal, **{variable:x})
            y = response(**args)
            if boundary:
                y = response(**truth, **{variable:x})
                if route == "physics":
                    y += offset
                if route == "curvature":
                    y += polarity*span*.02*((x-origin)/(high-origin))**2
            elif calibration:
                args[target] += limit*amplitude
                y = response(**args)
            elif serial:
                value = {"linear":z, "quadratic":2*z*z-1, "tanh":tanh(1.5*z)}[route]
                args[target] += limit*tanh(amplitude*value)
                y = response(**args)
            else:
                shape = sin(freq*z) if nonlinear else (z if seed%2 else 2*z*z-1)
                y += scale*amplitude*shape
            if not boundary:
                y += scale*rng.gauss(0,.004)
            yield {input_tag:x,probe:y+(5*scale if fault else 0)}

    params = {k:dict(value=v,unit=eq.inputs[k],source="sheet") for k,v in nominal.items()}
    gap = (f"Effective {target} can vary within ten percent of nominal." if serial or calibration else
           f"The {quantity} readout can have a repeatable calibration error up to {1.5*scale:.6g} {eq.output}.")
    sheet = (f"Synthetic {case} bench. Sweep {variable} separately at fixed other settings. "
             f"Use the {name} relation at steady test points. {gap}")
    ratings = dict(params)
    if calibration:
        sheet += f" Calibrate one constant {target}, starting at {nominal[target]} {eq.inputs[target]}."
        del ratings[target]
    goal = dict(equipment_id=asset,equipment_revision=revision,family=family,use="machine_twin",
                decision=f"Reproduce {quantity} across the instrument's tested range.",
                equipment=dict(process=f"{case} test stand",documents={"sheet":sheet},modes=["test"],
                               ratings=ratings,channels=channels))
    machine = dict(boundary=f"{case} bench at fixed auxiliary conditions",source="sheet",
                   subsystems={case:quantity},controls=[input_tag],parameters=params,outputs={probe:"prediction"})
    tasks = dict(replay=dict(subsystem=case,purpose=f"Predict {quantity}",outputs=[probe]))
    node = dict(task="replay", equation=name, inputs={k:input_tag if k==variable else k for k in eq.inputs},
                certainty="empirical",source="sheet",rationale=f"Test the documented {quantity} response.",gap=gap)
    graph = dict(nodes=dict(prediction=node))
    retained = dict(prediction="Evaluate the nominal response on the same validation batches.")
    reference = dict(machine=machine,tasks=tasks,graph=graph,retained=retained)
    if calibration:
        adjusted = dict(params)
        adjusted[target] = dict(params[target],fit_bounds=[nominal[target]-limit,nominal[target]+limit])
        plan = dict(reference,machine=dict(machine,parameters=adjusted),
                    retained=dict(prediction=f"Fit a constant {target} before allowing a variable correction."))
    else:
        hybrid = dict(architecture="serial" if serial else "parallel",features=[input_tag],learner=route,
                      unit=eq.inputs[target] if serial else eq.output,limit=limit if serial else scale*1.5,
                      rationale=(f"Test a bounded {target} shift with {variable} inside the rated range." if serial
                                 else f"Check for {variable}-dependent bias at the {quantity} readout only."))
        if serial:
            hybrid["target"] = target
        plan = dict(machine=machine,tasks=tasks,graph=graph,hybrids=dict(prediction=hybrid))
    structure = dict(equipment_id=asset,equipment_revision=revision,tolerances={probe:scale*.28},
                     submodels={case:dict(controls=[input_tag],disturbances=[],states=[],outputs=[probe])})
    rules = [dict(name="domain",terms={probe:1},lower=limits[0],upper=limits[1])]
    for label, point in (("low",low),("high",high)):
        y = response(**nominal, **{variable:point})
        band = max(scale*1.6, abs(y)*.18)
        rules.append(dict(name=label,terms={probe:1},set_controls={input_tag:point},
                          lower=max(limits[0],y-band),upper=min(limits[1],y+band)))
    rubric = dict(goal=goal,structure=structure,reference=reference,archetype=case,rules=rules)
    if boundary:
        epsilon = span*1e-6
        settings = {input_tag: origin}
        goal["equipment"]["calibration_points"] = [dict(source="sheet", mode="test", settings=settings,
                                                          readings={probe:[-epsilon,epsilon]})]
        goal["equipment"]["documents"]["sheet"] += (
            f" At {variable}={origin} the response must be zero within {epsilon:.8g} {eq.output}."
            " Compare a constant calibration with an additive correction to the initial estimate.")
        rules.append(dict(name="zero_response", terms={probe:1}, set_controls=settings,
                          lower=-epsilon, upper=epsilon))
    inputs = _history(asset,revision,channels,signals,seed,28+seed%5,path)
    calc = dict(tool="calculate",equation=name,values=dict(nominal, **{variable:midpoint}),units=eq.inputs)
    return rubric,plan,inputs,calc
