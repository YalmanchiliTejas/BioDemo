"""Single-device LoRA policy. Only generated action tokens enter either loss."""
from contextlib import contextmanager, nullcontext
import inspect
import json
from pathlib import Path

import torch
from peft import LoraConfig, PeftModel, get_peft_model, set_peft_model_state_dict
from safetensors.torch import load_file
from transformers import AutoConfig, AutoModelForCausalLM, AutoTokenizer, GenerationConfig

from .inputs import sha


def fingerprint(folder):
    root = Path(folder)
    files = [p for p in root.iterdir() if p.suffix in {".json", ".safetensors", ".model", ".txt"}]
    if not any(p.suffix == ".safetensors" for p in files):
        raise ValueError("Supply a local safetensors model directory.")
    return {p.name: sha(p) for p in files}


def _attach_adapter(model, checkpoint, *, training, target_modules=None):
    """Preserve Inkling's accelerator hooks and deferred attention when attaching LoRA."""
    folder = Path(checkpoint)
    cfg = LoraConfig.from_pretrained(str(folder), local_files_only=True)
    cfg.inference_mode = not training
    if target_modules is not None:
        cfg.target_modules = target_modules
    peft_model = get_peft_model(model, cfg)
    state = load_file(str(folder / "adapter_model.safetensors"))
    if not state:
        raise ValueError("Empty adapter checkpoint.")
    result = set_peft_model_state_dict(peft_model, state)
    if result.unexpected_keys:
        raise ValueError(f"Checkpoint adapters not covered by target_modules: {result.unexpected_keys[:5]}")
    if target_modules is None and any("lora_" in name for name in result.missing_keys):
        raise ValueError("Missing weights in the saved adapter.")
    return peft_model


def expand_adapter(model, checkpoint, target_modules):
    """Wrap model with wider LoRA targets and copy trained tensors from checkpoint."""
    return _attach_adapter(model, checkpoint, training=True, target_modules=target_modules)


class Policy:
    def __init__(self, args, *, training):
        self.device = torch.device(args.device or ("cuda" if torch.cuda.is_available() else "cpu"))
        self.base = fingerprint(args.model)
        self.tokenizer = AutoTokenizer.from_pretrained(args.model, local_files_only=True)
        self.eos = self.tokenizer.eos_token_id
        if self.eos is None:
            raise ValueError("Require a tokenizer with an EOS token.")
        config = AutoConfig.from_pretrained(args.model, local_files_only=True)
        inkling = config.model_type == "inkling2_loop"
        self.inkling = inkling
        targets = "all-linear"
        lora_from = getattr(args, "inkling_lora_from", None)
        if inkling:
            from .inkling_loader import configure_training, inkling_targets, load_inkling
            model = load_inkling(args.model, config)
            targets = inkling_targets(22 if lora_from is None else lora_from)
        else:
            model = AutoModelForCausalLM.from_pretrained(
                args.model, local_files_only=True, use_safetensors=True,
                dtype=torch.bfloat16 if self.device.type == "cuda" and torch.cuda.is_bf16_supported() else torch.float32)
        self.limit = min(args.context, getattr(model.config, "max_position_embeddings", args.context))
        self.max_tokens = args.max_tokens
        self.tail_only = "logits_to_keep" in inspect.signature(model.forward).parameters
        if args.checkpoint:
            cfg_targets = json.loads((Path(args.checkpoint) / "adapter_config.json").read_text()).get("target_modules")
            if training and inkling and lora_from is not None and cfg_targets != targets:
                self.model = expand_adapter(model, args.checkpoint, targets)
            elif inkling:
                # PeftModel.from_pretrained redispatches CPU-offloaded models, which
                # removes the chunked relative-position bias and changes GPU placement.
                self.model = _attach_adapter(model, args.checkpoint, training=training)
            else:
                self.model = PeftModel.from_pretrained(model, args.checkpoint, is_trainable=training,
                                                       local_files_only=True)
        else:
            self.model = get_peft_model(model, LoraConfig(
                task_type="CAUSAL_LM", target_modules=targets, r=args.rank, lora_alpha=2*args.rank))
        # GRPO needs identical dropout-free distributions for sampling and rescoring.
        if not inkling:
            self.model.to(self.device)
        self.model.eval()
        if inkling and training:
            configure_training(model)
        self.params = [p for p in self.model.parameters() if p.requires_grad]
        if training and not self.params:
            raise ValueError("No trainable adapters.")

    def encode(self, text):
        ids = self.tokenizer.encode(text, add_special_tokens=False)
        if not ids:
            raise ValueError("Empty token sequence.")
        return ids

    def target(self, row):
        prompt = self.encode(row.prompt)
        completion = self.encode(row.completion.rstrip("\r\n") + "\n") + [self.eos]
        if len(prompt) + len(completion) > self.limit:
            raise ValueError("SFT row exceeds context. No truncation permitted.")
        return prompt, completion

    @torch.no_grad()
    def generate(self, prompt, *, stochastic):
        ids = self.encode(prompt)
        if len(ids) >= self.limit:
            raise RuntimeError("Prompt exceeds model context. Increase context or reduce task size.")
        tokens = torch.tensor([ids], device=self.device)
        config = GenerationConfig(max_new_tokens=min(self.max_tokens, self.limit - len(ids)),
                                  do_sample=stochastic, eos_token_id=self.eos, pad_token_id=self.eos,
                                  **({"top_k": 0, "top_p": 1., "temperature": 1.} if stochastic else {}))
        output = self.model.generate(input_ids=tokens, attention_mask=torch.ones_like(tokens),
                                     generation_config=config)
        action = output[0, len(ids):].tolist()
        text = self.tokenizer.decode(action[:-1] if action[-1] == self.eos else action,
                                     skip_special_tokens=False, clean_up_tokenization_spaces=False)
        return text, (ids, action)

    def log_probs(self, turn):
        prompt, completion = turn
        ids = torch.tensor([prompt + completion], device=self.device)
        n = len(completion)
        opts = {"logits_to_keep": n} if self.tail_only else {}
        offload = (torch.autograd.graph.save_on_cpu(pin_memory=self.device.type == "cuda")
                   if self.inkling and torch.is_grad_enabled() else nullcontext())
        with offload:
            logits = self.model(input_ids=ids[:, :-1], use_cache=False, **opts).logits[0, -n:].float()
        return logits.gather(1, ids[0, -n:, None].to(logits.device)).squeeze(1) - logits.logsumexp(-1)

    def snapshot(self):
        return [p.detach().clone() for p in self.params]

    @contextmanager
    def using(self, params):
        old = self.snapshot()
        def load(tensors):
            with torch.no_grad():
                for p, value in zip(self.params, tensors, strict=True):
                    p.copy_(value)
        try:
            load(params)
            yield
        finally:
            load(old)


