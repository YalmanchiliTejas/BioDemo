"""Limit peak attention memory during teacher forcing, preserving all visible keys."""
from copy import copy
from functools import partial

import torch
from torch.utils.checkpoint import checkpoint


def chunks(eager, module, query, key, value, attention_mask, *, scaling, position_bias,
           sinks, dropout=0., sliding_window=None, width=256, **kwargs):
    bias, hidden, distances, positions = position_bias
    length = query.size(-2)
    if not length or dropout or key.size(-2) != length or attention_mask is None:
        return eager(module, query, key, value, attention_mask, scaling=scaling, dropout=dropout,
                     position_bias=bias(hidden, distances, positions), sinks=sinks, **kwargs)

    def block(q, k, v, mask, h, dist, pos, sink):
        return eager(module, q, k, v, mask, scaling=scaling, position_bias=bias(h, dist, pos), sinks=sink)[0]

    outputs = []
    for start in range(0,length,width):
        end = min(length,start+width)
        left = max(0,start-sliding_window) if sliding_window else 0
        rows, cols = slice(start,end), slice(left,end)
        inputs = (query[...,rows,:], key[...,cols,:], value[...,cols,:], attention_mask[...,rows,cols],
                  hidden[:,rows,:], distances[rows,cols], positions[...,rows], sinks[...,rows,:])
        if torch.is_grad_enabled() and any(t.requires_grad for t in inputs):
            out = checkpoint(block,*inputs,use_reentrant=False)
        else:
            out = block(*inputs)
        outputs.append(out)
    return torch.cat(outputs,dim=1), None


def install(model):
    from transformers.models.inkling2_loop.modeling_inkling2_loop import (
        ALL_ATTENTION_FUNCTIONS, eager_attention_forward,
    )
    name = "sievance_inkling_bounded_memory"
    ALL_ATTENTION_FUNCTIONS.register(name,partial(chunks,eager_attention_forward))
    for layer in model.model.language_model.layers:
        attention = layer.self_attn
        # Keep the parent's native causal mask construction and message attention.
        attention.config = copy(attention.config)
        attention.config._attn_implementation = name
        bias = attention.relative_position_bias
        bias.forward = partial(_defer, bias.forward)


def _defer(bias, hidden, distances, positions):
    return bias, hidden, distances, positions
