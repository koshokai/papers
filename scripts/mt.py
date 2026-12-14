"""免费的英译中，在 GitHub Actions 里跑开源模型，不需要任何账号或 API Key。

后端（config.TRANSLATE["backend"]）：
- "llm"（默认）：开源小模型 Qwen2.5-Instruct（GGUF），由 llama.cpp 的 llama-server 在 CPU 上推理。
  一篇论文的所有片段一次送进去，用 JSON Schema 约束输出「同样条数的译文数组」，术语表写在提示词里。
- "marian"：Helsinki-NLP/opus-mt-en-zh，快但术语翻得差，只作备用。
"""
from __future__ import annotations

import concurrent.futures as cf
import json
import os
import re
import time
import urllib.request

import config

CFG = config.TRANSLATE

SYSTEM = """你是计算机视觉领域的专业学术翻译。把用户给出的英文论文片段逐条翻译成简体中文。
要求：
1. 准确、通顺，符合中文论文的表达习惯；不增删内容，不解释，不总结。
2. 模型名、方法名、数据集名、人名、缩写一律保留英文原样，不要音译或意译，例如 PanoLlama、FlashDepth、Marigold、Depth Anything、DPT、VLM、MLLM、LLM、ViT、NeRF、FPS、2K、AbsRel。
3. 术语用通行译法：training→训练，pre-trained→预训练，architecture→架构，backbone→主干网络，encoder→编码器，decoder→解码器，token→token，autoregressive→自回归，diffusion model→扩散模型，multimodal→多模态，agent→智能体，world model→世界模型，vision-language model→视觉-语言模型，crop→裁剪块，patch→patch，ground truth→真值，zero-shot→零样本，monocular→单目，metric depth→度量深度，panorama→全景图，equirectangular→等距柱状投影，benchmark→基准，state-of-the-art→最先进，fine-tune→微调，inference→推理，embedding→嵌入，prompt→提示，cold start→冷启动，rollout→rollout，reinforcement learning→强化学习。
4. "In this paper/work" 译为「本文」，"we propose" 译为「我们提出」。
5. 公式变量、数字、单位原样保留。
只输出一个 JSON 数组：第 i 项是第 i 段的译文，条数与输入相同。"""

FIXUPS = [  # 两种后端都做的兜底修正
    (r"在这份文件中|在本文件中", "本文"),
    (r"变压器|变形金刚", "Transformer"),
    (r"地面真相|地面真理|地面实况", "真值"),
    (r"零射|零镜头|零枪", "零样本"),
    (r"世界模式", "世界模型"),
]
_cc = None


def _post(zh: str) -> str:
    global _cc
    if _cc is None:
        try:
            import opencc
            _cc = opencc.OpenCC("t2s")
        except Exception:  # noqa: BLE001
            _cc = False
    if _cc:
        zh = _cc.convert(zh)
    for rx, rep in FIXUPS:
        zh = re.sub(rx, rep, zh)
    zh = re.sub(r"\s*([，。；：！？、])\s*", r"\1", zh)
    zh = re.sub(r"(?<=[一-龥]),(?=[一-龥])", "，", zh)
    zh = re.sub(r"([一-龥])\s+([一-龥])", r"\1\2", zh)
    return zh.strip()


# ------------------------------------------------------------------ llama-server 后端
URL = os.environ.get("LLAMA_URL", "http://127.0.0.1:8080")


def _chat(messages, schema=None, max_tokens=3000, timeout=600):
    body = {"messages": messages, "temperature": 0.1, "max_tokens": max_tokens, "cache_prompt": True}
    if schema:
        body["response_format"] = {"type": "json_schema", "json_schema": {"schema": schema}}
    req = urllib.request.Request(URL + "/v1/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())["choices"][0]["message"]["content"]


def _llm_one_paper(segs: list[str]) -> list[str]:
    if not segs:
        return []
    schema = {"type": "array", "items": {"type": "string"}, "minItems": len(segs), "maxItems": len(segs)}
    budget = min(6000, int(sum(len(s) for s in segs) * 0.9) + 200 * len(segs))
    try:
        out = json.loads(_chat([{"role": "system", "content": SYSTEM},
                                {"role": "user", "content": json.dumps(segs, ensure_ascii=False)}],
                               schema=schema, max_tokens=budget))
        if isinstance(out, list) and len(out) == len(segs) and all(isinstance(x, str) for x in out):
            return [_post(x) for x in out]
    except Exception as e:  # noqa: BLE001
        print("   整篇翻译失败，改为逐段：", str(e)[:120], flush=True)
    res = []  # 退而求其次：一段一段翻
    for s in segs:
        try:
            one = json.loads(_chat([{"role": "system", "content": SYSTEM},
                                    {"role": "user", "content": json.dumps([s], ensure_ascii=False)}],
                                   schema={"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 1},
                                   max_tokens=min(3000, len(s) + 300)))
            res.append(_post(one[0]))
        except Exception:  # noqa: BLE001
            res.append("")
    return res


def wait_server(timeout=300):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            with urllib.request.urlopen(URL + "/health", timeout=5) as r:
                if r.status == 200:
                    return True
        except Exception:  # noqa: BLE001
            pass
        time.sleep(2)
    return False


# ------------------------------------------------------------------ Marian 后端（备用）
_model = _tok = None


def _marian(texts: list[str]) -> list[str]:
    global _model, _tok
    from extract import sentences
    import torch
    from transformers import MarianMTModel, MarianTokenizer

    if _model is None:
        _tok = MarianTokenizer.from_pretrained(CFG["marian_model"])
        _model = MarianMTModel.from_pretrained(CFG["marian_model"]).eval()
    plan, flat = [], []
    for t in texts:
        idx = []
        for s in sentences(t or ""):
            idx.append(len(flat))
            flat.append(s)
        plan.append(idx)
    out = [""] * len(flat)
    order = sorted(range(len(flat)), key=lambda i: len(flat[i]))
    for k in range(0, len(order), 24):
        ids = order[k:k + 24]
        enc = _tok([">>cmn_Hans<< " + flat[i] for i in ids], return_tensors="pt", padding=True, truncation=True)
        with torch.inference_mode():
            gen = _model.generate(**enc, num_beams=3, max_new_tokens=400)
        for i, g in zip(ids, _tok.batch_decode(gen, skip_special_tokens=True)):
            out[i] = _post(g)
    return ["".join(out[i] for i in idx) for idx in plan]


# ------------------------------------------------------------------ 对外接口
def translate_papers(papers: list[list[str]]) -> list[list[str]]:
    """每篇论文一组英文片段 → 对应的中文片段。"""
    if CFG["backend"] == "marian":
        return [_marian(segs) for segs in papers]
    with cf.ThreadPoolExecutor(CFG.get("parallel", 2)) as ex:
        return list(ex.map(_llm_one_paper, papers))