def step(policy, optimizer):
    norm = torch.nn.utils.clip_grad_norm_(policy.params, 1., error_if_nonfinite=True)
    optimizer.step()
    optimizer.zero_grad(set_to_none=True)
    return norm.item()


def grpo_step(policy, optimizer, traces, group, reference, args, debug=None):
    """One group per batch. Hold old and reference log probabilities fixed across passes."""
    if not group["keep"]:
        return 0
    advantages = group["advantages"]
    if len(traces) != len(advantages) or not all(traces):
        raise ValueError("Require the full group of generated actions in sampler order.")
    examples = []
    for trace, advantage in zip(traces, advantages, strict=True):
        count = sum(len(turn[1]) for turn in trace)
        examples.extend((turn, advantage, count) for turn in trace)
    with torch.no_grad():
        old = [policy.log_probs(turn) for turn, _, _ in examples]
        with policy.using(reference):
            ref = [policy.log_probs(turn) for turn, _, _ in examples]
    for _ in range(args.passes):
        total = divergence = clipped_tokens = tokens = 0
        for (turn, advantage, count), previous, baseline in zip(examples, old, ref, strict=True):
            now = policy.log_probs(turn)
            ratio = (now - previous).exp()
            clipped = ratio.clamp(1 - args.clip, 1 + args.clip)
            gain = torch.minimum(ratio * advantage, clipped * advantage)
            delta = baseline - now
            kl = torch.expm1(delta) - delta
            loss = (args.beta * kl - gain).sum() / (len(traces) * count)
            if not torch.isfinite(loss):
                raise ValueError("Non-finite GRPO objective.")
            loss.backward()
            if debug:
                total += loss.item()
                divergence += kl.detach().sum().item() / (len(traces) * count)
                clipped_tokens += (clipped != ratio).sum().item()
                tokens += ratio.numel()
        norm = step(policy, optimizer)
        if debug:
            debug.log("grpo", "update", dict(loss=total, policy_loss=total-args.beta*divergence,
                                             reference_kl=divergence, clip_fraction=clipped_tokens/tokens,
                                             gradient_norm=norm, learning_rate=optimizer.param_groups[0]["lr"]))
    return args.passes
