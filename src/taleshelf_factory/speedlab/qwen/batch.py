"""使用固定宽度的 CUDA 解码图批量生成 Qwen3-TTS 音频。"""

import os
import time

os.environ.update(
    TRANSFORMERS_OFFLINE="1", HF_HUB_OFFLINE="1", HF_DATASETS_OFFLINE="1", OMP_NUM_THREADS="3"
)
import torch

from taleshelf_factory.speedlab.checks import qwen_frame_limit, qwen_text
from taleshelf_factory.paths import ROOT
from taleshelf_factory.speedlab.common import RATE, sha


def sync():
    torch.cuda.synchronize()
    return time.perf_counter()


def waveform(audio, sr, reference_frames, total_frames):
    """Validate only the generated tail, before clipping or converting to PCM."""
    if sr != RATE:
        return None, "sample_rate"
    if audio is None or not len(audio) or audio[0] is None:
        return None, "empty"
    x = torch.as_tensor(audio[0], dtype=torch.float32).flatten().cpu()
    x = x[int(len(x) * reference_frames / total_frames) :]
    if not len(x):
        return None, "empty"
    if not x.isfinite().all():
        return None, "nonfinite"
    if x.abs().max() < 1e-4:
        return None, "near_silent"
    return (x.clamp(-1, 1) * 32767).to(torch.int16).numpy().tobytes(), None


def pick(scores, rng):
    logits = scores / 0.9
    edge = logits.topk(50, dim=-1).values[:, -1:]
    probs = logits.masked_fill(logits < edge, -torch.inf).softmax(-1).float()
    c = probs.cumsum(-1)
    return (c <= rng[:, None] * c[:, -1:]).sum(-1).clamp_max(logits.size(-1) - 1)


