"""批量解码位置不确定时使用单句 FP32 回退。沿用 Transformers 原始解码层，句子之间只更换未填充的提示序列。单词元计算图复用有容量上限的 StaticCache。"""

import torch
from transformers.cache_utils import StaticCache


class GuardReplay:
    def __init__(self, lm, capacity=1024):
        self.lm = lm
        self.core = lm.llm.model.model
        self.capacity = capacity
        self.kv = StaticCache(config=self.core.config, max_cache_len=capacity)
        exemplar = lm.speech_embedding.weight
        self.input = exemplar.new_zeros((1, 1, exemplar.shape[1]))
        self.pos = torch.zeros((1, 1), device=exemplar.device, dtype=torch.long)
        self.cols = torch.arange(capacity, device=exemplar.device)
        self.graph = None

    def step(self):
        mask = (self.cols <= self.pos.reshape(1)).view(1, 1, 1, -1)
        y = self.core(
            inputs_embeds=self.input,
            position_ids=self.pos,
            past_key_values=self.kv,
            attention_mask={"full_attention": mask},
            use_cache=True,
            return_dict=True,
        )
        self.pos.add_(1)
        return self.lm.llm_decoder(y.last_hidden_state[:, -1]).log_softmax(-1)[0]

    def capture(self):
        self.stream = torch.cuda.Stream()
        self.stream.wait_stream(torch.cuda.current_stream())
        with torch.cuda.stream(self.stream):
            for _ in range(3):
                self.step()
            self.stream.synchronize()
            self.graph = torch.cuda.CUDAGraph()
            with torch.cuda.graph(self.graph, stream=self.stream, capture_error_mode="thread_local"):
                self.logp = self.step()
        torch.cuda.current_stream().wait_stream(self.stream)

    def generate(self, prefix, length, seed):
        n = prefix.size(0)
        if n >= self.capacity:
            return None
        if self.graph is None:
            self.capture()
        torch.manual_seed(seed)
        initial = self.core(
            inputs_embeds=prefix[None, ...],
            attention_mask=torch.ones((1, n), dtype=torch.bool, device=prefix.device),
            use_cache=True,
            return_dict=True,
        )
        self.kv.reset()
        for index, layer in enumerate(initial.past_key_values.layers):
            self.kv.update(layer.keys, layer.values, index)
        self.pos.fill_(n)
        scores = self.lm.llm_decoder(initial.last_hidden_state[:, -1]).log_softmax(-1)[0]
        output = []
        for i in range(20 * length):
            token = self.lm.sampling_ids(scores, output, 25, ignore_eos=i < 2 * length)
            if token in self.lm.stop_token_ids:
                return output
            if n + i >= self.capacity:
                # The caller restarts this one seed with a dynamically sized cache.
                return None
            output.append(token)
            self.input.copy_(self.lm.speech_embedding.weight[token].view(1, 1, -1))
            self.graph.replay()
            scores = self.logp
        return []
