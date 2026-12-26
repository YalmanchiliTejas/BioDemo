"""End-to-end tests for SSA port-graph compiler, runner, fail-closed reports."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from backend.Research.digital_twin_agent import harness
from backend.Research.digital_twin_agent import ssa_protocol as ssa
from backend.Research.digital_twin_agent.indirect_example import bench
from backend.Research.rl_environment.machine_grpo import MachineGrader
from backend.Research.training import mistral_cases as mc
from backend.Research.training import ssa_teacher


def test_ssa_syn_chamber_end_to_end_real_grader(tmp_path):
    """Compile a 12-line flat SSA model for SYN-CHAMBER and pass the real private MachineGrader."""
    task = mc.fixture(tmp_path, "chamber", 1000011, "coupled", None)
    grader = MachineGrader(task.rubric, manifest_id=task.manifest_id, clean_file=task.clean_file)

    turns = [
        """<think>
Two thermal lumps (shelf and wall) with fan modes off/on and contact conductance gap up to 0.8 W/K.
Use flat SSA equations grouped by [shelf] and [wall]. Python auto-derives tasks, deps, connections, and ratings.
</think>
<action>
tool propose
control heater
disturbance ambient

[shelf]
state Ts = shelf_probe
q_contact = conductance(Th=Ts, Tc=Tw, UA=contact) gap="Contact conductance varies with heater power"
shelf_net = subtract(left=heater, right=q_contact)
d/dt Ts = thermal_storage(Qnet=shelf_net, C=shelf_c)
output shelf_probe = Ts

[wall]
state Tw = wall_probe
q_room = conductance(Th=Tw, Tc=ambient, UA=passive)
mode on: q_room = conductance(Th=Tw, Tc=ambient, UA=forced)
wall_net = subtract(left=q_contact, right=q_room)
d/dt Tw = thermal_storage(Qnet=wall_net, C=wall_c)
output wall_probe = Tw
</action>""",
        """<think>
D0 passed physics. Compare baseline physics against bounded serial correction on q_contact.UA (limit 0.8 W/K).
</think>
<action>
tool preview base=D0
physics
serial q_contact.UA linear(heater) limit=0.8
</action>""",
        """<think>
Preview 2 passed physics with lower validation RMSE than Preview 1. Submit Preview 2.
</think>
<action>
tool submit
preview 2
note: Serial contact conductance correction reduces validation error within the documented bound.
</action>""",
    ]
    idx = {"n": 0}

    def sample(_step, _prompt):
        text = turns[idx["n"]]
        idx["n"] += 1
        return {"text": text, "request_id": f"r{idx['n']}", "finish": "stop", "model": "mistral-5-flash"}

    result = ssa_teacher.rollout(task, sample, grader=grader)
    assert result["outcome"] == "winner", result
    assert result["grade"]["reward"] > 0
    assert result["grade"]["failures"] == []
    # Verify deterministic report contains exact numeric metrics authored by Python
    final_report = result["trace"][-1]["report"]
    assert final_report["decision"] == "submit"
    assert final_report["preview_id"] == 2
    assert "shelf_probe" in final_report["selected"]["val_rmse"]
    assert any("Preview 2 PASS:" in line for line in final_report["diagnosis"])


def test_ssa_coverage_halt_renders_exact_endpoints_deterministically(tmp_path):
    """Coverage halt requires only channel + side; Python looks up exact floats and passes _halt_grade."""
    task = mc.fixture(tmp_path, "press_density", 1000010, "linear", ("minimum", 0.05, True))
    grader = MachineGrader(task.rubric, manifest_id=task.manifest_id, clean_file=task.clean_file)
    req = ssa_teacher.coverage(grader)
    assert req and req["missing"]
    side = "min" if req["target"] < req["observed"] else "max"

    reply = f"""<think>
