"""Observe the terminal recurrent layer on fixed probes. Export scalars only."""
import torch
from torch.nn.functional import cosine_similarity


class LatentMonitor:
    def __init__(self, policy):
        base = policy.model.get_base_model()
        cfg = base.config.text_config
        self.layer = base.model.language_model.layers[cfg.loop_layer_index_end-1]
        self.passes = cfg.loop_num_passes
        self.rows = []

    def __enter__(self):
        def collect(module, args, out):
            # Copy just one vector. Never hold a GPU view into a full sequence.
            hidden = out[0] if isinstance(out, tuple) else out
            self.rows.append(hidden[0, -1].detach().to(device="cpu", dtype=torch.float32, copy=True))
        self.handle = self.layer.register_forward_hook(collect)
        return self

    def __exit__(self, *exc):
        self.handle.remove()

    def metrics(self, labels, groups):
        if self.passes < 2 or len(self.rows) != len(labels)*self.passes:
            raise ValueError("Incomplete latent capture.")
        x = torch.stack(self.rows).reshape(len(labels), self.passes, -1)
        if not torch.isfinite(x).all():
            raise ValueError("Nonfinite latent state.")
        result = {}
        previous = None
        for i, vectors in enumerate(x.unbind(1), 1):
            centered = vectors - vectors.mean(0)
            spectrum = torch.linalg.svdvals(centered).square()
            p = spectrum / spectrum.sum().clamp_min(1e-12)
            prefix = f"latent/pass_{i}"
            result[prefix+"/activation_norm"] = vectors.norm(dim=1).mean().item()
            result[prefix+"/effective_rank"] = torch.exp(-torch.special.xlogy(p,p).sum()).item() if p.sum() else 0.
            if i > 1:
                old = x[:, i-2]
                result[prefix+"/cosine_previous"] = cosine_similarity(vectors, old).mean().item()
                result[prefix+"/relative_change"] = ((vectors-old).norm(dim=1)/old.norm(dim=1).clamp_min(1e-8)).mean().item()
            # Diagnostic readout only. Fit on other benches and score on the excluded bench.
            y = torch.tensor(labels)
            predictions = []
            for v, group in zip(vectors, groups, strict=True):
                train = torch.tensor([g != group for g in groups])
                centers = torch.stack([vectors[train & (y==c)].mean(0) for c in (1,2)])
                if not torch.isfinite(centers).all():
                    raise ValueError("Readout needs both labels outside every held-out bench.")
                predictions.append(1+(v-centers).norm(dim=1).argmin().item())
            pred = torch.tensor(predictions)
            result[prefix+"/probe_accuracy"] = (pred==y).float().mean().item()
            if previous is not None:
                result[prefix+"/probe_flip_fraction"] = (pred!=previous).float().mean().item()
            previous = pred
        return result
