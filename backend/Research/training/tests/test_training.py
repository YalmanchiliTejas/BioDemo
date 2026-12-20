"""No network or production weights. Exercise LoRA, reward filtering and frozen replay."""
import json
from pathlib import Path
import sys

import pytest

torch = pytest.importorskip("torch")
pytest.importorskip("peft")
from safetensors.torch import load_file
from tokenizers import Tokenizer
from tokenizers.models import WordLevel
from tokenizers.pre_tokenizers import WhitespaceSplit
from transformers import GPT2Config, GPT2LMHeadModel, PreTrainedTokenizerFast

from backend.Research.digital_twin_agent.machine_example import example, structure_key
from backend.Research.rl_environment.grpo_demo import fixture, script
from backend.Research.training import train, validate, test as heldout
from backend.Research.training.machine_demo import actions
from backend.Research.training.policy import Policy


def write(path, data):
    path.write_text(json.dumps(data, default=str) + "\n")
    return str(path)


def tiny(path):
    torch.manual_seed(7)
    torch.set_num_threads(1)
    vocab = ["<unk>", "<eos>", "Action", "success", "failure", '{"tool":"inspect_equipment"}']
    engine = Tokenizer(WordLevel({k: i for i, k in enumerate(vocab)}, unk_token="<unk>"))
    engine.pre_tokenizer = WhitespaceSplit()
    PreTrainedTokenizerFast(tokenizer_object=engine, unk_token="<unk>", eos_token="<eos>").save_pretrained(path)
    GPT2LMHeadModel(GPT2Config(vocab_size=len(vocab), n_positions=4096, n_embd=8, n_layer=1, n_head=1,
                              eos_token_id=1, bos_token_id=1)).save_pretrained(path)


@pytest.mark.parametrize("scripted", [False, True])
def test_pipeline(tmp_path, monkeypatch, scripted):
    base = tmp_path/"base"
    tiny(base)
    rubric, plan, inputs = fixture(tmp_path/"practice")
    split = "test" if scripted else "validation"
    partitions = {"train": ["teacher", "bench"], split: ["SYN-CHAMBER"]}
    rubric["partitions"] = partitions
    common = ["run", "--model", str(base), "--partitions", write(tmp_path/"ids", partitions),
              "--device", "cpu"]
    target = tmp_path/"run"
    data = dict(prompt="teacher context " * 24 + "Action ", completion='{"tool":"inspect_equipment"}',
                equipment_id="teacher", manifest_id="f"*64, source="synthetic")
    goal, design, manifest = example(tmp_path/"audit")
    if scripted:
        # Replace generation only. Compute real returns, gradients, optimizer steps and audits.
        commands = [script(plan), script(rubric["reference"])]
        teacher = actions(design)

        def sample(self, prompt, *, stochastic):
            if not stochastic:
                return json.dumps(next(teacher)), None
            if prompt.endswith("Remaining actions 24\nAction "):
                self.rollout = getattr(self, "rollout", -1) + 1
            return commands[self.rollout](prompt), ([2], [3+self.rollout, 1])

        monkeypatch.setattr(Policy, "generate", sample)
        training = ["--method", "grpo"]
    else:
        common.extend(["--max-steps", "2", "--max-tokens", "3"])
        training = ["--method", "sft-grpo", "--sft-data", write(tmp_path/"sft", data)]
    monkeypatch.setattr(sys, "argv", common + training + ["--group-size", "2", "--grpo-data",
                        write(tmp_path/"grpo", dict(inputs, rubric=rubric)), "--output", str(target)])
    train.main()
    stages = json.loads((target/"result.json").read_text())["stages"]
    from tensorboard.backend.event_processing.event_accumulator import EventAccumulator
    events = EventAccumulator(str(target/"debugging/tensorboard")).Reload()
    if scripted:
        assert len(events.Scalars("grpo/update/loss")) == 2
        assert events.Scalars("grpo/group/reward/positive_fraction")[0].value == .5
        assert stages[0]["updates"] == 2 and stages[0]["kept"] == 1
    else:
        assert events.Scalars("grpo/group/groups/all_failed")[0].value == 1
        assert "grpo/update/loss" not in events.Tags()["scalars"]
        assert stages[0]["updates"] == 1 and stages[1]["dropped"] == 1
        assert not (target/"grpo-1").exists()
    checkpoint = Path(stages[0]["checkpoint"])
    weights = load_file(checkpoint/"adapter_model.safetensors")
    assert any(torch.count_nonzero(t) for key, t in weights.items() if "lora_B" in key)
    row = dict(goal=goal, structure=structure_key(), manifest_id=manifest, clean_file="audit/split/development/clean.json",
               final_file="audit/split/evaluator/final_test.json")
    args = common + ["--checkpoint", str(checkpoint)]
    monkeypatch.setattr(sys, "argv", args + [f"--{split}-data", write(tmp_path/"tasks",row),
                                            "--output", str(tmp_path/"out")])
    (heldout if scripted else validate).main()
    report = json.loads((tmp_path/"out/result.json").read_text())
    scores = EventAccumulator(str(tmp_path/"out/debugging/tensorboard")).Reload()
    assert scores.Scalars(f"{split}/task/pass_fraction")[0].value == int(scripted)
    assert report["correct_structure"] == int(scripted)
    assert report["tasks"] == 1 and report["submitted"] == report["meets_replay_limit"] == int(scripted)
    assert all(torch.equal(value, weights[key]) for key, value in
               load_file(checkpoint/"adapter_model.safetensors").items())
    if not scripted:
        monkeypatch.setattr(sys, "argv", args + ["--output", str(tmp_path/"test"), "--test-data", str(tmp_path/"tasks")])
        with pytest.raises(ValueError, match="partition"):
            heldout.main()


