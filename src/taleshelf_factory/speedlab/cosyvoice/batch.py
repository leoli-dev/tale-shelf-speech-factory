"""为已安装的 CosyVoice3LM 提供静态键值缓存解码和显卡端 RAS 采样。每个工作进程独立处理请求。"""

import math

import torch
import torch.nn.functional as F


def ras(scores, history, noise, cursor, ignore, vocab=6561, *, watch=None):
    """Upstream .8/25/10/.1 RAS with per-packet, native multinomial randomness.
    The number of random draws consumed depends on repetition, never on other rows.
    """
    scores = scores.float().log_softmax(-1)
    scores[:, vocab].masked_fill_(ignore, -torch.inf)
    prob = scores.softmax(-1)
    values, ids = prob.sort(descending=True, stable=True, dim=-1)
    cumulative = values[:, :24].cumsum(-1)
    keep = F.pad(cumulative < 0.8, (1, 0), value=True)
    # CUDA multinomial(n=1) uses argmax(prob / Exp(1)) in PyTorch 2.7.
    # A full draw shares its first K exponentials with a K-way one on this GPU.
    rows = torch.arange(history.size(0), device=history.device)
    a = noise[rows, cursor % 64, :25]
    race = (values[:, :25] * keep) / a
    idx = race.argmax(-1, keepdim=True)
    chosen = ids.gather(1, idx)
    repeat = (history == chosen).any(-1, keepdim=True)
    other = scores.scatter(1, chosen, -torch.inf).softmax(-1)
    b = noise[rows, (cursor + 1) % 64, :]
    alternate = other / b
    fallback = alternate.argmax(-1, keepdim=True)
    if watch is not None:
        # A rank sampled by the native multinomial can move to another token
        # when nearly equal logits change order. Check both adjacent ranks.
        minima, done = watch
        center = scores.gather(1, chosen)
        left = scores.gather(1, ids.gather(1, (idx - 1).abs()))
        right = scores.gather(1, ids.gather(1, idx + 1))
        neighbor = torch.minimum((center - left).abs(), (right - center).abs())
        boundary = (cumulative - 0.8).abs().amin(-1, keepdim=True)

        def margin(t):
            peak, runner = t.topk(2, dim=-1).values.chunk(2, -1)
            return (peak - runner) / peak.clamp_min(1e-30)

        gap = torch.minimum(margin(race), torch.where(repeat, margin(alternate), 1.0))
        diagnostic = torch.cat([neighbor, boundary, gap], 1)
        minima.copy_(torch.where(done[:, None], minima, torch.minimum(minima, diagnostic)))
    cursor.add_(1 + repeat[:, 0].long())
    return torch.where(repeat, fallback, chosen)


def validate_noise(device):
    """Fail closed on a CUDA/PyTorch combination with a different draw layout."""
    a = torch.Generator(device=device).manual_seed(73)
    b = torch.Generator(device=device).manual_seed(73)
    for size in [1, 7, 25, 6761, 2, 13, 6761, 21]:
        small = torch.empty(size, device=device).exponential_(generator=a)
        large = torch.empty(6761, device=device).exponential_(generator=b)
        if not torch.equal(small, large[:size]) or a.get_offset() != b.get_offset():
            raise RuntimeError("Unsupported RNG implementation. Check the pinned CUDA runtime.")


def check_model(lm):
    core = lm.llm.model.model
    c = core.config
    if (
        type(lm).__name__ != "CosyVoice3LM"
        or core.training
        or c._attn_implementation != "sdpa"
        or any(t != "full_attention" for t in c.layer_types)
        or (c.hidden_size, c.num_attention_heads, c.num_key_value_heads, c.intermediate_size)
        != (896, 14, 2, 4864)
        or lm.stop_token_ids != list(range(6561, 6761))
        or c.hidden_act != "silu"
    ):
        raise ValueError("Unverified CosyVoice3 or Qwen2 architecture")
    return core


def norm(x, module):
    # Qwen2 variance and normalization are computed in float32.
    y = x.float()
    return module.weight * (
        y * torch.rsqrt((y * y).mean(-1, keepdim=True) + module.variance_epsilon)
    ).to(x.dtype)


def packed_projection(modules):
    """Share storage between prefill linears and the concatenated decoding weight.

    Only for this process-local inference model, before graph capture. Each
    original projection receives a contiguous, disjoint view of the same rows.
    """
    sizes = [m.weight.shape[0] for m in modules]
    w = torch.cat([m.weight for m in modules])
    for m, view in zip(modules, w.split(sizes), strict=True):
        if not view.is_contiguous():
            raise ValueError("Unsupported prefill weight strides")
        m.weight = torch.nn.Parameter(view, requires_grad=False)
    return w


