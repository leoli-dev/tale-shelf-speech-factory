"""面向固定版本上游 CosyVoice 3 组件的推理适配器。"""

import logging
import json
import re
import sys

from taleshelf_factory.paths import ROOT
from taleshelf_factory.speedlab.common import RATE, digest
from taleshelf_factory.speedlab.runtime import MODELS, SOURCES

sys.path[:0] = [str(SOURCES / "cosyvoice"), str(SOURCES / "matcha")]

import torch
from transformers import Qwen2ForCausalLM
from hyperpyyaml import load_hyperpyyaml
from cosyvoice.cli.frontend import CosyVoiceFrontEnd
from cosyvoice.cli.model import CosyVoice3Model
from cosyvoice.llm.llm import Qwen2Encoder

CHECKPOINT = MODELS / "cosy"


class PromptEncoder(Qwen2Encoder):
    """Keep the trained weights at FP32 and attend over the entire unpadded prompt on guard replays."""

    def __init__(self, pretrain_path):
        torch.nn.Module.__init__(self)
        self.model = Qwen2ForCausalLM.from_pretrained(
            pretrain_path, dtype=torch.float32, local_files_only=True, attn_implementation="sdpa"
        )

    def forward_one_step(self, xs, masks, cache=None):
        # Single-row guard path. SDPA constructs its own causal mask. A [1,1] mask
        # on incremental steps would incorrectly hide the voice and text in the KV cache.
        if xs.size(0) != 1:
            raise ValueError("Expected one unpadded replay")
        hidden = self.model.model(
            inputs_embeds=xs, past_key_values=cache, use_cache=True, return_dict=True
        )
        return hidden.last_hidden_state, hidden.past_key_values


def inference_recipe():
    # HyperPyYAML can construct Python objects. Validate before parsing and omit
    # training-only modules such as dataset processors and discriminators.
    source = CHECKPOINT / "cosyvoice3.yaml"
    locked = json.loads((ROOT / "setup/assets.lock.json").read_bytes())
    if digest(source) != locked["models"]["cosy"]["files"][source.name][1]:
        raise ValueError("Unexpected CosyVoice model recipe")
    allowed = {
        "__set_seed1",
        "__set_seed2",
        "__set_seed3",
        "__set_seed4",
        "sample_rate",
        "llm_input_size",
        "llm_output_size",
        "spk_embed_dim",
        "qwen_pretrain_path",
        "token_frame_rate",
        "token_mel_ratio",
        "chunk_size",
        "num_decoding_left_chunks",
        "llm",
        "flow",
        "hift",
        "get_tokenizer",
        "allowed_special",
        "feat_extractor",
    }
    blocks = re.split(r"(?m)^(?=\w+:)", source.read_text("utf-8"))
    recipe = "".join(block for block in blocks if block.partition(":")[0] in allowed)
    key = "!new:cosyvoice.llm.llm.Qwen2Encoder"
    if recipe.count(key) != 1:
        raise ValueError("Incompatible Qwen2 configuration")
    return recipe.replace(key, "!new:taleshelf_factory.speedlab.cosyvoice.loader.PromptEncoder")


def load():
    if not torch.cuda.is_available():
        raise RuntimeError("CUDA is required for CosyVoice 3")
    torch.set_num_threads(4)
    logging.disable(logging.CRITICAL)
    params = load_hyperpyyaml(
        inference_recipe(), overrides={"qwen_pretrain_path": str(CHECKPOINT / "CosyVoice-BlankEN")}
    )
    if params["sample_rate"] != RATE:
        raise ValueError("Unexpected CosyVoice 3 sample rate")
    frontend = CosyVoiceFrontEnd(
        params["get_tokenizer"],
        params["feat_extractor"],
        str(CHECKPOINT / "campplus.onnx"),
        str(CHECKPOINT / "speech_tokenizer_v3.onnx"),
        allowed_special=params["allowed_special"],
    )
    model = CosyVoice3Model(params["llm"], params["flow"], params["hift"], fp16=False)
    if model.llm.speech_token_size != 6561 or model.llm.sampling.keywords != dict(
        top_p=0.8, top_k=25, win_size=10, tau_r=0.1
    ):
        raise ValueError("Unexpected CosyVoice RAS configuration")
    for key in ("llm", "flow", "hift"):
        component = getattr(model, key)
        state = torch.load(CHECKPOINT / f"{key}.pt", map_location="cpu", mmap=True, weights_only=True)
        if key == "hift":
            state = {k.removeprefix("generator."): v for k, v in state.items()}
        component.load_state_dict(state, strict=True)
        del state
        component.eval().to(device=model.device)
    return model, frontend