Required {req['tag']} endpoint lies outside observed training support. Halt immediately.
</think>
<action>
tool halt
coverage {req['tag']} {side}
note: Operating target lies outside observed training range.
</action>"""

    result = ssa_teacher.rollout(
        task,
        lambda _step, _prompt: {"text": reply, "request_id": "r0", "finish": "stop", "model": "mistral-5-flash"},
        grader=grader,
    )
    assert result["outcome"] == "winner", result
    assert result["grade"]["reward"] == 1.0
    reason = result["trace"][-1]["report"]["reason"]
    assert str(req["target"]) in reason and str(req["observed"]) in reason


def test_ssa_limit_auto_and_fail_closed_hallucination_guard(tmp_path):
    """Verify auto-inferred unit, limit=auto on serial_limits, and fail-closed note checks."""
    goal, _plan, inputs = bench(tmp_path)

    def act_bad_note(prompt):
        tail, _, _, _ = ssa.prompt_state(prompt)
        if tail["stage"] == "formulate":
            return """<action>
tool propose
control command
[bench]
power = identity(value=command) gap="readout drift"
output meter = power
</action>"""
        if tail["stage"] == "compare":
            return """<action>
tool preview base=D0
physics
parallel power linear(command) limit=5
</action>"""
        # Attempt to sneak a fabricated float into submit note -> must fail closed!
        return """<action>
tool submit
preview 1
note: Selected passing model with fabricated RMSE 333.35227476375585 W.
</action>"""

    with pytest.raises(ValueError, match="Unverified number"):
        harness.run_agent_from_split(
            goal,
            **inputs,
            planner={"source": "checkpoint_evaluation"},
            runner="ssa",
            sample=act_bad_note,
            repair=False,
        )


def test_ssa_patch_fit_param_ten_percent_and_space_unit():
    brief = {
        "process": "transfer_velocity test stand",
        "documents": {"sheet": "Calibrate one constant D, starting at 0.032602973507449756 m."},
        "channels": {
            "CH49": {"unit": "m^3/s", "description": "Q"},
            "CH21": {"unit": "m/s", "description": "v"},
        },
        "ratings": {},
    }
    base_ast = ssa._parse_propose_or_patch_lines(
        [
            "control CH49",
            "param D = 0.032602973507449756 unit=m",
            "param h = 13.75 unit=W/(m^2 K)",
            "v = pipe_velocity(Q=CH49, D=D) [gap]",
            "output CH21 = v",
        ],
        is_patch=False,
    )
    patch_ast = ssa._parse_propose_or_patch_lines(["fit_param D 10%"], is_patch=True)
    merged = ssa.merge_ssa_ast(base_ast, patch_ast)
    compiled = ssa.compile_ssa_to_plan_dict(merged, brief)
    lo, hi = compiled["machine"]["parameters"]["D"]["fit_bounds"]
    assert pytest.approx(lo) == 0.032602973507449756 * 0.9
    assert pytest.approx(hi) == 0.032602973507449756 * 1.1
    assert compiled["machine"]["parameters"]["h"]["unit"] == "W/(m^2 K)"


def test_ssa_snapshot_freeze_and_verify(tmp_path: Path):
    from backend.Research.training import ssa_snapshot

    archive = tmp_path / "archive"
    raw = archive / "raw" / "0000" / "000"
    raw.mkdir(parents=True)
    (archive / "config.json").write_text(json.dumps({"version": ssa.VERSION}))
    mid = "m0"
    (raw / "result.json").write_text(
        json.dumps({"version": ssa.VERSION, "manifest_id": mid, "outcome": "winner"})
    )
    (raw / "00.json").write_text(json.dumps({"prompt": "p"}))
    progress = {"processed": 1, "target": 10, "winners": 1}
    dest = tmp_path / "snap"
    ssa_snapshot.freeze(archive, dest, progress, [{"index": 0, "manifest": mid}], minimum=1)
    assert (dest / "snapshot.json").is_file()
    ssa_snapshot.verify_snapshot(dest, {mid}, [mid], minimum=1)


def test_render_report_handles_dict_violations():
    class FakeEngine:
        rows = {
            1: {"physics": "PASS", "val_rmse": {"CH1": 0.1}, "train_rmse": {"CH1": 0.09}, "selected": {}, "violations": []},
            2: {"physics": "FAIL", "val_rmse": {"CH1": 0.05}, "train_rmse": {"CH1": 0.04}, "selected": {}, "violations": [{"tag": "CH1", "predicted": 1.2}]},
        }

    rep = ssa.render_report({"tool": "submit", "preview_id": 1, "note": "Valid."}, FakeEngine())
    assert any("Rejected Preview 2 FAIL:" in line and "CH1" in line for line in rep["diagnosis"])