class Decoder:
    def __init__(self, lm, batch, half=False, *, guard=False):
        self.guard = guard
        self.margins = None
        self.core = check_model(lm)
        self.lm = lm
        self.batch = batch
        self.dtype = torch.float16 if half else torch.float32
        if half:
            lm.half()
        self.graph = None
        self.cap = 0
        self.dev = lm.speech_embedding.weight.device
        self.layers = []

    def pack(self):
        # Retain the native backbone for a fully causal variable-length prefill.
        if self.layers:
            return
        for layer in self.core.layers:
            a = layer.self_attn
            qkv = (a.q_proj, a.k_proj, a.v_proj)
            self.layers.append(
                (
                    layer,
                    packed_projection(qkv),
                    torch.cat([m.bias for m in qkv]),
                    packed_projection((layer.mlp.gate_proj, layer.mlp.up_proj)),
                )
            )

    def allocate(self, cap):
        if cap <= self.cap:
            return
        if cap > 3072:
            raise ValueError("Prompt and text exceed the 3072-token tested window")
        self.graph = None
        self.cap = cap
        b = self.batch
        d = self.dev
        self.cache = torch.zeros((len(self.layers), 2, b, 2, cap, 64), dtype=self.dtype, device=d)
        self.col = torch.arange(cap, device=d)
        self.pos = torch.ones(1, device=d, dtype=torch.long)
        self.left = torch.zeros((b, 1), device=d, dtype=torch.long)
        self.hist = torch.full((b, 10), -1, device=d, dtype=torch.long)
        self.minlen = torch.ones(b, device=d, dtype=torch.long)
        self.rng = torch.ones(b, 64, 6761, device=d)
        self.cursor = torch.zeros(b, device=d, dtype=torch.long)
        self.seq = torch.zeros((cap, b), device=d, dtype=torch.long)
        self.step = torch.zeros(1, device=d, dtype=torch.long)
        self.prev = torch.zeros((b, 1), device=d, dtype=torch.long)
        self.done = torch.zeros(b, device=d, dtype=torch.bool)
        self.invalid = torch.zeros(b, device=d, dtype=torch.bool)
        if self.guard:
            self.margins = torch.ones((b, 3), device=d)
        # Build rotary constants via the checkpoint's own RoPE implementation.
        cos, sin = self.core.rotary_emb(self.lm.speech_embedding.weight, self.col[None, :])
        self.cos = cos[0]
        self.sin = sin[0]

    def next_hidden(self):
        # Merge the seven query heads per KV head into the query dimension.
        # This is grouped-query attention without physically repeating K or V.
        b = self.batch
        x = self.lm.speech_embedding(self.prev).reshape(b, 896)
        allowed = ((self.col <= self.pos) & (self.col >= self.left))[:, None, None, :]
        mask = torch.zeros_like(allowed, dtype=x.dtype).masked_fill_(~allowed, -torch.inf)
        rp = (self.pos - self.left[:, 0]).clamp_min(0)
        cos = self.cos.index_select(0, rp)[:, None, :]
        sin = self.sin.index_select(0, rp)[:, None, :]
        for idx, (layer, w, bias, mlp) in enumerate(self.layers):
            a = layer.self_attn
            qkv = F.linear(norm(x, layer.input_layernorm), w, bias).view(b, 18, 64)
            qk = qkv[:, :16]
            rotated = torch.cat((-qk[:, :, 32:], qk[:, :, :32]), -1)
            qk = qk * cos + rotated * sin
            k, v = self.cache[idx].unbind(0)
            k.index_copy_(2, self.pos, qk[:, 14:, None, :])
            v.index_copy_(2, self.pos, qkv[:, 16:, None, :])
            y = F.scaled_dot_product_attention(
                qk[:, :14].reshape(b, 2, 7, 64), k, v, attn_mask=mask, dropout_p=0.0, scale=a.scaling
            )
            x = x + a.o_proj(y.reshape(b, 896))
            gate, up = F.linear(norm(x, layer.post_attention_layernorm), mlp).chunk(2, -1)
            x = x + layer.mlp.down_proj(F.silu(gate) * up)
        return norm(x, self.core.norm)

    def choose(self, hidden):
        logits = self.lm.llm_decoder(hidden)
        self.invalid.logical_or_(~torch.isfinite(logits).all(-1) & ~self.done)
        watch = (self.margins, self.done) if self.guard else None
        nxt = ras(logits, self.hist, self.rng, self.cursor, self.step < self.minlen, watch=watch)
        self.done.logical_or_(nxt[:, 0] >= 6561)
        self.seq.index_copy_(0, self.step, nxt.T)
        self.hist.copy_(torch.cat([self.hist[:, 1:], nxt], 1))
        self.prev.copy_(nxt.clamp_max(6560))
        self.step.add_(1)

    def one(self):
        self.choose(self.next_hidden())
        self.pos.add_(1)

    def refill(self, n, first=False):
        # A decode window is at most 24 steps (48 draws). A fixed ring keeps
        # memory independent of chapter length and avoids per-token .item().
        consumed = [0] * n if first else self.cursor[:n].tolist()
        for i, position in enumerate(consumed):
            stop = position + 48
            for j in range(self.available[i], stop):
                self.rng[i, j % 64].exponential_(generator=self.generators[i])
            self.available[i] = stop

    def capture(self):
        stream = torch.cuda.Stream(device=self.dev)
        cur = torch.cuda.current_stream()
        stream.wait_stream(cur)
        with torch.cuda.stream(stream):
            for _ in range(3):
                self.one()
            stream.synchronize()
            graph = torch.cuda.CUDAGraph()
            graph.capture_begin(capture_error_mode="thread_local")
            try:
                self.one()
            finally:
                graph.capture_end()
        cur.wait_stream(stream)
        self.stream = stream
        self.graph = graph

    def inputs(self, inp):
        lm = self.lm
        emb = lm.speech_embedding
        text = inp["text"]
        if "prompt_text" in inp:
            text = torch.cat((inp["prompt_text"], text), 1)
        if not (text == 151646).any().item():
            raise ValueError("Missing end of prompt")
        parts = [
            emb.weight[lm.sos][None, :],
            self.core.embed_tokens(text)[0],
            emb.weight[lm.task_id][None, :],
        ]
        if "llm_prompt_speech_token" in inp:
            parts.append(emb(inp["llm_prompt_speech_token"])[0])
        return torch.cat(parts, 0)

    def prefill(self, xs):
        lengths = [x.size(0) for x in xs]
        m = max(lengths)
        padding = [m - n for n in lengths]
        self.left.copy_(torch.tensor(padding, device=self.dev)[:, None])
        x = torch.stack([F.pad(t, (0, 0, p, 0)) for t, p in zip(xs, padding, strict=True)])
        col = self.col[:m]
        pos = (col - self.left).clamp_min(0)
        mask = (col[None, :] <= col[:, None]) & (col[None, :] >= self.left[:, None])
        result = self.core(
            inputs_embeds=x,
            attention_mask={"full_attention": mask[:, None, :, :]},
            position_ids=pos,
            use_cache=True,
            return_dict=True,
        )
        for i, s in enumerate(result.past_key_values.layers):
            self.cache[i, 0, :, :, :m].copy_(s.keys)
            self.cache[i, 1, :, :, :m].copy_(s.values)
        self.pos.fill_(m)
        return result.last_hidden_state[:, -1, :].contiguous()

    @torch.inference_mode()
    def generate(self, items, seeds):
        n = len(items)
        if not 1 <= n <= self.batch or n != len(seeds):
            raise ValueError("Invalid batch")
        self.pack()
        xs = [self.inputs(i) for i in items]
        lengths = [i["text"].size(1) for i in items]
        if min(lengths) < 1:
            raise ValueError("No text tokens")
        prefix = max(x.size(0) for x in xs)
        budget = max(lengths) * 20
        # Keep a stable graph for normal chapters, expand only when actually needed.
        self.allocate(max(768, 256 * math.ceil((prefix + max(lengths) * 8) / 256)))
        if self.graph is None:
            validate_noise(self.dev)
            self.capture()
        xs.extend([xs[-1]] * (self.batch - n))
        self.hist.fill_(-1)
        self.step.zero_()
        self.done.zero_()
        self.done[n:] = True
        self.invalid.zero_()
        if self.guard:
            self.margins.fill_(1.0)
        self.minlen.copy_(
            torch.tensor([2 * l for l in lengths] + [0] * (self.batch - n), device=self.dev)
        )
        self.cursor.zero_()
        self.generators = [torch.Generator(device=self.dev).manual_seed(s) for s in seeds]
        self.available = [0] * n
        self.refill(n, first=True)
        self.cache.zero_()
        self.choose(self.prefill(xs))
        limit = min(budget, self.cap - prefix + 1)
        count = 1
        while count < limit:
            if count > 1:
                self.refill(n)
            for _ in range(min(23 if count == 1 else 24, limit - count)):
                self.graph.replay()
                count += 1
            if self.done.all().item():
                break
        if self.invalid.any().item():
            raise ArithmeticError("Nonfinite AR logits")
        tokens = self.seq[:count, :n].T.tolist()
        out = []
        for i, seq in enumerate(tokens):
            stop = next((k for k, x in enumerate(seq) if x >= 6561), None)
            if stop is None and count < budget:
                self.allocate(256 * math.ceil((prefix + budget) / 256))
                return self.generate(items, seeds)
            if stop is None or stop >= 20 * lengths[i] or stop == 0:
                out.append([])  # Refuse truncation. The outer runner may retry this row alone.
                continue
            out.append(seq[:stop])
        return out
