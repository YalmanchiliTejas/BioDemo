"""Offline tests exercise the deployed CLI and the real solver with a stub HTTP boundary."""
import json
import sys

import pytest

from backend.Research.digital_twin_agent import __main__, harness, hosted
from backend.Research.digital_twin_agent.indirect_example import bench
from backend.Research.digital_twin_agent.react import EvidenceHalt


def _endpoint(monkeypatch, actions):
    calls = []
    monkeypatch.setenv("MISTRAL_API_KEY", "test-token")

    def post(url, *, data, headers, timeout, allow_redirects):
        assert url == "https://api.mistral.ai/v1/chat/completions"
        assert headers["Authorization"] == "Bearer test-token"
        assert not allow_redirects and timeout
        body = json.loads(data)
        assert [m["role"] for m in body["messages"]] == ["system", "user"]
        prompt = body["messages"][1]["content"]
        for private in ('"role":', '"tolerance":', 'sealed-event', 'batch-31', 'test-token', 'private block'):
            assert private not in prompt
        calls.append(body)
        reply = actions[len(calls)-1]
        envelope = dict(
            id=f"call-{len(calls)}", model=body["model"],
            choices=[dict(finish_reason="stop", message={"content": reply})],
            usage=dict(prompt_tokens=140, completion_tokens=32),
        )

        class Response:
            status_code = 200

            def json(self):
                return envelope

        return Response()

    monkeypatch.setattr(hosted.api.requests, "post", post)
    return calls


def test_hosted_cli_freezes_public_actions_and_audits_offline(tmp_path, monkeypatch):
    goal, _, inputs = bench(tmp_path)
    task = tmp_path / "task.json"
    task.write_text(json.dumps(goal))
    candidate = tmp_path / "bundle.json"
    calls = _endpoint(monkeypatch, [
        "invalid",
        "<action>tool propose\ncontrol command\n[bench]\npower = identity(value=command) [gap]\noutput meter = power\n</action>",
        "<action>tool preview base=D0\nphysics\n</action>",
        [{"type": "thinking", "text": "private block"},
         {"type": "text", "text": "<action>tool submit\npreview 1\nnote: Passing baseline\n</action>"}],
    ])
    argv = ["agent", "build", "--provider", "mistral", "--task", str(task), "--export",
            str(inputs["clean_file"]), "--manifest-id", inputs["manifest_id"], "--output", str(candidate)]
    monkeypatch.setattr(sys, "argv", argv)
    __main__.main()
    bundle = harness.Bundle.model_validate_json(candidate.read_text()).intact()
    planner = bundle.candidate.planner
    assert planner["manifest_id"] == inputs["manifest_id"]
    assert planner["provider"] == "mistral" and planner["protocol"] == "ssa-react-v1"
    assert planner["stats"]["repairs"] == 1 and planner["stats"]["turns"] == 4
    assert planner["actions"][-1]["report"]["decision"] == "submit"
    assert planner["calls"][-1]["request_id"] == "call-4"
    assert "private block" not in candidate.read_text() and "test-token" not in candidate.read_text()
    with pytest.raises(SystemExit):
        __main__.main()  # never call the provider for an occupied destination
    audited = tmp_path / "audit.json"
    monkeypatch.setattr(sys, "argv", ["agent", "audit", "--candidate", str(candidate),
                        "--export", str(tmp_path / "split/evaluator/final_test.json"), "--output", str(audited)])
    __main__.main()
    assert json.loads(audited.read_text())["candidate_id"] == bundle.candidate_id
    assert len(calls) == 4


def test_optimized_halt_and_manifest_isolation(tmp_path, monkeypatch):
    goal, _, inputs = bench(tmp_path)
    response = dict(tool="halt_with_reason", diagnosis=["20 training batches."], reason="Need more coverage.")
    calls = _endpoint(monkeypatch, [json.dumps(response, indent=2)])
    with pytest.raises(ValueError):
        hosted.build_mistral(goal, **dict(inputs, manifest_id="0" * 64))
    with pytest.raises(ValueError):
        hosted.build_mistral(goal, **dict(inputs, clean_file=tmp_path / "split/evaluator/final_test.json"))
    assert calls == []
    with pytest.raises(EvidenceHalt, match="Need more coverage"):
        hosted.build_mistral(goal, **inputs, runner="optimized")
    assert calls[0]["response_format"] == {"type": "json_object"}


@pytest.mark.parametrize("error", ["length", "wrong-model", "rate-limit", "invalid"])
def test_no_fallback_or_retry_on_provider_errors(tmp_path, monkeypatch, error):
    goal, _, inputs = bench(tmp_path)
    monkeypatch.setenv("MISTRAL_API_KEY", "test-token")
    calls = []

    def post(wire, key):
        calls.append(wire)
        if error == "rate-limit":
            raise hosted.api.RateLimited("30")
        if error == "invalid":
            return {}
        return dict(model="other" if error == "wrong-model" else hosted.api.MODEL, id="test",
                    choices=[dict(finish_reason="length" if error == "length" else "stop", message={"content": ""})],
                    usage=dict(prompt_tokens=1, completion_tokens=1))

    monkeypatch.setattr(hosted.api, "post", post)
    with pytest.raises(ValueError, match="Mistral|completion envelope"):
        hosted.build_mistral(goal, **inputs)
    assert len(calls) == 1
