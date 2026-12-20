"""Single-device LoRA policy. Only generated action tokens enter either loss."""
from contextlib import contextmanager
import inspect
from pathlib import Path

import torch
from peft import LoraConfig, PeftModel, get_peft_model
from transformers import AutoConfig, AutoModelForCausalLM, AutoTokenizer, GenerationConfig

from .inputs import sha


def fingerprint(folder):
    root = Path(folder)
    files = [p for p in root.iterdir() if p.suffix in {".json", ".safetensors", ".model", ".txt"}]
    if not any(p.suffix == ".safetensors" for p in files):
        raise ValueError("Supply a local safetensors model directory.")
    return {p.name: sha(p) for p in files}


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
        targets = "all-linear"
        if inkling:
            from .inkling_loader import TARGETS, load_inkling
            model = load_inkling(args.model, config)
            targets = TARGETS
        else:
            model = AutoModelForCausalLM.from_pretrained(
                args.model, local_files_only=True, use_safetensors=True,
                dtype=torch.bfloat16 if self.device.type == "cuda" and torch.cuda.is_bf16_supported() else torch.float32)
        self.limit = min(args.context, getattr(model.config, "max_position_embeddings", args.context))
        self.max_tokens = args.max_tokens
        self.tail_only = "logits_to_keep" in inspect.signature(model.forward).parameters
        if args.checkpoint:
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
            model.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
            for layer in model.model.language_model.layers[-2:]:
                layer.train()
                for module in layer.modules():
                    if getattr(module, "attention_dropout", 0):
                        raise ValueError("Require dropout-free checkpointing.")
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
                                  **({"top_k": 0} if stochastic else {}))
        output = self.model.generate(input_ids=tokens, attention_mask=torch.ones_like(tokens),
                                     generation_config=config, use_model_defaults=False)
        action = output[0, len(ids):].tolist()
        text = self.tokenizer.decode(action[:-1] if action[-1] == self.eos else action,
                                     skip_special_tokens=False, clean_up_tokenization_spaces=False)
        return text, (ids, action)

    def log_probs(self, turn):
        prompt, completion = turn
        ids = torch.tensor([prompt + completion], device=self.device)
        n = len(completion)
        opts = {"logits_to_keep": n} if self.tail_only else {}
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
