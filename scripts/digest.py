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
import zlib
from html.parser import HTMLParser

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config  # noqa: E402
import extract  # noqa: E402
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
    (r"\boverview\b", 4), (r"\barchitecture\b", 4), (r"\bpipeline\b", 4), (r"\bframework\b", 4),
    (r"\bour (method|model|approach|network)\b|\bproposed\b", 2), (r"\bnetwork\b", 2), (r"\billustration\b", 1),
    (r"\bmodule\b|\bblock\b|\bdesign\b", 1),
    (r"\bcomparison\b|\bqualitative\b|\bvisuali[sz]ation\b|\bresults?\b|\bexamples?\b|\bfailure\b", -3),
    (r"\boutperform|\bablation\b|\bexploration\b|\bvs\.?\s|\bversus\b|\bperformance\b|\bstatistics\b|\bdistribution\b", -3),
    (r"\b(data|dataset|benchmark)\b.{0,30}\b(construction|curation|generation|collection|annotation|pipeline)\b"
     r"|\b(construction|curation|annotation) pipeline\b", -3),
]


def fig_score(caption: str, num: int) -> float:
    s = sum(w for rx, w in FIG_KEYS if re.search(rx, caption, re.I))
    return s + {1: 0.5, 2: 1.0, 3: 0.6}.get(num, 0)  # 方法图多半是 Figure 2，其次 1、3


def pick_teaser(figs: list[dict], arch):
    """Figure 1（论文的「一图看懂」），和结构图不是同一张、也不是纯结果对比时才要。"""
    for f in figs[:3]:
        if f["num"] == 1 and f is not arch and (not arch or f["num"] != arch["num"]):
            return f
    return None


def pick_figure(figs: list[dict]):
    """figs: [{num, caption, ...}] → 最像网络结构/流程图的一张；都不像就返回 None。"""
    best, best_s = None, 2.9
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
        self.runin = 0         # 段落式小标题（\paragraph{...}）：1 = 标题里，2 = 标题完，正文接在同一行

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
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6") and not self.in_bib:
            if "ltx_runin" in cls or "ltx_title_paragraph" in cls or "ltx_title_subparagraph" in cls:
                # 段落式小标题（如「Finding 1.」）不算小节，并到后面那段的开头
                self.out.append("\n")
                self.runin = 1
                return
            # h1 = 论文标题，h2 = 章节（含摘要），h3/h4 = 小节
            self.out.append("\n\n" + {"h1": "# ", "h2": "## "}.get(tag, "### "))
            return
        if self.in_bib:
            return
        if tag == "li":
            self.out.append("\n- ")
            return
        if tag == "span" and "ltx_tag_item" in cls:  # 列表项前面的 • / (1)，已经用 "- " 表示
            self.skip += 1
            return
        if tag in ("p", "div") and "li" not in self.stack[-4:-1]:  # 列表项里的段落不换行
            if not self.runin:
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
        if self.runin == 1 and tag in ("h3", "h4", "h5", "h6"):
            self.runin = 2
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
        if self.runin == 2 and data.strip():
            self.out.append(" ")
            self.runin = 0
        self.out.append(data)

    def text(self) -> str:
        t = "".join(self.out)
        t = re.sub(r"[ \t\r\f\v]+", " ", t)
        t = re.sub(r"\n\s*\n\s*(\n\s*)+", "\n\n", t)
        t = re.sub(r" *\n *", "\n", t)
        t = re.sub(r"^- \n+", "- ", t, flags=re.M)  # 列表项的符号和正文并到一行
        # 去掉 arXiv 页面上方的导航、反馈框等，从论文标题开始
        m = re.search(r"^#{1,3} ", t, re.M)
        if m and m.start() < 3000:
            t = t[m.start():]
        t = re.sub(r"^\\paperlogo.*$|^\[\d+mm\].*$", "", t, flags=re.M)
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
    # 和浏览器一样解析相对路径：页面是 /html/2411.15867（无斜杠），图片写成 2411.15867v3/x1.png
    base = urllib.parse.urljoin(final, p.base) if p.base else final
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
    caps = []
    for i, page in enumerate(doc):
        if i >= 8:
            break
        for b in page.get_text("blocks"):
            txt = b[4].strip()
            m = CAP_RE.match(txt)
            if m:
                caps.append({"num": int(m.group(2)), "caption": clean(txt[m.end():]), "page": i,
                             "rect": pymupdf.Rect(b[:4])})
    text = extract.pdf_to_text(doc)
    seen, uniq = set(), []
    for c in caps:  # 同一张图的图注只留第一次出现的
        if c["num"] not in seen:
            seen.add(c["num"])
            uniq.append(c)
    chosen = pick_figure(uniq)

    def crop(c, suffix):
        if not c:
            return None
        if not fig_out:
            return {"num": c["num"], "caption": c["caption"]}
        try:
            file = crop_figure(doc[c["page"]], c["rect"], fig_out.replace(".jpg", f"-{suffix}.jpg"))
            if file:
                return {"num": c["num"], "caption": c["caption"], "file": file}
        except Exception as e:  # noqa: BLE001
            log("   crop failed:", e)
        return None

    return text, crop(chosen, "arch"), None


