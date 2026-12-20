"""Scripted control. It receives the same public action responses as the policy."""


def prepare(obs, send):
    # This policy sees only public JSON. No seed, simulator, hidden laws or evaluator access.
    units = {v: k for k, v in obs["units"].items()}
    tags = {
        s: units[u]
        for s, u in zip(
            ("u", "d", "i", "w", "q", "phase"),
            ("V", "N m", "A", "rad/s", "rad", "code"),
        )
    }
    sample = send(tool="read", batch="B0", start=53)["result"]
    edge = next(i for i, r in enumerate(sample) if r[tags["u"]] == 0)
    relay = next(i for i, r in enumerate(sample) if r[tags["phase"]] == 2)
    send(
        tool="audit",
        tags=tags,
        states=["i", "w", "q"],
        phases=["drive", "brake", "coast"],
        sparse="q",
        lead=relay - edge,
        sample={
            "batch": "B0",
            "tick": 53 + relay,
            "current": round(sample[relay][tags["i"]], 4),
        },
    )
    laws = ["inductor", "rotor", "shaft"]
    if "spring" in obs["schematic"]:
        laws.append("spring")
    send(tool="assemble", laws=laws)
    send(tool="calibrate", batches=["B0", "B1", "B3", "B4"])
    return send(tool="triage")


def reference(obs, send):
    triage = prepare(obs, send)
    if triage["stage"] == "learn":
        proposals = []
        for site, diag in triage["result"]["residuals"].items():
            if diag["rms"] > 0.05:
                feature = max("iw", key=diag["association"].get)
                proposals.append(
                    {
                        "port": site,
                        "inputs": [feature],
                        "basis": "spline",
                        "knots": [0.6, 1.3, 2.2, 3.2],
                    }
                )
        if proposals:
            for knots in ([0.6, 1.3, 2.2, 3.2], [0.45, 0.95, 1.55], [0.6, 1.35]):
                for term in proposals:
                    if term["inputs"] == ["w"] or len(proposals) == 1:
                        term["knots"] = knots
                test = send(tool="learn", terms=proposals)
                if test["stage"] == "ready":
                    break
            if test["stage"] != "ready":
                return send(tool="stop")
        else:
            return send(tool="stop")
    return send(tool="freeze")
