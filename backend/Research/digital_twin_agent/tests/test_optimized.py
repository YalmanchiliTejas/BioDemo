"""Exercise prefix stability, guarded decoding and recovery through the public runner."""

import json

import pytest

from backend.Research.digital_twin_agent import harness
from backend.Research.digital_twin_agent import optimized as opt
from backend.Research.digital_twin_agent import optimized_protocol as protocol
from backend.Research.digital_twin_agent.indirect_example import bench
from backend.Research.digital_twin_agent.react import EvidenceHalt


def test_public_bootstrap_repair_patch_and_cache(tmp_path):
    goal, plan, inputs = bench(tmp_path)
    stats, prompts, events = {}, [], []

    def probe(view, args):
        assert "export" not in view and args == {}
        view["public"]["DOCS_EXCERPT"].clear()
        return {"max_error": 0.137}

    def act(prompt):
        tail, facts = protocol.prompt_state(prompt)
        if prompts:
            assert prompt.startswith(prompts[-1].rsplit("NEXT ", 1)[0])
        prompts.append(prompt)
        assert all(s not in prompt for s in ('"role":', '"tolerance":', "sealed-event", "batch-31"))
        assert tail["turns_left"] == 7 - len(prompts)
        if len(prompts) == 1:
            assert set(tail["tools"]) == {"halt_with_reason", "propose_physics", "detail"}
            assert "1.2" not in facts and "PASS" not in facts
            return '{"tool":"submit","preview_id":99}'
        if len(prompts) == 2:
            assert "Rejected " in prompt
            return json.dumps({"tool": "detail", "diagnosis": ["Check 20 training batches."]})
        if len(prompts) == 3:
            assert "0.137" in facts
            plan["graph"]["nodes"]["power"]["inputs"]["value"] = "meter"
            return json.dumps(
                dict(
                    tool="propose_physics",
                    diagnosis=["Probe error 0.137."],
                    **{k: plan[k] for k in ("machine", "tasks", "graph")},
                )
            )
        if len(prompts) == 4:
            assert "preview_batch" not in tail["tools"] and "FAIL" in facts
            patch = {"graph": {"nodes": {"power": {"inputs": {"value": "command"}}}}}
            return json.dumps(
                {"tool": "patch_physics", "base": "D0", "patch": patch, "diagnosis": ["Binding FAIL."]}
            )
        if len(prompts) == 5:
            assert tail["passing"] == ["D1"] and "PASS" in facts
            assert "Nominal delivery" not in prompt
            return json.dumps(
                {
                    "tool": "preview_batch",
                    "base": "D1",
                    "candidates": [{}, {}],
                    "diagnosis": ["Physics PASS. Compare candidates."],
                }
            )
        rows = events[-1]["observation"]["candidates"]
        value = rows[0]["val_rmse"]["meter"]
        submit = {
            "tool": "submit",
            "preview_id": 1,
            "reason": "Valid.",
            "diagnosis": ["PASS with RMSE 99999.123."],
        }
        with pytest.raises(ValueError, match="exact validation"):
            protocol.parse(json.dumps(submit), prompt)
        return json.dumps(dict(submit, diagnosis=[f"Validation RMSE {value}."]))

    bundle = harness.run_agent_from_split(
        goal,
        **inputs,
        planner={"source": "checkpoint_evaluation"},
        runner="optimized",
        sample=act,
        stats=stats,
        record=events.append,
        summarize=lambda public: {"n": public["SENSOR_DATA_SUMMARY"]["train_batches"]},
        diagnostics={"detail": opt.Diagnostic("Public summary", probe)},
    )
    assert bundle.intact().candidate.planner["manifest_id"] == inputs["manifest_id"]
    assert stats["repairs"] == stats["invalid_actions"] == stats["cache_hits"] == 1
    assert stats["fits"] == 1 + len(bundle.candidate.task.train)
    assert stats["turns"] == 6


def test_schema_repair_only_once_and_never_in_constrained_mode(tmp_path):
    goal, _, inputs = bench(tmp_path)
    stats = {}
    with pytest.raises(ValueError, match="finite"):
        harness.run_agent_from_split(
            goal,
            **inputs,
            planner={"source": "training_rollout"},
            runner="optimized",
            sample=lambda p: "bad",
            stats=stats,
        )
    assert stats["turns"] == 2 and stats["repairs"] == 1

    def request(endpoint, body=None):
        if endpoint == "/server_info":
            return {"model_path": opt.BASE_MODEL, "revision": "a" * 40, "inkling2_loop_num_passes": 3}
        variants = body["response_format"]["json_schema"]["schema"]["anyOf"]
        assert [v["properties"]["tool"]["const"] for v in variants] == ["propose_physics", "halt_with_reason"]
        return {
            "id": "id",
            "choices": [{"text": "{}"}],
            "usage": {"completion_tokens": 4},
            "sievance_execution": {"generation_id": "id", "completed_tokens": 4, "passes_by_token": [[3, 4]]},
        }

    with pytest.raises(ValueError, match="unavailable"):
        harness.run_agent_from_split(
            goal,
            **inputs,
            planner={"revision": "a" * 40},
            runner="optimized",
            request=request,
            constrained=True,
            stats=stats,
        )
    assert stats["turns"] == 1 and stats["repairs"] == 0 and stats["completion_tokens"] == 4
    with pytest.raises(ValueError, match="differs"):
        harness.run_agent_from_split(
            goal, **inputs, planner={"revision": "b" * 40}, runner="optimized", request=request
        )
    with pytest.raises(ValueError, match="Private"):
        harness.run_agent_from_split(
            goal, **inputs, planner={}, runner="optimized", summarize=lambda _: {"role": "output"}
        )


def test_no_example_citations_and_bounded_replies(tmp_path):
    goal, _, inputs = bench(tmp_path)

    def act(prompt):
        answer = {"tool": "halt_with_reason", "reason": "Insufficient.", "diagnosis": ["Only 20 batches."]}
        for bad in ("PASS status.", "Error 6.3 W.", "Too long 20" + " " * 250, "20\nlines."):
            with pytest.raises(ValueError):
                protocol.parse(json.dumps(dict(answer, diagnosis=[bad])), prompt)
        with pytest.raises(ValueError):
            protocol.parse(json.dumps(answer) + " " * 65536, prompt)
        return json.dumps(answer)

    with pytest.raises(EvidenceHalt):
        harness.run_agent_from_split(
            goal, **inputs, planner={"source": "training_rollout"}, runner="optimized", sample=act
        )


def test_reading_from_document_counts_but_invented_status_does_not():
    prompt = protocol.HEADER + 'BRIEF {"documents":{"sheet":"Maximum 0.0977249 m/s. PASS."}}\n'
    prompt += 'NEXT {"tools":["halt_with_reason"]}\nAction '
    action = {"tool":"halt_with_reason", "reason":"Insufficient", "diagnosis":["Limit 0.0977249 m/s."]}
    assert protocol.parse(json.dumps(action), prompt) == action
    with pytest.raises(ValueError):
        protocol.parse(json.dumps(dict(action, diagnosis=["Status PASS."])), prompt)
