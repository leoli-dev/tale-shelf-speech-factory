"""进程内使用的 Fun-CosyVoice3 适配器，提供 FP32 保护解码。"""

import time
import torch
from taleshelf_factory.speedlab.common import PHONE, RATE, dump, sha
from taleshelf_factory.speedlab.cosyvoice.loader import load
from taleshelf_factory.speedlab.cosyvoice.batch import Decoder
from taleshelf_factory.speedlab.checks import close_draw
from taleshelf_factory.speedlab.cosyvoice.guard import GuardReplay


def sync():
    torch.cuda.synchronize()
    return time.perf_counter()


def pcm(wav):
    x = wav.detach().reshape(-1).float().cpu()
    if not x.numel() or not x.isfinite().all() or x.abs().max().item() < 1e-4:
        raise ValueError("Empty, nonfinite or silent waveform")
    return (x.clamp(-1, 1) * 32767).to(torch.int16).numpy().tobytes()


class Engine:
    def __init__(self, ref, transcript, *, batch=12):
        if not transcript:
            raise ValueError("CosyVoice 3 requires a reference transcript")
        self.m, self.front = load()
        self.ref = str(ref)
        self.transcript = transcript
        self.prompt = None
        self.ar = Decoder(self.m.llm, batch, guard=True)
        self.replay = None

    def prepare(self, row):
        text = row["text"]
        special = {"allowed_special": self.front.allowed_special}
        ids = self.front.tokenizer.encode(text, **special)
        pos = 0
        for mark in PHONE.findall(text):
            code = self.front.tokenizer.encode(mark, **special)
            if len(code) != 1:
                raise ValueError("Unsupported pronunciation token")
            pos = ids.index(code[0], pos) + 1
        if self.prompt is None:
            prompt = "You are a helpful assistant.<|endofprompt|>" + self.transcript
            x = self.front.frontend_zero_shot(text, prompt, self.ref, RATE, "")
            self.prompt = {k: v for k, v in x.items() if k not in ("text", "text_len")}
        else:
            x = dict(self.prompt)
            x["text"], x["text_len"] = self.front._extract_text_token(text)
        return x

    def replay_single(self, x, seed):
        """Run just one original LM pass, using the already frozen inputs and prompt."""
        if self.replay is None:
            self.replay = GuardReplay(self.m.llm)
        tokens = self.replay.generate(self.ar.inputs(x), x["text"].size(1), seed)
        if tokens is not None:
            return tokens
        device = self.ar.dev
        empty = torch.empty(1, 0, device=device, dtype=torch.int32)
        text = x["text"].to(device)
        prompt = x.get("prompt_text", empty).to(device)
        speech = x.get("llm_prompt_speech_token", empty).to(device)
        embedding = x.get("llm_embedding", torch.zeros(0, 192, device=device)).to(device)

        def length(t):
            return torch.tensor([t.shape[1]], dtype=torch.int32, device=device)

        torch.manual_seed(seed)
        tokens = list(
            self.m.llm.inference(
                text=text,
                text_len=length(text),
                prompt_text=prompt,
                prompt_text_len=length(prompt),
                prompt_speech_token=speech,
                prompt_speech_token_len=length(speech),
                embedding=embedding,
            )
        )
        return tokens if 0 < len(tokens) < 20 * text.shape[1] else []

    @torch.inference_mode()
    def render(self, rows):
        t0 = sync()
        features = [self.prepare(row) for row in rows]
        t1 = sync()
        ids = self.ar.generate(features, [r["seed"] for r in rows])
        replayed = []
        for i, gaps in enumerate(self.ar.margins[: len(rows)].tolist()):
            if not close_draw(gaps):
                continue
            started = sync()
            original = self.replay_single(features[i], rows[i]["seed"])
            replayed.append(
                dict(slot=i, margins=gaps, changed=original != ids[i], seconds=sync() - started)
            )
            ids[i] = original
        self.token_hashes = [sha(dump(seq).encode()) for seq in ids]
        t2 = sync()
        out = []
        flow = hift = 0.0
        for row, inp, seq in zip(rows, features, ids, strict=True):
            filtered = []
            count = 0
            for ix in seq:
                count = count + 1 if ix in self.m.silent_tokens else 0
                if count <= 5:
                    filtered.append(ix)
            if not filtered:
                out.append(None)
                continue
            torch.manual_seed(row["seed"])
            a = sync()
            device = self.ar.dev
            mel, _ = self.m.flow.inference(
                token=torch.tensor([filtered], device=device, dtype=torch.int32),
                token_len=torch.tensor([len(filtered)], device=device, dtype=torch.int32),
                prompt_token=inp["flow_prompt_speech_token"],
                prompt_token_len=inp["flow_prompt_speech_token_len"],
                prompt_feat=inp["prompt_speech_feat"],
                prompt_feat_len=inp["prompt_speech_feat_len"],
                embedding=inp["flow_embedding"],
                streaming=False,
                finalize=True,
            )
            b = sync()
            wav, _ = self.m.hift.inference(speech_feat=mel, finalize=True)
            out.append(pcm(wav))
            c = sync()
            flow += b - a
            hift += c - b
        self.last = dict(
            front=t1 - t0,
            ar=t2 - t1,
            flow=flow,
            hift=hift,
            frames=[len(x) for x in ids],
            replayed=replayed,
            token_hashes=self.token_hashes,
        )
        return out
