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
    if scripted:
        assert stages[0]["updates"] == 2 and stages[0]["kept"] == 1
    else:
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
    assert report["correct_structure"] == int(scripted)
    assert report["tasks"] == 1 and report["submitted"] == report["meets_replay_limit"] == int(scripted)
    assert all(torch.equal(value, weights[key]) for key, value in
               load_file(checkpoint/"adapter_model.safetensors").items())
    if not scripted:
        monkeypatch.setattr(sys, "argv", args + ["--output", str(tmp_path/"test"), "--test-data", str(tmp_path/"tasks")])
        with pytest.raises(ValueError, match="partition"):
            heldout.main()
