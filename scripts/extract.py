"""从论文正文里摘出作者自己写的关键段落（不需要大模型）：
一句话、贡献点、方法开头、方法小节标题、结论、局限。

输入是带标题标记的纯文本：「# 标题」「## 章节」「### 小节」，列表项以「- 」开头，段落之间空行。
arXiv HTML 由 digest.ArxivHTML 生成；PDF 由 pdf_to_text() 生成（尽力而为）。
"""
from __future__ import annotations

import re

# ------------------------------------------------------------------ 分章节
def sections(text: str) -> list[dict]:
    """→ [{lvl, title, paras: [str], items: [str]}]，items 是列表项（同时也按顺序放在 paras 里，前缀 "- "）。"""
    out = [{"lvl": 0, "title": "", "paras": []}]
    for raw in re.split(r"\n\s*\n|\n(?=- )|\n(?=#)", text):
        blk = raw.strip()
        if not blk:
            continue
        m = re.match(r"^(#{1,3}) (.*)", blk)
        if m:
            title, rest = (m.group(2).split("\n", 1) + [""])[:2]
            out.append({"lvl": len(m.group(1)), "title": title.strip(), "paras": []})
            blk = rest.strip()
            if not blk:
                continue
        out[-1]["paras"].append(re.sub(r"\s*\n\s*", " ", blk))
    return out


def _bare(title: str) -> str:
    """去掉章节号：「3.1 Ray Embedding」→「ray embedding」。"""
    return re.sub(r"^[\dIVXivx]+(\.\d+)*\.?\s+|^[A-Z]\.\s+", "", title).strip().lower()


INTRO = re.compile(r"^introduction\b")
METHOD = re.compile(r"\b(method|methods|methodology|approach|our (model|framework|method|approach)|proposed|framework|"
                    r"architecture|model|pipeline|overview)\b")
NOT_METHOD = re.compile(r"\b(related|background|preliminar|experiment|evaluation|result|conclusion|discussion|"
                        r"ablation|limitation|introduction|dataset|benchmark setup|implementation details|appendix|"
                        r"supplementary|acknowledg|reference)\b")
CONCL = re.compile(r"\b(conclusions?|concluding|summary|discussion)\b")
LIMIT = re.compile(r"\blimitations?\b")


def _section_body(secs: list[dict], i: int) -> list[dict]:
    """第 i 个章节及它下面的小节。"""
    lvl = secs[i]["lvl"]
    j = i + 1
    while j < len(secs) and secs[j]["lvl"] > lvl:
        j += 1
    return secs[i:j]


def find(secs: list[dict], rx, exclude=None, lvl=2):
    for i, s in enumerate(secs):
        if s["lvl"] == lvl and rx.search(_bare(s["title"])) and not (exclude and exclude.search(_bare(s["title"]))):
            return i
    return None


# ------------------------------------------------------------------ 清理成适合翻译的句子
_TEX = {"\\times": "×", "\\cdot": "·", "\\sim": "~", "\\approx": "≈", "\\leq": "≤", "\\geq": "≥", "\\le": "≤",
        "\\ge": "≥", "\\pm": "±", "\\%": "%", "\\rightarrow": "→", "\\to": "→", "\\infty": "∞", "\\times$": "×$"}


def clean(t: str) -> str:
    t = re.sub(r"\s*(?:††|\u2020\u2020|\\dagger\\dagger).*$", "", t, flags=re.S)  # Meta 等模板的「††Date / Contact」元信息
    for k in sorted(_TEX, key=len, reverse=True):
        t = t.replace(k + " ", _TEX[k]) if k not in ("\\%", "\\infty") else t
        t = t.replace(k, _TEX[k])
    t = re.sub(r"(?<=[a-z]{2}[.;:])(?=[A-Z][a-z])", " ", t)  # 「rollouts.To」→「rollouts. To」
    t = re.sub(r"\s*\[(\d+(\s*[,–-]\s*\d+)*)\]", "", t)                       # [12] [3, 5] [7–9]
    t = re.sub(r"\s*\((?:[A-Z][\w'-]+(?: et al\.)?(?: and [A-Z][\w'-]+)?,? \d{4}[a-z]?;?\s*)+\)", "", t)  # (Smith et al., 2024)
    t = re.sub(r"\$\\(?:math\w+|text\w*|operatorname)\{([^{}]*)\}\$", r"\1", t)
    t = re.sub(r"\$([^$]{1,40})\$", lambda m: re.sub(r"\\(?:math\w+|text\w*|bm|boldsymbol)\{([^{}]*)\}", r"\1", m.group(1))
               .replace("\\", "").replace("{", "").replace("}", "").replace("^", "").strip(), t)
    t = re.sub(r"\$[^$]{40,}\$", "", t)      # 长公式直接去掉
    t = re.sub(r"\s+([,.;:)])", r"\1", t)
    t = re.sub(r"\(\s*\)", "", t)
    return re.sub(r"\s{2,}", " ", t).strip()


