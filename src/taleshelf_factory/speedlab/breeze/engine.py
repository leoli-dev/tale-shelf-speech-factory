"""Reference cloning with a single resident graph pair and bounded prompt caching."""

import gc

import numpy as np
import torch

from taleshelf_factory.speedlab.breeze.graphs import (
    IndependentDepth,
    ReplayBackbone,
    combine,
    install_padded_text,
    pick,
)
from taleshelf_factory.speedlab.breeze.plan import (
    ContextTooLong,
    frame_budget,
    plain_text,
    plan_batches,
)
from taleshelf_factory.speedlab.runtime import MODELS

from breeze_infer.runtime import load_runtime, update_generation_config_for_breeze
from breeze_infer.templates import get_template, prepare_inputs
from breeze_infer.audio import encode_prompt_audio

CKPT = MODELS / "breeze"


class Engine:
    @torch.inference_mode()
    def __init__(self, ref, transcript):
        self.tok, m, self.codec = load_runtime(CKPT, device="cuda:0", attn_implementation="eager")
        # Audio is handled by the bundled tokenizer and the active text encoder
        # supplies embeddings. Do not keep the fallback tables on the GPU.
        assert m.text_encoder is not None
        m.embed_text_tokens.to("cpu")
        m.codec_model.to("cpu")
        assert m.device.type == "cuda"
        torch.cuda.empty_cache()
        combine(m)
        install_padded_text(m)
        layers = m.text_encoder.layers.to("cpu")
        self.cpu_encoder = {k: v.detach() for k, v in layers.state_dict().items()}
        assert all(t.device.type == "cpu" for t in self.cpu_encoder.values())
        torch.cuda.empty_cache()
        self.model = m
        self.prompts = {}
        update_generation_config_for_breeze(m)
        self.transcript = transcript
        self.bgraph = self.depth = self.shape = None

        if self.codec.model.decoder.total_upsample != 1920 or m.config.num_codebooks != 16:
            raise RuntimeError("Unexpected codec configuration")
        self.vocab = m.config.codec_config.codebook_size
        self.eos = m.config.vocab_size
        if m.lm_head.out_features != self.eos + 1:
            raise ValueError("Unexpected output vocabulary")

        self.codes = encode_prompt_audio(self.codec, ref)
        self.codec.model.encoder.to("cpu")
        torch.cuda.empty_cache()
        # The clone template contains one EOS after the reference audio.
        self.ref_tokens = self.token_count(transcript) + len(self.codes) + 1
        self.ref = str(ref)

    def token_count(self, text):
        # Match the pinned template's separate BOS-rendered text segments.
        ids = self.tok("[S0]" + text, add_special_tokens=True)["input_ids"]
        rendered = self.tok.decode(ids, skip_special_tokens=False)
        return len(self.tok(rendered, add_special_tokens=False)["input_ids"])

    def encode(self, *args, **kwargs):
        # Session identity includes both the reference digest and transcript.
        return {"audio_codes": [self.codes]}

    def select_shape(self, shape):
        if self.shape == shape:
            return
        if self.shape is not None:
            # A second graph and KV cache must not compete with the QA model.
            torch.cuda.synchronize()
            self.depth = self.bgraph = None
            self.prompts.clear()
            gc.collect()
            torch.cuda.empty_cache()
        m = self.model
        m._breeze_text_batch = shape.text_batch
        self.bgraph = ReplayBackbone(
            m.backbone_model,
            m.lm_head,
            m.backbone_model.embed_tokens,
            m.config,
            batch_size=shape.batch,
            max_seq_len=shape.limit,
            guidance_scale=1.0,
        )
        self.bgraph.capture()
        self.depth = IndependentDepth(
            m.depth_decoder,
            m.config.depth_decoder_config,
            batch_size=shape.batch,
            bucket_sizes=[shape.batch],
            num_codebooks=m.config.num_codebooks,
            codec_codebook_size=m.config.codec_config.codebook_size,
        )
        self.depth.uniforms = torch.full((shape.batch, 15), 0.5, device="cuda")
        self.depth.capture()
        self.shape = shape

    def inputs(self, rows):
        requests = []
        for row in rows:
            text = plain_text(row)
            requests.append(
                dict(
                    id=row["id"],
                    speaker="S0",
                    text=text,
                    ref_text=self.transcript,
                    ref_audio_path=self.ref,
                )
            )
        new = {r["text"]: r for r in requests if r["text"] not in self.prompts}
        if new:
            # The decoder and the QA network do not need text-encoder layers.
            # Keep an immutable host copy, upload once per cache miss group.
            layers = self.model.text_encoder.layers
            layers.to("cuda")
            try:
                pairs = self.encode_rows(list(new.values()))
            finally:
                layers.load_state_dict(self.cpu_encoder, strict=True, assign=True)
            for key, emb, mask in zip(new, *pairs, strict=True):
                self.prompts[key] = (emb.clone(), mask.clone())
        ready = tuple(
            torch.stack([self.prompts[r["text"]][i] for r in requests]).to("cuda") for i in (0, 1)
        )
        while len(self.prompts) * self.shape.prefix > 256 * 192:
            self.prompts.pop(next(iter(self.prompts)))
        return ready

    def encode_rows(self, requests):
        values = prepare_inputs(
            self.tok,
            self,
            self.model,
            requests,
            get_template("ref_clone_tata"),
            guidance_scale=1.0,
            guidance_scale_ref=None,
            guidance_scale_ins=None,
        )
        mask = values["attention_mask"]
        merged = self.model._merge_input_ids_with_input_values(**values)
        padding = self.shape.prefix - mask.size(1)
        if padding < 0:
            raise ContextTooLong("Breeze prompt exceeds the selected prefix")
        return (
            torch.nn.functional.pad(merged["inputs_embeds"], (0, 0, padding, 0)).cpu(),
            torch.nn.functional.pad(mask, (padding, 0)).cpu(),
        )

    @torch.inference_mode()
    def generate(self, rows, needed, check):
        # Group by each row's token and frame budgets before padding. This
        # keeps a retake on the same numerical path even when requested alone.
        groups = plan_batches(rows, needed, lambda text: self.ref_tokens + self.token_count(text))
        result = {}
        launches = 0
        for shape in sorted(groups, key=lambda item: item != self.shape):
            indices = groups[shape]
            check()
            self.select_shape(shape)
            for lo in range(0, len(indices), shape.batch):
                check()
                slots = indices[lo : lo + shape.batch]
                codes = self._generate([rows[i] for i in slots], check)
                launches += 1
                for i, sequence in zip(slots, codes, strict=True):
                    result[i] = sequence
        return result, launches

    def _generate(self, rows, check):
        batch, prefix = self.shape.batch, self.shape.prefix
        n = len(rows)
        padded = [*rows, *([rows[-1]] * (batch - n))]
        embeds, mask = self.inputs(padded)
        budgets = [frame_budget(row) for row in padded]
        steps = max(budgets)
        if steps + embeds.size(1) > self.shape.limit - 2:
            raise ContextTooLong("Breeze generation exceeds the context")
        # One private stream per row, independent of sort order, neighbour lengths and concurrent ASR.
        draws = torch.stack(
            [
                torch.rand((steps, 16), generator=torch.Generator().manual_seed(r["seed"]))
                for r in padded
            ],
            dim=1,
        ).to("cuda")
        pos = mask.long().cumsum(-1) - 1
        pos.masked_fill_(mask == 0, 1)
        # Copy each bounded prefill straight to the static decode cache.
        # This caps the transient memory and preserves the original matrix sizes.
        pieces = []
        self.bgraph.static_cache.reset()
        for lo in range(0, n, self.shape.prefill):
            hi = lo + self.shape.prefill
            check()
            prefill = self.model.backbone_model(
                inputs_embeds=embeds[lo:hi],
                attention_mask=mask[lo:hi],
                position_ids=pos[lo:hi],
                use_cache=True,
            )
            pieces.append(prefill.last_hidden_state[:, -1].contiguous())
            for li, layer in enumerate(self.bgraph.static_cache.layers):
                k, v = prefill.past_key_values[li]
                layer.keys[lo:hi, :, :prefix].copy_(k)
                layer.values[lo:hi, :, :prefix].copy_(v)
            del prefill, k, v
        hidden = torch.cat(pieces)
        if hidden.size(0) < batch:
            hidden = torch.nn.functional.pad(hidden, (0, 0, 0, batch - hidden.size(0)))
        logits = self.model.lm_head(hidden.float())
        self.bgraph._prefill_len = prefix
        self.bgraph.set_generation_state(mask)
        del embeds, mask, pieces
        seen = torch.zeros_like(logits, dtype=torch.bool)
        ids = torch.empty((steps, batch, 16), device="cuda", dtype=torch.long)
        ends = torch.full((batch,), steps, device="cuda", dtype=torch.long)
        caps = torch.tensor(budgets, device="cuda")
        for step in range(steps):
            if step % 32 == 0:
                check()
            scores = torch.where(seen, torch.where(logits > 0, logits / 1.1, logits * 1.1), logits)
            scores[:, self.vocab : self.eos] = -torch.inf
            first = pick(scores, draws[step, :, 0])
            done = first.eq(self.eos)
            ends = torch.where(done & ends.eq(steps), step, ends)
            if step % 3 == 0 and bool(((ends[:n] != steps) | (caps[:n] <= step)).all()):
                break
            safe = first.masked_fill(done, 0)
            seen.scatter_(1, safe.unsqueeze(1), True)
            rest = self.depth.step(hidden, safe, draws[step, :, 1:])
            ids[step, :, 0] = safe
            ids[step, :, 1:] = rest
            h = self.bgraph.run(ids[step].unsqueeze(1), step)
            hidden = h[:, 0]
            # Raw per-row logits are available before the streaming path combines CFG branches.
            logits = self.bgraph.logits_buf
        ends = ends.tolist()
        return [
            ids[:length, i, :].contiguous() if 0 < length < budgets[i] else None
            for i, length in enumerate(ends[:n])
        ]

    @torch.inference_mode()
    def decode(self, codes):
        if codes is None:
            return None
        if codes.amax().item() >= self.vocab or codes.amin().item() < 0:
            raise ArithmeticError("Invalid Breeze audio token")
        x = self.codec.model.decoder.chunked_decode(
            codes.T.unsqueeze(0).contiguous(), chunk_size=80, left_context_size=25
        )
        x = x.flatten().float().cpu().numpy()
        if len(x) != len(codes) * 1920 or not np.isfinite(x).all() or np.max(np.abs(x)) < 0.0001:
            return None
        return (x.clip(-1, 1) * 32767).astype("<i2").tobytes()