def crop_figure(page, cap, out_path):
    """截取图注上方的图形区域：从图注往上把相邻的图形元素（矢量线条、位图）聚成一团。
    这团图形跨过页面中线就按通栏图截，否则只截图注所在的那一栏。"""
    import pymupdf

    W, H = page.rect.width, page.rect.height
    margin, mid = W * 0.05, W / 2
    top = H * 0.04
    for b in page.get_text("blocks"):  # 页眉（页码、短标题）不算进图里
        if b[3] < H * 0.1 and len(b[4].strip()) < 100 and b[3] < cap.y0 - 20:
            top = max(top, b[3] + 2)
    band = pymupdf.Rect(margin, max(top, cap.y0 - H * 0.7), W - margin, cap.y0 + 1)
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
    zoom = min(2.5, 1200 / max(clip.width, 1))
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=clip)
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    try:  # WebP 比 JPEG 小一半左右
        import io

        from PIL import Image
        out_path = os.path.splitext(out_path)[0] + ".webp"
        Image.open(io.BytesIO(pix.tobytes("png"))).save(out_path, "WEBP", quality=70, method=6)
    except ImportError:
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
            figs = [f for f in figs if f["imgs"]]
            f = pick_figure(figs)
            t = pick_teaser(figs, f)
            as_fig = lambda x: {"num": x["num"], "caption": x["caption"], "imgs": x["imgs"]} if x else None  # noqa: E731
            return {"text": text, "source": "arxiv-html", "arxiv": aid, "fig": as_fig(f), "teaser": as_fig(t)}
    pdf_url = f"https://arxiv.org/pdf/{aid}" if aid else L.get("pdf")
    if pdf_url and "openreview.net" not in pdf_url:
        try:
            data = get(pdf_url, timeout=90, tries=2)
            if data[:4] == b"%PDF":
                out = os.path.join(FIG_DIR, safe_name(p["id"]) + ".jpg")
                text, fig, teaser = pdf_extract(data, out)
                for f in (fig, teaser):
                    if f and f.get("file"):
                        f["file"] = os.path.relpath(f["file"], ROOT)
                if len(text) > 3000:
                    return {"text": text, "source": "pdf", "arxiv": aid, "fig": fig, "teaser": teaser}
        except Exception as e:  # noqa: BLE001
            log("   pdf failed:", pdf_url, str(e)[:120])
    return {"text": "", "source": "abstract", "arxiv": aid, "fig": None, "teaser": None}


# ------------------------------------------------------------------ 模型
SYSTEM = """你是计算机视觉方向的资深研究员和审稿人，为一位研究「大模型×视觉、世界模型、深度估计、全景/360°图像」的读者写论文精读笔记。
读者每天要刷几十篇论文，要靠你的笔记在 3 分钟内判断：这篇讲了什么、精髓在哪、值不值得读原文、对自己有什么用。

写作要求：
- 全部用简体中文；专业术语第一次出现时在括号里保留英文，如「度量深度（metric depth）」。模型名、数据集名、指标名保持英文原样。
- 只依据给出的论文内容（正文、图注、附带的图片），不编造数字、数据集或结论；拿不准就不写，对应字段留空。
- 信息密度高：每句话都要有具体内容（模块名、做法、数字），不写「具有重要意义」「取得了优异的性能」「本文提出了一种新颖的」这类空话。
- 讲清楚「为什么有效」，而不只是「做了什么」。
- 有图片时，先看图再写：结构图解释要对应图里真实的模块名和箭头方向。

各字段：
- cat：分类路径 2~3 级，用「 › 」分隔。第一级从「大模型×视觉」「世界模型」「深度估计」「全景·360°」「其他」中选一个，后面写子方向和技术路线，如「深度估计 › 视频深度 › 扩散模型」「大模型×视觉 › 空间推理 › 强化学习」。
- about：一句话，以「这是关于」开头，≤60 字：什么任务 + 什么办法 + 最大亮点。
- essence：这篇论文的精髓，2~3 句、≤120 字。抓住最核心的洞见（key insight）：作者看到了别人没注意到的什么，凭什么能 work。不要复述摘要。
- verdict：值不值得读原文。level 取「必读」「精读」「略读」「了解」之一（必读 = 方向里的里程碑或强基线；精读 = 方法有可借鉴的设计；略读 = 有增量；了解 = 知道有这回事即可），why ≤40 字说理由。
- problem：背景与问题，80~160 字：要解决什么问题，现有方法卡在哪里（点名代表性方法），为什么难。
- method_overview：方法总览，100~180 字，从输入到输出把整体流程串起来。
- steps：方法拆解，3~6 步，按数据流顺序。h 是模块或步骤名（≤14 字，可带英文名），d 是 40~120 字的具体做法（结构、公式思想、训练目标），必要时写清楚形状、损失、监督信号来自哪里。
- fig_zh：如果提供了网络结构图，用 2~4 句讲解这张图：从左到右/从上到下各部分是什么、数据怎么流动、哪部分是本文新加的；没有就留空。
- teaser_zh：如果提供了 Figure 1，用 1~2 句说明它展示了什么；没有就留空。
- innov：创新点 3~5 条。h ≤14 字的小标题，d ≤70 字：具体新在哪里，和以往做法相比改了什么。
- results：主要实验结果 2~5 条。h 是数据集/设置/任务（≤16 字），d 写指标和关键数字、比谁好多少；只写论文里有的数字。
- compare：和已有代表性工作的区别 0~4 条。w 是对比的工作名（论文里提到的），d ≤60 字说清楚本质区别。
- limits：局限 1~3 条，每条 ≤60 字。论文自己承认的写在前面；你看出的可能问题以「可能」开头。
- inspire：对读者研究方向（大模型×视觉、世界模型、深度估计、全景）的启发 1~3 条，每条 ≤60 字，要具体到「可以把 X 用到 Y 上」这种程度；实在无关就写 1 条说明可借鉴的通用技巧。
- abs_zh：英文摘要的完整中文翻译，忠实通顺，不删减，不加内容。
- terms：读懂这篇需要的关键术语 0~5 个。en 英文原词，zh 中文译名，d ≤50 字的解释。
- kw：3~6 个关键词标签。"""

_STR = {"type": "string"}
_HD = {"type": "array", "items": {"type": "object", "properties": {"h": _STR, "d": _STR},
                                  "required": ["h", "d"], "additionalProperties": False}}