_ABBR = r"(?<!\be\.g)(?<!\bi\.e)(?<!\bet al)(?<!\bFig)(?<!\bEq)(?<!\bSec)(?<!\bTab)(?<!\bvs)(?<!\bcf)(?<!\betc)(?<!\bapprox)"


def sentences(t: str) -> list[str]:
    parts = re.split(_ABBR + r"(?<=[.!?])\s+(?=[A-Z(\"“])", t)
    return [p.strip() for p in parts if len(p.strip()) > 2]


def cap_len(paras: list[str], limit: int) -> list[str]:
    """按句子截到 limit 个字符以内（至少保留第一句）。"""
    out, n = [], 0
    for p in paras:
        keep = []
        for s in sentences(p):
            if n + len(s) > limit and (out or keep):
                break
            keep.append(s)
            n += len(s) + 1
        if keep:
            out.append(" ".join(keep))
        if n >= limit:
            break
    return out


# ------------------------------------------------------------------ 各部分
CONTRIB_LEAD = re.compile(r"\b(contributions?|we summari[sz]e|in summary|to summari[sz]e|main (?:idea|novelt)|"
                          r"key (?:contributions?|insights?|ideas?)|our work (?:makes|offers))\b", re.I)


def contributions(secs: list[dict]) -> list[str]:
    i = find(secs, INTRO)
    if i is None:
        return []
    paras = [p for s in _section_body(secs, i) for p in s["paras"]]
    # 1) 「贡献如下：」后面的列表
    for k, p in enumerate(paras):
        if not p.startswith("- ") and CONTRIB_LEAD.search(p):
            items = []
            for q in paras[k + 1:]:
                if q.startswith("- "):
                    items.append(q[2:])
                elif items:
                    break
                else:
                    break
            if len(items) >= 2:
                return [clean(x) for x in items[:6]]
            # 2) 同一段里 (1)… (2)… / First, … Second, …
            seg = p[CONTRIB_LEAD.search(p).start():]
            parts = re.split(r"\s*\((?:\d|i{1,3}|iv|v)\)\s*|\s*(?:First|Second|Third|Fourth|Finally|Lastly),\s+", seg)
            parts = [x.strip(" ;,.") for x in parts[1:] if len(x.strip()) > 25]
            if len(parts) >= 2:
                return [clean(x) + "." for x in parts[:6]]
    # 3) 引言里任意一个列表（多半就是贡献）
    items = [p[2:] for p in paras if p.startswith("- ")]
    if 2 <= len(items) <= 6 and all(len(x) > 30 for x in items):
        return [clean(x) for x in items]
    # 4) 退而求其次：引言里「We propose/introduce …」开头的句子
    out = []
    for p in paras:
        for s in sentences(p):
            if re.match(r"(?:In this (?:paper|work),?\s+)?(?:we|We) (?:propose|introduce|present|develop|design|devise)\b", s):
                out.append(clean(s))
    return out[:4]


def method(secs: list[dict]) -> dict:
    """方法章节的开头（总览）和它的小节标题（各模块）。"""
    i = find(secs, METHOD, NOT_METHOD)
    if i is None:  # 有的论文直接用方法名当章节标题：取引言/相关工作之后的第一个非实验章节
        seen_intro = False
        for k, s in enumerate(secs):
            if s["lvl"] != 2:
                continue
            b = _bare(s["title"])
            if INTRO.search(b) or re.search(r"\brelated|background|preliminar", b):
                seen_intro = True
                continue
            if seen_intro and not NOT_METHOD.search(b):
                i = k
                break
    if i is None:
        return {}
    body = _section_body(secs, i)
    head = [p for p in body[0]["paras"] if not p.startswith("- ")]
    if not head and len(body) > 1:  # 章节开头没有总览段，就用第一个小节的开头
        head = [p for p in body[1]["paras"] if not p.startswith("- ")][:1]
    parts = [re.sub(r"^[\d.]+\s+", "", s["title"]) for s in body[1:] if s["lvl"] == 3][:8]
    return {"title": re.sub(r"^[\dIVX.]+\s+", "", secs[i]["title"]),
            "paras": cap_len([clean(p) for p in head], 800),
            "parts": [clean(x) for x in parts if 2 < len(x) < 90]}


