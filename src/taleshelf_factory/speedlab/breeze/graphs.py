"""Fixed CUDA replay buffers, independent sampling and grouped BF16 projections for Breeze TTS 2."""

import sys
from types import MethodType

import torch

from taleshelf_factory.speedlab.runtime import SOURCES

# The pinned Apache-2.0 implementation uses absolute imports under "models".
# Only the isolated Breeze process imports this module.
sys.path.insert(0, str(SOURCES / "breeze"))
from models.breeze import apply_rotary_pos_emb
from models.cudagraph.backbone_graph import BackboneGraph
from models.cudagraph.depth_decoder_graph import DepthDecoderGraph


def pick(logits, draw):
    # Keep the 50 highest logits per row. Use separate, precomputed uniforms for each row.
    values, keys = torch.topk(logits.float(), 50, dim=-1)
    cdf = (values / 0.9).softmax(-1).cumsum(-1)
    pos = (cdf <= draw[:, None] * cdf[:, -1:]).sum(-1, keepdim=True).clamp_max(49)
    return keys.gather(1, pos).squeeze(-1)


class IndependentDepth(DepthDecoderGraph):
    """The upstream bucket pairs samples for CFG. These are plain, independent clones instead."""

    def _full_loop(self):
        self.column = 0
        super()._full_loop()
        assert self.column == self.num_decode_codebooks

    def _cfg_sample(self, logits):
        # All slots condition on their own prompt. Exclude the reserved codebook ids.
        self._tok_buf.copy_(
            pick(logits[:, 0, : self.codec_codebook_size], self.uniforms[:, self.column])
        )
        self.column += 1

    def step(self, hidden, first, draws):
        self.backbone_hidden_buf.copy_(hidden)
        self.first_cb_token_buf.copy_(first)
        self.uniforms.copy_(draws)
        self.static_cache.reset()
        self.graph.replay()
        return self.output_tokens


class TableOnHost(torch.nn.Module):
    """Use only selected rows of the large, read-once text vocabulary on the GPU."""

    def __init__(self, table):
        super().__init__()
        self.table = table.to("cpu")

    @property
    def weight(self):
        return self.table.weight

    def forward(self, ids):
        return self.table(ids.cpu()).to(ids.device)


class JoinedMLP(torch.nn.Module):
    def __init__(self, mlp):
        super().__init__()
        assert mlp.gate_proj.bias is None and mlp.up_proj.bias is None
        self.register_buffer("weight", torch.cat([mlp.gate_proj.weight, mlp.up_proj.weight]))
        self.act = mlp.act_fn
        self.down = mlp.down_proj

    def forward(self, x):
        gate, up = torch.nn.functional.linear(x, self.weight).chunk(2, -1)
        return self.down(self.act(gate) * up)


class GroupedAttention(torch.nn.Module):
    """Join QKV and multiply each group of query heads by a single KV head."""

    def __init__(self, attn):
        super().__init__()
        modules = [attn.q_proj, attn.k_proj, attn.v_proj]
        assert all(m.bias is None for m in modules) and getattr(attn, "sliding_window", None) is None
        self.register_buffer("qkv", torch.cat([m.weight for m in modules]))
        self.dims = [m.out_features for m in modules]
        self.out = attn.o_proj
        self.dim = attn.head_dim
        self.scale = attn.scaling
        self.i = attn.layer_idx
        self.kv = self.dims[1] // self.dim
        self.group = attn.num_key_value_groups
        self.qnorm = getattr(attn, "q_norm", None)
        self.knorm = getattr(attn, "k_norm", None)

    def forward(
        self,
        hidden_states,
        position_embeddings,
        attention_mask=None,
        past_key_values=None,
        cache_position=None,
        **kwargs,
    ):
        x = hidden_states
        b, s, _ = x.shape
        q, k, v = torch.nn.functional.linear(x, self.qkv).split(self.dims, -1)
        q = q.view(b, s, -1, self.dim)
        k = k.view(b, s, -1, self.dim)
        v = v.view(b, s, -1, self.dim).transpose(1, 2)
        if self.qnorm is not None:
            q = self.qnorm(q)
            k = self.knorm(k)
        q = q.transpose(1, 2)
        k = k.transpose(1, 2)
        cos, sin = position_embeddings
        q, k = apply_rotary_pos_emb(q, k, cos, sin)
        if past_key_values is not None:
            k, v = past_key_values.update(
                k, v, self.i, {"sin": sin, "cos": cos, "cache_position": cache_position}
            )
        length = k.size(-2)
        H = b * self.kv
        g = self.group
        q = q.reshape(H, g * s, self.dim)
        k = k.reshape(H, length, self.dim)
        v = v.reshape(H, length, self.dim)
        a = torch.bmm(q, k.transpose(1, 2)) * self.scale
        if attention_mask is not None:
            a = a.view(b, -1, s, length) + attention_mask[:, :, :, :length]
        prob = a.softmax(-1, dtype=torch.float32).to(x.dtype).view(H, g * s, length)
        y = torch.bmm(prob, v).view(b, -1, s, self.dim)
        return self.out(y.transpose(1, 2).reshape(b, s, -1)), None


def combine(model):
    for sub in (model.backbone_model, model.depth_decoder.model):
        for layer in sub.layers:
            layer.self_attn = GroupedAttention(layer.self_attn)
            layer.mlp = JoinedMLP(layer.mlp)
    model.text_encoder.embed_tokens = TableOnHost(model.text_encoder.embed_tokens)
    model.eval()


class ReplayBackbone(BackboneGraph):
    def run(self, input_ids, step_idx):
        self.input_ids_buf.copy_(input_ids)
        self.position_ids.copy_((self._base_position + step_idx).unsqueeze(1))
        k = self._prefill_len + step_idx
        self.cache_position.fill_(k)
        self._set_attention_mask(k)
        self.graph.replay()
        return self.hidden_buf


def install_padded_text(model):
    # Keep every text-encoder forward shape independent of the other rows.
    # Deduplicate the common reference before running the encoder.
    assert tuple(model.text_encoder_feature_layer_idx) == (-1,)

    def fixed_text(self, segments, output_hidden_states=False):
        if output_hidden_states:
            raise ValueError("this path uses only the final text states")
        if not segments:
            return [], None
        device = segments[0].device
        keys = [tuple(s.tolist()) for s in segments]
        unique = {k: s for k, s in zip(keys, segments, strict=True)}
        values = {}
        batch = self._breeze_text_batch
        buckets = {}
        for k in unique:
            buckets.setdefault(((len(k) + 47) // 48) * 48, []).append(k)
        for width, group in buckets.items():
            for start in range(0, len(group), batch):
                requested = group[start : start + batch]
                ids = torch.zeros((batch, width), dtype=torch.long, device=device)
                lengths = torch.zeros((batch, 1), dtype=torch.long, device=device)
                for i, key in enumerate(requested):
                    ids[i, : len(key)] = unique[key]
                    lengths[i] = len(key)
                # Populate dummy rows to avoid rows with a completely masked sequence.
                lengths[len(requested) :] = 1
                pos = torch.arange(width, device=device).unsqueeze(0)
                valid = pos < lengths
                result = self.text_encoder(
                    input_ids=ids,
                    attention_mask=valid.long(),
                    position_ids=pos * valid,
                    output_hidden_states=False,
                )
                for i, key in enumerate(requested):
                    values[key] = result.last_hidden_state[i, : len(key)]
        return [values[k] for k in keys], None

    model._batched_text_encoder_forward = MethodType(fixed_text, model)