SCHEMA = {
    "type": "object",
    "properties": {
        "cat": _STR, "about": _STR, "essence": _STR,
        "verdict": {"type": "object", "properties": {"level": {"type": "string", "enum": ["必读", "精读", "略读", "了解"]},
                                                     "why": _STR},
                    "required": ["level", "why"], "additionalProperties": False},
        "problem": _STR, "method_overview": _STR, "steps": _HD,
        "fig_zh": _STR, "teaser_zh": _STR,
        "innov": _HD, "results": _HD,
        "compare": {"type": "array", "items": {"type": "object", "properties": {"w": _STR, "d": _STR},
                                               "required": ["w", "d"], "additionalProperties": False}},
        "limits": {"type": "array", "items": _STR},
        "inspire": {"type": "array", "items": _STR},
        "abs_zh": _STR,
        "terms": {"type": "array", "items": {"type": "object", "properties": {"en": _STR, "zh": _STR, "d": _STR},
                                             "required": ["en", "zh", "d"], "additionalProperties": False}},
        "kw": {"type": "array", "items": _STR},
    },
    "required": ["cat", "about", "essence", "verdict", "problem", "method_overview", "steps", "fig_zh", "teaser_zh",
                 "innov", "results", "compare", "limits", "inspire", "abs_zh", "terms", "kw"],
    "additionalProperties": False,
}
DIGEST_VERSION = 2


def image_block(src: str):
    """把论文原图转成给模型看的图片：长边缩到 1568 像素以内的 JPEG（base64）。失败返回 None。"""
    import base64
    import pymupdf
    try:
        if src.startswith("http"):
            data = get(src, timeout=60, tries=2)
        else:
            with open(os.path.join(ROOT, src), "rb") as f:
                data = f.read()
        pix = pymupdf.Pixmap(data)
        if pix.alpha or pix.colorspace is None or pix.colorspace.n != 3:
            pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
            if pix.alpha:
                pix = pymupdf.Pixmap(pix, 0)
        k = 0
        while max(pix.width, pix.height) > 1568 and k < 4:
            pix.shrink(1)  # 每次缩小一半
            k += 1
        jpg = pix.tobytes("jpeg", jpg_quality=85)
        if len(jpg) < 2000:
            return None
        return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                            "data": base64.b64encode(jpg).decode()}}
    except Exception as e:  # noqa: BLE001
        log("   image failed:", src[-80:], str(e)[:100])
        return None


def fig_srcs(fig) -> list[str]:
    if not fig:
        return []
    return fig.get("imgs") or ([fig["file"]] if fig.get("file") else [])