def conclusion(secs: list[dict]) -> list[str]:
    i = find(secs, CONCL)
    if i is None:
        return []
    paras = [clean(p.lstrip("- ")) for p in secs[i]["paras"]]
    return cap_len(paras, 500)


def limitations(secs: list[dict]) -> list[str]:
    out = []
    i = find(secs, LIMIT, lvl=2)
    if i is None:
        i = find(secs, LIMIT, lvl=3)
    if i is not None:
        out = cap_len([clean(p.lstrip("- ")) for p in secs[i]["paras"] if len(p.split()) >= 6], 500)
    if not out:  # 结论里提到 limitation / future work 的句子
        j = find(secs, CONCL)
        if j is not None:
            for p in secs[j]["paras"]:
                for s in sentences(p):
                    if re.search(r"\blimitation|\bfail|\bcannot\b|\bfuture work\b|\bremains? (?:challenging|open)", s, re.I):
                        out.append(clean(s))
    return out[:3]


_PRIOR = re.compile(r"\b(however|existing|prior|previous|current(?:ly)?|conventional|typical(?:ly)?|most (?:methods|approaches|works)|"
                    r"limitation|fail|struggle|suffer|challeng|bottleneck|unlike|in contrast|"
                    r"key (?:idea|insight|observation)|we (?:argue|observe|hypothesi[sz]e|find|show|claim|posit|identify|reveal))", re.I)
EXPER = re.compile(r"\b(experiments?|evaluation|results?|comparisons?|benchmarks?)\b")
_RESULT = re.compile(r"\b(outperform|surpass|improv|achiev|state-of-the-art|sota|gain|reduc|better|faster|exceed|beats?)\w*", re.I)


def intro_bits(secs: list[dict], limit: int = 1800) -> list[str]:
    """引言里讲「前人怎么做、卡在哪、作者的观点」的段落（第一段 + 带转折/批评/主张词的段落）。"""
    i = find(secs, INTRO)
    if i is None:
        return []
    paras = [clean(p) for s in _section_body(secs, i) for p in s["paras"] if not p.startswith("- ") and len(p.split()) > 15]
    if not paras:
        return []
    keep = [paras[0]] + [p for p in paras[1:] if _PRIOR.search(p) and not CONTRIB_LEAD.search(p)]
    return cap_len(keep, limit)


def exp_bits(secs: list[dict], limit: int = 900) -> list[str]:
    """实验章节里带数字的结论句（和谁比、好多少）。"""
    i = find(secs, EXPER, re.compile(r"\bsetup|implementation|related"))
    if i is None:
        return []
    out, n = [], 0
    for s in _section_body(secs, i):
        for p in s["paras"]:
            for x in sentences(clean(p.lstrip("- "))):
                if re.search(r"\d", x) and _RESULT.search(x) and 40 < len(x) < 400:
                    if n + len(x) > limit:
                        return out
                    out.append(x)
                    n += len(x) + 1
    return out


# 作者自己点明「洞察」的句子：key insight / we observe that / surprisingly …（分数越高越像洞察）
_INS = [
    (5, re.compile(r"\b(?:key|core|central|main|crucial|simple|fundamental) (?:insight|observation|idea|intuition|finding|takeaway)s?\b|"
                   r"\bour (?:core |main |key )?(?:insight|intuition|observation|hypothesis)\b|\bthe crux\b|"
                   r"\bwe (?:make|draw) (?:the|a|an) (?:key |crucial |simple |surprising )?(?:observation|insight)", re.I)),
    (4, re.compile(r"\bwe (?:empirically |first )?(?:observe|find|found|notice|discover|identify|reveal|uncover)\b|"
                   r"\bsurprising(?:ly)?\b|\bcounter-?intuitive(?:ly)?\b|\binteresting(?:ly)?\b|\bremarkabl[ey]\b", re.I)),
    (3, re.compile(r"\b(?:motivated|inspired) by (?:this|these|the|our|such) (?:observation|finding|insight|fact|analysis)s?|"
                   r"\bwe (?:hypothesi[sz]e|argue|conjecture|posit|contend|believe) that\b|\bit turns out\b|"
                   r"\b(?:root|real|underlying|fundamental) (?:cause|reason|problem|issue)\b|\bis (?:not|neither) (?:necessary|needed|required)\b", re.I)),
    (2, re.compile(r"\bthis (?:suggests|indicates|implies|reveals|shows|means) that\b|\b(?:crucially|importantly|notably)\b|"
                   r"\bin fact\b|\bthe reason (?:is|why)\b|\bwe show that\b|\brather than\b|\binstead of\b", re.I)),
]
NOT_INS = re.compile(r"\b(related|reference|acknowledg|appendix|supplementar|implementation details?|broader impact|ethic)", re.I)


