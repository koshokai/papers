#!/usr/bin/env python3
"""给论文生成中文解读：分类、一句话、摘要翻译、创新点、方法介绍、网络结构图。

流程（每次运行）：
  1. 取回上次提交的 Message Batch 结果（如果有）
  2. 按优先级挑出还没有解读的论文（新 arXiv、深度估计/全景、Oral 等优先）
  3. 取正文：优先 arXiv HTML 版（正文 + 图片地址），否则 PDF（PyMuPDF 抽文字、截网络图）
  4. 交给 Claude 生成结构化 JSON（默认用 Message Batches，价格减半）
  5. 每篇解读存成 data/digest/<id>.json，并把「分类 / 一句话 / 创新点」写回 data/papers.json

需要环境变量 ANTHROPIC_API_KEY。没有的话只做第 5 步（把已有解读写回 papers.json）。

用法：
  python scripts/digest.py                 # 正常运行
  python scripts/digest.py --dry-run 5     # 不调用模型，只测试取正文和截图（打印结果）
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime as dt
import hashlib
import html
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from html.parser import HTMLParser

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config  # noqa: E402
from fetch_papers import ARXIV_API, NS, clean, get, load_doc, log, norm_title, save_doc  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data", "papers.json")
DIGEST_DIR = os.path.join(ROOT, "data", "digest")
FIG_DIR = os.path.join(ROOT, "figs")
PENDING = os.path.join(ROOT, "cache", "digest_pending.json")
FAILS = os.path.join(ROOT, "cache", "digest_failures.json")
CFG = config.DIGEST


def safe_name(pid: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", pid)[:120]


def custom_id(pid: str) -> str:
    return hashlib.sha1(pid.encode()).hexdigest()[:24]


def load_json(path, default):
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return default


def save_json(path, obj, indent=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=indent, separators=None if indent else (",", ":"))
    os.replace(tmp, path)


# ------------------------------------------------------------------ 网络结构图的挑选
FIG_KEYS = [
    (r"\boverview\b|\boverall\b", 4), (r"\barchitecture\b", 4), (r"\bpipeline\b", 4), (r"\bframework\b", 4),
    (r"\bour (method|model|approach|network)\b|\bproposed\b", 2), (r"\bnetwork\b", 2), (r"\billustration\b", 1),
    (r"\bmodule\b|\bblock\b|\bdesign\b", 1),
    (r"\bcomparison\b|\bqualitative\b|\bvisuali[sz]ation\b|\bresults?\b|\bexamples?\b|\bfailure\b", -3),
]


def fig_score(caption: str, num: int) -> float:
    s = sum(w for rx, w in FIG_KEYS if re.search(rx, caption, re.I))
    return s + {1: 0.5, 2: 1.0, 3: 0.6}.get(num, 0)  # 方法图多半是 Figure 2，其次 1、3


def pick_figure(figs: list[dict]):
    """figs: [{num, caption, ...}] → 最像网络结构/流程图的一张；都不像就返回 None。"""
    best, best_s = None, 1.9
    for f in figs[:10]:
        s = fig_score(f["caption"], f["num"])
        if s > best_s:
            best, best_s = f, s
    return best


# ------------------------------------------------------------------ arXiv HTML
class ArxivHTML(HTMLParser):
    """把 arXiv（LaTeXML）HTML 转成带小标题的纯文本，并收集图片和图注。"""
    SKIP = {"script", "style", "nav", "header", "footer", "button"}
    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source",
            "track", "wbr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.figs: list[dict] = []
        self.skip = 0          # 在跳过的标签里
        self.math = 0          # 在公式里（用 alttext 代替）
        self.fig_depth = 0     # 在 ltx_figure 里
        self.cap = None        # 正在收集的图注
        self.cur_fig = None
        self.in_bib = 0
        self.stack: list[str] = []
        self.base = ""

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = a.get("class", "") or ""
        if tag == "base" and a.get("href"):
            self.base = a["href"]
        if tag in self.VOID:
            if tag == "img" and self.cur_fig is not None and a.get("src"):
                self.cur_fig["imgs"].append(a["src"])
            return
        self.stack.append(tag)
        if self.skip or tag in self.SKIP:
            self.skip += 1
            return
        if "ltx_bibliography" in cls:
            self.in_bib = len(self.stack)
        if tag == "math":
            self.math += 1
            if self.math == 1:
                alt = a.get("alttext", "")
                (self.cap if self.cap is not None else self.out).append(f" ${alt}$ " if alt else " ")
            return
        if tag == "figure" and "ltx_figure" in cls and "ltx_figure_panel" not in cls and self.cur_fig is None:
            self.cur_fig = {"imgs": [], "caption": "", "depth": len(self.stack)}
        if tag == "figcaption" and self.cur_fig is not None and self.cap is None:
            self.cap = []
        if tag in ("h1", "h2", "h3", "h4") and not self.in_bib:
            self.out.append("\n\n## ")
        if tag in ("p", "div", "li") and not self.in_bib:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in self.VOID:
            return
        depth = len(self.stack)
        if self.stack:
            self.stack.pop()
        if self.skip:
            self.skip -= 1
            return
        if self.in_bib and depth <= self.in_bib:
            self.in_bib = 0
        if tag == "math":
            self.math = max(0, self.math - 1)
            return
        if tag == "figcaption" and self.cap is not None and self.cur_fig is not None:
            self.cur_fig["caption"] = clean("".join(self.cap))
            self.cap = None
        if tag == "figure" and self.cur_fig is not None and depth <= self.cur_fig["depth"]:
            if self.cur_fig["imgs"]:
                self.figs.append(self.cur_fig)
            self.cur_fig = None

    def handle_data(self, data):
        if self.skip or self.math or self.in_bib:
            return
        if self.cap is not None:
            self.cap.append(data)
            return
        if self.cur_fig is not None:
            return  # 图里的文字不进正文
        self.out.append(data)

    def text(self) -> str:
        t = "".join(self.out)
        t = re.sub(r"[ \t\r\f\v]+", " ", t)
        t = re.sub(r"\n\s*\n\s*(\n\s*)+", "\n\n", t)
        t = re.sub(r" *\n *", "\n", t)
        return t.strip()


def fetch_arxiv_html(aid: str):
    """返回 (正文, 图列表) 或 None（没有 HTML 版）。"""
    url = f"https://arxiv.org/html/{aid}"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; paper-feed/1.0)"})
        with urllib.request.urlopen(req, timeout=60) as r:
            final = r.geturl()
            body = r.read().decode("utf-8", "replace")
    except Exception:  # noqa: BLE001 - 404 = 没有 HTML 版
        return None
    if "ltx_document" not in body:
        return None
    p = ArxivHTML()
    try:
        p.feed(body)
    except Exception:  # noqa: BLE001
        return None
    base = urllib.parse.urljoin(final, p.base) if p.base else final.rstrip("/") + "/"
    figs = []
    for f in p.figs:
        m = re.match(r"\s*(?:Figure|Fig\.?)\s*(\d+)\s*[:.]?\s*", f["caption"], re.I)
        num = int(m.group(1)) if m else len(figs) + 1
        cap = f["caption"][m.end():] if m else f["caption"]
        figs.append({"num": num, "caption": cap.strip(),
                     "imgs": [urllib.parse.urljoin(base, s) for s in f["imgs"][:4]]})
    return p.text(), figs


# ------------------------------------------------------------------ PDF（PyMuPDF）
CAP_RE = re.compile(r"^\s*(Figure|Fig\.)\s*(\d+)\s*[:.]", re.I)


def pdf_extract(pdf_bytes: bytes, fig_out: str | None):
    """返回 (正文, 选中的图 {num, caption, file} 或 None)。"""
    import pymupdf  # 只有处理 PDF 时才需要

    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    texts, caps = [], []
    for i, page in enumerate(doc):
        if i >= 14:
            break
        t = page.get_text()
        texts.append(t)
        if i < 8:
            for b in page.get_text("blocks"):
                txt = b[4].strip()
                m = CAP_RE.match(txt)
                if m:
                    caps.append({"num": int(m.group(2)), "caption": clean(txt[m.end():]), "page": i,
                                 "rect": pymupdf.Rect(b[:4])})
        if re.search(r"\n\s*References\s*\n", t) and i >= 4:
            break
    text = "\n".join(texts)
    cut = re.search(r"\n\s*References\s*\n", text)
    if cut and cut.start() > len(text) * 0.5:
        text = text[:cut.start()]
    chosen = pick_figure(caps)
    fig = None
    if chosen and fig_out:
        try:
            file = crop_figure(doc[chosen["page"]], chosen["rect"], fig_out)
            if file:
                fig = {"num": chosen["num"], "caption": chosen["caption"], "file": file}
        except Exception as e:  # noqa: BLE001
            log("   crop failed:", e)
    elif chosen:
        fig = {"num": chosen["num"], "caption": chosen["caption"]}
    return re.sub(r"[ \t]+", " ", text), fig


def crop_figure(page, cap, out_path):
    """截取图注上方的图形区域：从图注往上把相邻的图形元素（矢量线条、位图）聚成一团。
    这团图形跨过页面中线就按通栏图截，否则只截图注所在的那一栏。"""
    import pymupdf

    W, H = page.rect.width, page.rect.height
    margin, mid = W * 0.05, W / 2
    band = pymupdf.Rect(margin, max(H * 0.04, cap.y0 - H * 0.7), W - margin, cap.y0 + 1)
    gfx = []
    for d in page.get_drawings():
        r = d.get("rect")
        if r and r.width < W * 0.95 and (r.width > 3 or r.height > 3):
            r = pymupdf.Rect(r.x0 - 1, r.y0 - 1, r.x1 + 1, r.y1 + 1)  # 细线的外框高度为 0，先撑开一点
            if r.intersects(band):
                gfx.append(r & band)
    for info in page.get_image_info():
        r = pymupdf.Rect(info["bbox"])
        if r.intersects(band):
            gfx.append(r & band)
    # 图注所在的一栏
    if cap.x0 < mid - 20 and cap.x1 > mid + 20:
        col = (margin, W - margin)
    elif cap.x1 <= mid + 20:
        col = (margin, mid)
    else:
        col = (mid, W - margin)
    # 从紧贴图注上方的图形元素出发，把相邻（间隔 < 25pt）的元素逐步并进来，得到整张图
    gfx = [r for r in gfx if r.y1 <= cap.y0 + 2]
    seeds = [r for r in gfx if r.y1 >= cap.y0 - 40 and r.x1 > col[0] and r.x0 < col[1]]
    cluster = list(seeds)
    if cluster:
        u = pymupdf.Rect(cluster[0])
        for r in cluster[1:]:
            u |= r
        rest = [r for r in gfx if r not in cluster]
        grown = True
        while grown and rest:
            grown = False
            box = pymupdf.Rect(u.x0 - 25, u.y0 - 25, u.x1 + 25, u.y1)
            keep = []
            for r in rest:
                if r.intersects(box):
                    cluster.append(r)
                    u |= r
                    grown = True
                else:
                    keep.append(r)
            rest = keep
    if cluster:
        u = cluster[0]
        for r in cluster[1:]:
            u |= r
        full = u.x0 < mid - 25 and u.x1 > mid + 25
        x0, x1 = (margin, W - margin) if full else col
        clip = pymupdf.Rect(x0, max(band.y0, u.y0 - 6), x1, cap.y0 - 1)
    else:
        # 没有矢量/位图元素：退回用上方最近一段正文当上边界
        x0, x1 = col
        top = band.y0
        for b in page.get_text("blocks"):
            r = pymupdf.Rect(b[:4])
            if r.y1 > cap.y0 - 2 or r.x1 < x0 or r.x0 > x1:
                continue
            if (b[4].count("\n") >= 2 and r.width > (x1 - x0) * 0.8 and len(b[4]) > 200) or CAP_RE.match(b[4].strip()):
                top = max(top, r.y1 + 2)
        clip = pymupdf.Rect(x0, top, x1, cap.y0 - 1)
    if clip.height < 50 or clip.width < 120:
        return None
    zoom = min(2.5, 1400 / max(clip.width, 1))
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=clip)
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    pix.save(out_path, jpg_quality=72)
    return out_path


# ------------------------------------------------------------------ 找 arXiv 版本
def arxiv_by_title(title: str) -> str | None:
    q = re.sub(r"[^\w\s-]", " ", title)
    q = " ".join(w for w in q.split() if len(w) > 2)[:200]
    params = urllib.parse.urlencode({"search_query": f'ti:"{q}"', "max_results": 5})
    try:
        import xml.etree.ElementTree as ET
        root = ET.fromstring(get(f"{ARXIV_API}?{params}", timeout=60, tries=2))
    except Exception:  # noqa: BLE001
        return None
    want = norm_title(title)
    for e in root.findall("a:entry", NS):
        if norm_title(clean(e.findtext("a:title", "", NS))) == want:
            return re.sub(r"v\d+$", "", (e.findtext("a:id", "", NS) or "").rsplit("/abs/", 1)[-1])
    return None


# ------------------------------------------------------------------ 准备一篇论文的输入
def prepare(p: dict):
    """返回 {text, source, fig, arxiv}。fig: {num, caption, imgs:[url]} 或 {num, caption, file}。"""
    L = p.get("l", {})
    aid = None
    if L.get("arxiv"):
        aid = L["arxiv"].rsplit("/abs/", 1)[-1]
    elif p.get("_aid"):
        aid = p["_aid"]
    if aid:
        r = fetch_arxiv_html(aid)
        if r and len(r[0]) > 3000:
            text, figs = r
            f = pick_figure(figs)
            return {"text": text, "source": "arxiv-html", "arxiv": aid,
                    "fig": {"num": f["num"], "caption": f["caption"], "imgs": f["imgs"]} if f else None}
    pdf_url = f"https://arxiv.org/pdf/{aid}" if aid else L.get("pdf")
    if pdf_url and "openreview.net" not in pdf_url:
        try:
            data = get(pdf_url, timeout=90, tries=2)
            if data[:4] == b"%PDF":
                out = os.path.join(FIG_DIR, safe_name(p["id"]) + ".jpg")
                text, fig = pdf_extract(data, out)
                if fig and fig.get("file"):
                    fig["file"] = os.path.relpath(fig["file"], ROOT)
                if len(text) > 3000:
                    return {"text": text, "source": "pdf", "arxiv": aid, "fig": fig}
        except Exception as e:  # noqa: BLE001
            log("   pdf failed:", pdf_url, str(e)[:120])
    return {"text": "", "source": "abstract", "arxiv": aid, "fig": None}


# ------------------------------------------------------------------ 模型
SYSTEM = """你是计算机视觉方向的资深研究员，帮一位研究「大模型×视觉、深度估计、全景/360°图像」的读者快速刷论文。
读者没时间读全文，需要你读完论文后给出准确、具体、信息密度高的中文解读。

