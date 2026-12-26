import json

import pytest

from backend.Research.digital_twin_agent import react_benchmark as bench


def test_longest_prefix_includes_repairs_and_earlier_matches():
    calls = [("abcd", "12", None), ("az", "3", None), ("abcdX", 4, 5)]
    report = bench.token_cost(calls, str.encode)
    assert report == {
        "prompt_tokens": 11,
        "prefix_cache_hit_ratio": 5 / 11,
        "reused_prefix_tokens": 5,
        "uncached_prefill_tokens": 6,
        "decode_tokens": 7,
        "effective_layer_tokens": 13 * 48,
    }
    with pytest.raises(ValueError, match="disagrees"):
        bench.token_cost([("abcd", 20, 3)], str.encode)
    assert bench._union_seconds([(2, 4), (1, 3), (5, 6)]) == 4


def test_paired_scripts_replay_sealed_chamber():
    report = bench.benchmark()
    assert report["mode"] == "scripted" and report["model"] is None
    legacy, optimized = report["runs"]
    assert (legacy["runner"], optimized["runner"]) == ("legacy", "optimized")
    assert legacy["turns"] == 18 and optimized["turns"] == 3
    for arm in (legacy, optimized):
        assert arm["structure_pass"] and arm["audit_pass"]
        assert set(arm["rmse"]) == {"shelf_probe", "wall_probe"}
        assert arm["wall_seconds"] >= arm["solver_seconds"] > 0
        assert arm["llm_seconds"] == 0 and arm["solver_fits"] >= 6
        assert arm["invalid_actions"] == arm["repairs"] == 0
        assert 0 < arm["prefix_cache_hit_ratio"] < 1
    assert optimized["solver_fits"] < legacy["solver_fits"]
    assert optimized["rmse"] == pytest.approx(legacy["rmse"])


@pytest.mark.parametrize("runner", ("legacy", "optimized"))
def test_served_benchmark_rejects_unmetered_loops(tmp_path, runner):
    def serve(endpoint, body):
        if endpoint == "/server_info":
            return {"model_path": bench.MODEL, "revision": bench.REVISION, "inkling2_loop_num_passes": 3}
        return {
            "choices": [{"text": '{"tool":"halt_with_reason","reason":"missing evidence"}'}],
            "usage": {"completion_tokens": 12},
        }

    goal, plan, manifest = bench.machine_example.example(tmp_path)
    with pytest.raises(RuntimeError, match="pass counters"):
        bench._episode(runner, goal, tmp_path / "split" / bench.CLEAN, manifest, plan, str.encode, serve)


@pytest.mark.parametrize("runner", ("legacy", "optimized"))
def test_served_malformed_call_charged_and_halt_kept(tmp_path, runner):
    halt = {"tool": "halt_with_reason", "reason": "missing evidence"}
    if runner == "optimized":
        halt["diagnosis"] = ["Only 5 training batches observed."]
    responses = iter(["not-json", json.dumps(halt)])

    def serve(endpoint, body):
        if endpoint == "/server_info":
            return {"model_path": bench.MODEL, "revision": bench.REVISION, "inkling2_loop_num_passes": 3}
        return {
            "id": "call",
            "choices": [{"text": next(responses)}],
            "usage": {"completion_tokens": 12},
            "sievance_execution": {"generation_id": "call", "completed_tokens": 12, "passes_by_token": [[3, 12]]},
        }

    goal, plan, manifest = bench.machine_example.example(tmp_path)
    report, bundle = bench._episode(
        runner, goal, tmp_path / "split" / bench.CLEAN, manifest, plan, str.encode, serve
    )
    assert bundle is None and report["status"] == "halt"
    assert report["turns"] == 2 and report["decode_tokens"] == 24
    assert report["invalid_action_rate"] == 0.5
    assert report["repairs"] == int(runner == "optimized")
    assert report["llm_seconds"] > 0