def build_params(p: dict, prep: dict) -> dict:
    parts = [f"标题：{p['t']}"]
    if p.get("v"):
        parts.append(f"发表：{p['v']}" + (f"（{p['st']}）" if p.get("st") else ""))
    if p.get("au"):
        parts.append("作者：" + ", ".join(p["au"][:12]))
    parts.append(f"\n英文摘要：\n{p.get('ab', '')}")
    content = []
    for key, name, n_img in (("fig", "网络结构图", 2), ("teaser", "Figure 1", 1)):
        fig = prep.get(key)
        if not fig:
            continue
        blocks = [b for b in (image_block(s) for s in fig_srcs(fig)[:n_img]) if b]
        parts.append(f"\n{name}（Figure {fig['num']}）的图注：\n{fig['caption']}"
                     + ("\n（这张图的图片附在最前面）" if blocks else ""))
        if blocks:
            content.append({"type": "text", "text": f"{name}（Figure {fig['num']}）："})
            content.extend(blocks)
    if prep["text"]:
        body = prep["text"][: CFG["max_chars"]]
        parts.append(f"\n论文正文（{'arXiv HTML' if prep['source'] == 'arxiv-html' else 'PDF 提取'}，可能截断）：\n{body}")
    else:
        parts.append("\n（没有拿到正文，只能根据摘要写；steps、results 等写得简短些，不要编造，没有依据的字段留空。）")
    content.append({"type": "text", "text": "\n".join(parts)})
    return {
        "model": CFG["model"],
        "max_tokens": 16000,
        "system": SYSTEM,
        "messages": [{"role": "user", "content": content}],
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


def store_digest(p: dict, d: dict, fig: dict | None, source: str, teaser: dict | None = None):
    rec = {
        "id": p["id"], "t": p["t"], **d, "ver": DIGEST_VERSION,
        "src": source, "model": CFG["model"], "at": dt.date.today().isoformat(),
    }
    for key, f in (("fig", fig), ("teaser", teaser)):
        if f and fig_srcs(f):
            rec[key] = {"num": f["num"], "cap": f["caption"], "imgs": fig_srcs(f)}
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
        for k in ("cat", "about", "innov", "dg", "fg", "lv", "mt", "az", "task", "gn", "kd", "lt", "hk", "ins", "it"):
            p.pop(k, None)
        if not d:
            continue
        if d.get("abs_zh"):
            p["az"] = d["abs_zh"]  # 中文摘要：存到 data/abz/，卡片上按需加载
        if d.get("ver") == "mt":
            names = config.TOPICS
            tp = [names[t]["name"] for t in p.get("tp", []) if t in names]
            subs = [x.split(":", 1)[1] for x in p.get("sub", [])][:2]
            p["cat"] = " › ".join(tp[:1] + ([" · ".join(subs)] if subs else []))
            g = d.get("gist") or {}
            p["about"] = g.get("core") or (d.get("about") or {}).get("zh", "")
            if g.get("task"):
                p["task"] = g["task"]
            if (d.get("story") or {}).get("hook"):
                p["hk"] = d["story"]["hook"]
            if (d.get("insight") or {}).get("text"):
                p["ins"], p["it"] = d["insight"]["text"], d["insight"].get("type", "")
            if g.get("gain"):
                p["gn"] = g["gain"]  # 亮点和中文摘要一起放在 data/abz/，按需加载
            if g.get("kind") and g["kind"] != "新方法":
                p["kd"] = g["kind"]
            if d.get("lite"):
                p["lt"] = 1
            p["innov"] = [x["zh"] for x in d.get("contrib", [])[:4] if x.get("zh")]
            p["dg"] = d["_file"][:-5]
            p["mt"] = 1
            if d.get("fig"):
                p["fg"] = 1
            if not p["about"]:
                for k in ("cat", "about", "innov", "dg", "mt", "fg", "az", "task", "gn", "kd", "lt", "hk", "ins", "it"):
                    p.pop(k, None)
                continue
            n += 1
            continue
        p["cat"], p["about"] = d.get("cat", ""), d.get("about", "")
        # 卡片上只放创新点的小标题 + 说明（旧版解读是纯字符串）
        p["innov"] = [x if isinstance(x, str) else f"{x.get('h', '')}｜{x.get('d', '')}" for x in d.get("innov", [])[:5]]
        p["dg"] = d["_file"][:-5]
        if (d.get("verdict") or {}).get("level"):
            p["lv"] = d["verdict"]["level"]
        if d.get("fig"):
            p["fg"] = 1
        n += 1
    doc["digests"] = n
    return n


# ------------------------------------------------------------------ 优先级
def priority(p: dict, today: str) -> float:
    s = 0.0
    tp = p.get("tp", [])
    if {"depth", "pano", "world"} & set(tp):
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


# ------------------------------------------------------------------ 免费速览：摘原文 + 机器翻译
BCFG = config.BRIEF


IV = 2  # 关键洞察版本（2：先如实写洞察，再单独归类）
TV = 1  # 洞察归类版本：改了归类方法就加 1，只重判类型、不动洞察内容
SV = 2  # 故事线版本（2 = 换 Qwen3-4B + 主张检查）：做了什么 → 主张 → 前人 → 问题 → 方法 → 实验证明
GV = 1  # 速览规则版本：1 = 有「任务/核心/亮点」提炼、过滤公式表格碎片、残留英文重翻


def junk(t: str, title: bool = False) -> bool:
    """表格数字、公式编号、LaTeX 碎片这类不值得翻译的段落。"""
    t = (t or "").strip()
    if not t:
        return True
    if re.fullmatch(r"[(\[]?\s*[\dA-Za-z]{1,3}\s*[)\]]?\.?", t) or re.search(r"displaystyle|\\(?:mathbf|frac|sum)", t):
        return True
    n = len(t)
    letters = sum(c.isalpha() for c in t)
    if letters / n < 0.5 or sum(c.isdigit() for c in t) / n > 0.25:
        return True
    words = re.findall(r"[A-Za-z]{2,}", t)
    return len(words) < (1 if title else 4) or (title and letters < 3)


def brief_texts(p: dict, pr: dict) -> tuple[dict, list[str]]:
    """抽取要翻译的英文，返回 (结构, 英文段落列表)；结构里用下标指向英文段落。"""
    ex = extract.extract(pr["text"], p.get("ab", ""))
    en: list[str] = []

    def slot(t, title=False):
        t = (t or "").strip()
        if junk(t, title):
            return None
        en.append(t)
        return len(en) - 1

    m = ex.get("method") or {}
    plan = {
        "about_en": ex["about"],  # 原文的一句话只留英文；中文的「这是关于」改用提炼结果
        "abs_en": ex["abstract"],
        "abs": slot(ex["abstract"]),
        "contrib": [slot(x) for x in ex["contrib"]],
        "method": {"title": m.get("title", ""), "paras": [slot(x) for x in m.get("paras", [])],
                   "parts": [slot(x, True) for x in m.get("parts", [])]},
        "concl": [slot(x) for x in ex["concl"]],
        "limits": [slot(x) for x in ex["limits"]],
        "fig": slot(extract.clean((pr.get("fig") or {}).get("caption", "")), True),
        "teaser": slot(extract.clean((pr.get("teaser") or {}).get("caption", "")), True),
        "ctx": {"intro": ex.get("intro", []), "exp": ex.get("exp", []), "ins": ex.get("ins", [])},
    }
    return plan, en


def story_extra(ctx: dict, d: dict, limit: int = 3600) -> str:
    """喂给模型的正文摘录（英文）：引言里的前人/问题/主张、贡献、方法开头、实验数字、结论。"""
    en = lambda xs: " ".join(x["en"] if isinstance(x, dict) else x for x in xs or [])  # noqa: E731
    m = d.get("method") or {}
    parts = [("Introduction", " ".join(ctx.get("intro") or [])), ("Contributions", en(d.get("contrib"))),
             ("Method", en(m.get("paras"))[:900]), ("Experiments", " ".join(ctx.get("exp") or [])),
             ("Conclusion", en(d.get("concl"))[:600])]
    out, n = [], 0
    for k, v in parts:
        v = v.strip()
        if not v:
            continue
        v = v[: max(0, limit - n)]
        if len(v) < 80:
            break
        out.append(f"[{k}] {v}")
        n += len(v)
    return "\n".join(out)


def mt_model_name() -> str:
    t = config.TRANSLATE
    return t["gguf_file"].removesuffix(".gguf") if t["backend"] == "llm" else t["marian_model"]


def brief_record(p: dict, pr: dict, plan: dict, en: list[str], zh: list[str], gist: dict, story: dict | None = None) -> dict:
    bi = lambda i: {"en": en[i], "zh": zh[i]} if i is not None and zh[i] else None  # noqa: E731
    lst = lambda ids: [x for x in (bi(i) for i in ids) if x]  # noqa: E731
    rec = {
        "id": p["id"], "t": p["t"], "ver": "mt", "gv": GV, "src": pr["source"], "model": mt_model_name(),
        "at": dt.date.today().isoformat(),
        "gist": gist,
        "about": {"en": plan.get("about_en", "")},
        "abs_zh": zh[plan["abs"]] if plan["abs"] is not None else "",
        "contrib": lst(plan["contrib"]),
        "method": {"title": plan["method"]["title"], "paras": lst(plan["method"]["paras"]),
                   "parts": lst(plan["method"]["parts"])},
        "concl": lst(plan["concl"]),
        "limits": lst(plan["limits"]),
    }
    if story:
        rec["story"], rec["sv"] = story, SV
    if any(plan.get("ctx", {}).values()):
        rec["ctx"] = plan["ctx"]
    if pr.get("arxiv"):
        rec["aid"] = pr["arxiv"]
    if pr.get("lite"):
        rec["lite"] = 1
    for key in ("fig", "teaser"):
        f = pr.get(key)
        if f and fig_srcs(f):
            rec[key] = {"num": f["num"], "cap": f["caption"], "imgs": fig_srcs(f),
                        "cap_zh": zh[plan[key]] if plan[key] is not None else ""}
    return rec


def _with_gists(mt, chunk: list[dict], plans: list[tuple[dict, list[str]]]):
    """翻译和故事线同时发给模型服务（服务端会排队），让 4 个并发槽一直有活干。"""
    items = []
    for p, (plan, en) in zip(chunk, plans):
        d = {"contrib": [en[i] for i in plan["contrib"] if i is not None],
             "method": {"paras": [en[i] for i in plan["method"]["paras"] if i is not None]},
             "concl": [en[i] for i in plan["concl"] if i is not None]}
        items.append((p["t"], p.get("ab") or plan.get("abs_en", ""), story_extra(plan.get("ctx") or {}, d)))
    with cf.ThreadPoolExecutor(1) as ex:
        fut = ex.submit(mt.stories, items)
        zh_all = mt.translate_papers([en for _, en in plans])
        return zh_all, fut.result()


def show(rec: dict, pr: dict | None = None):
    g = rec.get("gist") or {}
    log(f"-- {rec['t'][:90]}\n   来源 {rec['src']}  图 {(rec.get('fig') or {}).get('num')}  贡献点 {len(rec['contrib'])}  "
        f"方法段 {len(rec['method']['paras'])}  小节 {len(rec['method']['parts'])}  结论 {len(rec['concl'])}  局限 {len(rec['limits'])}")
    log(f"   [提炼] 〔{g.get('kind', '')}〕{g.get('task', '')} ｜ {g.get('core', '')} ｜ 亮点：{g.get('gain', '')}")
    st = rec.get("story")
    if st:
        c = rec.get("ctx") or {}
        log(f"   [故事线] 正文摘录：引言 {len(c.get('intro', []))} 段，实验 {len(c.get('exp', []))} 句")
        for k, n in (("hook", "记住它"), ("what", "做了什么"), ("claim", "主张"), ("prior", "前人"), ("gap", "问题")):
            log(f"     {n}：{st.get(k, '')}")
        for x in st.get("how", []):
            log(f"     方法·{x['h']}：{x['d']}")
        for x in st.get("proof", []):
            log(f"     证明·{x['h']}：{x['d']}")
    for x in rec["contrib"][:3]:
        log(f"   [贡献] {x['en'][:140]}\n          {x['zh'][:110]}")
    for x in rec["method"]["paras"][:1]:
        log(f"   [方法] {x['en'][:160]}\n          {x['zh'][:130]}")
    if rec["method"]["parts"]:
        log(f"   [小节] {' / '.join(x['zh'] + '(' + x['en'] + ')' for x in rec['method']['parts'][:6])}")
    if rec.get("fig"):
        log(f"   [图注] {rec['fig']['cap_zh'][:150]}")
    log(f"   [摘要] {rec['abs_zh'][:220]}")


def run_brief(doc: dict, todo: list[dict], dry_run: int, t_end: float, searches: int, lite: bool = False) -> int:
    """完整速览（取全文）或轻量速览（只有摘要翻译 + 提炼，不下载全文）。"""
    import mt

    done = 0
    stats: dict[str, int] = {}
    step = 8
    for k in range(0, len(todo), step):
        if time.time() > t_end:
            log(f"   到达时间上限，本次处理 {done} 篇，剩下的下次继续")
            break
        chunk = todo[k:k + step]
        t0 = time.time()
        if lite:
            preps = [{"text": "", "source": "abstract", "lite": 1, "fig": None, "teaser": None} for _ in chunk]
        else:
            for p in chunk:  # 会议论文没有 arXiv 链接：按标题找 arXiv 版（拿全文和原图）
                if not p.get("l", {}).get("arxiv") and searches > 0:
                    searches -= 1
                    aid = arxiv_by_title(p["t"])
                    time.sleep(3.1)
                    if aid:
                        p["_aid"] = aid
            with cf.ThreadPoolExecutor(BCFG["workers"]) as ex:
                preps = list(ex.map(prepare, chunk))
        t1 = time.time()
        plans = [brief_texts(p, pr) for p, pr in zip(chunk, preps)]
        zh_all, gs = _with_gists(mt, chunk, plans)
        n_seg = sum(len(en) for _, en in plans)
        t2 = time.time()
        for p, pr, (plan, en), zh, g in zip(chunk, preps, plans, zh_all, gs):
            if (en and not any(zh)) or not g:
                log("   翻译失败，跳过：", p["t"][:60])
                continue
            rec = brief_record(p, pr, plan, en, zh, mt.story_gist(g), g)
            stats[pr["source"]] = stats.get(pr["source"], 0) + 1
            if dry_run:
                show(rec, pr)
            else:
                prev = (load_json(digest_path(p["id"]), {}) or {}).get("insight") or {}
                if prev.get("text") and "insight" not in rec:
                    rec["insight"] = prev   # 轻量升级成完整：先留着旧洞察（不带 iv，稍后按全文重写），页面不出现空白
                save_json(digest_path(p["id"]), rec, indent=1)
            done += 1
        log(f"   {'轻量' if lite else '完整'}速览 {done}/{len(todo)}（取全文 {t1 - t0:.0f}s，翻译 {n_seg} 段 + 提炼 {len(chunk)} 篇 "
            f"{t2 - t1:.0f}s）{stats}\n      模型请求 {mt.stats_line()}")
    return done


def _items(d: dict):
    """一份旧速览里所有中英对照的条目（用于检查残留英文）。"""
    for key in ("contrib", "concl", "limits"):
        for x in d.get(key) or []:
            yield key, x, False
    m = d.get("method") or {}
    for x in m.get("paras") or []:
        yield "paras", x, False
    for x in m.get("parts") or []:
        yield "parts", x, True


def run_fix(papers: dict, olds: list[dict], dry_run: int, t_end: float) -> int:
    """旧速览按新规则补一遍：加提炼、去掉碎片、残留英文的重翻。"""
    import mt

    done = 0
    step = 8
    for k in range(0, len(olds), step):
        if time.time() > t_end:
            log(f"   到达时间上限，本次补了 {done} 篇旧速览")
            break
        chunk = olds[k:k + step]
        jobs: list[list[str]] = []
        refs: list[list] = []
        items = []
        for d in chunk:
            p = papers.get(d["id"]) or {}
            ab = p.get("ab", "")
            items.append((d["t"], ab))
            en, ref = [], []
            for key in ("contrib", "concl", "limits"):
                d[key] = [x for x in d.get(key) or [] if not junk(x.get("en", ""))]
            m = d.setdefault("method", {})
            m["paras"] = [x for x in m.get("paras") or [] if not junk(x.get("en", ""))]
            m["parts"] = [x for x in m.get("parts") or [] if not junk(x.get("en", ""), True)]
            for _, x, _t in _items(d):
                if mt.leftovers(x.get("zh", "")):
                    en.append(x["en"])
                    ref.append(x)
            for key in ("fig", "teaser"):
                f = d.get(key)
                if f and f.get("cap") and (not f.get("cap_zh") or mt.leftovers(f["cap_zh"])):
                    en.append(extract.clean(f["cap"]))
                    ref.append((f, "cap_zh"))
            if ab and (not d.get("abs_zh") or mt.leftovers(d["abs_zh"])):
                en.append(ab)
                ref.append((d, "abs_zh"))
            jobs.append(en)
            refs.append(ref)
        with cf.ThreadPoolExecutor(1) as ex:
            fut = ex.submit(mt.gists, items)
            zh_all = mt.translate_papers(jobs)
            gs = fut.result()
        for d, ref, zh, g in zip(chunk, refs, zh_all, gs):
            for r, z in zip(ref, zh):
                if not z:
                    continue
                if isinstance(r, tuple):
                    r[0][r[1]] = z
                else:
                    r["zh"] = z
            if not g:
                continue
            d["gist"] = g
            d["gv"] = GV
            ab_en = (d.get("about") or {}).get("en", "")
            d["about"] = {"en": ab_en}
            fn = d.pop("_file")
            if dry_run:
                show(d)
                log(f"   重翻 {len(ref)} 段")
            else:
                save_json(os.path.join(DIGEST_DIR, fn), d, indent=1)
            done += 1
        log(f"   旧速览补提炼 {done}/{len(olds)}，本批重翻 {sum(len(j) for j in jobs)} 段\n      模型请求 {mt.stats_line()}")
    return done


_AID = re.compile(r"arxiv\.org/(?:html|abs|pdf)/(\d{4}\.\d{4,5})")


def aid_of(d: dict, p: dict) -> str | None:
    if d.get("aid"):
        return d["aid"]
    for u in [(p.get("l") or {}).get("arxiv", "")] + [i for k in ("fig", "teaser") for i in ((d.get(k) or {}).get("imgs") or [])]:
        m = _AID.search(u or "")
        if m:
            return m.group(1)
    return None


def story_ctx(d: dict, p: dict) -> dict:
    """旧速览没存引言/实验摘录：有 arXiv 版就重新取一次 HTML 正文（不重新截图）。"""
    if "ctx" in d or d.get("src") == "abstract":
        return d.get("ctx") or {}
    aid = aid_of(d, p)
    ctx = {"intro": [], "exp": []}
    if aid:
        try:
            r = fetch_arxiv_html(aid)
            if r and len(r[0]) > 3000:
                secs = extract.sections(r[0])
                ctx = {"intro": extract.intro_bits(secs), "exp": extract.exp_bits(secs)}
                d["aid"] = aid
        except Exception as e:  # noqa: BLE001
            log("   arXiv 正文获取失败：", aid, str(e)[:80])
    d["ctx"] = ctx
    return ctx


def run_story(papers: dict, olds: list[dict], dry_run: int, t_end: float) -> int:
    """已有速览补「故事线」：做了什么 → 主张 → 前人 → 问题 → 方法 → 实验证明。"""
    import mt

    done = 0
    step = 8
    for k in range(0, len(olds), step):
        if time.time() > t_end:
            log(f"   到达时间上限，本次补了 {done} 篇故事线")
            break
        chunk = olds[k:k + step]
        t0 = time.time()
        with cf.ThreadPoolExecutor(BCFG["workers"]) as ex:
            ctxs = list(ex.map(lambda d: story_ctx(d, papers.get(d["id"]) or {}), chunk))
        items = [(d["t"], (papers.get(d["id"]) or {}).get("ab") or (d.get("about") or {}).get("en", ""),
                  story_extra(c, d)) for d, c in zip(chunk, ctxs)]
        t1 = time.time()
        sts = mt.stories(items)
        for d, st in zip(chunk, sts):
            if not st:
                continue
            d["story"], d["sv"] = st, SV
            d["gist"] = mt.story_gist(st)
            c = d.pop("ctx", None) or {}
            if c.get("intro") or c.get("exp"):
                d["ctx"] = c
            fn = d.pop("_file")
            if dry_run:
                show(d)
            else:
                save_json(os.path.join(DIGEST_DIR, fn), d, indent=1)
            done += 1
        log(f"   故事线 {done}/{len(olds)}（取正文 {t1 - t0:.0f}s，生成 {time.time() - t1:.0f}s）\n      模型请求 {mt.stats_line()}")
    return done


def insight_ctx(d: dict, p: dict) -> list[dict]:
    """作者自己点明洞察的候选句：有 arXiv 全文就从全文挑（结果存进 ctx.ins），否则从摘要和已存的作者原话里挑。"""
    c = d.get("ctx") or {}
    if "ins" in c:
        return c["ins"]
    aid = aid_of(d, p) if d.get("src") != "abstract" else None
    if aid:
        try:
            r = fetch_arxiv_html(aid)
            if r and len(r[0]) > 3000:
                secs = extract.sections(r[0])
                c = dict(c, ins=extract.insight_bits(secs))
                if not c.get("intro"):
                    c.update(intro=extract.intro_bits(secs), exp=extract.exp_bits(secs))
                d["ctx"], d["aid"] = c, aid
                return c["ins"]
        except Exception as e:  # noqa: BLE001
            log("   arXiv 正文获取失败：", aid, str(e)[:80])
    m = d.get("method") or {}
    texts = [("Abstract", p.get("ab") or (d.get("about") or {}).get("en", ""))]
    texts += [("Introduction", x) for x in c.get("intro", [])]
    texts += [("Contributions", x.get("en", "")) for x in d.get("contrib", [])]
    texts += [(m.get("title") or "Method", x.get("en", "")) for x in m.get("paras", [])]
    texts += [("Conclusion", x.get("en", "")) for x in d.get("concl", [])]
    return extract.insight_bits_text(texts)


def run_types(todo: list[dict], t_end: float) -> int:
    """只重判洞察的类型；没判出来的保留原来的类型，下次再试。"""
    import mt

    done = ok = 0
    for k in range(0, len(todo), 40):
        if time.time() > t_end:
            break
        chunk = todo[k:k + 40]
        t0 = time.time()
        for d, t in zip(chunk, mt.insight_types([d["insight"]["text"] for d in chunk])):
            done += 1
            if not t:
                continue
            d["insight"]["type"], d["tv"] = t, TV
            save_json(os.path.join(DIGEST_DIR, d["_file"]), {a: b for a, b in d.items() if a != "_file"}, indent=1)
            ok += 1
        log(f"   归类 {done}/{len(todo)}（成功 {ok}，{time.time() - t0:.0f}s）")
    return ok


def run_insight(papers: dict, todo: list[dict], dry_run: int, t_end: float) -> int:
    """慢慢补「关键洞察」：每次用剩下的时间做一批，新论文优先。"""
    import mt

    done = 0
    step = 8
    for k in range(0, len(todo), step):
        if time.time() > t_end:
            log(f"   到达时间上限，本次补了 {done} 篇洞察（还剩 {len(todo) - done}）")
            break
        chunk = todo[k:k + step]
        t0 = time.time()
        with cf.ThreadPoolExecutor(BCFG["workers"]) as ex:
            cands = list(ex.map(lambda d: insight_ctx(d, papers.get(d["id"]) or {}), chunk))
        items = [(d["t"], (papers.get(d["id"]) or {}).get("ab") or (d.get("about") or {}).get("en", ""), c, d.get("story") or {})
                 for d, c in zip(chunk, cands)]
        t1 = time.time()
        res = mt.insights(items)
        for d, ins, c in zip(chunk, res, cands):
            old = d.get("insight") or {}
            if (ins or {}).get("text") or not old.get("text"):   # 重写失败就保留旧的，不让已有的洞察消失
                d["insight"] = ins or {"text": ""}
            d["iv"] = IV
            if (ins or {}).get("type"):
                d["tv"] = TV
            fn = d.pop("_file")
            if dry_run:
                log(f"-- {d['t'][:90]}\n   [洞察] 候选原句 {len(c)}：" + " ｜ ".join(x["s"][:90] for x in c[:3]))
                if old.get("text"):
                    log(f"     旧：{old.get('type')} | {old['text']}")
                for key, n in (("type", "类型"), ("text", "洞察"), ("basis", "依据"), ("reuse", "可借鉴")):
                    log(f"     {n}：{d['insight'].get(key, '')}")
                q = d["insight"].get("quote")
                if q:
                    log(f"     原句（{q.get('sec')}）：{q['en'][:200]}\n           {q['zh'][:160]}")
            else:
                save_json(os.path.join(DIGEST_DIR, fn), d, indent=1)
            done += 1
        log(f"   洞察 {done}/{len(todo)}（取正文 {t1 - t0:.0f}s，生成 {time.time() - t1:.0f}s）\n      模型请求 {mt.stats_line()}")
    return done


def clean_figs(digests: dict):
    """删掉已经没有任何解读在用的截图（待取回批次里的保留）。"""
    used = {img for d in digests.values() for k in ("fig", "teaser") for img in (d.get(k) or {}).get("imgs", [])}
    for item in (load_json(PENDING, {}) or {}).get("items", {}).values():
        used.update(s for k in ("fig", "teaser") for s in fig_srcs(item.get(k)))
    if os.path.isdir(FIG_DIR):
        for fn in os.listdir(FIG_DIR):
            if f"figs/{fn}" not in used:
                os.remove(os.path.join(FIG_DIR, fn))


def free_run(doc: dict, digests: dict, args):
    """免费速览：① 旧速览补提炼 ② 没有速览的先做轻量版 ③ 轻量版按优先级升级成完整版。都受时间上限约束。"""
    import mt

    today = dt.date.today().isoformat()
    shard = None
    if args.shard:
        i, n = (int(x) for x in args.shard.split("/"))
        shard = lambda pid: zlib.crc32(pid.encode()) % n == i  # noqa: E731
    mine = (lambda pid: True) if shard is None else shard  # noqa: E731
    papers = {p["id"]: p for p in doc["papers"]}
    titles_done = {norm_title(d["t"]) for d in digests.values()}
    pri = lambda p: priority(p, today)  # noqa: E731

    olds = [d for d in digests.values() if d.get("ver") == "mt" and d.get("gv") != GV and mine(d["id"])]
    nost = [d for d in digests.values() if d.get("ver") == "mt" and d.get("sv") != SV and d.get("gv") == GV and mine(d["id"])]
    nost.sort(key=lambda d: pri(papers[d["id"]]) if d["id"] in papers else -1, reverse=True)
    olds.sort(key=lambda d: pri(papers[d["id"]]) if d["id"] in papers else -1, reverse=True)
    new = [p for p in doc["papers"] if p["id"] not in digests and norm_title(p["t"]) not in titles_done and mine(p["id"])]
    new.sort(key=pri, reverse=True)
    ups = [papers[d["id"]] for d in digests.values() if d.get("lite") and d["id"] in papers and mine(d["id"])]
    ups.sort(key=pri, reverse=True)
    noins = [d for d in digests.values() if d.get("ver") == "mt" and d.get("sv") == SV and d.get("iv") != IV and mine(d["id"])]
    if args.dry_run:  # 测试：已有洞察的也重写，方便和旧的对比
        noins = [d for d in digests.values() if d.get("ver") == "mt" and d.get("sv") == SV and mine(d["id"])]
    # 还没有洞察的先写，再按新规则重写旧的
    noins.sort(key=lambda d: (not (d.get("insight") or {}).get("text"), pri(papers[d["id"]]) if d["id"] in papers else -1), reverse=True)
    log(f"== 免费速览{' 分片 ' + args.shard if args.shard else ''}：旧速览待补 {len(olds)}，没有速览 {len(new)}，"
        f"轻量待升级 {len(ups)}，待写故事线 {len(nost)}，待写洞察 {len(noins)}（已有 {len(digests)} 篇）")

    if args.dry_run:  # 测试：会议论文（按标题找全文）和 arXiv 各一半做完整速览，再补 3 篇旧速览
        a = [p for p in new if p["l"].get("arxiv")][: (args.dry_run + 1) // 2]
        b = [p for p in new if not p["l"].get("arxiv") and p["src"] != "arxiv"][: args.dry_run // 2]
        new, ups, olds = [], a + b, olds[:3]
        nost = nost[: args.dry_run]
        noins = noins[:: max(1, len(noins) // args.dry_run)][: args.dry_run]  # 均匀抽样
    if args.minutes:
        BCFG["time_budget_min"] = args.minutes
    if config.TRANSLATE["backend"] == "llm" and not mt.wait_server():
        log("== 翻译服务（llama-server）没有启动，跳过速览")
        return
    t_end = time.time() + BCFG["time_budget_min"] * 60
    searches = BCFG["arxiv_title_search"] if shard is None else BCFG.get("arxiv_title_search_shard", 30)
    if shard is not None:
        BCFG["workers"] = BCFG.get("workers_shard", 2)
    if olds:
        run_fix(papers, olds, args.dry_run, t_end)
    if new and time.time() < t_end:
        run_brief(doc, new[: args.limit or BCFG["per_run"]], args.dry_run, t_end, 0, lite=True)
    if nost and time.time() < t_end:
        run_story(papers, nost, args.dry_run, t_end)
    if ups and time.time() < t_end:
        run_brief(doc, ups[: args.limit or BCFG["per_run"]], args.dry_run, t_end, searches)
    noty = [d for d in digests.values() if d.get("iv") == IV and d.get("tv") != TV and (d.get("insight") or {}).get("text") and mine(d["id"])]
    if noty and not args.dry_run and time.time() < t_end:
        run_types(noty, t_end)
    if noins and time.time() < t_end:
        run_insight(papers, noins, args.dry_run, t_end)
    if args.dry_run or shard is not None:
        return
    digests = load_digests()
    n = annotate(doc, digests)
    save_doc(doc)
    clean_figs(digests)
    log(f"== papers.json 中 {n} 篇有速览")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", type=int, default=0, help="不调用模型，测试 N 篇的正文/截图提取")
    ap.add_argument("--limit", type=int, default=None, help="覆盖 per_run")
    ap.add_argument("--minutes", type=float, default=None, help="速览最多花多少分钟（覆盖 BRIEF.time_budget_min）")
    ap.add_argument("--shard", default=None, help="i/N：只处理第 i 份（多台机器并行），不写 papers.json")
    ap.add_argument("--annotate-only", action="store_true", help="只把 data/digest 合并回 papers.json")
    args = ap.parse_args()

    doc = load_doc()
    if not doc:
        log("没有 data/papers.json")
        return
    digests = load_digests()
    if args.annotate_only:
        n = annotate(doc, digests)
        save_doc(doc)
        clean_figs(digests)
        log(f"== 合并完成：papers.json 中 {n} 篇有速览（其中完整 {sum(1 for d in digests.values() if not d.get('lite'))}）")
        return
    if not CFG.get("enabled"):
        free_run(doc, digests, args)
        return
    papers = {p["id"]: p for p in doc["papers"]}
    titles_done = {norm_title(d["t"]) for d in digests.values()}
    key = os.environ.get("ANTHROPIC_API_KEY") if CFG.get("enabled") else None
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
                    store_digest(p, d, item.get("fig"), item.get("source", ""), item.get("teaser"))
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
        if not CFG.get("enabled"):
            log("== 解读功能已关闭（config.DIGEST.enabled），不调用 API")
        elif not key:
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
                t = pr.get("teaser")
                if t:
                    log(f"   Figure 1: {t['caption'][:100]}  {fig_srcs(t)}")
                for u in fig_srcs(fig)[:1]:
                    if u.startswith("http"):
                        try:
                            get(u, timeout=30, tries=1)
                            log("   原图地址可以访问")
                        except Exception as e:  # noqa: BLE001
                            log("   原图地址打不开:", e)
                    else:
                        import base64
                        import pymupdf
                        pix = pymupdf.Pixmap(os.path.join(ROOT, u))
                        while pix.width > 700:
                            pix.shrink(1)
                        log("   THUMB " + u + " " + base64.b64encode(pix.tobytes("jpeg", jpg_quality=60)).decode())
                params = build_params(p, pr)
                imgs = [c for c in params["messages"][0]["content"] if c["type"] == "image"]
                log(f"   送给模型的图片 {len(imgs)} 张，约 {sum(len(c['source']['data']) for c in imgs) // 1365} KB")
                log("   正文开头: " + pr["text"][:300].replace("\n", " | "))
            return

        # ---- 4. 调用模型
        reqs = [(p, pr, build_params(p, pr)) for p, pr in zip(todo, preps)]
        if CFG["use_batch"]:
            batch = client.messages.batches.create(
                requests=[{"custom_id": custom_id(p["id"]), "params": params} for p, _, params in reqs])
            save_json(PENDING, {
                "batch_id": batch.id, "submitted": dt.datetime.now(dt.timezone.utc).isoformat(),
                "items": {custom_id(p["id"]): {"id": p["id"], "fig": pr["fig"], "teaser": pr.get("teaser"),
                                               "source": pr["source"],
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
                        store_digest(p, d, pr["fig"], pr["source"], pr.get("teaser"))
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
    if not args.dry_run:
        clean_figs(digests)
    log(f"== papers.json 中 {n} 篇有解读")


if __name__ == "__main__":
    main()
