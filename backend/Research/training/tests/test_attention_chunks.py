"""Compare full and chunked causal attention including sinks and bias gradients."""
import pytest

torch = pytest.importorskip("torch")

from backend.Research.training.attention_chunks import chunks


@pytest.mark.parametrize("window",[None,3])
def test_attention_forward_backward(window):
    torch.manual_seed(33)
    length=11
    q,k,v = [torch.randn(1,2,length,3,requires_grad=True) for _ in range(3)]
    hidden = torch.randn(1,length,2,requires_grad=True)
    sink = torch.randn(1,2,length,1,requires_grad=True)
    positions = torch.arange(length)[None]
    distances = positions.T-positions
    mask = (distances < 0) | (distances >= (window or length))
    mask = torch.zeros_like(distances,dtype=torch.float).masked_fill(mask,-torch.inf)[None,None]
    def bias(h,d,p):
        return h.transpose(1,2).unsqueeze(-1) * d + p[:,None,:,None]*.001

    def eager(module,query,key,value,attention_mask,scaling,position_bias,sinks):
        logits=query@key.transpose(-2,-1)*scaling+position_bias+attention_mask
        scores=torch.cat((logits,sinks),-1).softmax(-1)
        return (scores[...,:-1]@value).transpose(1,2),None

    args=(None,q,k,v,mask)
    direct=eager(*args,scaling=.5,position_bias=bias(hidden,distances,positions),sinks=sink)[0]
    tiled=chunks(eager,*args,scaling=.5,position_bias=(bias,hidden,distances,positions),
                 sinks=sink,sliding_window=window,width=4)[0]
    torch.testing.assert_close(tiled,direct)
    grads=lambda x:torch.autograd.grad(x.square().sum(),(q,k,v,hidden,sink))
    for actual,expected in zip(grads(tiled),grads(direct),strict=True):
        torch.testing.assert_close(actual,expected,atol=2e-5,rtol=1e-4)
