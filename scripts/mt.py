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


# 小模型常留着不翻的术语：确定性替换成中文（只换夹在中文里的小写单词，不动专名/大写缩写）
GLOSS = {
    "embodied": "具身", "occupancy": "占用", "articulated": "铰接", "ego": "自车", "egocentric": "第一人称",
    "exocentric": "第三人称", "jailbreak": "越狱", "jailbreaks": "越狱", "jailbreaking": "越狱",
    "hallucination": "幻觉", "hallucinations": "幻觉", "hallucinated": "幻觉的", "affordance": "可供性",
    "affordances": "可供性", "agent": "智能体", "agents": "智能体", "agentic": "智能体式", "curated": "精选的",
    "episodic": "情景", "humanoid": "人形", "humanoids": "人形机器人", "grounded": "有依据的", "grounding": "定位",
    "interleaved": "交错的", "intelligence": "智能", "memory": "记忆", "attribution": "归因", "omni": "全模态",
    "planning": "规划", "epoch": "轮", "epochs": "轮", "task": "任务", "tasks": "任务", "largely": "很大程度上",
    "equity": "公平性", "manipulation": "操作", "locomotion": "运动控制", "trajectory": "轨迹", "trajectories": "轨迹",
    "backbone": "骨干网络", "benchmark": "基准", "benchmarks": "基准", "pipeline": "流程", "fine": "精细",
    "denoising": "去噪", "inpainting": "修复", "rendering": "渲染", "splatting": "泼溅", "reasoning": "推理",
}
_GL = re.compile(r"(?<![A-Za-z_\d./-])(" + "|".join(sorted(GLOSS, key=len, reverse=True)) + r")(?![A-Za-z_\d])")


def gloss(zh: str) -> str:
    if not zh or not re.search(r"[一-龥]", zh):
        return zh
    return re.sub(r"([一-龥])\s+(?=[一-龥])", r"\1", _GL.sub(lambda m: GLOSS[m.group(1)], zh))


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
    return gloss(zh).strip()


# ------------------------------------------------------------------ llama-server 后端
URL = os.environ.get("LLAMA_URL", "http://127.0.0.1:8080")


import threading  # noqa: E402

STATS: dict[str, list] = {}
_LOCK = threading.Lock()