def ins_score(s: str) -> int:
    sc = next((w for w, rx in _INS if rx.search(s)), 0)
    if sc and sc < 5 and re.search(r"\b(?:we (?:propose|introduce|present)|outperform|state-of-the-art|sota)\b", s, re.I):
        sc -= 2  # 「我们提出 / 超过 SOTA」是贡献和结果，不是洞察
    return sc


def insight_bits(secs: list[dict], limit: int = 1500, k: int = 8) -> list[dict]:
    """全文里最像「作者的洞察」的句子 → [{s, sec}]，按原文顺序，引言和分析章节优先。"""
    cands, cur = [], ""
    for i, sec in enumerate(secs):
        if sec["lvl"] <= 2:
            cur = sec["title"] if sec["lvl"] == 2 else "Abstract"   # 一级标题是论文名，下面是摘要
        if NOT_INS.search(_bare(cur)) or NOT_INS.search(_bare(sec["title"])):
            continue
        for p in sec["paras"]:
            for x in sentences(clean(p.lstrip("- "))):
                sc = ins_score(x)
                if sc >= 2 and 40 < len(x) < 420 and not re.search(r"x00[0-9A-F]{2}|\ufffd|\(cid:\d+\)", x):
                    bonus = 1 if INTRO.search(_bare(cur)) or re.search(r"analys|motivat|observ|insight|discussion|why", _bare(sec["title"])) else 0
                    cands.append((sc + bonus, len(cands), x, re.sub(r"^(?:\d+|[IVX]+)(?:\.\d+)*\.?\s+", "", cur)[:40]))
    top = sorted(cands, key=lambda c: (-c[0], c[1]))
    out, n = [], 0
    for c in top:
        if len(out) >= k or n + len(c[2]) > limit:
            break
        out.append(c)
        n += len(c[2])
    return [{"s": c[2], "sec": c[3]} for c in sorted(out, key=lambda c: c[1])]


def insight_bits_text(texts: list[tuple[str, str]], k: int = 6) -> list[dict]:
    """没有全文时：从摘要 / 作者原话里挑（[(章节名, 文本)]）。"""
    secs = [{"lvl": 2, "title": t, "paras": [x]} for t, x in texts if x]
    return insight_bits(secs, k=k)


def one_liner(abstract: str) -> str:
    """摘要里说「我们提出了什么」的那一句。"""
    ss = sentences(clean(abstract))
    for s in ss:
        if re.search(r"\b(?:we|We) (?:propose|introduce|present|develop|design|devise|build|contribute|study|"
                     r"investigate|show|explore|address)\b|\bthis (?:paper|work)\b", s):
            return s
    return ss[0] if ss else ""


def abstract_of(secs: list[dict]) -> str:
    """全文里的摘要（比会议网站上复制粘贴的摘要干净）。"""
    for s in secs[:6]:
        if re.match(r"^abstract\b", _bare(s["title"])):
            t = " ".join(p for p in s["paras"] if not p.startswith("- "))
            return t if len(t) > 300 else ""
    return ""


def extract(text: str, abstract: str) -> dict:
    secs = sections(text) if text else []
    abstract = abstract_of(secs) or abstract
    return {
        "abstract": clean(abstract),
        "about": one_liner(abstract),
        "contrib": contributions(secs) if secs else [],
        "method": method(secs) if secs else {},
        "concl": conclusion(secs) if secs else [],
        "limits": limitations(secs) if secs else [],
        "intro": intro_bits(secs) if secs else [],
        "exp": exp_bits(secs) if secs else [],
        "ins": insight_bits(secs) if secs else [],
    }