class Qwen:
    def __init__(self, ref, transcript, batch):
        import soundfile as sf
        from faster_qwen3_tts import FasterQwen3TTS

        if not transcript:
            raise ValueError("Qwen3-TTS requires a reference transcript")
        if not 1 <= batch <= 16:
            raise ValueError("Use at most 16 Qwen rows")
        self.batch = batch
        torch.set_num_threads(3)
        base = FasterQwen3TTS.from_pretrained(
            str(ROOT / "models/qwen"), max_seq_len=2048, local_files_only=True
        )
        m = base.model.model
        m.speaker_encoder.to(dtype=m.dtype)
        x, sr = sf.read(str(ref), dtype="float32", always_2d=True)
        self.prompt = base.model.create_voice_clone_prompt(
            ref_audio=(x.mean(1), sr), ref_text=transcript
        )
        self.base = base
        self.t = m.talker
        self.cfg = m.config.talker_config
        self.p = base.predictor_graph
        self.p._build_attention_masks()
        self.eos = int(self.cfg.codec_eos_token_id)
        self.vocab = int(self.cfg.vocab_size)
        self.D = self.cfg.hidden_size
        self.dtype = m.dtype
        self.graph = None
        self.cap = 0
        self.last = {}
        if self.p.num_codebooks != 15 or self.cfg.sliding_window is not None:
            raise ValueError("Unexpected Qwen3-TTS configuration")
        print("Qwen3-TTS 1.7B", self.dtype, "B", batch, flush=True)

    def allocate(self, capacity):
        from transformers.cache_utils import StaticCache

        self.graph = None
        self.cap = capacity
        b = self.batch
        self.pcache = StaticCache(config=self.p.pred_model.config, max_cache_len=self.p.max_seq)
        self.tcache = StaticCache(config=self.cfg, max_cache_len=self.cap)
        self.ix = torch.arange(self.cap, device="cuda")
        self.pos = torch.ones(1, dtype=torch.long, device="cuda")
        self.step = torch.zeros(1, dtype=torch.long, device="cuda")
        self.left = torch.zeros(b, dtype=torch.long, device="cuda")
        self.tok = torch.zeros(b, dtype=torch.long, device="cuda")
        self.out = torch.zeros(self.cap, b, 16, dtype=torch.long, device="cuda")
        self.past = torch.zeros(b, 1, self.D, dtype=self.dtype, device="cuda")
        self.pad = torch.zeros_like(self.past)
        self.noise = torch.zeros(self.cap + 1, 16, b, device="cuda")
        self.seen = torch.zeros((b, self.vocab), dtype=torch.bool, device="cuda")
        self.done = torch.zeros(b, dtype=torch.bool, device="cuda")
        self.bad = torch.zeros_like(self.done)
        self.end = torch.full((b,), self.cap, dtype=torch.long, device="cuda")
        col = torch.arange(self.vocab, device="cuda")
        self.ban = (col >= self.vocab - 1024) & (col != self.eos)
        self.is_eos = col == self.eos

    def choose(self, scores):
        changed = torch.where(scores > 0, scores / 1.05, scores * 1.05)
        scores = torch.where(self.seen, changed, scores)
        self.bad.logical_or_(~scores.isfinite().all(1) & ~self.done)
        mask = self.ban | ((self.step < 2) & self.is_eos)
        ids = pick(scores.masked_fill(mask, -torch.inf), self.noise.index_select(0, self.step)[0, 0])
        stop = ids == self.eos
        self.end.copy_(torch.where(stop & ~self.done, self.step, self.end))
        self.done.logical_or_(stop)
        self.tok.copy_(ids.masked_fill(self.done, 0))
        self.seen.scatter_(1, self.tok[:, None], True)

    def frame(self):
        t, p = self.t, self.p
        noise = self.noise.index_select(0, self.step)[0]
        self.pcache.reset()
        emb = t.get_input_embeddings()(self.tok[:, None])
        inputs = [emb]
        codes = [self.tok.clone()]
        x = torch.cat((self.past, emb), 1)
        for i in range(15):
            h = p.pred_model(
                inputs_embeds=p.small_to_mtp(x),
                attention_mask=p.prefill_attn if not i else p.decode_attn[i - 1],
                past_key_values=self.pcache,
                cache_position=p.prefill_cache_pos if not i else p.decode_cache_positions[i - 1],
                use_cache=True,
            ).last_hidden_state
            z = p.lm_heads[i](h[:, -1])
            self.bad.logical_or_(~z.isfinite().all(1) & ~self.done)
            token = pick(z, noise[i + 1])
            codes.append(token)
            x = p.codec_embeds[i](token[:, None])
            inputs.append(x)
        self.out.index_copy_(0, self.step, torch.stack(codes, -1)[None])
        y = torch.cat(inputs, 1).sum(1, keepdim=True) + self.pad
        mask = ((self.ix >= self.left[:, None]) & (self.ix <= self.pos))[:, None, None, :]
        bias = torch.zeros_like(mask, dtype=self.dtype).masked_fill_(~mask, torch.finfo(self.dtype).min)
        position = (self.pos - self.left).float().view(1, -1, 1).expand(3, -1, -1)
        hidden = t.model(
            inputs_embeds=y,
            past_key_values=self.tcache,
            cache_position=self.pos,
            attention_mask=bias,
            position_ids=position,
            use_cache=True,
        ).last_hidden_state
        self.past.copy_(hidden)
        self.step.add_(1)
        self.pos.add_(1)
        self.choose(t.codec_head(hidden[:, -1]))

    def capture(self):
        cur = torch.cuda.current_stream()
        s = torch.cuda.Stream()
        s.wait_stream(cur)
        with torch.cuda.stream(s):
            for _ in range(3):
                self.frame()
            s.synchronize()
            g = torch.cuda.CUDAGraph()
            g.capture_begin(capture_error_mode="thread_local")
            try:
                self.frame()
            finally:
                g.capture_end()
        cur.wait_stream(s)
        self.graph = g
        self.stream = s

    def prepare(self, rows):
        base = self.base
        voices = self.prompt * len(rows)
        texts = [base.model._build_assistant_text(qwen_text(r)) for r in rows]
        ids = base.model._tokenize_texts(texts)
        vcp, ref_ids, icl = base._resolve_precomputed_voice_clone_prompt(ids, "", voices)
        if not icl:
            raise ValueError("Requires full ICL")
        tie, tam, tail, pad = base._build_talker_inputs_local(
            m=base.model.model,
            input_ids=ids,
            ref_ids=ref_ids,
            voice_clone_prompt=vcp,
            languages=["Chinese"] * len(rows),
            speakers=None,
            non_streaming_mode=True,
            instruct_ids=[None] * len(rows),
        )
        if tail.size(1) != 1 or not torch.equal(tail, pad.expand_as(tail)):
            raise ValueError("Expected text-first ICL prompt")
        return tie, tam, pad, vcp["ref_code"][0]

    def decode(self, prefill, rows):
        tie, tam, pad, _ = prefill
        _, m, _ = tie.shape
        n = len(rows)
        if m + 3 >= self.cap:
            raise ValueError("Reference and text too long")
        self.left.copy_((tam == 0).sum(-1))
        self.pos.fill_(m)
        self.step.zero_()
        self.bad.zero_()
        self.done.zero_()
        self.done[n:] = True
        self.end.fill_(self.cap)
        self.seen.zero_()
        self.pad.copy_(pad.expand_as(self.pad))
        rng = torch.stack(
            [
                torch.rand((self.cap + 1, 16), generator=torch.Generator().manual_seed(r["seed"]))
                for r in rows
            ],
            -1,
        )
        self.noise[:, :, :n].copy_(rng)
        self.tcache.reset()
        self.t.rope_deltas = None
        first = self.t(
            inputs_embeds=tie,
            attention_mask=tam,
            use_cache=True,
            output_hidden_states=False,
            return_dict=True,
            trailing_text_hidden=pad,
            tts_pad_embed=pad,
            past_key_values=None,
        )
        for i, layer in enumerate(first.past_key_values.layers):
            self.tcache.update(layer.keys, layer.values, i, {"cache_position": self.ix[:m]})
        self.past.copy_(first.past_hidden)
        self.choose(first.logits[:, -1])
        del first
        budgets = [qwen_frame_limit(r) for r in rows]
        # Do not grow the entire KV cache to 2048 because one short line is
        # stuck. An over-budget line is failed, never delivered as truncated PCM.
        limit = min(self.cap - m - 2, max(budgets))
        for i in range(0, limit, 8):
            for _ in range(min(8, limit - i)):
                self.graph.replay()
            if self.done.all().item():
                break
        if self.bad.any().item():
            raise ArithmeticError("Invalid Qwen logits")
        lengths = self.end[:n].tolist()
        if self.cap < 2048 and any(
            k == self.cap and limit < budget for k, budget in zip(lengths, budgets, strict=True)
        ):
            return None
        result = []
        for i, (length, budget) in enumerate(zip(lengths, budgets, strict=True)):
            complete = 2 <= length <= budget and length != self.cap
            result.append(self.out[: length if complete else 0, i].contiguous())
        return result

    @torch.inference_mode()
    def render(self, rows, *, on_reject=None):
        t0 = sync()
        inputs = self.prepare(rows + [rows[-1]] * (self.batch - len(rows)))
        m = inputs[0].size(1)
        size = max(512, ((m + max(len(r["spoken"]) for r in rows) * 4 + 127) // 128) * 128)
        if size > 2048:
            raise ValueError("Split this Qwen packet or use a shorter reference")
        t1 = sync()
        if size > self.cap:
            self.allocate(size)
        while True:
            if self.graph is None:
                self.capture()
            codes = self.decode(inputs, rows)
            if codes is not None:
                break
            if self.cap == 2048:
                raise ValueError("Qwen budget reached without EOS")
            self.allocate(min(2048, self.cap * 2))
        t2 = sync()
        ref = inputs[3].to("cuda")
        waves = []
        for slot, seq in enumerate(codes):
            if not len(seq):
                raw, reason = None, "no_codes"
            else:
                ids = torch.cat([ref, seq], 0)
                audio, sr = self.base.speech_tokenizer.decode({"audio_codes": ids.unsqueeze(0)})
                raw, reason = waveform(audio, sr, len(ref), len(ids))
            if reason and on_reject is not None:
                on_reject(slot, reason)
            # A codec contract violation or numerical failure is an engine fault.
            # A missing take occupies its original slot so other takes still reach QA.
            if reason == "sample_rate":
                raise ValueError("Unexpected Qwen sample rate")
            if reason == "nonfinite":
                raise ArithmeticError("Nonfinite Qwen waveform")
            waves.append(raw)
        self.last = dict(
            front=t1 - t0,
            ar=t2 - t1,
            codec=sync() - t2,
            frames=[len(c) for c in codes],
            token_hashes=[sha(c.cpu().numpy().tobytes()) for c in codes],
        )
        return waves