def _chat(messages, schema=None, max_tokens=3000, timeout=600):
    body = {"messages": messages, "temperature": 0.1, "max_tokens": max_tokens, "cache_prompt": True}
    if schema:
        body["response_format"] = {"type": "json_schema", "json_schema": {"schema": schema}}
    req = urllib.request.Request(URL + "/v1/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        res = json.loads(r.read())
    tm = res.get("timings") or {}
    kind = "gist" if schema is GIST_SCHEMA else "story" if schema is STORY_SCHEMA else "claim" if messages[0]["content"] is CLAIM_SYSTEM else "insight" if schema is INSIGHT_SCHEMA else "titles" if schema else "one" if len(messages) == 2 else "retry"
    with _LOCK:
        st = STATS.setdefault(kind, [0, 0, 0, 0.0])
        st[0] += 1
        st[1] += int(tm.get("prompt_n", 0))
        st[2] += int(tm.get("predicted_n", 0))
        st[3] += time.time() - t0
    return res["choices"][0]["message"]["content"]


def stats_line() -> str:
    """各类请求的次数 / 输入 token / 输出 token / 累计秒数（并发时会重叠）。"""
    with _LOCK:
        out = "  ".join(f"{k}:{v[0]}次 入{v[1]} 出{v[2]} {v[3]:.0f}s" for k, v in STATS.items())
        STATS.clear()
    return out


SHORT = 90  # 不超过这个长度、且不是完整句子的（小节标题）合并成一次请求


# 译文里允许保留的小写英文词（术语习惯不译）；其余小写英文单词视为「没翻完」
KEEP_EN = {"token", "tokens", "patch", "patches", "rollout", "rollouts", "batch", "pixel", "pixels", "voxel", "voxels",
           "mesh", "logits", "softmax", "prompt", "prompts", "query", "queries", "key", "keys", "value", "values",
           "top", "and", "the", "of", "for", "via", "with", "sim", "real", "max", "min", "log", "exp", "arg", "argmax"}
_LOWER = re.compile(r"(?<![A-Za-z_\d./-])[a-z]{3,}(?![A-Za-z_\d])")


_MATH = re.compile(r"\\[A-Za-z]+|\b(?:alpha|beta|gamma|delta|epsilon|theta|lambda|sigma|tau|phi|psi|omega|ell|hat|dots|ldots|"
                   r"times|mathbb|mathbf|mathcal|textbf|displaystyle|iii|url|github|arxiv)\b")


def leftovers(zh: str) -> list[str]:
    """译文里还没翻成中文的普通英文单词（专有名词通常首字母大写或全大写，不算；公式符号也不算）。"""
    z = _MATH.sub(" ", re.sub(r"https?://\S+|\S+@\S+|\$[^$]*\$", " ", zh or ""))
    words = [w for w in _LOWER.findall(z) if w not in KEEP_EN]
    if not re.search(r"[一-龥]", z):  # 整段都是英文：短的多半是专名（如模型名做标题），长的才算没翻
        return words or (["(全英文)"] if len(z) > 60 else [])
    return words


def _one(seg: str) -> str:
    """一段一段翻：每次只有一段，不会出现整篇打包时的错位。译文里残留英文单词时再翻一次。"""
    best, best_bad = "", 10 ** 6
    for attempt in range(2):
        msgs = [{"role": "system", "content": SYSTEM_ONE}, {"role": "user", "content": seg}]
        if best and attempt:
            msgs.append({"role": "assistant", "content": best})
            msgs.append({"role": "user", "content": f"译文里还有没翻译的英文：{'、'.join(leftovers(best)[:8])}。"
                                                    "请重新输出完整译文，把这些也译成中文（模型名、缩写除外）。只输出译文。"})
        try:
            zh = _chat(msgs, max_tokens=min(3000, len(seg) // 2 + 200))
            zh = _post(zh.strip().strip('"“”'))
        except Exception as e:  # noqa: BLE001
            if attempt == 1:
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
- task：这篇论文研究的具体任务，名词短语，4~14 个字，必须来自这篇摘要本身（例如双目匹配就写双目匹配，视频编辑就写视频编辑），不要套用别的任务名。
- core：核心做法，写成一句完整的话，20~50 个字，讲清「用什么、怎么做」，句式如「方法名 用 A 做 B，再通过 C 实现 D」（A、B、C、D 换成这篇论文里的真实内容）。只写一个模块名或几个名词堆在一起是不合格的。不要写「本文」「我们提出了一种」「为了解决……」这类套话；方法名保留英文，放在句首。
- gain：效果或亮点，一句话，不超过 40 个字。必须具体：摘要里有数字（提升多少、快多少倍、数据集多大）就写上数字；摘要只说了「效果更好」之类的空话就输出空字符串，不要编。
- kind：论文类型。主要贡献是新模型或新算法 → 新方法；主要贡献是新数据集 → 数据集；主要贡献是评测基准、评测平台 → 基准评测；主要是实验分析、现象研究 → 分析研究；综述 → 综述。
要求：只依据摘要内容，不编造；模型名、数据集名、缩写保留英文；其余全部用中文表达，不要夹带英文单词。"""

GIST_SCHEMA = {  # 不加 maxLength：长度约束会让 llama.cpp 的语法采样变得很慢，拖慢同时在跑的所有请求
    "type": "object",
    "properties": {
        "task": {"type": "string"}, "core": {"type": "string"}, "gain": {"type": "string"},
        "kind": {"type": "string", "enum": ["新方法", "数据集", "基准评测", "分析研究", "综述"]},
    },
    "required": ["task", "core", "gain", "kind"],
}
_CUT = {"task": 20, "core": 80, "gain": 60}


def _cut(t: str, n: int) -> str:
    if len(t) <= n:
        return t
    full, t = t, t[:n]
    k = max(t.rfind(c) for c in "，；、,;")
    if k > n // 2:
        return t[:k]
    if re.match(r"[A-Za-z0-9]", full[n]) and re.search(r"[A-Za-z0-9]$", t):  # 别把英文单词切成两半
        m = re.search(r"[^A-Za-z0-9-]+[A-Za-z0-9-]*$", t)
        if m and m.start() >= 3:
            return t[:m.start()].rstrip(" -")
    return t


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
        for k, n in _CUT.items():
            g[k] = _cut(g[k], n)
        if re.search(r"bench|arena", title, re.I) and g["kind"] in ("新方法", "分析研究"):
            g["kind"] = "基准评测"
        elif g["kind"] == "分析研究" and re.search(r"\b(?:introduce|present|release|construct|build|curate)\w*\b[^.]{0,80}\bdataset", abstract, re.I):
            g["kind"] = "数据集"
        if re.search(r"提升|提高|更好|优异|出色|领先|显著", g["gain"]) and not re.search(r"\d", g["gain"]) and len(g["gain"]) < 16:
            g["gain"] = ""  # 「性能提升」这类空话不要
        if g["core"]:
            last = g
            if len(leftovers(g["core"] + g["task"])) <= 1:
                return g
    return last


STORY_SYSTEM = """你是计算机视觉方向的研究员，给一位每天刷论文的读者写「论文故事线」笔记。读者习惯按这个顺序抓住一篇论文：
做了什么 → 作者主张什么 → 前人怎么做 → 前人卡在哪、这篇解决了什么 → 具体方法 → 实验怎么证明主张。
规则：
- 只依据给出的标题、摘要和正文摘录。原文没提到的，输出空字符串或空列表，绝不编造方法名、数字和结论。
- 用简体中文写。方法名、模型名、数据集名、指标名保留英文原样，其余不要夹英文单词。
- 每句话都要有具体内容。不要写「本文」「我们」「该方法」开头的套话，不要写「具有重要意义」「取得了优异的性能」这类空话。
字段：
- task：研究的具体任务，4~14 字的名词短语，来自这篇论文本身。
- kind：主要贡献是新模型或新算法 → 新方法；新数据集 → 数据集；评测基准 → 基准评测；实验分析、现象研究 → 分析研究；综述 → 综述。
- what：这篇工作做了一件什么事，1~2 句话，30~70 字。句子的主语就是论文里的方法名或数据集名，接着说它用什么关键办法、把什么变成了什么。
- claim：作者的核心主张，一句话，以「作者认为」开头，20~60 字。它是作者对这个问题本身的判断：什么才是真正的瓶颈、什么其实不需要、什么被前人忽视了、什么能力可以从哪里得到。不能出现方法名，不能写「解决了」「提出了」「有效」「优于」——那是结果，不是主张。
- prior：前人通常怎么做这件事，1~2 句，30~80 字，原文点名的代表方法要写出来。原文没讲就输出空字符串。
- gap：前人的做法卡在哪里、这篇因此解决了什么问题，1~2 句，30~80 字。
- how：方法拆成 2~4 步，按数据流顺序。h 是步骤名（不超过 12 字，可带英文模块名），d 是 20~60 字的具体做法。
- proof：实验怎样证明主张，1~3 条，每条讲不同的实验。h 写这条实验用的数据集名或基准名（照抄原文的名字，不超过 16 字），原文没写就输出空字符串；d 写结果和关键数字，以及这说明了什么（不超过 60 字）。原文没有数字就写定性结论，什么都没有就输出空列表。
- hook：一句话记住这篇，不超过 24 字，像标签一样好记，抓住最反直觉或最关键的一点。"""

_HD = {"type": "array", "items": {"type": "object", "properties": {"h": {"type": "string"}, "d": {"type": "string"}},
                                  "required": ["h", "d"]}}
STORY_SCHEMA = {
    "type": "object",
    "properties": {
        "task": {"type": "string"},
        "kind": {"type": "string", "enum": ["新方法", "数据集", "基准评测", "分析研究", "综述"]},
        "what": {"type": "string"}, "claim": {"type": "string"}, "prior": {"type": "string"}, "gap": {"type": "string"},
        "how": _HD, "proof": _HD, "hook": {"type": "string"},
    },
    "required": ["task", "kind", "what", "claim", "prior", "gap", "how", "proof", "hook"],
}
_SCUT = {"task": 20, "what": 110, "claim": 90, "prior": 120, "gap": 120}
_VAGUE = re.compile(r"^(?:无|暂无|未提及|原文未提及|未知|不详|N/?A|none)[。.]?$", re.I)


def _s(x, n=None) -> str:
    t = _post(str(x or "").strip()).strip("。 ")
    t = "" if _VAGUE.match(t) else t
    return _cut(t, n) if n else t


def _story_fix(g: dict, title: str, abstract: str) -> dict:
    out = {k: _s(g.get(k), n) for k, n in _SCUT.items()}
    out["kind"] = str(g.get("kind") or "新方法")
    out["what"] = _FILLER.sub("", out["what"]).lstrip("，, ")
    hook = _s(g.get("hook"))
    if len(hook) > 30:
        head = re.split(r"[，,；;]", hook)[0]
        hook = head if 6 <= len(head) <= 30 and not re.match(r"(?:通过|利用|基于|借助|在|使用)", head) else ""
    out["hook"] = hook
    out["what"] = re.sub(r"^(?:方法|框架|模型)[，,]\s*", "", out["what"])
    out["what"] = re.sub(r"方法名\s*[：:+＋]?\s*|数据集名\s*[：:+＋]?\s*", "", out["what"]).replace("输入输入", "输入")
    m = re.match(r"\s*([A-Za-z][\w.+-]*(?:[ -][A-Z0-9][\w.+-]*)?)\s*:", title)
    name = m.group(1) if m and len(m.group(1)) <= 24 else ""
    if name and name.lower() not in out["what"].lower():
        rest = re.sub(r"^.{0,10}?(?:方法|框架|模型|系统)[，,：:]\s*|^(?:新的|一种|一个|一套|新)?(?:方法|框架|模型|系统)?[，,：:]?\s*", "", out["what"])
        out["what"] = f"{name} {rest}" if rest else out["what"]
    for k in ("how", "proof"):
        items = []
        for x in (g.get(k) or [])[:4 if k == "how" else 3]:
            if not isinstance(x, dict):
                continue
            h, d = _s(x.get("h"), 26), _s(x.get("d"), 90)
            if re.fullmatch(r"(?:实验|数据集|设置|实验设置|结果|步骤|定量结果|定性结果|方法)\s*\d*", h):
                h = ""
            if d and not _VAGUE.match(d) and all(d != y["d"] and d[:14] != y["d"][:14] for y in items):
                items.append({"h": h, "d": d})
        out[k] = items
    if out["claim"] and not out["claim"].startswith("作者"):
        out["claim"] = "作者认为" + out["claim"].lstrip("，,：:")
    if re.search(r"bench|arena", title, re.I) and out["kind"] in ("新方法", "分析研究"):
        out["kind"] = "基准评测"
    elif out["kind"] == "分析研究" and re.search(r"\b(?:introduce|present|release|construct|build|curate)\w*\b[^.]{0,80}\bdataset", abstract, re.I):
        out["kind"] = "数据集"
    return out


_CLAIM_BAD = re.compile(r"解决了?|能(?:够)?(?:有效)?解决|提出了?|实现了?|揭示了?|有效(?:地)?(?:提升|提高|改善|解决)|优于|显著(?:提升|提高)|表现(?:出色|优异)|通过.{0,20}(?:实现|提升)")
CLAIM_SYSTEM = """你是计算机视觉研究员。读下面的论文信息，用一句话写出作者的核心主张。
要求：以「作者认为」开头，20~60 字，简体中文；写作者对这个研究问题本身的判断或洞见——例如真正的瓶颈在哪里、哪种常见做法其实不必要、前人忽视了什么因素、某种能力可以从哪里获得。
禁止：出现方法名；写「解决了」「提出了」「实现了」「有效」「优于」「显著提升」这类描述结果的词；复述摘要的第一句。
只输出这一句话。"""


def claim_bad(claim: str, title: str, what: str = "") -> bool:
    """主张是不是在复述「方法解决了问题」：带方法名，或带「解决了 / 优于」之类的结果词。"""
    if not claim:
        return True
    names = set()
    m = re.match(r"\s*([A-Za-z][\w.+-]*(?:[ -][A-Z0-9][\w.+-]*)?)\s*:", title)
    if m:
        names.add(m.group(1))
    m = re.match(r"\s*([A-Za-z][\w.+-]{2,})", what)
    if m and re.search(r"[A-Z].*[A-Z]|\d", m.group(1)):
        names.add(m.group(1))
    body = claim.removeprefix("作者认为")
    return bool(_CLAIM_BAD.search(body)) or any(n.lower() in body.lower() for n in names) or len(body) < 10


def claim_one(title: str, abstract: str, g: dict) -> str:
    """单独再问一次主张（第一次写成了「方法解决了问题」时用）。"""
    user = (f"标题：{title}\n\n摘要：{abstract}\n\n前人做法：{g.get('prior', '')}\n前人卡在：{g.get('gap', '')}")
    best = ""
    for _ in range(2):
        try:
            c = _s(_chat([{"role": "system", "content": CLAIM_SYSTEM}, {"role": "user", "content": user}],
                         max_tokens=120).splitlines()[0].strip("「」\"' "), 90)
        except Exception:  # noqa: BLE001
            continue
        if c and not c.startswith("作者"):
            c = "作者认为" + c.lstrip("，,：:")
        if c and not claim_bad(c, title, g.get("what", "")):
            return c
        best = best or c
    return ""


def story_one(title: str, abstract: str, extra: str = "") -> dict:
    """标题 + 摘要（+ 引言/实验摘录）→ 故事线 {task, kind, what, claim, prior, gap, how, proof, hook}。"""
    if not abstract:
        return {}
    user = f"标题：{title}\n\n摘要：{abstract}" + (f"\n\n正文摘录：\n{extra}" if extra else "")
    best, best_bad = {}, 1e9
    for _ in range(2):
        try:
            g = json.loads(_chat([{"role": "system", "content": STORY_SYSTEM}, {"role": "user", "content": user}],
                                 schema=STORY_SCHEMA, max_tokens=1000))
        except Exception:  # noqa: BLE001
            continue
        g = _story_fix(g, title, abstract)
        if not g["what"]:
            continue
        txt = " ".join([g[k] for k in ("task", "what", "claim", "prior", "gap", "hook")] + [x["d"] for x in g["how"] + g["proof"]])
        bad = len(leftovers(txt)) + (0 if g["how"] else 3) + (2 if claim_bad(g["claim"], title, g["what"]) else 0)
        if bad < best_bad:
            best, best_bad = g, bad
        if bad <= 1:
            break
    if best and claim_bad(best["claim"], title, best["what"]):
        best["claim"] = claim_one(title, abstract, best)  # 再写不好就留空：页面不显示这一步，也不给读者看复述
    return best


INSIGHT_SYSTEM = """你是计算机视觉方向的资深研究员，帮读者抓住一篇论文最关键的洞察（insight）。
洞察 = 作者看到了而别人没看到的东西。正因为有这个洞察，方法才会这样设计。
洞察不是方法描述（「用 X 模块做 Y」），也不是实验结果（「提升了 Z%」），也不是泛泛的立场（「X 很重要」）。
先判断类型，再按这个类型的写法写洞察。判断类型时按下面的顺序逐条检查，第一条符合的就是答案：
1. 去繁就简：作者发现某个大家默认要用的组件、步骤、监督信号、训练阶段或假设其实不需要、多余或可以拿掉。
   写法例：「X 并不需要单独的 Y，Z 本身就够了」「去掉 Y 之后 X 反而更稳」
2. 跨界借用：洞察的核心是别的领域、别的任务或别的预训练模型里已经有的能力或知识，可以直接拿来解决这个问题。
   写法例：「视频生成模型里早已学到了 X，只要换个读法就能拿来做 Y」「X 领域的 Y 做法正好适合解决 Z」
3. 发现现象：作者自己做了观察、预实验或分析，发现了一个之前没人注意到的规律或反常现象（原句常有 we observe / we find / surprisingly / analysis shows）。
   写法例：「X 在 Y 情况下会出现 Z，这个现象之前没人注意到」「X 越大，Y 反而越差」
4. 换个视角：作者把原问题重新表述成另一种已经会解的问题，或者换了一种看待数据或任务的方式。
   写法例：「把 X 看成 Y 问题，就能直接用 Z」「X 其实可以当作 Y 来处理」
5. 找准瓶颈：以上都不符合，且作者明确诊断出前人失败的根本原因。只说「前人方法有不足」不算，要说出具体是哪个原因。
   写法例：「X 做不好是因为 Y，而不是 Z」
大多数论文都会提到前人的不足，但这不代表类型就是找准瓶颈，一定要先检查 1~4。
规则：
- 只依据给出的标题、摘要、作者原句和故事线。原文没有体现的不要编。
- 用简体中文写。方法名、模型名、数据集名保留英文，其余不夹英文单词。
- 不要每句都写成「真正限制……的不是……而是……」「……的本质是……而非……」，按所选类型的写法写，句式要自然多样。
字段：
- type：按上面的顺序判断出的类型。
- insight：一句话，25~70 字，写成有信息量的判断。不要出现本文方法名。
- basis：作者凭什么得出这个洞察（观察到的现象、预实验、分析或理论依据），20~70 字；原文没写依据就输出空字符串。
- src：作者原句里最直接说出这个洞察的那一句的编号；没有合适的输出 0。
- reuse：这个洞察还能用到哪些别的任务或场景，20~50 字，要具体到任务名。"""
INSIGHT_TYPES = ["发现现象", "找准瓶颈", "去繁就简", "跨界借用", "换个视角"]
INSIGHT_SCHEMA = {
    "type": "object",
    "properties": {"type": {"type": "string", "enum": INSIGHT_TYPES}, "insight": {"type": "string"},
                   "basis": {"type": "string"}, "src": {"type": "integer"}, "reuse": {"type": "string"}},
    "required": ["type", "insight", "basis", "src", "reuse"],
}
# 原文里的类型信号：小模型容易一律选「找准瓶颈」，把这些线索告诉它
_TYPE_CUES = [
    ("去繁就简", re.compile(r"\b(?:is|are) (?:not|neither|un)(?: strictly)? ?(?:necessary|needed|required|essential)\b|\bunnecessary\b|\bredundant\b|"
                         r"\bsuperfluous\b|\bwithout the need for\b|\b(?:simply|just) (?:removing|dropping|discarding)\b", re.I)),
    ("跨界借用", re.compile(r"\b(?:borrow(?:ed|ing|s)?|inspired by|draw(?:ing|s)? (?:inspiration|on)|repurpos(?:e|es|ed|ing)|"
                         r"(?:leverag|exploit|harness|unlock|tap)(?:e|es|ed|ing)? (?:the )?(?:rich |strong |powerful |implicit |inherent |learned )*(?:priors?|knowledge)|"
                         r"(?:priors?|knowledge) (?:embedded|encoded|learned) in|from the (?:field|domain|literature) of)\b", re.I)),
    ("发现现象", re.compile(r"\bwe (?:empirically |first |further )?(?:observe|find|found|notice|discover|reveal|uncover)\b|\bsurprising(?:ly)?\b|"
                         r"\bcounter-?intuitive(?:ly)?\b|\binteresting(?:ly)?\b|\b(?:our )?(?:analysis|experiments?|study) (?:shows?|reveals?|suggests?)\b|"
                         r"\bwe (?:conduct|perform) (?:a |an )?(?:systematic |comprehensive |empirical |pilot )?(?:study|analysis|investigation)", re.I)),
    ("换个视角", re.compile(r"\b(?:reformulat|recast|reinterpret|rethink)(?:e|es|ed|ing|s)?\b|\b(?:cast|frame|formulate|view|treat|regard|model)(?:s|ed|ing)? (?:\w+ ){0,5}as an?\b|"
                         r"\bfrom (?:a|the) (?:new |novel |different |\w+ )?perspective\b|\b(?:a|the) lens of\b", re.I)),
]


def type_cues(texts: list[str]) -> list[str]:
    """原句和摘要里出现的类型信号 → 类型名（按判断顺序）。"""
    t = " ".join(texts)
    return [k for k, rx in _TYPE_CUES if rx.search(t)]


_INS_BAD = re.compile(r"提升了?\s*\d|\d+(?:\.\d+)?\s*%|优于|超过了?(?:现有|SOTA|基线)|达到(?:了)?(?:最优|SOTA)|提出了?|本文|该方法|我们")


def _bigrams(t: str) -> set:
    t = re.sub(r"\s+", "", t)
    return {t[i:i + 2] for i in range(len(t) - 1)}


def insight_bad(ins: str, title: str, what: str = "", claim: str = "") -> int:
    """洞察写得不合格的程度：0 = 好。带方法名 / 结果数字 / 套话，或者只是把「主张」换个说法。"""
    if len(ins) < 14:
        return 9
    bad = 0
    if claim_bad("作者认为" + ins, title, what) and not _INS_BAD.search(ins):
        bad += 1 if re.search(r"解决|实现", ins) else 2   # 带方法名
    if _INS_BAD.search(ins):
        bad += 3
    a, b = _bigrams(ins), _bigrams(claim.removeprefix("作者认为"))
    if a and b and len(a & b) / len(a) > 0.6:
        bad += 1                                        # 和「作者主张」几乎一样
    return bad


def insight_one(title: str, abstract: str, cands: list[dict], story: dict) -> dict:
    """标题 + 摘要 + 作者原句候选 + 故事线 → {text, type, basis, quote{en, zh, sec}, reuse}。"""
    if not abstract:
        return {}
    story = story or {}
    lines = "\n".join(f"[{i}]（{c.get('sec') or '正文'}）{c['s']}" for i, c in enumerate(cands, 1)) or "（无）"
    cues = type_cues([abstract] + [c["s"] for c in cands])
    hint = ("\n\n原文里出现了这些类型的信号（仅供参考，仍按顺序判断）：" + "、".join(cues)) if cues else ""
    user = (f"标题：{title}\n\n摘要：{abstract}\n\n作者原句：\n{lines}\n\n故事线：\n做了什么：{story.get('what', '')}\n"
            f"作者主张：{story.get('claim', '')}{hint}")
    best, best_bad = None, 99
    for _ in range(2):
        try:
            g = json.loads(_chat([{"role": "system", "content": INSIGHT_SYSTEM}, {"role": "user", "content": user}],
                                 schema=INSIGHT_SCHEMA, max_tokens=500))
        except Exception:  # noqa: BLE001
            continue
        ins = _s(g.get("insight"), 100)
        bad = insight_bad(ins, title, story.get("what", ""), story.get("claim", "")) + len(leftovers(ins))
        if g.get("type") != "找准瓶颈" and re.search(r"真正.{0,15}(?:不是|而非)|本质(?:上)?是.{0,30}(?:而非|而不是)", ins):
            bad += 1   # 套「真正……不是……而是」句式：再写一次
        if bad < best_bad:
            best, best_bad = g, bad
        if bad == 0:
            break
    if not best or best_bad >= 3:  # 写成了结果或套话：宁可不显示
        return {"text": ""}
    out = {"text": _s(best.get("insight"), 100), "type": best.get("type") if best.get("type") in INSIGHT_TYPES else "",
           "basis": _s(best.get("basis"), 100), "reuse": _s(best.get("reuse"), 80)}
    k = best.get("src") or 0
    if isinstance(k, int) and 1 <= k <= len(cands):
        en = cands[k - 1]["s"]
        try:
            zh = _one(en)
        except Exception:  # noqa: BLE001
            zh = ""
        out["quote"] = {"en": en, "zh": zh, "sec": cands[k - 1].get("sec", "")}
    return out


def insights(items: list[tuple[str, str, list, dict]]) -> list[dict]:
    with cf.ThreadPoolExecutor(CFG.get("parallel", 2)) as ex:
        return list(ex.map(lambda x: insight_one(*x), items))


def story_gist(st: dict) -> dict:
    """旧版「提炼」字段由故事线派生（卡片和旧页面继续可用）。"""
    gain = next((x["d"] for x in st.get("proof", []) if re.search(r"\d", x["d"])), "")
    return {"task": st.get("task", ""), "core": st.get("what", ""), "gain": _cut(gain, 60), "kind": st.get("kind", "新方法")}


def stories(items: list[tuple[str, str, str]]) -> list[dict]:
    with cf.ThreadPoolExecutor(CFG.get("parallel", 2)) as ex:
        return list(ex.map(lambda x: story_one(*x), items))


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
