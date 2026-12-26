"""Pinned Inkling 2 Mini Base text training across one or more BF16 GPUs."""
import torch

from . import attention_chunks


def inkling_targets(start_layer=22):
    if not 0 <= start_layer <= 23:
        raise ValueError("Inkling layer index must be in 0..23.")
    layers = "|".join(str(i) for i in range(start_layer, 24))
    return rf"model\.language_model\.layers\.({layers})\.self_attn\.(q_proj|v_proj)\.linear"


# Limit cold-start backpropagation to the final attention blocks. Keep loop and image weights frozen.
TARGETS = inkling_targets(22)


def _cpu_backed_vision(model, name, param):
    """Accelerate can attach the offload hook to the layer or its parent."""
    path, _, key = name.rpartition(".")
    while path == "model.vision_tower" or path.startswith("model.vision_tower."):
        hook = getattr(model.get_submodule(path), "_hf_hook", None)
        for item in getattr(hook, "hooks", (hook,)):
            if not getattr(item, "offload", False):
                continue
            try:
                weight = item.weights_map[key]
            except KeyError:
                continue
            return weight.device.type == "cpu" and weight.shape == param.shape and weight.dtype == param.dtype
        path, _, child = path.rpartition(".")
        key = child + "." + key
    return False


def _check_weights(model):
    for name, param in model.named_parameters():
        if param.is_meta and not _cpu_backed_vision(model, name, param):
            raise ValueError(f"Unmaterialized parameter in Inkling checkpoint: {name}")


def load_inkling(folder, config):
    from transformers import Inkling2LoopForConditionalGeneration

    count = torch.cuda.device_count()
    if count < 1 or not torch.cuda.is_bf16_supported():
        raise ValueError("Allocate at least one BF16-capable GPU for Inkling.")
    if config.text_config.num_hidden_layers != 24:
        raise ValueError("This device map is specific to Inkling 2 Mini Base.")
    # Transformers 5.27.1 converts the original expert tensors to BF16 in
    # Inkling2LoopDequantizeExperts. The generic ModelOpt loader cannot do this.
    if hasattr(config, "quantization_config"):
        if config.quantization_config.get("quant_algo") != "NVFP4":
            raise ValueError("Unexpected Inkling checkpoint format.")
        del config.quantization_config
    prefix = "model.language_model."
    last = count - 1
    # Keep the unused vision encoder in host RAM so GPU 0 preserves VRAM for text layers.
    placement = {"model.vision_tower": "cpu", "lm_head": last, prefix+"embed_tokens": 0,
                 prefix+"message_input": last, prefix+"final_input": last, prefix+"norm": last}
    placement.update({prefix+f"layers.{n}": n * count // 24 for n in range(24)})
    # Local weights alone don't prevent Transformers 5.27 from resolving Hub kernels.
    model, info = Inkling2LoopForConditionalGeneration.from_pretrained(
        folder, config=config, local_files_only=True, use_safetensors=True, use_kernels=False,
        dtype=torch.bfloat16, device_map=placement, output_loading_info=True)
    for kind in ("missing_keys","unexpected_keys","mismatched_keys","error_msgs"):
        if info.get(kind):
            raise ValueError(f"Invalid Inkling load {kind}: {str(info[kind])[:500]}")
    _check_weights(model)
    # Bound eager attention memory on long teacher prompts without truncating keys.
    attention_chunks.install(model)
    return model


def configure_training(model):
    """Checkpoint active layers (including recurrent loop entry) without retaining earlier frozen layers."""
    model.activation_checkpointing_enable(activation_checkpointing_kwargs={"use_reentrant": False})
    # Transformers also enables gradients on embedding outputs. Non-reentrant
    # checkpointing can start the graph at the first trainable LoRA projection.
    model.disable_input_require_grads()
    layers = model.model.language_model.layers
    first = next((i for i, layer in enumerate(layers) if any(p.requires_grad for p in layer.parameters())), None)
    if first is None:
        raise ValueError("No trainable Inkling layers.")
    text_cfg = getattr(getattr(model, "config", None), "text_config", None)
    loop_start = getattr(text_cfg, "loop_layer_index_start", None)
    loop_end = getattr(text_cfg, "loop_layer_index_end", None)
    # If any trainable LoRA lies inside the recurrent loop, later passes re-enter at loop_start
    # with requires_grad=True, so checkpoint from loop_start onward.
    start = min(first, loop_start) if (
        loop_start is not None and loop_end is not None and loop_start <= first < loop_end
    ) else first
    for layer in layers[start:]:
        layer.train()
        if any(getattr(module, "attention_dropout", 0) for module in layer.modules()):
            raise ValueError("Require dropout-free checkpointing.")
