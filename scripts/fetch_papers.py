#!/usr/bin/env python3
"""抓取顶会已发表论文 + arXiv 最新论文，按主题分类后写入 data/papers.json。

只用 Python 标准库。数据来源：
  - CVF Open Access（CVPR / ICCV / WACV 的论文列表、PDF、摘要）
  - 会议官网的录用数据（ICLR / NeurIPS / ICML / ECCV，以及 CVPR/ICCV 的 Oral/Highlight 状态）
  - arXiv API（每日最新预印本，并从作者评论里识别「已录用 XXX」）

会议论文和摘要缓存在 cache/ 下（gzip），只下载一次；之后每次运行只用缓存重新分类，
所以改 scripts/config.py 里的关键词也会马上对所有论文生效。

用法：
  python scripts/fetch_papers.py              # 正常运行
  python scripts/fetch_papers.py --offline    # 不联网，只用缓存重新分类（调关键词时用）
  python scripts/fetch_papers.py --only arxiv # 只跑某个来源：arxiv 或会议 key（如 CVPR2026）
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime as dt
import gzip
import html
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data", "papers.json")
CACHE = os.path.join(ROOT, "cache")
UA = "Mozilla/5.0 (compatible; paper-feed/1.0; personal reading list)"
TODAY = dt.date.today().isoformat()


def log(*a):
    print(*a, flush=True)


# ------------------------------------------------------------------ HTTP
def get(url: str, *, tries: int = 4, timeout: int = 90) -> bytes:
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (400, 401, 403, 404, 410):
                raise
            time.sleep(min(60, 4 * 2 ** i))
        except Exception as e:  # noqa: BLE001 - 各种网络错误都重试
            last = e
            time.sleep(min(60, 4 * 2 ** i))
    raise RuntimeError(f"GET failed after {tries} tries: {url}: {last}")


def get_text(url: str, **kw) -> str:
    return get(url, **kw).decode("utf-8", "replace")


# ------------------------------------------------------------------ cache
def cache_path(key: str) -> str:
    return os.path.join(CACHE, f"{key}.json.gz")


def load_cache(key: str):
    p = cache_path(key)
    if not os.path.exists(p):
        return None
    with gzip.open(p, "rt", encoding="utf-8") as f:
        return json.load(f)


def save_cache(key: str, obj) -> None:
    os.makedirs(CACHE, exist_ok=True)
    data = json.dumps(obj, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    # mtime=0：内容不变时文件也不变，避免每天产生无意义的提交
    with open(cache_path(key), "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as gz:
        gz.write(data)


# ------------------------------------------------------------------ text helpers
TAG_RE = re.compile(r"<[^>]+>")
WS_RE = re.compile(r"\s+")


def clean(s) -> str:
    if not s:
        return ""
    return WS_RE.sub(" ", html.unescape(TAG_RE.sub(" ", str(s)))).strip()


def norm_title(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", t.lower())


GITHUB_RE = re.compile(r"https?://(?:www\.)?github\.com/[\w.-]+/[\w.-]+", re.I)
URL_RE = re.compile(r"https?://[^\s,;)\]}>\"'\\]+", re.I)


def find_code(*texts) -> str | None:
    for t in texts:
        m = GITHUB_RE.search(t or "")
        if m:
            return m.group(0).rstrip(".")
    return None


def find_page(*texts) -> str | None:
    for t in texts:
        for m in URL_RE.finditer(t or ""):
            u = m.group(0).rstrip(".")
            if "github.com" in u or "arxiv.org" in u:
                continue
            if "github.io" in u or "project" in u.lower() or "huggingface.co" in u or "sites.google" in u:
                return u
    return None


# ------------------------------------------------------------------ classification
TOPIC_RULES = {k: (t["threshold"], [(re.compile(p, re.I), w) for p, w in t["rules"]])
               for k, t in config.TOPICS.items()}
SUBTAG_RULES = {k: [(name, re.compile(p, re.I)) for name, p in v] for k, v in config.SUBTAGS.items()}
VISION_GATE = re.compile(config.VISION_GATE, re.I)
VISION_AREA = re.compile(config.VISION_AREA, re.I)
VISION_ABSTRACT = re.compile(config.VISION_ABSTRACT, re.I)


def vision_related(title: str, abstract: str, area: str) -> bool:
    return bool(VISION_AREA.search(area or "") or VISION_GATE.search(title)
                or len(VISION_ABSTRACT.findall(abstract or "")) >= 3)


def classify(title: str, abstract: str, keywords: str = "", cv_venue: bool = True, area: str = ""):
    """返回 (主题列表, 细分标签列表, 分数)。"""
    body = f"{abstract} {keywords}"
    topics, scores = [], {}
    for k, (threshold, rules) in TOPIC_RULES.items():
        s = 0
        for rx, w in rules:
            if rx.search(title):
                s += 3 * w
            s += w * min(len(rx.findall(body)), 2)
        if s >= threshold:
            if k in ("mllm", "world") and not cv_venue and not vision_related(title, abstract, area):
                continue
            topics.append(k)
            scores[k] = s
    full = f"{title} {body}"
    subtags = [f"{k}:{name}" for k in topics for name, rx in SUBTAG_RULES.get(k, []) if rx.search(full)]
    return topics, subtags, max(scores.values()) if scores else 0


def is_candidate(title: str, extra: str, cv_venue: bool) -> bool:
    """没有摘要的论文是否值得去抓摘要。视觉会议全抓；ML 会议只抓和视觉沾边的。"""
    if cv_venue:
        return True
    if classify(title, extra)[0]:
        return True
    return bool(VISION_GATE.search(title) or VISION_AREA.search(extra))


# ------------------------------------------------------------------ CVF (CVPR / ICCV / WACV)
CVF = "https://openaccess.thecvf.com"


def cvf_list(key: str):
    page = get_text(f"{CVF}/{key}?day=all", timeout=240)
    out = []
    for chunk in page.split('<dt class="ptitle">')[1:]:
        m = re.search(r'<a href="([^"]+)">(.*?)</a>', chunk, re.S)
        if not m:
            continue
        pdf = re.search(r'href="([^"]+_paper\.pdf)"', chunk)
        arx = re.search(r'href="(https?://arxiv\.org/abs/[^"]+)"', chunk)
        out.append({
            "title": clean(m.group(2)),
            "authors": [html.unescape(a) for a in re.findall(r'name="query_author" value="([^"]*)"', chunk)],
            "page": CVF + m.group(1),
            "pdf": CVF + pdf.group(1) if pdf else None,
            "arxiv": arx.group(1).replace("http://", "https://") if arx else None,
        })
    return out


def cvf_abstract(url: str) -> str:
    page = get_text(url, tries=3, timeout=60)
    m = re.search(r'<div id="abstract"[^>]*>(.*?)</div>', page, re.S)
    return clean(m.group(1)) if m else ""


# ------------------------------------------------------------------ 会议官网（virtual site）
def virtual_list(base: str, slug: str):
    url = f"{base}/static/virtual/data/{slug}-orals-posters.json"
    results, pages = [], 0
    while url and pages < 60:
        try:
            d = json.loads(get_text(url, timeout=240))
        except Exception as e:  # noqa: BLE001
            if not results:
                raise
            log(f"   官网分页中断（已取得 {len(results)} 条）: {e}")
            break
        results += d.get("results") or []
        url = d.get("next")
        if url:
            url = url.replace("http://", "https://")
            time.sleep(0.5)
        pages += 1
    out = []
    for r in results:
        decision = f"{r.get('decision') or ''} {r.get('eventtype') or ''}".lower()
        if "reject" in decision or "withdraw" in decision:
            continue
        status = ("Oral" if "oral" in decision else "Spotlight" if "spotlight" in decision
                  else "Highlight" if "highlight" in decision else "Poster")
        if not r.get("decision") and (r.get("eventtype") or "").lower() not in ("oral", "spotlight", "poster"):
            continue
        paper_url = r.get("paper_url") or ""
        pdf_url = r.get("paper_pdf_url") or ""
        extra = r.get("url") or ""
        links = {}
        if "openreview.net/forum" in paper_url:
            links["openreview"] = paper_url
            links["pdf"] = paper_url.replace("/forum?", "/pdf?")
        if pdf_url.endswith(".pdf"):
            links["pdf"] = pdf_url
        elif pdf_url:
            links["page"] = pdf_url
        if extra:
            links["code" if "github.com" in extra else "project"] = extra
        if r.get("virtualsite_url"):
            links["virtual"] = base + r["virtualsite_url"]
        kw = r.get("keywords") or []
        out.append({
            "title": clean(r.get("name")),
            "authors": [a.get("fullname", "") for a in r.get("authors") or []],
            "abstract": clean(r.get("abstract")),
            "keywords": ", ".join(kw) if isinstance(kw, list) else str(kw),
            "area": r.get("topic") or "",
            "status": status,
            "links": links,
        })
    return out


VIRT_ABS_RE = re.compile(r'<div class="abstract-text-inner">(.*?)</div>', re.S)


def virtual_abstract(url: str) -> str:
    page = get_text(url, tries=3, timeout=60)
    m = VIRT_ABS_RE.search(page)
    return clean(m.group(1)) if m else ""


RANK = {"Oral": 3, "Spotlight": 2, "Highlight": 2, "Poster": 1, None: 0}


class Budget:
    def __init__(self, n):
        self.n = n
        self.lock = threading.Lock()

    def take(self, k):
        with self.lock:
            k = min(k, self.n)
            self.n -= k
            return k


def fetch_venue(v, budget: Budget, offline: bool):
    """返回该会议的论文列表（每篇：title, authors, abstract, keywords, area, status, links）。"""
    key, cv_venue = v["key"], v.get("cv", True)
    cached = {norm_title(p["title"]): p for p in (load_cache(key) or [])}
    if offline:
        return list(cached.values())
    meta = load_meta().get(key, {})
    fresh = meta.get("fetched", "") >= (dt.date.today() - dt.timedelta(days=config.VENUE_REFRESH_DAYS)).isoformat()
    if cached and fresh and meta.get("complete") and meta.get("config") == config_hash():
        log(f"   用缓存（{meta['fetched']} 下载，{len(cached)} 篇）")
        return list(cached.values())

    items: dict[str, dict] = {}
    if v.get("cvf"):
        try:
            for p in cvf_list(v["cvf"]):
                links = {"page": p["page"]}
                if p["pdf"]:
                    links["pdf"] = p["pdf"]
                if p["arxiv"]:
                    links["arxiv"] = p["arxiv"]
                items[norm_title(p["title"])] = {"title": p["title"], "authors": p["authors"], "abstract": "",
                                                 "keywords": "", "area": "", "status": None, "links": links}
            log(f"   CVF: {len(items)} papers")
        except Exception as e:  # noqa: BLE001
            log(f"   !! CVF list failed: {e}")
    if v.get("virtual"):
        base, slug = v["virtual"]
        try:
            vlist = virtual_list(base, slug)
            log(f"   官网: {len(vlist)} entries")
            matched = 0
            for p in vlist:
                k = norm_title(p["title"])
                if not k:
                    continue
                if v.get("cvf") and items:
                    # 已有 CVF 列表：官网只用来补状态和摘要（官网列表里还混有 workshop 等）
                    if k in items:
                        it = items[k]
                        if RANK[p["status"]] > RANK[it["status"]]:
                            it["status"] = p["status"]
                        it["abstract"] = it["abstract"] or p["abstract"]
                        for lk, lu in p["links"].items():
                            it["links"].setdefault(lk, lu)
                        matched += 1
                    continue
                if k in items:  # 同一篇论文的 Oral 场次和 Poster 场次
                    it = items[k]
                    if RANK[p["status"]] > RANK[it["status"]]:
                        it["status"] = p["status"]
                    it["abstract"] = it["abstract"] or p["abstract"]
                    for lk, lu in p["links"].items():
                        it["links"].setdefault(lk, lu)
                else:
                    items[k] = p
            if v.get("cvf"):
                log(f"   官网状态匹配到 {matched} 篇")
        except Exception as e:  # noqa: BLE001
            log(f"   !! 官网数据失败: {e}")

    if not items:
        log("   (用缓存)")
        return list(cached.values())

    # 补摘要：先用缓存，再按预算联网抓
    todo = []
    for k, it in items.items():
        old = cached.get(k)
        if not it["abstract"] and old and old.get("abstract"):
            it["abstract"] = old["abstract"]
        if old and old.get("_noabs") and not it["abstract"]:
            it["_noabs"] = old["_noabs"]
        if it["abstract"] or it.get("_noabs"):
            continue
        if not is_candidate(it["title"], f"{it['keywords']} {it['area']}", cv_venue):
            continue
        url = it["links"].get("page") if "openaccess.thecvf.com" in it["links"].get("page", "") else None
        url = url or it["links"].get("virtual")
        if url:
            todo.append((it, url))
    n_need = len(todo)
    n = budget.take(n_need)
    if todo:
        log(f"   需要补摘要 {len(todo)} 篇，本次抓 {n} 篇")
    todo = todo[:n]

    def work(job):
        it, url = job
        try:
            return virtual_abstract(url) if "/virtual/" in url else cvf_abstract(url)
        except Exception as e:  # noqa: BLE001
            return e

    t0, fails = time.time(), 0
    with cf.ThreadPoolExecutor(8) as ex:
        for i, ((it, url), ab) in enumerate(zip(todo, ex.map(work, todo))):
            if isinstance(ab, Exception):
                fails += 1
                if fails <= 3:
                    log(f"   abstract failed {url}: {ab}")
            elif ab:
                it["abstract"] = ab
            else:
                it["_noabs"] = TODAY  # 页面上确实没有摘要，别每天重抓
            if i % 1000 == 999:
                log(f"   … {i + 1}/{len(todo)} ({time.time() - t0:.0f}s)")
    if todo:
        log(f"   摘要完成 ({time.time() - t0:.0f}s, 失败 {fails})")

    out = list(items.values())
    save_cache(key, out)
    complete = len(todo) == n_need and fails == 0  # 没抓完或有失败的，下次运行继续补
    m = load_meta()
    m[key] = {"fetched": TODAY, "complete": complete, "config": config_hash(), "papers": len(out)}
    save_meta(m)
    return out


def load_meta():
    p = os.path.join(CACHE, "meta.json")
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    return {}


def save_meta(m):
    os.makedirs(CACHE, exist_ok=True)
    with open(os.path.join(CACHE, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(m, f, ensure_ascii=False, indent=1, sort_keys=True)


def config_hash():
    """候选规则变了（比如加了新关键词），就需要重新检查哪些论文要补摘要。"""
    import hashlib
    src = json.dumps([config.TOPICS, config.VISION_GATE], sort_keys=True, ensure_ascii=False)
    return hashlib.sha1(src.encode()).hexdigest()[:10]


# ------------------------------------------------------------------ arXiv
ARXIV_API = "https://export.arxiv.org/api/query"
NS = {"a": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}
_VENUE_ALT = "|".join(sorted(config.ACCEPT_VENUES, key=len, reverse=True))
ACCEPT_RE = re.compile(r"(?<![A-Za-z])(" + _VENUE_ALT + r")(?![A-Za-z])[\s'’]*((?:20)?\d{2})?(?!\d)", re.I)
ACCEPT_HINT = re.compile(r"accept|to appear|published|camera[- ]ready|proceedings|main (conference|track)|"
                         r"\boral\b|highlight|spotlight|\bposter\b|journal|transactions", re.I)
NOT_YET = re.compile(r"submitted to|under review|in submission|submission to", re.I)


def canon_venue(name: str) -> str:
    n = name.upper().replace(" ", "")
    table = {"NIPS": "NeurIPS", "NEURIPS": "NeurIPS", "T-PAMI": "TPAMI", "PAMI": "TPAMI", "ACMMM": "ACM MM",
             "RAL": "RA-L", "RA-L": "RA-L", "SIGGRAPHASIA": "SIGGRAPH Asia", "CORL": "CoRL",
             "PATTERNANALYSISANDMACHINEINTELLIGENCE": "TPAMI", "INTERNATIONALJOURNALOFCOMPUTERVISION": "IJCV",
             "TRANSACTIONSONIMAGEPROCESSING": "TIP", "TRANSACTIONSONVISUALIZATIONANDCOMPUTERGRAPHICS": "TVCG"}
    return table.get(n, name.upper() if len(name) <= 5 else name)


def detect_accept(comment: str, journal: str) -> str | None:
    for text, need_hint in ((journal, False), (comment, True)):
        if not text:
            continue
        if need_hint and not ACCEPT_HINT.search(text):
            continue
        if NOT_YET.search(text) and not re.search(r"accept", text, re.I):
            continue
        m = ACCEPT_RE.search(text)
        if m:
            name = canon_venue(m.group(1))
            yr = m.group(2)
            if yr:
                yr = yr if len(yr) == 4 else "20" + yr
                name = f"{name} {yr}"
            if re.search(r"workshop", text[m.start():m.end() + 40], re.I):
                name += " Workshop"
            return name
    return None


def arxiv_query(search: str, start: int, n: int):
    q = urllib.parse.urlencode({"search_query": search, "sortBy": "submittedDate", "sortOrder": "descending",
                                "start": start, "max_results": n})
    root = ET.fromstring(get(f"{ARXIV_API}?{q}", timeout=120))
    out = []
    for e in root.findall("a:entry", NS):
        aid = re.sub(r"v\d+$", "", (e.findtext("a:id", "", NS) or "").rsplit("/abs/", 1)[-1])
        if not aid:
            continue
        out.append({
            "id": aid,
            "title": clean(e.findtext("a:title", "", NS)),
            "authors": [clean(a.findtext("a:name", "", NS)) for a in e.findall("a:author", NS)],
            "abstract": clean(e.findtext("a:summary", "", NS)),
            "date": (e.findtext("a:published", "", NS) or "")[:10],
            "comment": clean(e.findtext("arxiv:comment", "", NS)),
            "journal": clean(e.findtext("arxiv:journal_ref", "", NS)),
            "cats": [c.get("term") for c in e.findall("a:category", NS)],
        })
    return out


CV_CATS = ("cs.CV", "eess.IV", "cs.GR")


def is_cv_cats(cats) -> bool:
    return not cats or any(c in CV_CATS for c in cats)


def arxiv_cats(ids: list[str]) -> dict[str, list[str]]:
    """按 id 批量查 arXiv 分类号（给早先没记分类号的旧记录补上）。"""
    out = {}
    for k in range(0, len(ids), 100):
        chunk = ids[k:k + 100]
        q = urllib.parse.urlencode({"id_list": ",".join(chunk), "max_results": len(chunk)})
        try:
            root = ET.fromstring(get(f"{ARXIV_API}?{q}", timeout=120))
        except Exception as e:  # noqa: BLE001
            log("   arXiv 分类号查询失败：", e)
            break
        for e in root.findall("a:entry", NS):
            aid = re.sub(r"v\d+$", "", (e.findtext("a:id", "", NS) or "").rsplit("/abs/", 1)[-1])
            if aid:
                out[aid] = [c.get("term") for c in e.findall("a:category", NS)]
        time.sleep(3.1)
    return out


def fetch_arxiv(days: int):
    since = (dt.date.today() - dt.timedelta(days=days)).isoformat()
    got: dict[str, dict] = {}
    start, page = 0, 400
    while start < 15000:
        batch = []
        for attempt in range(3):  # arXiv API 偶尔返回空页，重试
            try:
                batch = arxiv_query("cat:cs.CV", start, page)
            except Exception as e:  # noqa: BLE001
                log("   arXiv page failed:", e)
            if batch:
                break
            time.sleep(8)
        if not batch:
            break
        for p in batch:
            got[p["id"]] = p
        oldest = min(p["date"] for p in batch)
        log(f"   cs.CV start={start}: {len(batch)} (到 {oldest})")
        if oldest < since:
            break
        start += page
        time.sleep(3.2)
    for q in config.ARXIV_EXTRA_QUERIES:
        time.sleep(3.2)
        try:
            batch = arxiv_query(q, 0, 300)
        except Exception as e:  # noqa: BLE001
            log("   arXiv extra query failed:", q, e)
            continue
        new = [p for p in batch if p["id"] not in got and p["date"] >= since]
        for p in new:
            got[p["id"]] = p
        log(f"   定向检索 [{q[:36]}…]: +{len(new)}")
    return [p for p in got.values() if p["date"] >= since]


# ------------------------------------------------------------------ 组装记录
def short_authors(au: list) -> list:
    """作者太多时只留前 8 位和最后一位（通讯作者常在最后），页面上显示为「…」。"""
    au = [a for a in au if a]
    return au if len(au) <= 10 else au[:8] + ["…", au[-1]]


# 页面用的数据拆成两部分：data/papers.json（不含完整摘要，首屏加载）+ data/abs/<分组>.json（按需加载）
ABS_DIR = os.path.join(ROOT, "data", "abs")
ABZ_DIR = os.path.join(ROOT, "data", "abz")  # 中文摘要（有速览的论文才有），同样按分组拆开
PREVIEW = 160


def abs_group(p: dict) -> str:
    if p["id"].startswith("arxiv:"):
        return "arxiv-" + p["d"][:7]
    return p["id"].split(":", 1)[0]


def load_doc() -> dict:
    """读入 papers.json，并把完整摘要合并回每篇论文的 ab 字段。"""
    if not os.path.exists(DATA):
        return {}
    with open(DATA, encoding="utf-8") as f:
        doc = json.load(f)
    groups: dict[str, dict] = {}
    zgroups: dict[str, dict] = {}
    for p in doc.get("papers", []):
        if "ab" in p:  # 旧格式
            continue
        g = abs_group(p)
        if g not in groups:
            path = os.path.join(ABS_DIR, g + ".json")
            groups[g] = json.load(open(path, encoding="utf-8")) if os.path.exists(path) else {}
            path = os.path.join(ABZ_DIR, g + ".json")
            zgroups[g] = json.load(open(path, encoding="utf-8")) if os.path.exists(path) else {}
        p["ab"] = groups[g].get(p["id"], p.get("ab0", ""))
        p.pop("ab0", None)
        z = zgroups[g].get(p["id"])
        if isinstance(z, list):  # [中文摘要, 亮点]
            p["az"], p["gn"] = z[0], z[1]
        elif z:
            p["az"] = z
    return doc


def compact_links(links: dict) -> dict:
    """能从别的链接推出来的 PDF 地址不存（页面上再拼回来）。"""
    L = dict(links)
    pdf = L.get("pdf", "")
    derived = None
    if L.get("arxiv"):
        derived = L["arxiv"].replace("/abs/", "/pdf/")
    elif "openaccess.thecvf.com" in L.get("page", ""):
        derived = L["page"].replace("/html/", "/papers/").replace(".html", ".pdf")
    elif L.get("openreview"):
        derived = L["openreview"].replace("/forum?", "/pdf?")
    if pdf and pdf == derived:
        del L["pdf"]
    return L


def save_doc(doc: dict) -> None:
    """写出 papers.json（摘要只留开头，已有中文解读的不留）和按分组拆开的完整摘要。"""
    groups: dict[str, dict] = {}
    zgroups: dict[str, dict] = {}
    slim = []
    for p in doc["papers"]:
        q = {k: v for k, v in p.items() if k not in ("ab", "az", "gn")}
        q["l"] = compact_links(p.get("l", {}))
        ab = p.get("ab", "")
        groups.setdefault(abs_group(p), {})[p["id"]] = ab
        if p.get("az") and p.get("about"):
            zgroups.setdefault(abs_group(p), {})[p["id"]] = [p["az"], p["gn"]] if p.get("gn") else p["az"]
        if ab and not p.get("about"):
            q["ab0"] = ab if len(ab) <= PREVIEW + 20 else ab[:PREVIEW].rsplit(" ", 1)[0] + " …"
        slim.append(q)
    os.makedirs(ABS_DIR, exist_ok=True)
    for fn in os.listdir(ABS_DIR):
        if fn.endswith(".json") and fn[:-5] not in groups:
            os.remove(os.path.join(ABS_DIR, fn))
    for g, m in groups.items():
        with open(os.path.join(ABS_DIR, g + ".json"), "w", encoding="utf-8") as f:
            json.dump(m, f, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    os.makedirs(ABZ_DIR, exist_ok=True)
    for fn in os.listdir(ABZ_DIR):
        if fn.endswith(".json") and fn[:-5] not in zgroups:
            os.remove(os.path.join(ABZ_DIR, fn))
    for g, m in zgroups.items():
        with open(os.path.join(ABZ_DIR, g + ".json"), "w", encoding="utf-8") as f:
            json.dump(m, f, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    out = dict(doc, papers=slim)
    with open(DATA, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))

def venue_record(src: dict, v: dict):
    title, abstract = src["title"], src.get("abstract", "")
    topics, subtags, score = classify(title, abstract, src.get("keywords", ""), cv_venue=v.get("cv", True),
                                      area=src.get("area", ""))
    if not topics:
        return None
    links = dict(src.get("links") or {})
    if "virtual" in links and any(k in links for k in ("page", "openreview", "pdf")):
        del links["virtual"]  # 有论文页时不再存会议页，减小数据
    if "code" not in links:
        c = find_code(abstract)
        if c:
            links["code"] = c
    if "project" not in links:
        pg = find_page(abstract)
        if pg:
            links["project"] = pg
    rec = {
        "id": f"{v['key']}:{norm_title(title)[:90]}",
        "t": title,
        "au": short_authors(src.get("authors", [])),
        "ab": abstract,
        "v": v["name"],
        "src": "venue",
        "st": src.get("status") if src.get("status") != "Poster" else None,
        "d": v["date"],
        "tp": topics,
        "sub": subtags,
        "sc": round(score, 1),
        "l": links,
    }
    return rec


def arxiv_record(src: dict):
    title, abstract = src["title"], src["abstract"]
    # 跨分类检索进来的（cs.LG、cs.RO、q-bio…）要和视觉沾边，才算「大模型×视觉」「世界模型」
    cv = is_cv_cats(src.get("cats"))
    topics, subtags, score = classify(title, abstract, cv_venue=cv)
    if not topics:
        return None
    aid = src["id"]
    links = {"arxiv": f"https://arxiv.org/abs/{aid}", "pdf": f"https://arxiv.org/pdf/{aid}"}
    code = find_code(src.get("comment"), abstract)
    if code:
        links["code"] = code
    pg = find_page(src.get("comment"), abstract)
    if pg:
        links["project"] = pg
    rec = {
        "id": f"arxiv:{aid}",
        "t": title,
        "au": short_authors(src["authors"]),
        "ab": abstract,
        "v": detect_accept(src.get("comment", ""), src.get("journal", "")),
        "src": "arxiv",
        "st": None,
        "d": src["date"],
        "tp": topics,
        "sub": subtags,
        "sc": round(score, 1),
        "l": links,
        "cv": int(cv),  # 是否属于视觉分类（cs.CV / eess.IV / cs.GR）
    }
    if src.get("comment"):
        rec["cm"] = src["comment"][:300]
    return rec


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", action="store_true", help="只用缓存，不联网")
    ap.add_argument("--only", default=None, help="只跑一个来源：arxiv 或会议 key")
    args = ap.parse_args()

    old_doc = load_doc()
    old = {p["id"]: p for p in old_doc.get("papers", [])}
    stats = dict(old_doc.get("stats") or {})
    records: dict[str, dict] = {}
    budget = Budget(config.ABSTRACT_BUDGET)
    ran = set()

    # ---- 会议
    for v in config.VENUES:
        if args.only and args.only != v["key"]:
            continue
        ran.add(v["key"])
        log(f"== {v['name']}")
        try:
            items = fetch_venue(v, budget, args.offline)
        except Exception as e:  # noqa: BLE001
            log(f"   !! {v['key']} failed: {e}")
            items = load_cache(v["key"]) or []
        n = 0
        for src in items:
            rec = venue_record(src, v)
            if rec:
                records[rec["id"]] = rec
                n += 1
        with_abs = sum(1 for s in items if s.get("abstract"))
        stats[v["key"]] = {"name": v["name"], "total": len(items), "abstracts": with_abs, "matched": n}
        log(f"   命中 {n} 篇 / 共 {len(items)} 篇（有摘要 {with_abs}）")

    # ---- arXiv
    arxiv_items = []
    if not args.only or args.only == "arxiv":
        ran.add("arxiv")
        log("== arXiv")
        if not args.offline:
            first = not any(p["src"] == "arxiv" for p in old.values())
            try:
                arxiv_items = fetch_arxiv(config.ARXIV_FIRST_RUN_DAYS if first else config.ARXIV_LOOKBACK_DAYS)
            except Exception as e:  # noqa: BLE001
                log("   !! arXiv failed:", e)
        n = 0
        for src in arxiv_items:
            rec = arxiv_record(src)
            if rec:
                records[rec["id"]] = rec
                n += 1
        stats["arxiv"] = {"name": "arXiv", "total": len(arxiv_items), "matched": n}
        log(f"   命中 {n} 篇 / 共 {len(arxiv_items)} 篇")

    # ---- 旧记录：arXiv 论文在保留期内继续保留（用当前关键词重新分类）；没跑到的会议原样保留
    keep_after = (dt.date.today() - dt.timedelta(days=config.ARXIV_KEEP_DAYS)).isoformat()
    venue_keys = {v["key"] for v in config.VENUES}
    if not args.offline:  # 早先的记录没存分类号：补查一次
        miss = [pid.split(":", 1)[1] for pid, p in old.items()
                if p["src"] == "arxiv" and "cv" not in p and pid not in records]
        if miss:
            log(f"== 补查 {len(miss)} 篇旧 arXiv 论文的分类号")
            cats = arxiv_cats(miss)
            for aid, cs in cats.items():
                if f"arxiv:{aid}" in old:
                    old[f"arxiv:{aid}"]["cv"] = int(is_cv_cats(cs))
    for pid, p in old.items():
        if pid in records:
            continue
        if p["src"] == "arxiv":
            if p["d"] >= keep_after or p.get("v"):
                topics, subtags, score = classify(p["t"], p["ab"], cv_venue=p.get("cv", 1) != 0)
                if topics:
                    p.update(tp=topics, sub=subtags, sc=score)
                    records[pid] = p
        else:
            vkey = pid.split(":", 1)[0]
            if vkey in venue_keys and vkey not in ran:
                records[pid] = p

    # ---- 同一篇论文的会议版和 arXiv 版合并成一条（保留会议信息，补上 arXiv 链接和代码）
    by_title = {norm_title(p["t"]): pid for pid, p in records.items() if p["src"] == "venue"}
    for pid, p in list(records.items()):
        if p["src"] != "arxiv":
            continue
        vid = by_title.get(norm_title(p["t"]))
        if not vid:
            continue
        vrec = records[vid]
        for k in ("arxiv", "code", "project"):
            if k in p["l"]:
                vrec["l"].setdefault(k, p["l"][k])
        vrec["ad"] = p["d"]
        del records[pid]
    # 会议论文如果有 arXiv 链接，补上 arXiv 日期以外的信息不需要；这里只记录首次收录日期
    for pid, p in records.items():
        p["add"] = old.get(pid, {}).get("add") or TODAY

    papers = sorted(records.values(), key=lambda p: (p["add"], p["d"], p["sc"]), reverse=True)
    doc = {
        "updated": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "topics": {k: t["name"] for k, t in config.TOPICS.items()},
        "venues": [v["name"] for v in config.VENUES],
        "subtags": {k: [n for n, _ in v] for k, v in config.SUBTAGS.items()},
        "stats": stats,
        "papers": papers,
    }
    os.makedirs(os.path.dirname(DATA), exist_ok=True)
    # 保留已有的中文解读字段（digest.py 写入），下一步 digest.py 会再统一刷新
    for p in papers:
        o = old.get(p["id"])
        if o:
            for k in ("cat", "about", "innov", "dg", "fg", "lv", "mt", "task", "gn", "kd", "lt", "hk", "ins", "it", "az"):
                if k in o:
                    p[k] = o[k]
    save_doc(doc)
    log(f"== 写入 {len(papers)} 篇, papers.json {os.path.getsize(DATA) / 1e6:.1f} MB, 剩余摘要预算 {budget.n}")
    by = {}
    for p in papers:
        for t in p["tp"]:
            k = (p["v"] if p["src"] == "venue" else "arXiv", t)
            by[k] = by.get(k, 0) + 1
    for (vn, t), n in sorted(by.items()):
        log(f"   {vn:14s} {t:6s} {n}")


if __name__ == "__main__":
    main()
