"""免费的英译中：在 GitHub Actions 里用开源翻译模型（默认 Helsinki-NLP/opus-mt-en-zh）在 CPU 上跑。
不需要任何账号或 API Key。依赖：torch（CPU 版）、transformers、sentencepiece、opencc。
"""
from __future__ import annotations

import re
import time

import config

CFG = config.TRANSLATE
_model = None
_tok = None
_cc = None

# 机器翻译常见的专业术语误译（模型名、架构名不该翻）
FIXUPS = [
    (r"扩散变压器", "Diffusion Transformer"),
    (r"视觉变压器", "Vision Transformer"),
    (r"变压器|变形金刚", "Transformer"),
    (r"地面真相|地面真理|地面实况", "真值"),
    (r"代币", "token"),
    (r"艺术状态|最先进的状态", "最先进"),
    (r"零射|零镜头|零枪", "零样本"),
    (r"少射|几枪|少镜头", "少样本"),
    (r"深度地图", "深度图"),
    (r"世界模式", "世界模型"),
]


def _load():
    global _model, _tok, _cc
    if _model is not None:
        return
    import torch
    from transformers import MarianMTModel, MarianTokenizer

    torch.set_num_threads(max(1, torch.get_num_threads()))
    t0 = time.time()
    _tok = MarianTokenizer.from_pretrained(CFG["model"])
    _model = MarianMTModel.from_pretrained(CFG["model"]).eval()
    try:
        import opencc
        _cc = opencc.OpenCC("t2s")
    except Exception:  # noqa: BLE001 - 没装 opencc 就不做繁简转换
        _cc = None
    print(f"   翻译模型 {CFG['model']} 加载 {time.time() - t0:.0f}s", flush=True)


def _post(zh: str) -> str:
    if _cc:
        zh = _cc.convert(zh)
    for rx, rep in FIXUPS:
        zh = re.sub(rx, rep, zh)
    zh = re.sub(r"\s*([，。；：！？、])\s*", r"\1", zh)
    zh = re.sub(r"([一-龥])\s+([一-龥])", r"\1\2", zh)
    return zh.strip()


def _split_long(s: str, limit: int = 400) -> list[str]:
    if len(s) <= limit:
        return [s]
    parts = re.split(r"(?<=[;:])\s+|,\s+(?=(?:which|while|where|and|but|whereas)\b)", s)
    out, cur = [], ""
    for p in parts:
        if cur and len(cur) + len(p) > limit:
            out.append(cur)
            cur = p
        else:
            cur = f"{cur} {p}".strip()
    if cur:
        out.append(cur)
    return out


def translate(texts: list[str]) -> list[str]:
    """把若干段英文（每段可以是多句）翻成中文，一一对应返回。"""
    from extract import sentences

    _load()
    import torch

    # 拆成句子统一批量翻译，再按段落拼回
    plan, flat = [], []
    for t in texts:
        idx = []
        for s in sentences(t or ""):
            for piece in _split_long(s):
                idx.append(len(flat))
                flat.append(piece)
        plan.append(idx)
    out = [""] * len(flat)
    order = sorted(range(len(flat)), key=lambda i: len(flat[i]))  # 长度相近的放一批，少做 padding
    bs = CFG["batch"]
    prefix = CFG.get("prefix", "")
    for k in range(0, len(order), bs):
        ids = order[k:k + bs]
        batch = [prefix + flat[i] for i in ids]
        enc = _tok(batch, return_tensors="pt", padding=True, truncation=True, max_length=400)
        with torch.inference_mode():
            gen = _model.generate(**enc, num_beams=CFG["beams"], max_new_tokens=400)
        for i, g in zip(ids, _tok.batch_decode(gen, skip_special_tokens=True)):
            out[i] = _post(g)
    return ["".join(out[i] for i in idx) for idx in plan]
