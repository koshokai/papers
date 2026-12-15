"""免费的英译中，在 GitHub Actions 里跑开源模型，不需要任何账号或 API Key。

后端（config.TRANSLATE["backend"]）：
- "llm"（默认）：开源小模型 Qwen2.5-Instruct（GGUF），由 llama.cpp 的 llama-server 在 CPU 上推理。
  正文一段一段翻（几个并行槽位同时跑），小节标题合并成一次请求并检查对齐；术语表写在提示词里。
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

RULES = """要求：
1. 准确、通顺，符合中文论文的表达习惯；不增删内容，不解释，不总结。
2. 模型名、方法名、数据集名、人名、缩写一律保留英文原样，不要音译或意译，例如 PanoLlama、FlashDepth、Marigold、Depth Anything、DPT、VLM、MLLM、LLM、ViT、NeRF、FPS、2K、AbsRel。
3. 术语用通行译法：training→训练，pre-trained→预训练，architecture→架构，backbone→主干网络，encoder→编码器，decoder→解码器，token→token，autoregressive→自回归，diffusion model→扩散模型，multimodal→多模态，agent→智能体，world model→世界模型，vision-language model→视觉-语言模型，crop→裁剪块，patch→patch，ground truth→真值，zero-shot→零样本，monocular→单目，metric depth→度量深度，panorama→全景图，equirectangular→等距柱状投影，benchmark→基准，state-of-the-art→最先进，fine-tune→微调，inference→推理，embedding→嵌入，prompt→提示，cold start→冷启动，rollout→rollout，reinforcement learning→强化学习。
4. "In this paper/work" 译为「本文」，"we propose" 译为「我们提出」。
5. 公式变量、数字、单位原样保留。
6. 除了上面说的专有名词和缩写，不要在译文里留下英文单词（如 novel、extensive、impressive、versatile 都要译成中文）。"""

SYSTEM_ONE = "你是计算机视觉领域的专业学术翻译。把用户给出的一段英文论文内容翻译成简体中文。\n" + RULES + \
    "\n只输出译文本身，不要加引号、前缀或说明。"
SYSTEM_LIST = "你是计算机视觉领域的专业学术翻译。用户给出一个 JSON 数组，里面是论文的小节标题，逐条翻译成简体中文。\n" + RULES + \
    "\n只输出一个 JSON 数组：第 i 项是第 i 条的译文，条数与输入相同。"

FIXUPS = [  # 两种后端都做的兜底修正
    (r"在这份文件中|在本文件中", "本文"),
    (r"变压器|变形金刚", "Transformer"),
    (r"地面真相|地面真理|地面实况", "真值"),
    (r"零射|零镜头|零枪", "零样本"),
    (r"世界模式", "世界模型"),
    (r"^(?:In|To|For|As|By|With|On|At|From|We|This|Our)(?=[一-龥])", ""),  # 「In本文」「To克服」
    (r"\s*(?<![A-Za-z])novel(?![A-Za-z])\s*", "新颖"), (r"\s*(?<![A-Za-z])extensive(?![A-Za-z])\s*", "大量"), (r"\s*(?<![A-Za-z])impressive(?![A-Za-z])\s*", "出色"),
    (r"\s*(?<![A-Za-z])versatile(?![A-Za-z])\s*", "通用"), (r"\s*(?<![A-Za-z])[Ee]nforcing(?![A-Za-z])\s*", "保证"), (r"\s*(?<![A-Za-z])autoregressive(?![A-Za-z])\s*", "自回归"),
    (r"\s*(?<![A-Za-z])robust(?![A-Za-z])\s*", "稳健"), (r"\s*(?<![A-Za-z])comprehensive(?![A-Za-z])\s*", "全面"), (r"\s*(?<![A-Za-z])seamless(?:ly)?(?![A-Za-z])\s*", "无缝"),
    (r"新颖\s*的", "新颖的"),
    (r"^(?:译文|翻译|中文)[:：]\s*", ""),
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


SHORT = 90  # 不超过这个长度、且不是完整句子的（小节标题）合并成一次请求


# 译文里允许保留的小写英文词（术语习惯不译）；其余小写英文单词视为「没翻完」
KEEP_EN = {"token", "tokens", "patch", "patches", "rollout", "rollouts", "batch", "pixel", "pixels", "voxel", "voxels",
           "mesh", "logits", "softmax", "prompt", "prompts", "query", "queries", "key", "keys", "value", "values",
           "top", "and", "the", "of", "for", "via", "with", "sim", "real", "max", "min", "log", "exp", "arg", "argmax"}
_LOWER = re.compile(r"(?<![A-Za-z_\d./-])[a-z]{3,}(?![A-Za-z_\d])")


def leftovers(zh: str) -> list[str]:
    """译文里还没翻成中文的普通英文单词（专有名词通常首字母大写或全大写，不算）。"""
    z = re.sub(r"https?://\S+|\S+@\S+|\$[^$]*\$", " ", zh or "")
    if not re.search(r"[一-龥]", z):
        return _LOWER.findall(z) or ["(全英文)"]
    return [w for w in _LOWER.findall(z) if w not in KEEP_EN]


def _one(seg: str) -> str:
    """一段一段翻：每次只有一段，不会出现整篇打包时的错位。译文里残留英文单词时再翻一次。"""
    best, best_bad = "", 10 ** 6
    for attempt in range(3):
        msgs = [{"role": "system", "content": SYSTEM_ONE}, {"role": "user", "content": seg}]
        if best and attempt:
            msgs.append({"role": "assistant", "content": best})
            msgs.append({"role": "user", "content": f"译文里还有没翻译的英文：{'、'.join(leftovers(best)[:8])}。"
                                                    "请重新输出完整译文，把这些也译成中文（模型名、缩写除外）。只输出译文。"})
        try:
            zh = _chat(msgs, max_tokens=min(3000, len(seg) // 2 + 200))
            zh = _post(zh.strip().strip('"“”'))
        except Exception as e:  # noqa: BLE001
            if attempt == 2:
                print("   翻译失败：", str(e)[:100], flush=True)
            continue
        if not zh:
            continue
        bad = len(leftovers(zh))
        if bad < best_bad:
            best, best_bad = zh, bad
        if best_bad == 0:
            break
    return best


_LATIN = re.compile(r"[A-Za-z][A-Za-z0-9\-]*[A-Z0-9][A-Za-z0-9\-]*|\d+")


def _aligned(en: list[str], zh: list[str]) -> bool:
    """标题批量翻译后检查是否错位：英文里的专有名词 / 数字应该出现在对应的译文里。"""
    for e, z in zip(en, zh):
        toks = _LATIN.findall(e)
        if not z or (toks and not any(t in z for t in toks)):
            return False
    return True


def _titles(segs: list[str]) -> list[str]:
    schema = {"type": "array", "items": {"type": "string"}, "minItems": len(segs), "maxItems": len(segs)}
    try:
        out = json.loads(_chat([{"role": "system", "content": SYSTEM_LIST},
                                {"role": "user", "content": json.dumps(segs, ensure_ascii=False)}],
                               schema=schema, max_tokens=60 * len(segs) + 100))
        if isinstance(out, list) and len(out) == len(segs):
            out = [_post(str(x)) for x in out]
            if _aligned(segs, out):
                return [x if not leftovers(x) else _one(e) for e, x in zip(segs, out)]
    except Exception:  # noqa: BLE001
        pass
    return [_one(x) for x in segs]


GIST_SYSTEM = """你是计算机视觉论文的速读助手。读论文的标题和英文摘要，用简体中文提炼要点，帮读者三秒看懂这篇论文。
输出 JSON，字段：
- task：研究的任务或问题，名词短语，不超过 14 个字。例如「单目度量深度估计」「全景图像生成」「多模态大模型空间推理」。
- core：核心做法，一句话，不超过 50 个字。直接写关键思路（用了什么、怎么做），不要写「本文」「我们提出了一种」「为了解决……」这类套话；方法名保留英文，放在句首。
- gain：效果或亮点，一句话，不超过 40 个字；摘要里有具体数字（提升多少、多快、多大数据集）就写数字；摘要没写效果就输出空字符串。
- kind：论文类型，只能是「新方法」「数据集」「基准评测」「分析研究」「综述」之一。
要求：只依据摘要内容，不编造；模型名、数据集名、缩写保留英文；全部用中文表达，不要夹带英文单词。"""

GIST_SCHEMA = {
    "type": "object",
    "properties": {
        "task": {"type": "string", "maxLength": 30},
        "core": {"type": "string", "maxLength": 110},
        "gain": {"type": "string", "maxLength": 90},
        "kind": {"type": "string", "enum": ["新方法", "数据集", "基准评测", "分析研究", "综述"]},
    },
    "required": ["task", "core", "gain", "kind"],
}
_FILLER = re.compile(r"^(?:本文|本研究|该论文|这篇论文|我们|作者)?(?:中)?[，,]?\s*(?:提出了?|介绍了?|设计了?|开发了?|构建了?)(?:一种|一个|一套)?(?:名为|叫做)?")


def gist_one(title: str, abstract: str) -> dict:
    """标题 + 摘要 → {task, core, gain, kind}。"""
    if not abstract:
        return {}
    user = f"标题：{title}\n\n摘要：{abstract}"
    last: dict = {}
    for _ in range(2):
        try:
            g = json.loads(_chat([{"role": "system", "content": GIST_SYSTEM}, {"role": "user", "content": user}],
                                 schema=GIST_SCHEMA, max_tokens=400))
        except Exception:  # noqa: BLE001
            continue
        g = {k: _post(str(g.get(k, "")).strip().strip("。")) for k in ("task", "core", "gain", "kind")}
        g["core"] = _FILLER.sub("", g["core"]).lstrip("，, ")
        if g["core"]:
            last = g
            if len(leftovers(g["core"] + g["task"])) <= 1:
                return g
    return last


def gists(items: list[tuple[str, str]]) -> list[dict]:
    with cf.ThreadPoolExecutor(CFG.get("parallel", 2)) as ex:
        return list(ex.map(lambda x: gist_one(*x), items))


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
    """每篇论文一组英文片段 → 对应的中文片段（下标一一对应）。"""
    if CFG["backend"] == "marian":
        return [_marian(segs) for segs in papers]
    out = [[""] * len(segs) for segs in papers]
    jobs = []  # (函数, 参数, 写回位置)
    for i, segs in enumerate(papers):
        short = [j for j, x in enumerate(segs) if len(x) <= SHORT and not x.rstrip().endswith((".", "。"))]
        if len(short) >= 2:
            jobs.append((_titles, [segs[j] for j in short], [(i, j) for j in short]))
            rest = [j for j in range(len(segs)) if j not in short]
        else:
            rest = range(len(segs))
        for j in rest:
            jobs.append((_one, segs[j], [(i, j)]))
    jobs.sort(key=lambda jb: -len(str(jb[1])))  # 长的先翻，几个并行槽位更均衡
    with cf.ThreadPoolExecutor(CFG.get("parallel", 2)) as ex:
        futs = {ex.submit(fn, arg): pos for fn, arg, pos in jobs}
        for f in cf.as_completed(futs):
            res = f.result()
            pos = futs[f]
            if isinstance(res, str):
                res = [res]
            for (i, j), zh in zip(pos, res):
                out[i][j] = zh
    return out