# ------------------------------------------------------------------ PDF → 带标题的文本
HEAD_RE = re.compile(r"^((?:\d{1,2}|[IVX]{1,4})(?:\.\d{1,2}){0,2})\.?\s+([A-Z][A-Za-z0-9 ,:&'()/-]{2,70})$")
AFFIL_RE = re.compile(r",|Universit|Institut|Laborator|\bLab\b|College|School|Academy|Department|Inc\b|Ltd|Research|China|USA|Germany|Korea|Japan|@")
NUM_RE = re.compile(r"^((?:\d{1,2}|[IVX]{1,4})(?:\.\d{1,2}){0,2})\.?$")
TITLE_RE = re.compile(r"^[A-Z][A-Za-z0-9 ,:&'()/-]{2,70}$")
NAMED_RE = re.compile(r"^(Introduction|Related Works?|Background|Preliminar(?:y|ies)|Methods?|Methodology|Approach|"
                      r"Proposed Method|Our Method|Experiments?|Experimental Results|Results|Discussion|"
                      r"Limitations?(?: and Future Work)?|Conclusions?(?: and Future Work)?|Abstract|References|Acknowledg\w+)\.?$", re.I)


def pdf_to_text(doc, max_pages: int = 14) -> str:
    """用 PyMuPDF 的文本块拼出「## 章节 / ### 小节 / - 列表项 / 段落」格式。"""
    out = []
    pending = None  # 单独成块的章节编号（如「3」），和下一块的标题拼起来
    for i, page in enumerate(doc):
        if i >= max_pages:
            break
        H = page.rect.height
        for b in page.get_text("blocks"):
            if b[6] != 0:  # 图片块
                continue
            if b[1] < H * 0.06 or b[3] > H * 0.95:  # 页眉、页脚、页码
                continue
            raw = b[4].strip()
            if not raw:
                continue
            lines = [l.strip() for l in raw.split("\n") if l.strip()]
            if pending and TITLE_RE.match(lines[0]):
                lines[0] = f"{pending} {lines[0]}"
            pending = None
            if len(lines) == 1 and NUM_RE.match(lines[0]):
                pending = lines[0].rstrip(".")
                continue
            if len(lines) > 1 and NUM_RE.match(lines[0]) and TITLE_RE.match(lines[1]):  # 「1」「Introduction」分两行
                lines = [f"{lines[0].rstrip('.')} {lines[1]}"] + lines[2:]
            first = lines[0]
            m = HEAD_RE.match(first)
            named = NAMED_RE.match(first)
            if named and first.lower().startswith("references"):
                return "\n\n".join(out)
            if m and AFFIL_RE.search(first):  # 「1 AI Thrust, HKUST (Guangzhou), China」是作者单位
                m = None
            if m and len(first) < 80 and not first.endswith("."):
                lvl = "###" if "." in m.group(1) else "##"
                out.append(f"{lvl} {first}")
                lines = lines[1:]
                if not lines:
                    continue
            elif named:
                out.append(f"## {first.rstrip('.')}")
                lines = lines[1:]
                if not lines:
                    continue
            bullet = re.compile(r"^[•●▪◦–-]\s+")
            if sum(1 for l in lines if bullet.match(l)) >= 2:  # 一个块里按行首符号分成多个列表项
                items, cur = [], []
                for l in lines:
                    if bullet.match(l) and cur:
                        items.append(" ".join(cur)); cur = []
                    cur.append(l)
                items.append(" ".join(cur))
                for x in items:
                    x = re.sub(r"(\w)- (\w)", r"\1\2", x)
                    out.append("- " + bullet.sub("", x) if bullet.match(x) else x)
                continue
            txt = " ".join(lines)
            txt = re.sub(r"(\w)- (\w)", r"\1\2", txt)  # 行尾连字符
            # 一个块里的多个 • 列表项拆开
            items = [x.strip() for x in re.split(r"\s*[•●▪◦]\s+", txt)]
            if len(items) > 1:
                if items[0]:
                    out.append(items[0])
                out.extend("- " + x for x in items[1:] if x)
            elif re.match(r"^[–-]\s+\S", txt):
                out.append("- " + txt[2:])
            else:
                out.append(txt)
    return "\n\n".join(out)