要求：
- 全部用简体中文；专业术语第一次出现时在括号里保留英文（如：度量深度（metric depth））。
- 只依据给出的论文内容，不要编造数字或结论；正文里没有的信息就留空字符串或少写。
- 不要空话套话（如「具有重要意义」「取得了优异的性能」），每句话都要有具体信息。

各字段：
- cat：分类路径，2~3 级，用「 › 」分隔。第一级从「大模型×视觉」「深度估计」「全景·360°」「其他」中选最贴切的一个，后面写具体子方向和技术路线，例如「深度估计 › 视频深度 › 扩散模型」「大模型×视觉 › 空间推理 › 强化学习」。
- about：一句话，以「这是关于」开头，不超过 60 字，说清楚做什么任务、用什么办法、最大亮点。
- abs_zh：英文摘要的完整中文翻译，忠实、通顺，不删减。
- innov：3~5 条创新点，每条不超过 50 字，写具体做了什么新东西。
- method：方法介绍，250~450 字，分 2~4 段（段与段之间用空行），讲清楚输入输出、整体流程、关键模块怎么设计、训练数据和损失。
- fig_zh：如果提供了「网络结构图」的图注，用 1~3 句中文解释这张图（各部分是什么、数据怎么流动）；没提供就留空字符串。
- res：主要实验结果，1~2 句，带数据集、指标和关键数字；没有就留空字符串。
- kw：3~6 个关键词标签（中英文都可以）。"""

SCHEMA = {
    "type": "object",
    "properties": {
        "cat": {"type": "string"},
        "about": {"type": "string"},
        "abs_zh": {"type": "string"},
        "innov": {"type": "array", "items": {"type": "string"}},
        "method": {"type": "string"},
        "fig_zh": {"type": "string"},
        "res": {"type": "string"},
        "kw": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["cat", "about", "abs_zh", "innov", "method", "fig_zh", "res", "kw"],
    "additionalProperties": False,
}


def build_params(p: dict, prep: dict) -> dict:
    parts = [f"标题：{p['t']}"]
    if p.get("v"):
        parts.append(f"发表：{p['v']}" + (f"（{p['st']}）" if p.get("st") else ""))
    if p.get("au"):
        parts.append("作者：" + ", ".join(p["au"][:12]))
    parts.append(f"\n英文摘要：\n{p.get('ab', '')}")
    fig = prep.get("fig")
    if fig:
        parts.append(f"\n网络结构图（Figure {fig['num']}）的图注：\n{fig['caption']}")
    if prep["text"]:
        body = prep["text"][: CFG["max_chars"]]
        parts.append(f"\n论文正文（{'arXiv HTML' if prep['source'] == 'arxiv-html' else 'PDF 提取'}，可能截断）：\n{body}")
    else:
        parts.append("\n（没有拿到正文，只能根据摘要写；method 和 res 写得简短些，不要编造。）")
    return {
        "model": CFG["model"],
        "max_tokens": 12000,
        "system": SYSTEM,
        "messages": [{"role": "user", "content": "\n".join(parts)}],
        "output_config": {"effort": CFG["effort"], "format": {"type": "json_schema", "schema": SCHEMA}},
    }


def parse_message(msg) -> dict | None:
    if getattr(msg, "stop_reason", None) in ("refusal", "max_tokens"):
        return None
    text = next((b.text for b in msg.content if b.type == "text"), "")
    try:
        d = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not d.get("about"):
        return None
    return d


# ------------------------------------------------------------------ 存取解读
def digest_path(pid: str) -> str:
    return os.path.join(DIGEST_DIR, safe_name(pid) + ".json")


def store_digest(p: dict, d: dict, fig: dict | None, source: str):
    rec = {
        "id": p["id"], "t": p["t"], **d,
        "src": source, "model": CFG["model"], "at": dt.date.today().isoformat(),
    }
    if fig:
        rec["fig"] = {"num": fig["num"], "cap": fig["caption"],
                      "imgs": fig.get("imgs") or ([fig["file"]] if fig.get("file") else [])}
        if not rec["fig"]["imgs"]:
            del rec["fig"]
    save_json(digest_path(p["id"]), rec, indent=1)


def load_digests():
    out = {}
    if not os.path.isdir(DIGEST_DIR):
        return out
    for fn in os.listdir(DIGEST_DIR):
        if fn.endswith(".json"):
            try:
                d = load_json(os.path.join(DIGEST_DIR, fn), None)
            except json.JSONDecodeError:
                continue
            if d:
                d["_file"] = fn
                out[d["id"]] = d
    return out


def annotate(doc: dict, digests: dict):
    """把分类 / 一句话 / 创新点写回 papers.json（论文 id 变了时按标题匹配）。"""
    by_title = {norm_title(d["t"]): d for d in digests.values()}
    n = 0
    for p in doc["papers"]:
        d = digests.get(p["id"]) or by_title.get(norm_title(p["t"]))
        for k in ("cat", "about", "innov", "dg", "fg"):
            p.pop(k, None)
        if not d:
            continue
        p["cat"], p["about"], p["innov"] = d.get("cat", ""), d.get("about", ""), d.get("innov", [])[:5]
        p["dg"] = d["_file"][:-5]
        if d.get("fig"):
            p["fg"] = 1
        n += 1
    doc["digests"] = n
    return n


# ------------------------------------------------------------------ 优先级
def priority(p: dict, today: str) -> float:
    s = 0.0
    tp = p.get("tp", [])
    if "depth" in tp or "pano" in tp:
        s += 50
    if len(tp) >= 2:
        s += 15
    if p.get("st"):
        s += 25
    if p["src"] == "arxiv":
        age = (dt.date.fromisoformat(today) - dt.date.fromisoformat(p["d"])).days
        s += max(0, 40 - age * 4)  # 越新越优先
        if p.get("v"):
            s += 10
    else:
        s += 10
    return s + p.get("sc", 0) * 0.5


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", type=int, default=0, help="不调用模型，测试 N 篇的正文/截图提取")
    ap.add_argument("--limit", type=int, default=None, help="覆盖 per_run")
    args = ap.parse_args()

    doc = load_doc()
    if not doc:
        log("没有 data/papers.json")
        return
    digests = load_digests()
    papers = {p["id"]: p for p in doc["papers"]}
    titles_done = {norm_title(d["t"]) for d in digests.values()}
    key = os.environ.get("ANTHROPIC_API_KEY")
    client = None
    if key and not args.dry_run:
        import anthropic
        client = anthropic.Anthropic()

    # ---- 1. 取回上次的 batch
    pending = load_json(PENDING, None)
    if pending and client:
        b = client.messages.batches.retrieve(pending["batch_id"])
        log(f"== 上次的批次 {b.id}: {b.processing_status} {b.request_counts}")
        if b.processing_status == "ended":
            ok = bad = 0
            fails = load_json(FAILS, {})
            for r in client.messages.batches.results(b.id):
                item = pending["items"].get(r.custom_id)
                if not item:
                    continue
                p = papers.get(item["id"]) or item.get("paper")
                d = parse_message(r.result.message) if r.result.type == "succeeded" else None
                if d and p:
                    store_digest(p, d, item.get("fig"), item.get("source", ""))
                    ok += 1
                else:
                    fails[item["id"]] = fails.get(item["id"], 0) + 1
                    bad += 1
            save_json(FAILS, fails, indent=1)
            os.remove(PENDING)
            pending = None
            log(f"   取回 {ok} 篇，失败 {bad} 篇")
            digests = load_digests()
            titles_done = {norm_title(d["t"]) for d in digests.values()}

    # ---- 2. 选论文
    today = dt.date.today().isoformat()
    fails = load_json(FAILS, {})
    todo = [p for p in doc["papers"]
            if p["id"] not in digests and norm_title(p["t"]) not in titles_done and fails.get(p["id"], 0) < 2]
    todo.sort(key=lambda p: priority(p, today), reverse=True)
    if args.dry_run:  # 测试时一半 arXiv（HTML 版），一半没有 arXiv 链接的会议论文（PDF 截图）
        a = [p for p in todo if p["l"].get("arxiv")][: (args.dry_run + 1) // 2]
        b = [p for p in todo if not p["l"].get("arxiv")][: args.dry_run // 2]
        todo = a + b
    done_today = sum(1 for d in digests.values() if d.get("at") == today)
    limit = args.dry_run or min(args.limit if args.limit is not None else CFG["per_run"],
                                max(0, CFG["daily_limit"] - done_today))
    if not args.dry_run and limit == 0:
        log(f"== 今天已解读 {done_today} 篇，达到每日上限 {CFG['daily_limit']}")
    if not (client or args.dry_run) or pending:
        if not key:
            log("== 没有配置 ANTHROPIC_API_KEY，跳过生成解读")
        elif pending:
            log("== 上一批还没处理完，这次不提交新批次")
        todo = []
    todo = todo[:limit]
    log(f"== 待解读 {len(todo)} 篇（已有 {len(digests)} 篇）")

    # ---- 3. 准备正文和网络图
    if todo:
        searches = CFG["arxiv_title_search"]
        for p in todo:
            L = p.get("l", {})
            if not L.get("arxiv") and searches > 0:
                searches -= 1
                aid = arxiv_by_title(p["t"])
                time.sleep(3.1)
                if aid:
                    p["_aid"] = aid
        t0 = time.time()
        with cf.ThreadPoolExecutor(4) as ex:
            preps = list(ex.map(prepare, todo))
        src_count = {}
        for pr in preps:
            src_count[pr["source"]] = src_count.get(pr["source"], 0) + 1
        log(f"   正文来源 {src_count}，有网络图 {sum(1 for pr in preps if pr['fig'])} 篇（{time.time() - t0:.0f}s）")

        if args.dry_run:
            for p, pr in zip(todo, preps):
                fig = pr["fig"]
                log(f"-- {p['t'][:80]}\n   来源 {pr['source']} 正文 {len(pr['text'])} 字符 arXiv {pr['arxiv']}\n"
                    f"   图 {fig and fig['num']}: {(fig or {}).get('caption', '')[:120]}\n"
                    f"   {(fig or {}).get('imgs') or (fig or {}).get('file')}")
                log("   正文开头: " + pr["text"][:300].replace("\n", " | "))
            return

        # ---- 4. 调用模型
        reqs = [(p, pr, build_params(p, pr)) for p, pr in zip(todo, preps)]
        if CFG["use_batch"]:
            batch = client.messages.batches.create(
                requests=[{"custom_id": custom_id(p["id"]), "params": params} for p, _, params in reqs])
            save_json(PENDING, {
                "batch_id": batch.id, "submitted": dt.datetime.now(dt.timezone.utc).isoformat(),
                "items": {custom_id(p["id"]): {"id": p["id"], "fig": pr["fig"], "source": pr["source"],
                                               "paper": {k: p[k] for k in ("id", "t")}}
                          for p, pr, _ in reqs},
            }, indent=1)
            log(f"== 已提交批次 {batch.id}（{len(reqs)} 篇），下次运行取回结果")
        else:
            import anthropic

            def call(item):
                p, pr, params = item
                try:
                    return p, pr, parse_message(client.messages.create(**params))
                except anthropic.APIStatusError as e:
                    log("   API error:", e.status_code, str(e)[:200])
                except anthropic.APIConnectionError as e:
                    log("   connection error:", e)
                return p, pr, None

            ok = 0
            with cf.ThreadPoolExecutor(4) as ex:
                for p, pr, d in ex.map(call, reqs):
                    if d:
                        store_digest(p, d, pr["fig"], pr["source"])
                        ok += 1
                    else:
                        fails[p["id"]] = fails.get(p["id"], 0) + 1
            save_json(FAILS, fails, indent=1)
            log(f"== 生成 {ok}/{len(reqs)} 篇")
        digests = load_digests()

    # ---- 5. 写回 papers.json
    n = annotate(doc, digests)
    save_doc(doc)
    # 清理已经不在任何解读里的截图
    used = {img for d in digests.values() for img in (d.get("fig") or {}).get("imgs", []) if not img.startswith("http")}
    if os.path.isdir(FIG_DIR) and not pending:
        for fn in os.listdir(FIG_DIR):
            if f"figs/{fn}" not in used:
                os.remove(os.path.join(FIG_DIR, fn))
    log(f"== papers.json 中 {n} 篇有解读")


if __name__ == "__main__":
    main()
