"""在本地运行 HanziFlow V2.1 读音推理。"""

from itertools import groupby
import json

import numpy as np
from safetensors.torch import load_file
import torch
from torch.nn.functional import linear
from transformers import Wav2Vec2Config, Wav2Vec2FeatureExtractor, Wav2Vec2Model


from taleshelf_factory.paths import ROOT

MODEL_DIR = ROOT / "models/tones"
REVISION = "93c4b3f185f67b2f82135b34ca0397ddf8254de1"
HEADS = ("initial", "final", "tone")
RATE = 16_000
MIN_HEAD_PROBABILITY = 0.50
MAX_HEAD_PEAK_DISTANCE = 12  # The encoder produces one frame every 20 ms.

I_FINALS = {
    "i": "yi",
    "ia": "ya",
    "ie": "ye",
    "iao": "yao",
    "iou": "you",
    "ian": "yan",
    "in": "yin",
    "iang": "yang",
    "ing": "ying",
    "iong": "yong",
    "io": "yo",
}
U_FINALS = {
    "u": "wu",
    "ua": "wa",
    "uo": "wo",
    "uai": "wai",
    "uei": "wei",
    "uan": "wan",
    "uen": "wen",
    "uang": "wang",
    "ueng": "weng",
}
V_FINALS = {"v": "yu", "ve": "yue", "van": "yuan", "vn": "yun"}
ZERO_FINALS = {"a", "o", "e", "ai", "ei", "ao", "ou", "an", "en", "ang", "eng", "er", "m", "n", "ng"}
CONTRACTIONS = {"iou": "iu", "uei": "ui", "uen": "un"}
COMMON_FINALS = {
    "b": "a o ai ei ao an en ang eng i ie iao ian in ing u",
    "p": "a o ai ei ao ou an en ang eng i ie iao ian in ing u",
    "m": "a o e ai ei ao ou an en ang eng i ie iao iou ian in ing u",
    "f": "a o ei ou an en ang eng u",
    "d": "a e ai ei ao ou an en ang eng ong i ia ie iao iou ian ing u uo uei uan uen",
    "t": "a e ai ei ao ou an ang eng ong i ie iao ian ing u uo uei uan uen",
    "n": "a e ai ei ao ou an en ang eng ong i ie iao iou ian in iang ing u uo uan uen v ve",
    "l": "a o e ai ei ao ou an ang eng ong i ia ie iao iou ian in iang ing u uo uan uen v ve",
    "g": "a e ai ei ao ou an en ang eng ong u ua uo uai uei uan uen uang",
    "k": "a e ai ei ao ou an en ang eng ong u ua uo uai uei uan uen uang",
    "h": "a e ai ei ao ou an en ang eng ong u ua uo uai uei uan uen uang",
    "j": "i ia ie iao iou ian in iang ing iong v ve van vn",
    "q": "i ia ie iao iou ian in iang ing iong v ve van vn",
    "x": "i ia ie iao iou ian in iang ing iong v ve van vn",
    "zh": "a e ai ei ao ou an en ang eng ong i u ua uo uai uei uan uen uang",
    "ch": "a e ai ao ou an en ang eng ong i u ua uo uai uei uan uen uang",
    "sh": "a e ai ei ao ou an en ang eng i u ua uo uai uei uan uen uang",
    "r": "e ao ou an en ang eng ong i u ua uo uei uan uen",
    "z": "a e ai ei ao ou an en ang eng ong i u uo uei uan uen",
    "c": "a e ai ao ou an en ang eng ong i u uo uei uan uen",
    "s": "a e ai ao ou an en ang eng ong i u uo uei uan uen",
}
FINALS_BY_INITIAL = {initial: frozenset(finals.split()) for initial, finals in COMMON_FINALS.items()}
APICAL_INITIALS = {"zh", "ch", "sh", "r", "z", "c", "s"}


def syllable(initial, final, tone):
    if tone not in ("T1", "T2", "T3", "T4", "T5"):
        return None
    if initial in APICAL_INITIALS and final in ("ii", "iii"):
        final = "i"
    if initial == "ZERO":
        spelling = I_FINALS.get(final) or U_FINALS.get(final) or V_FINALS.get(final)
        if spelling is None and final in ZERO_FINALS:
            spelling = final
    elif final in FINALS_BY_INITIAL.get(initial, ()):
        ending = CONTRACTIONS.get(final, final)
        if initial in ("j", "q", "x"):
            ending = ending.replace("v", "u")
        spelling = initial + ending
    else:
        spelling = None
    return spelling + tone[1] if spelling else None


def uncertain():
    return {"aligned": False, "pinyin": []}


def collapse_ctc(logits, labels):
    probabilities, ids = logits.softmax(dim=-1).max(dim=-1)
    scores = probabilities.tolist()
    tokens = []
    for index, run in groupby(enumerate(ids.tolist()), key=lambda item: item[1]):
        if index == 0:
            continue
        peak, _ = max(run, key=lambda item: scores[item[0]])
        tokens.append((labels[index], peak, scores[peak]))
    return tokens


class AcousticModel:
    def __init__(self):
        settings = json.loads((MODEL_DIR / "config.json").read_text("utf-8"))
        if settings["blank_token_id"] != 0:
            raise RuntimeError("Unexpected blank token")
        self.weights = load_file(MODEL_DIR / "model.safetensors", device="cpu")
        config = Wav2Vec2Config.from_dict(settings["wav2vec2_config"])
        with torch.device("meta"):
            encoder = Wav2Vec2Model(config)
        encoder_weights = {
            key.removeprefix("encoder."): value
            for key, value in self.weights.items()
            if key.startswith("encoder.")
        }
        encoder.load_state_dict(encoder_weights, strict=True, assign=True)
        if any(buffer.is_meta for buffer in encoder.buffers()):
            encoder = Wav2Vec2Model(config)
            encoder.load_state_dict(encoder_weights, strict=True, assign=True)
        self.encoder = encoder.eval()
        self.processor = Wav2Vec2FeatureExtractor.from_pretrained(MODEL_DIR, local_files_only=True)
        self.labels = {}
        for head in HEADS:
            vocab = json.loads((MODEL_DIR / f"v2_1_{head}_vocabulary.json").read_text("utf-8"))
            self.labels[head] = {index: label for label, index in vocab.items()}

    @torch.inference_mode()
    def pronounce(self, pcm):
        if len(pcm) < 400 or float(np.sqrt(np.mean(np.square(pcm)))) < 0.001:
            return uncertain()
        inputs = self.processor(pcm, sampling_rate=RATE, return_tensors="pt")
        hidden = self.encoder(
            input_values=inputs.input_values, attention_mask=inputs.attention_mask
        ).last_hidden_state[0]
        parts = []
        for head in HEADS:
            logits = linear(
                hidden, self.weights[f"{head}_head.weight"], self.weights[f"{head}_head.bias"]
            )
            parts.append(collapse_ctc(logits, self.labels[head]))
        if not parts[0] or len({len(part) for part in parts}) != 1:
            return uncertain()
        pinyin = []
        for column in zip(*parts, strict=True):
            labels, frames, probabilities = zip(*column, strict=True)
            spelling = syllable(*labels)
            if (
                spelling is None
                or min(probabilities) < MIN_HEAD_PROBABILITY
                or max(frames) - min(frames) > MAX_HEAD_PEAK_DISTANCE
            ):
                return uncertain()
            pinyin.append(spelling)
        return {"aligned": True, "pinyin": pinyin}