def test_cold_bridge_grpo_cpu(tmp_path, monkeypatch):
    """Two teacher episodes for this CPU smoke test. Production count checks run separately."""
    from types import SimpleNamespace
    from backend.Research.training.inputs import Practice, TeacherEpisode
    from backend.Research.training.runtime import _train

    base = tmp_path/"base"
    tiny(base)
    args = SimpleNamespace(device="cpu", model=base, checkpoint=None, rank=4, max_tokens=64,
                           context=4096, output=tmp_path, epochs=1, cold_epochs=1, max_steps=24,
                           group_size=2, bridge_rollouts=8, bridge_min_reward=.5, lr=1e-4,
                           grpo_lr=5e-6, beta=.04, passes=1, clip=.2)
    policy = Policy(args, training=True)
    rubric, plan, inputs = fixture(tmp_path/"data")
    practice = Practice(**inputs, rubric=rubric)
    teacher = script(plan)
    actions = [json.loads(teacher("")) for _ in range(10)]
    actions.insert(5, {"tool": "lobo_summary"})
    submission = TeacherEpisode(**inputs, rubric=rubric, source="teacher", actions=actions)
    halt = {"tool":"halt_with_reason","reason":"Missing engineering evidence."}
    abstain = TeacherEpisode(**inputs, rubric=rubric, source="review", actions=actions[:2]+[halt],
                             reviewed_halt=halt["reason"])

    def dataset(stage, rows):
        return SimpleNamespace(stage=stage, rows=lambda: iter(rows), count=len(rows),
                               sha256=stage, receipt=lambda: {"inventory":"example"}, manifests={stage})

    # Reuse a tiny physical fixture here to exercise the optimizer, never the CLI split guard.
    stages = [dataset("cold-start", [submission, abstain]), dataset("bridge",[practice]),
              dataset("grpo",[practice])]
    samples = [script(plan)] + [script(rubric["reference"]) for _ in range(7)]
    samples += [script(plan),script(rubric["reference"])]
    weights = []
    def sample(prompt, *, stochastic):
        assert stochastic
        if prompt.endswith("Remaining actions 24\nAction "):
            weights.append(policy.snapshot())
        i = len(weights)-1
        return samples[i](prompt), ([2],[3 + (i % 2),policy.eos])
    monkeypatch.setattr(policy,"generate",sample)
    result = _train(policy, stages, args, {"manifests":[], "base":policy.base})
    cold, bridge, grpo = result["stages"]
    assert cold["reviewed_halts"] == 1 and cold["updates"] == 14
    assert bridge["sampled"] == 8 and bridge["episodes"] == 1 and bridge["updates"] == 10
    assert grpo["kept"] == grpo["updates"] == 1
    for w in weights[1:8]:
        assert all(torch.equal(a,b) for a,b in zip(weights[0],w,strict=True))
    assert any(not torch.equal(a,b) for a,b in zip(weights[0],weights[8],strict=True))
    for stage in result["stages"]:
        assert (Path(stage["checkpoint"])/"receipt.json").is_file()

    from tensorboard.backend.event_processing.event_accumulator import EventAccumulator
    events = EventAccumulator(str(tmp_path/"debugging/tensorboard")).Reload()
    assert len(events.Scalars("cold-start/update/loss")) == 14
    assert len(events.Scalars("bridge/update/loss")) == 10
    assert events.Scalars("bridge/group/accepted")[0].value == 1
    assert events.Scalars("grpo/group/steps/expected")[0].value == 7
    assert events.Scalars("grpo/group/steps/mean_absolute_deviation")[0].value == 3
    assert events.Scalars("grpo/group/sampling/tokens_per_second")[0].value > 0
    assert events.Scalars("grpo/update/reference_kl")[0].value >= 0
    assert events.Scalars("grpo/group/integrity/reward_mismatch")[0].value == 0
    snapshot = json.loads((tmp_path/"debugging/grpo-1.json").read_text())
    assert snapshot["checkpoint"] == grpo["checkpoint"]
    scalars = (tmp_path/"debugging/metrics.jsonl").read_text()
    assert "rated_band" not in scalars and "prompt" not in scalars

    # Simulate losing the process after the last group but before exporting the adapter.
    state = torch.load(tmp_path/"debugging/latest.pt", map_location="cpu", weights_only=True)
    assert state["stage"] == "grpo" and state["step"] == 1
    assert any(not torch.equal(a, b) for a, b in zip(state["adapters"], state["reference"], strict=True))
    args.output = tmp_path/"recovered"
    args.output.mkdir()
    resumed = Policy(args, training=True)
    monkeypatch.setattr(resumed, "generate", lambda *a, **kw: pytest.fail("replayed a completed group"))
    report = _train(resumed, stages, args, {"manifests": [], "base": policy.base}, state)
    assert [row["stage"] for row in report["stages"]] == ["cold-start", "bridge", "grpo"]
    assert report["stages"][-1]["updates"] == 1
    for trained, restored in zip(policy.params, resumed.params, strict=True):
        assert torch.equal(trained, restored)


