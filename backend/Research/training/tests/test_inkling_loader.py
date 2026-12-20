"""Exercise the offline loader contract without allocating two GPUs."""
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

torch = pytest.importorskip("torch")

from backend.Research.training import attention_chunks, inkling_loader


def test_offline_inkling_prevents_kernel_resolution(monkeypatch):
    monkeypatch.setattr(torch.cuda, "device_count", lambda: 2)
    monkeypatch.setattr(torch.cuda, "is_bf16_supported", lambda: True)
    model = torch.nn.Linear(2, 2)
    loader = Mock(return_value=(model, {}))
    stub = SimpleNamespace(from_pretrained=loader)
    monkeypatch.setitem(sys.modules, "transformers", SimpleNamespace(
        Inkling2LoopForConditionalGeneration=stub))
    install = Mock()
    monkeypatch.setattr(attention_chunks, "install", install)
    config = SimpleNamespace(text_config=SimpleNamespace(num_hidden_layers=24),
                             quantization_config={"quant_algo": "NVFP4"})
    assert inkling_loader.load_inkling("snapshot", config) is model
    options = loader.call_args.kwargs
    assert options["local_files_only"] is True
    assert options["use_kernels"] is False
    assert options["use_safetensors"] is True
    install.assert_called_once_with(model)


def test_inkling_frozen_loop_retains_no_graph_and_matches_adapter_gradients():
    """Run in Scholar's Inkling environment, using a tiny CPU model."""
    hf = pytest.importorskip("transformers")
    if not hasattr(hf, "Inkling2LoopForConditionalGeneration"):
        pytest.skip("Requires Scholar's Inkling build of Transformers")
    from peft import LoraConfig, get_peft_model
    from transformers.models.inkling2.configuration_inkling2 import Inkling2VisionConfig

    torch.manual_seed(42)
    text = hf.Inkling2LoopTextConfig(
        vocab_size=128, unpadded_vocab_size=128, eos_token_id=1, hidden_size=64,
        n_routed_experts=4, num_experts_per_tok=2, moe_intermediate_size=32,
        num_hidden_layers=24, num_attention_heads=2, num_key_value_heads=1, head_dim=32,
        swa_head_dim=32, swa_num_attention_heads=2, swa_num_key_value_heads=1,
        sliding_window_size=64, rel_extent=64, loop_gate_rank=8, d_rel=8)
    vision = Inkling2VisionConfig(text_hidden_size=64, hidden_size=64, num_hidden_layers=1,
                                 num_attention_heads=2, projection_hidden_dim=64)
    cfg = hf.Inkling2LoopConfig(text_config=text, vision_config=vision, image_token_id=127)
    model = hf.Inkling2LoopForConditionalGeneration(cfg)
    attention_chunks.install(model)
    policy = get_peft_model(model, LoraConfig(task_type="CAUSAL_LM", target_modules=inkling_loader.TARGETS,
                                              r=8, lora_alpha=16)).eval()
    ids = torch.randint(2, 125, (1, 32))
    tracked = []
    model.model.language_model.layers[6].register_forward_hook(
        lambda module, inputs, output: tracked.append(output.requires_grad))

    def run():
        tracked.clear()
        policy.zero_grad(set_to_none=True)
        logits = policy(input_ids=ids, use_cache=False, logits_to_keep=5).logits
        torch.nn.functional.cross_entropy(logits[0].float(), ids[0, -5:]).backward()
        return logits.detach(), [p.grad.clone() for p in policy.parameters() if p.requires_grad]

    model.enable_input_require_grads()
    reference, expected = run()
    assert tracked and all(tracked)
    model.disable_input_require_grads()
    inkling_loader.configure_training(model)
    actual, grads = run()
    assert tracked and not any(tracked)
    assert len(grads) == 8 and any(g.abs().sum() > 0 for g in grads)
    torch.testing.assert_close(actual, reference)
    torch.testing.assert_close(grads, expected)
