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
