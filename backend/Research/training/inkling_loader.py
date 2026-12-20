"""Pinned Inkling 2 Mini Base text training on two Scholar A40 GPUs."""
import torch

from . import attention_chunks


def load_inkling(folder, config):
    from transformers import Inkling2LoopForConditionalGeneration

    if torch.cuda.device_count() != 2 or not torch.cuda.is_bf16_supported():
        raise ValueError("Allocate two BF16-capable GPUs for Inkling.")
    if config.text_config.num_hidden_layers != 24:
        raise ValueError("This device map is specific to Inkling 2 Mini Base.")
    # Transformers 5.27.1 converts the original expert tensors to BF16 in
    # Inkling2LoopDequantizeExperts. The generic ModelOpt loader cannot do this.
    if hasattr(config, "quantization_config"):
        if config.quantization_config.get("quant_algo") != "NVFP4":
            raise ValueError("Unexpected Inkling checkpoint format.")
        del config.quantization_config
    prefix = "model.language_model."
    placement = {"model.vision_tower": 0, "lm_head": 1, prefix+"embed_tokens": 0,
                 prefix+"message_input": 1, prefix+"final_input": 1, prefix+"norm": 1}
    placement.update({prefix+f"layers.{n}": int(n>=12) for n in range(24)})
    # Local weights alone don't prevent Transformers 5.27 from resolving Hub kernels.
    model, info = Inkling2LoopForConditionalGeneration.from_pretrained(
        folder, config=config, local_files_only=True, use_safetensors=True, use_kernels=False,
        dtype=torch.bfloat16, device_map=placement, output_loading_info=True)
    for kind in ("missing_keys","unexpected_keys","mismatched_keys","error_msgs"):
        if info.get(kind):
            raise ValueError(f"Invalid Inkling load {kind}: {str(info[kind])[:500]}")
    if any(p.is_meta for p in model.parameters()):
        raise ValueError("Unmaterialized parameters in Inkling checkpoint.")
    # Bound eager attention memory on long teacher prompts without truncating keys.
    attention_chunks.install(model)
    return model


# Limit backpropagation to the final attention blocks. Keep loop and image weights frozen.
TARGETS = r"model\.language_model\.layers\.(22|23)\.self_attn\.(q_proj|v_proj)\.linear"


def configure_training(model):
    """Checkpoint the adapter layers without retaining the frozen loop's activations."""
    model.activation_checkpointing_enable(activation_checkpointing_kwargs={"use_reentrant": False})
    # Transformers also enables gradients on embedding outputs. Non-reentrant
    # checkpointing can start the graph at the first trainable LoRA projection.
    model.disable_input_require_grads()
    for layer in model.model.language_model.layers[-2:]:
        layer.train()
        if any(getattr(module, "attention_dropout", 0) for module in layer.modules()):
            raise ValueError("Require dropout-free checkpointing.")