def test_resume_second_epoch_matches_uninterrupted(tmp_path, monkeypatch):
    from backend.Research.training.recovery import Recovery
    from backend.Research.training.inputs import sha

    base = tmp_path/"base"
    tiny(base)
    partitions = write(tmp_path/"ids", {"train": ["teacher"], "validation": ["v"], "test": ["t"]})
    item = dict(prompt="Action ", completion='{"tool":"inspect_equipment"}',
                equipment_id="teacher", manifest_id="a"*64, source="synthetic")
    data = tmp_path/"examples"
    data.write_text((json.dumps(item)+"\n")*3)
    common = ["train", "--method", "sft", "--model", str(base), "--partitions", partitions,
              "--sft-data", str(data), "--device", "cpu", "--epochs", "2"]

    def run(name, *extra):
        target = tmp_path/name
        monkeypatch.setattr(sys, "argv", common + ["--output", str(target), *extra])
        train.main()
        return target

    baseline = run("uninterrupted")
    original = Recovery.save

    def interrupt(self, step, stats, **kwargs):
        original(self, step, stats, **kwargs)
        if self.header["epoch"] == 2 and step == 1:
            raise InterruptedError

    with monkeypatch.context() as patch:
        patch.setattr(Recovery, "save", interrupt)
        with pytest.raises(InterruptedError):
            run("partial")
    source = tmp_path/"partial/debugging/latest.pt"
    checksum = sha(source)
    result = run("resumed", "--resume-from", str(source))
    assert sha(source) == checksum
    for name in ("uninterrupted", "resumed"):
        stages = json.loads((tmp_path/name/"result.json").read_text())["stages"]
        assert [x["updates"] for x in stages] == [3, 3]
    assert sha(baseline/"sft-2/adapter_model.safetensors") == sha(result/"sft-2/adapter_model.safetensors")
    rows = [json.loads(line) for line in (result/"debugging/metrics.jsonl").read_text().splitlines()]
    assert [row["step"] for row in rows if row["series"]=="sft/update"] == [5, 6]
    with pytest.raises(ValueError, match="identical model"):
        run("bad", "--resume-from", str(source), "--lr", "0.03")
