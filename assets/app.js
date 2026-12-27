/* 论文速刷 —— 纯前端，数据来自 data/papers.json，个人状态存在 localStorage */
(() => {
  "use strict";

  const PAGE = 40;
  const TOPIC_ORDER = ["mllm", "world", "depth", "pano", "cross"];
  const TOPIC_NAME = { mllm: "大模型×视觉", world: "世界模型", depth: "深度估计", pano: "全景·360°", cross: "交叉" };
  const VIEW_KEYS = ["feed", "insight", "venue", "arxiv", "stars", "trends"];

  // ------------------------------------------------------------ 本地存储
  const store = {
    get(k, d) { try { const v = localStorage.getItem("pf." + k); return v == null ? d : JSON.parse(v); } catch { return d; } },
    set(k, v) { try { localStorage.setItem("pf." + k, JSON.stringify(v)); } catch { toast("浏览器存储已满，无法保存"); } },
  };
  let stars = store.get("stars", {});   // id -> {p: 论文快照, at: 收藏时间}
  let read = store.get("read", {});     // id -> 已读时间
  const prefs = Object.assign({ view: "feed", topic: "all", sort: null, hideRead: false, translator: "bing", abs: "clamp", innov: "show" },
    store.get("prefs", {}));
  const savePrefs = () => store.set("prefs", prefs);

  const S = {
    data: null, papers: [], byId: new Map(),
    view: prefs.view, topic: prefs.topic, sub: null, venue: null, hl: false,
    q: "", sort: prefs.sort, onlyNew: false, hideRead: prefs.hideRead, onlyDigest: false,
    list: [], shown: 0, focus: -1, baseline: null,
  };

  // ------------------------------------------------------------ 工具
  const $ = (s, r = document) => r.querySelector(s);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const topicColor = (t) => `var(--t-${t})`;
  const ACCENT_ORDER = ["depth", "pano", "world", "mllm"]; // 卡片光条：细分主题优先于宽泛的大模型

  // ------------------------------------------------------------ 主题（深色 / 浅色）
  const SUN = `<svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><circle cx="12" cy="12" r="4.2"/><path d="M12 2.5v2.2M12 19.3v2.2M2.5 12h2.2M19.3 12h2.2M5.3 5.3l1.6 1.6M17.1 17.1l1.6 1.6M5.3 18.7l1.6-1.6M17.1 6.9l1.6-1.6"/></svg>`;
  const MOON = `<svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"><path d="M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z"/></svg>`;
  function applyTheme(t) {
    document.documentElement.dataset.theme = t;
    const b = $("#theme-btn");
    if (b) { b.innerHTML = t === "dark" ? SUN : MOON; b.title = t === "dark" ? "切换到浅色" : "切换到深色"; }
    document.querySelector('meta[name="theme-color"]')?.setAttribute("content", t === "dark" ? "#06080f" : "#f5f6fb");
  }
  let toastTimer;
  function toast(msg) {
    const el = $("#toast");
    el.textContent = msg; el.classList.add("show");
    clearTimeout(toastTimer); toastTimer = setTimeout(() => el.classList.remove("show"), 1800);
  }
  const fmtDate = (iso) => {
    const d = new Date(iso);
    const p = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
  };
  const daysAgo = (n) => { const d = new Date(); d.setDate(d.getDate() - n); return d.toISOString().slice(0, 10); };

  // ------------------------------------------------------------ 「新增」基线：上一次打开页面时见过的最新收录日期
  function computeBaseline(maxAdd) {
    const sess = sessionStorage.getItem("pf.baseline");
    if (sess !== null) return sess || null;
    const prev = store.get("seenMaxAdd", null);
    sessionStorage.setItem("pf.baseline", prev || "");
    store.set("seenMaxAdd", maxAdd);
    return prev;
  }
  const isNew = (p) => !!S.baseline && p.add > S.baseline;

  // ------------------------------------------------------------ 加载数据
  async function load() {
    $("#list").innerHTML = `<div class="empty">加载中…</div>`;
    try {
      const r = await fetch(`data/papers.json?t=${Math.floor(Date.now() / 600000)}`);
      if (!r.ok) throw new Error(r.status);
      S.data = await r.json();
    } catch (e) {
      $("#list").innerHTML = `<div class="empty">还没有数据。第一次抓取完成后（GitHub Actions「更新论文」）刷新即可。</div>`;
      return;
    }
    S.papers = S.data.papers || [];
    for (const p of S.papers) {
      p._hay = hayOf(p);
      S.byId.set(p.id, p);
    }
    // 收藏里保存的旧快照，用最新数据替换
    for (const id in stars) if (S.byId.has(id)) stars[id].p = slim(S.byId.get(id));
    const maxAdd = S.papers.reduce((m, p) => (p.add > m ? p.add : m), "");
    S.maxAdd = maxAdd;
    S.baseline = computeBaseline(maxAdd);
    $("#updated").textContent = `更新于 ${fmtDate(S.data.updated)} · 共 ${S.papers.length} 篇`;
    applyView(S.view, true);
  }
  const slim = (p) => { const { _hay, ...rest } = p; return rest; };
  const pdfOf = (p) => {
    const L = p.l || {};
    if (L.pdf) return L.pdf;
    if (L.arxiv) return L.arxiv.replace("/abs/", "/pdf/");
    if ((L.page || "").includes("openaccess.thecvf.com")) return L.page.replace("/html/", "/papers/").replace(/\.html$/, ".pdf");
    if (L.openreview) return L.openreview.replace("/forum?", "/pdf?");
    return null;
  };

  // 完整摘要按会议 / 月份分组存放，用到时再加载
  const absGroup = (p) => (p.id.startsWith("arxiv:") ? "arxiv-" + (p.d || "").slice(0, 7) : p.id.split(":")[0]);
  const absLoading = new Map();
  function loadAbs(p) {
    if (p.ab) return Promise.resolve(p.ab);
    const g = absGroup(p);
    if (!absLoading.has(g)) {
      absLoading.set(g, fetch(`data/abs/${encodeURIComponent(g)}.json?t=${encodeURIComponent(S.data.updated)}`)
        .then((r) => (r.ok ? r.json() : {}))
        .then((m) => {
          for (const [id, ab] of Object.entries(m)) {
            const q = S.byId.get(id);
            if (q && !q.ab) { q.ab = ab; q._hay = hayOf(q); }
            if (stars[id] && !stars[id].p.ab) stars[id].p.ab = ab;
          }
          return m;
        })
        .catch(() => ({})));
    }
    return absLoading.get(g).then((m) => { if (!p.ab && m[p.id]) p.ab = m[p.id]; return p.ab || p.ab0 || ""; });
  }

  // 中文摘要（有速览的论文才有）：data/abz/<分组>.json，卡片显示时再加载
  const azLoading = new Map();
  function loadAz(p) {
    if (p.az !== undefined) return Promise.resolve(p.az);
    const g = absGroup(p);
    if (!azLoading.has(g)) {
      azLoading.set(g, fetch(`data/abz/${encodeURIComponent(g)}.json?t=${encodeURIComponent(S.data.updated)}`)
        .then((r) => (r.ok ? r.json() : {})).catch(() => ({})));
    }
    return azLoading.get(g).then((m) => {
      const v = m[p.id] || "";
      if (Array.isArray(v)) { p.az = v[0] || ""; p.gn = v[1] || ""; } else p.az = v;
      return p.az;
    });
  }
  function fillAz(list) {
    for (const p of list) {
      if (!p.about) continue;
      loadAz(p).then((az) => {
        const c = document.querySelector(`.card[data-id="${CSS.escape(p.id)}"] .abs-zh`);
        if (c && az && prefs.abs !== "hide") { c.innerHTML = `<b class="abs-lbl">摘要</b>${hilite(az)}`; c.classList.remove("none"); }
        const gEl = document.querySelector(`.card[data-id="${CSS.escape(p.id)}"] .gain`);
        if (gEl && p.gn) { gEl.innerHTML = `<b>亮点</b>${hilite(p.gn)}`; gEl.hidden = false; }
      });
    }
  }

  // 搜索时需要全部摘要：第一次输入搜索词时按组补齐（压缩后约 3 MB，只加载一次）
  let absAll = null;
  function loadAllAbs() {
    if (!absAll) {
      const todo = new Map();
      for (const p of S.papers) if (!p.ab && !todo.has(absGroup(p))) todo.set(absGroup(p), p);
      S.absLoading = todo.size > 0;
      absAll = Promise.all([...todo.values()].map(loadAbs)).then(() => {
        S.absLoading = false;
        for (const id in stars) if (stars[id].p.ab) stars[id].p._hay = hayOf(stars[id].p);
        if (S.q) render();
      });
    }
    return absAll;
  }

  const hayOf = (p) => `${p.t} ${(p.au || []).join(" ")} ${p.ab || p.ab0 || ""} ${p.v || ""} ${p.cm || ""} ${(p.sub || []).join(" ")} ${p.cat || ""} ${p.task || ""} ${p.ins || ""} ${p.about || ""} ${(p.innov || []).join(" ")}`.toLowerCase();

  // ------------------------------------------------------------ 筛选
  function venueGroup(p) {
    if (!p.v) return null;
    const vs = S.data.venues || [];
    if (vs.includes(p.v)) return p.v;
    return "其他已录用";
  }

  function baseList() {
    let a;
    switch (S.view) {
      case "venue": a = S.papers.filter((p) => p.src === "venue" || p.v); break;
      case "arxiv": a = S.papers.filter((p) => p.src === "arxiv"); break;
      case "insight": a = S.papers.filter((p) => p.ins); break;
      case "stars":
        a = Object.values(stars).sort((x, y) => y.at - x.at).map((s) => {
          const p = S.byId.get(s.p.id) || s.p;
          if (!p._hay) p._hay = hayOf(p);
          return p;
        });
        break;
      default: a = S.papers;
    }
    return a;
  }

  function matchTopic(p, t) {
    if (t === "all") return true;
    if (t === "cross") return (p.tp || []).length >= 2;
    return (p.tp || []).includes(t);
  }

  function passCommon(p) {
    if (S.hideRead && read[p.id]) return false;
    if (S.onlyDigest && !p.about) return false;
    if (S.onlyNew && !isNew(p)) return false;
    if (S.q) {
      for (const w of S.q.toLowerCase().split(/\s+/)) if (w && !p._hay.includes(w)) return false;
    }
    return true;
  }

  function compute() {
    const base = baseList().filter(passCommon);
    // 主题计数
    const tc = { all: base.length, mllm: 0, world: 0, depth: 0, pano: 0, cross: 0 };
    for (const p of base) {
      for (const t of p.tp || []) tc[t] = (tc[t] || 0) + 1;
      if ((p.tp || []).length >= 2) tc.cross++;
    }
    let a = base.filter((p) => matchTopic(p, S.topic));
    // 会议计数（顶会视图）
    const vc = new Map();
    if (S.view === "venue") {
      for (const p of a) { const g = venueGroup(p); if (g) vc.set(g, (vc.get(g) || 0) + 1); }
      if (S.venue) a = a.filter((p) => venueGroup(p) === S.venue);
      if (S.hl) a = a.filter((p) => p.st);
    }
    // 洞察类型计数（洞察视图）
    const ic = new Map();
    if (S.view === "insight") {
      for (const p of a) if (p.it) ic.set(p.it, (ic.get(p.it) || 0) + 1);
      if (S.it) a = a.filter((p) => p.it === S.it);
    }
    // 细分标签计数
    const sc = new Map();
    if (S.topic !== "all" && S.topic !== "cross") {
      for (const p of a) for (const s of p.sub || []) if (s.startsWith(S.topic + ":")) sc.set(s, (sc.get(s) || 0) + 1);
      if (S.sub) a = a.filter((p) => (p.sub || []).includes(S.sub));
    }
    // 排序
    const sort = S.sort || defaultSort();
    const venueRank = new Map((S.data.venues || []).map((v, i) => [v, i]));
    const stRank = { Oral: 3, Spotlight: 2, Highlight: 2 };
    if (S.view !== "stars") {
      a = a.slice().sort((x, y) => {
        if (sort === "score") return (y.sc + (stRank[y.st] || 0) * 2) - (x.sc + (stRank[x.st] || 0) * 2) || cmp(y.d, x.d);
        if (sort === "date") return cmp(y.ad || y.d, x.ad || x.d) || (venueRank.get(x.v) ?? 99) - (venueRank.get(y.v) ?? 99) || y.sc - x.sc;
        return cmp(y.add, x.add) || cmp(y.d, x.d) || y.sc - x.sc;
      });
    }
    S.list = a;
    return { tc, vc, sc, ic };
  }
  const cmp = (a, b) => (a > b ? 1 : a < b ? -1 : 0);
  const defaultSort = () => (S.view === "venue" ? "score" : S.view === "arxiv" ? "date" : "add");

  // ------------------------------------------------------------ 渲染：筛选条
  const CARET = `<svg class="caret" viewBox="0 0 12 12" aria-hidden="true"><path d="M3 4.5l3 3 3-3"/></svg>`;
  // 下拉菜单：<details> 自带展开/收起，点外面或选完自动关上
  function dd(key, label, value, items, opts = {}) {
    const active = opts.active ? " active" : "";
    return `<details class="dd${active}" data-dd="${key}"><summary>${label ? `<span class="k">${label}</span>` : ""}${value}${CARET}</summary>
      <div class="dd-menu${opts.wide ? " wide" : ""}">${items}</div></details>`;
  }
  const opt = (attr, val, on, html, n) =>
    `<button class="dd-opt ${on ? "on" : ""}" ${attr}="${esc(val)}">${html}${n !== undefined ? `<span class="n">${n}</span>` : ""}</button>`;
  const chk = (id, on, text, hidden) => (hidden ? "" : `<label class="dd-chk"><input type="checkbox" id="${id}" ${on ? "checked" : ""}> ${text}</label>`);

  function renderFilters(c) {
    const { tc, vc, sc, ic } = c;
    const dot = (t) => (t === "all" ? `<span class="dot none"></span>` : `<span class="dot" style="background:${topicColor(t)};color:${topicColor(t)}"></span>`);
    const tname = (t) => (t === "all" ? "全部" : TOPIC_NAME[t]);
    const out = [];
    out.push(dd("topic", "方向", `${dot(S.topic)}<b>${tname(S.topic)}</b>`,
      ["all", ...TOPIC_ORDER].map((t) => opt("data-topic", t, S.topic === t, `${dot(t)}${tname(t)}`, tc[t] || 0)).join(""),
      { active: S.topic !== "all" }));

    if (S.topic !== "all" && S.topic !== "cross" && sc.size) {
      const names = (S.data.subtags || {})[S.topic] || [];
      const items = names.map((n) => [`${S.topic}:${n}`, n]).filter(([k]) => sc.get(k));
      const cur = S.sub ? S.sub.split(":")[1] : "全部";
      out.push(dd("sub", "细分", `<b>${esc(cur)}</b>`,
        opt("data-sub", "", !S.sub, "全部") + items.map(([k, n]) => opt("data-sub", k, S.sub === k, esc(n), sc.get(k))).join(""),
        { active: !!S.sub, wide: items.length > 10 }));
    }

    if (S.view === "venue") {
      const order = [...(S.data.venues || []), "其他已录用"].filter((v) => vc.get(v) || S.venue === v);
      out.push(dd("venue", "会议", `<b>${esc(S.venue || "全部")}</b>`,
        opt("data-venue", "", !S.venue, "全部") + order.map((v) => opt("data-venue", v, S.venue === v, esc(v), vc.get(v) || 0)).join(""),
        { active: !!S.venue, wide: order.length > 10 }));
    }

    if (S.view === "insight") {
      const types = INS_TYPES.filter((t) => ic.get(t) || S.it === t);
      out.push(dd("it", "类型", `<b>${esc(S.it || "全部")}</b>`,
        opt("data-it", "", !S.it, "全部") + types.map((t) => opt("data-it", t, S.it === t, insType(t), ic.get(t))).join(""),
        { active: !!S.it }));
    }

    const SORTS = { add: "收录时间", date: "发表日期", score: "相关度" };
    const sort = S.sort || defaultSort();
    out.push(dd("sort", "排序", `<b>${SORTS[sort]}</b>`, Object.entries(SORTS).map(([k, v]) => opt("data-sort", k, sort === k, v)).join("")));

    const nOn = [S.onlyNew, S.hideRead, S.onlyDigest, S.view === "venue" && S.hl].filter(Boolean).length;
    out.push(dd("flt", "", `<b>筛选</b>${nOn ? `<span class="badge-n">${nOn}</span>` : ""}`,
      chk("only-new", S.onlyNew, "只看新增") + chk("hide-read", S.hideRead, "隐藏已读") +
      chk("only-digest", S.onlyDigest, "只看有速览", !S.papers.some((p) => p.about)) +
      chk("only-hl", S.hl, "只看 Oral / Spotlight / Highlight", S.view !== "venue"),
      { active: nOn > 0 }));

    const open = $("#dds").querySelector("details[open]")?.dataset.dd;
    $("#dds").innerHTML = out.join("");
    if (open === "flt") $("#dds").querySelector('[data-dd="flt"]').open = true;  // 勾选框连续点，菜单别收起
  }

  // 顶部概览：最近一次更新新增多少、各方向总量（点一下直接筛选）
  function renderHero() {
    const maxAdd = S.maxAdd;
    const fresh = S.papers.filter((p) => p.add === maxAdd).length;
    const cnt = {};
    for (const p of S.papers) for (const t of p.tp || []) cnt[t] = (cnt[t] || 0) + 1;
    const nd = S.papers.filter((p) => p.about).length;
    const all = fresh === S.papers.length;
    const day = maxAdd ? `${+maxAdd.slice(5, 7)} 月 ${+maxAdd.slice(8, 10)} 日` : "";
    const html = `<div class="orb" aria-hidden="true">${"<i></i>".repeat(9)}<b></b></div>
      <div class="big"><span data-count="${fresh}">${fresh}</span><small>${all ? "篇论文已收录" : day + "新收录"}</small></div>
      <div class="stats">${TOPIC_ORDER.filter((t) => cnt[t]).map((t) =>
        `<div class="st" data-topic="${t}" style="--c:${topicColor(t)}" title="只看${TOPIC_NAME[t]}"><i class="dot"></i><b data-count="${cnt[t]}">${cnt[t]}</b><span>${TOPIC_NAME[t]}</span></div>`).join("")}
        ${nd ? `<div class="st" data-act="digest" style="--c:var(--accent-2)" title="只看有中文速览的"><i class="dot"></i><b data-count="${nd}">${nd}</b><span>篇中文速览</span></div>` : ""}</div>`;
    if (html !== lastHero) { $("#hero").innerHTML = html; lastHero = html; }
  }

  let counted = false, lastHero = "";
  function countUp() {
    if (counted || matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    counted = true;
    const els = [...document.querySelectorAll("#hero [data-count]")];
    const t0 = performance.now(), dur = 1100;
    const ease = (x) => 1 - Math.pow(1 - x, 4);
    const step = (now) => {
      const k = Math.min(1, (now - t0) / dur);
      for (const el of els) el.textContent = Math.round(+el.dataset.count * ease(k));
      if (k < 1) requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  }

  // 卡片跟随鼠标 3D 倾斜（只在有鼠标、没有开「减少动态效果」时）
  function bindTilt() {
    if (!matchMedia("(hover: hover) and (pointer: fine)").matches || matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    let cur = null, raf = 0, ev = null;
    const MAX = 2.6;
    const apply = () => {
      raf = 0;
      if (!cur || !ev) return;
      const r = cur.getBoundingClientRect();
      const x = (ev.clientX - r.left) / r.width, y = (ev.clientY - r.top) / r.height;
      cur.style.setProperty("--mx", `${(x * 100).toFixed(1)}%`);
      cur.style.setProperty("--my", `${(y * 100).toFixed(1)}%`);
      cur.style.setProperty("--ry", `${((x - 0.5) * 2 * MAX).toFixed(2)}deg`);
      cur.style.setProperty("--rx", `${((0.5 - y) * 2 * MAX * Math.min(1, 260 / r.height)).toFixed(2)}deg`);
    };
    const reset = (el) => {
      el.classList.remove("tilt");
      for (const k of ["--rx", "--ry", "--mx", "--my"]) el.style.removeProperty(k);
    };
    $("#list").addEventListener("pointermove", (e) => {
      const c = e.target.closest(".card");
      if (c !== cur) { if (cur) reset(cur); cur = c; if (cur) cur.classList.add("tilt"); }
      ev = e;
      if (cur && !raf) raf = requestAnimationFrame(apply);
    });
    $("#list").addEventListener("pointerleave", () => { if (cur) reset(cur); cur = null; });
  }

  function renderSummary() {
    const n = S.list.length;
    const newCount = S.baseline ? baseList().filter(isNew).length : 0;
    const nd = S.list.filter((p) => p.about).length;
    const parts = [`<span><b>${n}</b> 篇${nd ? `（${nd} 篇有中文速览）` : ""}</span>`];
    if (S.view !== "stars" && S.baseline) {
      parts.push(newCount ? `<span>自上次访问新增 <b>${newCount}</b> 篇${S.onlyNew ? "" : ` · <button class="link" data-act="only-new">只看新增</button>`}</span>`
        : `<span>自上次访问没有新论文</span>`);
    }
    if (S.q && S.absLoading) parts.push(`<span class="muted">正在载入全部摘要，结果会再更新…</span>`);
    if (S.view === "stars" && n) parts.push(`<button class="link" data-act="export-bib">导出 BibTeX</button>`);
    if (S.view === "insight") parts.push(`<span class="muted">只看每篇论文最关键的洞察，点开看依据和作者原话。洞察在后台慢慢生成，每次更新补一批</span>`);
    if (S.q || S.sub || S.venue || S.it || S.topic !== "all" || S.onlyNew || S.hl) parts.push(`<button class="link" data-act="reset">清除筛选</button>`);
    $("#summary").innerHTML = parts.join("");
  }

  // ------------------------------------------------------------ 渲染：卡片
  function hilite(text) {
    let s = esc(text);
    if (!S.q) return s;
    for (const w of S.q.split(/\s+/).filter((w) => w.length > 1)) {
      const rx = new RegExp(`(${w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")})`, "ig");
      s = s.replace(rx, "<mark>$1</mark>");
    }
    return s;
  }

  function authorsLine(au) {
    if (!au || !au.length) return "";
    const a = au.length > 8 ? [...au.slice(0, 6), "…", au[au.length - 1]] : au;
    return a.map(esc).join(", ");
  }

  function card(p, idx) {
    const L = p.l || {};
    const titleHref = L.arxiv || L.page || L.openreview || L.virtual || pdfOf(p) || "#";
    const badges = [];
    if (p.src === "venue") badges.push(`<span class="badge venue">${esc(p.v)}</span>`);
    else if (p.v) badges.push(`<span class="badge accepted" title="作者在 arXiv 评论中标注的录用信息">已录用 ${esc(p.v)}</span>`);
    else badges.push(`<span class="badge">arXiv ${esc(p.d)}</span>`);
    if (p.st) badges.push(`<span class="badge hl">${esc(p.st)}</span>`);
    for (const t of p.tp || []) badges.push(`<span class="badge"><span class="dot" style="background:${topicColor(t)};color:${topicColor(t)}"></span>${TOPIC_NAME[t] || t}</span>`);
    if (p.src === "venue" && p.ad) badges.push(`<span>arXiv ${esc(p.ad)}</span>`);
    if (isNew(p)) badges.push(`<span class="badge new">● 新</span>`);

    const links = [];
    const pdf = pdfOf(p);
    if (pdf) links.push(`<a href="${esc(pdf)}" target="_blank" rel="noopener">PDF</a>`);
    if (L.arxiv) links.push(`<a href="${esc(L.arxiv)}" target="_blank" rel="noopener">arXiv</a>`);
    if (L.code) links.push(`<a href="${esc(L.code)}" target="_blank" rel="noopener">代码</a>`);
    if (L.project) links.push(`<a href="${esc(L.project)}" target="_blank" rel="noopener">项目页</a>`);
    if (L.openreview) links.push(`<a href="${esc(L.openreview)}" target="_blank" rel="noopener">OpenReview</a>`);
    if (L.page && !L.arxiv) links.push(`<a href="${esc(L.page)}" target="_blank" rel="noopener">论文页</a>`);
    else if (L.virtual && !L.page) links.push(`<a href="${esc(L.virtual)}" target="_blank" rel="noopener">会议页</a>`);
    if ((p.ab || p.ab0) && !p.about) links.push(`<a href="#" data-act="translate">翻译</a>`);
    if (L.arxiv) {
      const id = L.arxiv.split("/abs/")[1];
      links.push(`<a href="https://scholar.google.com/scholar?q=${encodeURIComponent(p.t)}" target="_blank" rel="noopener">Scholar</a>`);
      if (id) links.push(`<a href="https://huggingface.co/papers/${esc(id)}" target="_blank" rel="noopener">HF</a>`);
    } else {
      links.push(`<a href="https://scholar.google.com/scholar?q=${encodeURIComponent(p.t)}" target="_blank" rel="noopener">Scholar</a>`);
    }

    const absMode = prefs.abs;
    const abText = p.ab || p.ab0 || "";
    const absCls = !abText ? "none" : absMode === "open" ? "open" : absMode === "hide" ? "none" : "";
    const subs = (p.sub || []).map((s) => `<span data-sub="${esc(s)}" title="按这个细分筛选">${esc(s.split(":")[1])}</span>`).join("");
    const starred = !!stars[p.id], done = !!read[p.id];
    const tps = (p.tp || []).slice().sort((a, b) => ACCENT_ORDER.indexOf(a) - ACCENT_ORDER.indexOf(b));
    const accent = tps.length ? ` style="--c:${topicColor(tps[0])};--c2:${topicColor(tps[1] || tps[0])}"` : "";
    return `<article class="card ${done ? "read" : ""} ${idx === S.focus ? "focus" : ""}" data-id="${esc(p.id)}" data-idx="${idx}"${accent}>
      <div class="meta">${badges.join("")}</div>
      <h3 class="title"><a href="${esc(titleHref)}" target="_blank" rel="noopener">${hilite(p.t)}</a></h3>
      <div class="authors">${hilite(authorsLine(p.au))}</div>
      ${p.about ? brief(p) : `${p.tldr ? `<p class="tldr"><b>TL;DR</b> ${esc(p.tldr)}</p>` : ""}
      <p class="abs ${absCls}" data-act="abs" title="点击展开 / 收起">${hilite(abText)}</p>`}
      ${p.cm ? `<div class="comment">作者备注：${hilite(p.cm)}</div>` : ""}
      ${subs ? `<div class="subs">${subs}</div>` : ""}
      <div class="actions">${(links.length > 4 ? links.slice(0, 3) : links).join("")}${links.length > 4 ? `<details class="dd more-links"><summary>更多${CARET}</summary><div class="dd-menu">${links.slice(3).join("")}</div></details>` : ""}<span class="sp"></span>
        <button class="act star ${starred ? "on" : ""}" data-act="star" title="收藏 (s)">${starred ? "★" : "☆"}<span class="txt">${starred ? "已收藏" : "收藏"}</span></button>
        <button class="act done ${done ? "on" : ""}" data-act="read" title="标记已读 (r)">✓<span class="txt">${done ? "已读" : "标记已读"}</span></button>
      </div>
    </article>`;
  }

  // ------------------------------------------------------------ 洞察
  const INS_TYPES = ["发现现象", "找准瓶颈", "去繁就简", "跨界借用", "换个视角"];
  const INS_CLS = { 发现现象: "it-1", 找准瓶颈: "it-2", 去繁就简: "it-3", 跨界借用: "it-4", 换个视角: "it-5" };
  const INS_TIP = { 发现现象: "观察或实验发现了一个规律", 找准瓶颈: "指出前人真正卡住的原因", 去繁就简: "某个常用组件或假设其实不需要",
    跨界借用: "把别处已有的能力拿来用", 换个视角: "把问题换一种方式表述" };
  const insType = (t) => (t ? `<span class="ins-type ${INS_CLS[t] || ""}" title="${esc(INS_TIP[t] || "")}">${esc(t)}</span>` : "");
  const cardOf = (p, idx) => (S.view === "insight" && p.ins ? insightCard(p, idx) : card(p, idx));

  function insightCard(p, idx) {
    const L = p.l || {};
    const titleHref = L.arxiv || L.page || L.openreview || L.virtual || pdfOf(p) || "#";
    const badges = [];
    for (const t of p.tp || []) badges.push(`<span class="badge"><span class="dot" style="background:${topicColor(t)};color:${topicColor(t)}"></span>${TOPIC_NAME[t] || t}</span>`);
    badges.push(p.src === "venue" ? `<span class="badge venue">${esc(p.v)}</span>` : p.v ? `<span class="badge accepted">已录用 ${esc(p.v)}</span>` : `<span class="badge">arXiv ${esc(p.d)}</span>`);
    if (p.task) badges.push(`<span class="ins-task">${hilite(p.task)}</span>`);
    if (isNew(p)) badges.push(`<span class="badge new">● 新</span>`);
    const starred = !!stars[p.id], done = !!read[p.id];
    const tps = (p.tp || []).slice().sort((a, b) => ACCENT_ORDER.indexOf(a) - ACCENT_ORDER.indexOf(b));
    const accent = tps.length ? ` style="--c:${topicColor(tps[0])};--c2:${topicColor(tps[1] || tps[0])}"` : "";
    return `<article class="card ins-card ${done ? "read" : ""} ${idx === S.focus ? "focus" : ""}" data-id="${esc(p.id)}" data-idx="${idx}"${accent}>
      <div class="meta">${insType(p.it)}${badges.join("")}</div>
      <p class="ins-big" data-act="detail">${hilite(p.ins)}</p>
      <div class="ins-title"><a href="${esc(titleHref)}" target="_blank" rel="noopener" lang="en">${hilite(p.t)}</a></div>
      <div class="actions"><button class="more-btn" data-act="detail">依据 · 作者原话 · 故事线 →</button><span class="sp"></span>
        <button class="act star ${starred ? "on" : ""}" data-act="star" title="收藏 (s)">${starred ? "★" : "☆"}<span class="txt">${starred ? "已收藏" : "收藏"}</span></button>
        <button class="act done ${done ? "on" : ""}" data-act="read" title="标记已读 (r)">✓<span class="txt">${done ? "已读" : "标记已读"}</span></button>
      </div>
    </article>`;
  }

  function insightHtml(d) {
    const g = d.insight;
    if (!g || !g.text) return "";
    const q = g.quote;
    const row = (k, v) => (v ? `<div class="ins-row"><div class="ins-rk">${k}</div><div class="ins-rv">${v}</div></div>` : "");
    return `<div class="insight-box">
        ${insType(g.type)}
        <p class="ins-text">${esc(g.text)}</p>
        ${row("凭什么这么说", g.basis ? esc(g.basis) : "")}
        ${row(`作者原话${q && q.sec ? `<span class="muted">（${esc(q.sec)}）</span>` : ""}`, q ? `<blockquote class="ins-quote"><span class="en" lang="en">${esc(q.en)}</span>${q.zh ? `<span class="zh">${esc(q.zh)}</span>` : ""}</blockquote>` : "")}
        ${row("还能用在哪 <span class=\"muted\">AI 推测</span>", g.reuse ? esc(g.reuse) : "")}
      </div>
      <p class="note">由开源小模型从作者原话里提炼，可能不准，以原文为准。</p>`;
  }

  // ------------------------------------------------------------ 解读：卡片上的摘要
  const LV_CLS = { 必读: "lv-1", 精读: "lv-2", 略读: "lv-3", 了解: "lv-4" };
  const catPath = (c) => String(c || "").split(/\s*›\s*/).filter(Boolean).map((x) => `<span>${esc(x)}</span>`).join("");
  const splitInnov = (x) => (typeof x === "string" ? (x.includes("｜") ? x.split("｜") : ["", x]) : [x.h || "", x.d || ""]);

  function brief(p) {
    const innov = prefs.innov !== "hide" && (p.innov || []).length
      ? `<ul class="innov">${p.innov.map((x) => { const [h, d] = splitInnov(x); return `<li>${h ? `<b>${hilite(h)}</b>` : ""}${hilite(d)}</li>`; }).join("")}</ul>` : "";
    return `<div class="brief">
        ${p.lv || !p.mt ? `<div class="cat-line">${p.lv ? `<span class="lv ${LV_CLS[p.lv] || ""}">${esc(p.lv)}</span>` : ""}<span class="cat">${catPath(p.cat)}</span></div>` : ""}
        ${p.task ? `<div class="gist"><span class="task">${hilite(p.task)}</span>${p.kd ? `<span class="kind">${esc(p.kd)}</span>` : ""}</div>` : ""}
        ${p.hk ? `<div class="hook">${hilite(p.hk)}</div>` : ""}
        ${p.ins ? `<div class="ins-line" data-act="detail" title="点开看依据和作者原话"><span class="ins-k">洞察</span>${hilite(p.ins)}</div>` : ""}
        <div class="about">${p.mt && !p.task ? `<span class="mt-tag" title="摘自原文，机器翻译">机翻</span>` : ""}${p.hk ? `<b class="about-lbl">做了什么</b>` : ""}${hilite(p.about)}</div>
        ${p.task ? `<p class="gain" ${p.gn ? "" : "hidden"}>${p.gn ? `<b>亮点</b>${hilite(p.gn)}` : ""}</p>` : ""}
        <p class="abs abs-zh ${p.az && prefs.abs !== "hide" ? "" : "none"} ${prefs.abs === "open" ? "open" : ""}" data-act="abs" title="点击展开 / 收起">${p.az ? `<b class="abs-lbl">摘要</b>${hilite(p.az)}` : ""}</p>
        ${innov}
        <button class="more-btn" data-act="detail">${p.mt ? (p.hk ? `故事线<span class="muted">：主张 · 前人 · 问题 · 方法 · 实验证明${p.fg ? " · 网络图" : ""}</span>` : p.lt ? `速览<span class="muted">：中文摘要（完整版排队中）</span>` : `速览<span class="muted">：中文摘要 · ${p.fg ? "网络图 · " : ""}创新点 · 方法 · 结论</span>`) : `阅读解读<span class="muted">：精髓 · ${p.fg ? "网络图 · " : ""}方法 · 实验 · 中英摘要</span>`} →</button>
      </div>`;
  }

  const digestCache = new Map();
  async function loadDigest(p) {
    if (digestCache.has(p.dg)) return digestCache.get(p.dg);
    const r = await fetch(`data/digest/${encodeURIComponent(p.dg)}.json`);
    if (!r.ok) throw new Error(r.status);
    const d = await r.json();
    digestCache.set(p.dg, d);
    return d;
  }

  // ------------------------------------------------------------ 解读：阅读页
  const SRC_NAME = { "arxiv-html": "arXiv 全文", pdf: "PDF 全文", abstract: "摘要" };
  const paras = (t) => String(t || "").split(/\n\s*\n|\n/).filter((x) => x.trim()).map((x) => `<p>${esc(x.trim())}</p>`).join("");
  // 结果里的数字加粗，方便扫读
  const nums = (t) => esc(t).replace(/(?<![A-Za-z\d.δ_-])([+\-−±]?\d+(?:\.\d+)?\s?(?:%|×|x\b|dB|ms|FPS|fps|pp|[MBK]\b)?)(?![A-Za-z\d])/g, '<span class="num">$1</span>');

  function figureHtml(f, zh, label, cls) {
    if (!f || !(f.imgs || []).length) return "";
    const imgs = f.imgs.map((u) => `<a href="${esc(u)}" target="_blank" rel="noopener" title="查看原图"><img src="${esc(u)}" loading="lazy" alt="${esc(label)}"></a>`).join("");
    return `<figure class="r-fig ${cls || ""}">
      <div class="imgs ${f.imgs.length > 1 ? "multi" : ""}">${imgs}</div>
      <figcaption>
        <span class="fig-no">${esc(label)} · Figure ${esc(f.num)}</span>${zh ? esc(zh) : ""}
        ${f.cap ? `<details><summary>原图注</summary><p lang="en">${esc(f.cap)}</p></details>` : ""}
      </figcaption></figure>`;
  }

  function readerHtml(p, d) {
    const L = p.l || {};
    const S_ = [];   // [id, 标题, html]
    const add = (id, title, html) => { if (html) S_.push([id, title, html]); };
    const list = (arr, f) => (arr || []).filter(Boolean).map(f).join("");

    add("essence", "精髓", d.essence ? `<blockquote class="essence">${esc(d.essence)}</blockquote>` : "");
    add("problem", "问题与动机", paras(d.problem));
    const steps = (d.steps || []).length
      ? `<ol class="steps">${list(d.steps, (x) => `<li><h4>${esc(x.h)}</h4><p>${esc(x.d)}</p></li>`)}</ol>` : "";
    add("method", "方法", [
      figureHtml(d.fig, d.fig_zh, "网络结构图", "wide"),
      d.method_overview ? `<p class="lead">${esc(d.method_overview)}</p>` : "",
      steps,
      !d.method_overview && d.method ? paras(d.method) : "",   // 旧版解读
    ].join(""));
    add("innov", "创新点", (d.innov || []).length ? `<ol class="innov-list">${list(d.innov, (x) => {
      const [h, t] = splitInnov(x); return `<li>${h ? `<h4>${esc(h)}</h4>` : ""}<p>${esc(t)}</p></li>`;
    })}</ol>` : "");
    add("results", "实验结果", (d.results || []).length
      ? `<dl class="results">${list(d.results, (x) => `<dt>${esc(x.h)}</dt><dd>${nums(x.d)}</dd>`)}</dl>`
      : d.res ? `<p>${nums(d.res)}</p>` : "");
    add("compare", "与已有工作", (d.compare || []).length
      ? `<table class="compare"><thead><tr><th>对比工作</th><th>本质区别</th></tr></thead><tbody>${list(d.compare, (x) => `<tr><td>${esc(x.w)}</td><td>${esc(x.d)}</td></tr>`)}</tbody></table>` : "");
    add("limits", "局限与疑问", (d.limits || []).length ? `<ul class="plain">${list(d.limits, (x) => `<li>${esc(x)}</li>`)}</ul>` : "");
    add("inspire", "对我的启发", (d.inspire || []).length ? `<ul class="inspire">${list(d.inspire, (x) => `<li>${esc(x)}</li>`)}</ul>` : "");
    const ab = p.ab || "";
    add("abstract", "摘要", (d.abs_zh || ab) ? `<div class="abs-tabs" role="tablist">
        <button data-abs="zh" class="on">中文</button><button data-abs="en">English</button><button data-abs="both">对照</button></div>
      <div class="abs-body mode-zh"><div class="zh">${paras(d.abs_zh)}</div><div class="en" lang="en">${paras(ab)}</div></div>` : "");
    add("terms", "术语", (d.terms || []).length
      ? `<dl class="terms">${list(d.terms, (x) => `<dt><span lang="en">${esc(x.en)}</span>${x.zh ? ` · ${esc(x.zh)}` : ""}</dt><dd>${esc(x.d)}</dd>`)}</dl>` : "");

    const venue = p.src === "venue" ? `${esc(p.v)}${p.st ? ` · ${esc(p.st)}` : ""}` : p.v ? `已录用 ${esc(p.v)}` : `arXiv ${esc(p.d)}`;
    const links = [];
    const pdf = pdfOf(p);
    if (pdf) links.push(`<a href="${esc(pdf)}" target="_blank" rel="noopener">PDF</a>`);
    if (L.arxiv) links.push(`<a href="${esc(L.arxiv)}" target="_blank" rel="noopener">arXiv</a>`);
    if (L.code) links.push(`<a href="${esc(L.code)}" target="_blank" rel="noopener">代码</a>`);
    if (L.project) links.push(`<a href="${esc(L.project)}" target="_blank" rel="noopener">项目页</a>`);
    if (L.openreview) links.push(`<a href="${esc(L.openreview)}" target="_blank" rel="noopener">OpenReview</a>`);
    const v = d.verdict || {};
    const head = `<header class="r-head">
        <div class="cat-line">${v.level ? `<span class="lv ${LV_CLS[v.level] || ""}">${esc(v.level)}</span>` : ""}<span class="cat">${catPath(d.cat || p.cat)}</span></div>
        <h1 lang="en">${esc(p.t)}</h1>
        <div class="r-meta"><span>${venue}</span><span>${esc(authorsLine(p.au))}</span></div>
        <div class="r-links">${links.join("")}</div>
        <div class="tldr-box"><div class="about">${esc(d.about || p.about)}</div>
          ${v.why ? `<div class="why"><b>${esc(v.level)}</b>：${esc(v.why)}</div>` : ""}</div>
        ${figureHtml(d.teaser, d.teaser_zh, "一图速览", "teaser")}
      </header>`;
    const toc = S_.map(([id, t], i) => `<a href="#r-${id}" data-toc="${id}"><span>${String(i + 1).padStart(2, "0")}</span>${t}</a>`).join("");
    const body = S_.map(([id, t, h], i) => `<section id="r-${id}" class="r-sec"><h2><span class="no">${String(i + 1).padStart(2, "0")}</span>${t}</h2>${h}</section>`).join("");
    const kw = (d.kw || []).length ? `<div class="kw">${d.kw.map((k) => `<span>${esc(k)}</span>`).join("")}</div>` : "";
    return { toc, html: `${head}${body}<footer class="r-foot">${kw}<p class="muted">由 ${esc(d.model || "Claude")} 根据${SRC_NAME[d.src] || "论文"}${d.at ? `于 ${esc(d.at)} ` : ""}生成，可能有误，以原文为准。</p></footer>` };
  }

  // 免费速览：作者原话的机器翻译，每段都能对照英文
  const bi = (x, tag = "p") => x && x.zh ? `<${tag} class="bi"><span class="zh">${esc(x.zh)}</span><span class="en" lang="en">${esc(x.en)}</span></${tag}>` : "";
  function gistBox(d) {
    const g = d.gist || {};
    if (!g.core) return d.about && d.about.zh ? `<div class="tldr-box"><div class="label">这是关于</div>${bi(d.about, "div")}</div>` : "";
    const row = (k, v) => (v ? `<div class="g-row"><span class="g-k">${k}</span><span class="g-v">${esc(v)}</span></div>` : "");
    const en = (d.about || {}).en;
    return `<div class="tldr-box gist-box">${row("任务", g.task + (g.kind && g.kind !== "新方法" ? ` · ${g.kind}` : ""))}${row("核心", g.core)}${row("亮点", g.gain)}
      ${en ? `<details class="g-src"><summary>作者原话</summary><p lang="en">${esc(en)}</p></details>` : ""}</div>`;
  }
  // 故事线：做了什么 → 主张 → 前人 → 问题 → 方法 → 实验证明 → 局限
  function storyHtml(d) {
    const st = d.story;
    if (!st || !st.what) return "";
    const step = (n, k, body, cls = "") => (body ? `<li class="st-step ${cls}"><span class="st-n">${n}</span><div class="st-b"><div class="st-k">${k}</div>${body}</div></li>` : "");
    const txt = (t) => (t ? `<p>${esc(t)}</p>` : "");
    const hd = (xs) => ((xs || []).length ? `<ol class="st-sub">${xs.map((x) => `<li>${x.h ? `<b>${esc(x.h)}</b>` : ""}${esc(x.d)}</li>`).join("")}</ol>` : "");
    const lim = (d.limits || []).filter((x) => x.zh).slice(0, 2);
    let i = 0;
    const N = () => ++i;
    const rows = [
      step(N(), "做了什么", txt(st.what), "st-what"),
      st.claim ? step(N(), "作者主张", txt(st.claim), "st-claim") : "",
      st.prior ? step(N(), "前人怎么做", txt(st.prior)) : "",
      st.gap ? step(N(), "卡在哪 · 这篇解决什么", txt(st.gap)) : "",
      (st.how || []).length ? step(N(), "具体怎么做", hd(st.how) + (d.fig ? `<a class="st-jump" href="#r-method">看网络结构图 ↓</a>` : "")) : "",
      (st.proof || []).length ? step(N(), "实验怎么证明", hd(st.proof), "st-proof") : "",
      lim.length ? step(N(), "局限（作者自己说的）", `<ul class="st-sub">${lim.map((x) => `<li>${esc(x.zh)}</li>`).join("")}</ul>`) : "",
    ].join("");
    return `<ol class="story">${rows}</ol>
      <p class="note">由开源小模型根据${d.ctx ? "摘要和正文（引言、方法、实验）" : d.src === "abstract" ? "摘要" : "摘要和正文摘录"}整理，数字以原文为准。</p>`;
  }
  function readerMtHtml(p, d) {
    const L = p.l || {};
    const S_ = [];
    const add = (id, title, html) => { if (html) S_.push([id, title, html]); };
    const ab = p.ab || "";
    add("insight", "关键洞察", insightHtml(d));
    add("story", "故事线", storyHtml(d));
    add("abstract", "摘要", (d.abs_zh || ab) ? `<div class="abs-tabs" role="tablist">
        <button data-abs="zh" class="on">中文</button><button data-abs="en">English</button><button data-abs="both">对照</button></div>
      <div class="abs-body mode-zh"><div class="zh">${paras(d.abs_zh)}</div><div class="en" lang="en">${paras(ab)}</div></div>`
      + figureHtml(d.teaser, d.teaser && d.teaser.cap_zh, "一图速览", "teaser") : "");
    const m = d.method || {};
    add("contrib", "创新点（原文）", (d.contrib || []).length
      ? `<p class="note">作者在引言里列出的贡献</p><ol class="innov-list">${d.contrib.map((x) => `<li>${bi(x)}</li>`).join("")}</ol>` : "");
    const fig = d.fig ? figureHtml(d.fig, d.fig.cap_zh, "网络结构图", "wide") : "";
    const parts = (m.parts || []).length
      ? `<h4 class="sub">方法由这几部分组成</h4><ol class="parts">${m.parts.map((x) => `<li>${bi(x, "span")}</li>`).join("")}</ol>` : "";
    add("method", "方法（原文 · 网络图）", [fig, (m.paras || []).map((x) => bi(x)).join(""), parts].join("")
      + (m.title && (fig || (m.paras || []).length) ? `<p class="note">摘自原文「${esc(m.title)}」一节的开头</p>` : ""));
    add("concl", "结论（原文）", (d.concl || []).map((x) => bi(x)).join(""));
    add("limits", "局限（原文）", (d.limits || []).length ? `<ul class="plain">${d.limits.map((x) => `<li>${bi(x, "span")}</li>`).join("")}</ul>` : "");
    if (d.lite) add("more", "完整速览", `<p class="note">这篇目前只有中文摘要和要点提炼。创新点、方法、网络结构图正在排队，后台每天自动补上。</p>`);

    const venue = p.src === "venue" ? `${esc(p.v)}${p.st ? ` · ${esc(p.st)}` : ""}` : p.v ? `已录用 ${esc(p.v)}` : `arXiv ${esc(p.d)}`;
    const links = [];
    const pdf = pdfOf(p);
    if (pdf) links.push(`<a href="${esc(pdf)}" target="_blank" rel="noopener">PDF</a>`);
    if (L.arxiv) links.push(`<a href="${esc(L.arxiv)}" target="_blank" rel="noopener">arXiv</a>`);
    if (L.code) links.push(`<a href="${esc(L.code)}" target="_blank" rel="noopener">代码</a>`);
    if (L.project) links.push(`<a href="${esc(L.project)}" target="_blank" rel="noopener">项目页</a>`);
    if (L.openreview) links.push(`<a href="${esc(L.openreview)}" target="_blank" rel="noopener">OpenReview</a>`);
    const head = `<header class="r-head">
        <div class="cat-line"><span class="cat">${catPath(p.cat)}</span></div>
        <h1 lang="en">${esc(p.t)}</h1>
        <div class="r-meta"><span>${venue}</span><span>${esc(authorsLine(p.au))}</span></div>
        <div class="r-links">${links.join("")}</div>
        ${d.story && d.story.what ? `<div class="tldr-box hook-box">${d.story.task ? `<div class="gist"><span class="task">${esc(d.story.task)}</span>${d.story.kind && d.story.kind !== "新方法" ? `<span class="kind">${esc(d.story.kind)}</span>` : ""}</div>` : ""}
          <div class="hook big">${esc(d.story.hook || d.story.what)}</div></div>` : gistBox(d)}
      </header>`;
    const toc = S_.map(([id, t], i) => `<a href="#r-${id}" data-toc="${id}"><span>${String(i + 1).padStart(2, "0")}</span>${t}</a>`).join("");
    const body = S_.map(([id, t, h], i) => `<section id="r-${id}" class="r-sec"><h2><span class="no">${String(i + 1).padStart(2, "0")}</span>${t}</h2>${h}</section>`).join("");
    const src = { "arxiv-html": "arXiv 全文", pdf: "PDF", abstract: "摘要（没拿到全文）" }[d.src] || "原文";
    return { toc, html: `${head}${body}<footer class="r-foot"><p class="muted">内容摘自${src}，由开源模型 ${esc(d.model || "")} 机器翻译${d.at ? `（${esc(d.at)}）` : ""}。翻译可能生硬，点上方「中英对照」或看原文。</p></footer>` };
  }

  const R = { id: null, seq: 0 };
  function readerList() { return S.list.filter((p) => p.about); }
  async function openReader(id, push = true) {
    const p = S.byId.get(id) || stars[id]?.p;
    if (!p || !p.dg) return;
    const seq = ++R.seq;
    R.id = id;
    const el = $("#reader");
    el.hidden = false;
    el.classList.toggle("show-en", !!prefs.showEn);
    $("#r-en").classList.toggle("on", !!prefs.showEn);
    $("#r-en").hidden = !p.mt;
    document.body.classList.add("reading");
    if (push && location.hash !== `#read=${encodeURIComponent(id)}`) history.pushState({ read: id }, "", `#read=${encodeURIComponent(id)}`);
    $("#r-body").innerHTML = `<p class="muted r-loading">加载中…</p>`;
    $("#r-toc").innerHTML = "";
    updateReaderBar();
    el.querySelector(".r-scroll").scrollTop = 0;
    try {
      const [d] = await Promise.all([loadDigest(p), loadAbs(p)]);
      if (seq !== R.seq) return;
      const { toc, html } = d.ver === "mt" ? readerMtHtml(p, d) : readerHtml(p, d);
      $("#r-body").innerHTML = html;
      $("#r-toc").innerHTML = toc;
      spy();
    } catch {
      if (seq === R.seq) $("#r-body").innerHTML = `<p class="muted r-loading">解读加载失败，稍后再试。</p>`;
    }
    if (!read[id]) toggleRead(id, true);
    const idx = S.list.findIndex((x) => x.id === id);
    if (idx >= 0) S.focus = idx;
  }
  function closeReader(pop = true) {
    if ($("#reader").hidden) return;
    $("#reader").hidden = true;
    document.body.classList.remove("reading");
    R.id = null;
    if (pop && location.hash.startsWith("#read=")) history.back();
    const c = document.querySelector(`.card[data-idx="${S.focus}"]`);
    if (c) { setFocus(S.focus); }
  }
  function stepReader(dir) {
    const lst = readerList();
    const i = lst.findIndex((x) => x.id === R.id);
    const q = lst[i + dir];
    if (q) openReader(q.id, false), history.replaceState({ read: q.id }, "", `#read=${encodeURIComponent(q.id)}`);
    else toast(dir > 0 ? "已经是最后一篇有解读的论文" : "已经是第一篇");
  }
  function updateReaderBar() {
    const lst = readerList();
    const i = lst.findIndex((x) => x.id === R.id);
    $("#r-pos").textContent = i >= 0 ? `${i + 1} / ${lst.length}` : "";
    const st = !!stars[R.id];
    const b = $("#r-star");
    b.innerHTML = st ? `★<span class="t"> 已收藏</span>` : `☆<span class="t"> 收藏</span>`;
    b.classList.toggle("on", st);
  }
  function spy() {
    const box = $("#reader .r-scroll");
    const secs = [...document.querySelectorAll("#r-body .r-sec")];
    const links = [...document.querySelectorAll("#r-toc a")];
    let cur = "";
    const id = box.scrollTop + box.clientHeight >= box.scrollHeight - 4 ? secs.at(-1)?.id
      : secs.filter((s) => s.getBoundingClientRect().top < box.getBoundingClientRect().top + 140).at(-1)?.id;
    cur = (id || "").slice(2);
    links.forEach((a) => a.classList.toggle("on", a.dataset.toc === cur));
  }
  function bindReader() {
    const el = $("#reader");
    el.addEventListener("click", (e) => {
      const t = e.target;
      if (t.closest("[data-r=close]")) closeReader();
      else if (t.closest("[data-r=prev]")) stepReader(-1);
      else if (t.closest("[data-r=next]")) stepReader(1);
      else if (t.closest("[data-r=star]")) { toggleStar(R.id); updateReaderBar(); }
      else if (t.closest("[data-r=en]")) {
        prefs.showEn = !prefs.showEn; savePrefs();
        el.classList.toggle("show-en", prefs.showEn); t.closest("button").classList.toggle("on", prefs.showEn);
      }
      else if (t.closest("[data-abs]")) {
        const b = t.closest("[data-abs]"), box = b.parentElement.nextElementSibling;
        b.parentElement.querySelectorAll("button").forEach((x) => x.classList.toggle("on", x === b));
        box.className = `abs-body mode-${b.dataset.abs}`;
      } else if (t.closest("#r-toc a, a.st-jump")) {
        e.preventDefault();
        const a = t.closest("a");
        const sec = document.getElementById("r-" + (a.dataset.toc || a.getAttribute("href").slice(3)));
        sec?.scrollIntoView({ behavior: "smooth", block: "start" });
      }
    });
    let raf = 0;
    el.querySelector(".r-scroll").addEventListener("scroll", () => { cancelAnimationFrame(raf); raf = requestAnimationFrame(spy); }, { passive: true });
    window.addEventListener("popstate", () => {
      const m = location.hash.match(/^#read=(.+)$/);
      if (m) openReader(decodeURIComponent(m[1]), false); else closeReader(false);
    });
  }

  async function toggleAbs(cardEl, force) {
    const el = cardEl.querySelector(".abs");
    if (!el) return;
    const open = force ?? !el.classList.contains("open");
    el.classList.toggle("open", open);
    const p = S.byId.get(cardEl.dataset.id) || stars[cardEl.dataset.id]?.p;
    if (open && p && !p.ab && !el.classList.contains("abs-zh")) {
      await loadAbs(p);
      if (p.ab) el.innerHTML = hilite(p.ab);
    }
  }



  function translateUrl(p) {
    let text = `${p.t}\n\n${p.ab || ""}`;
    if (text.length > 1800) text = text.slice(0, 1800);
    const t = encodeURIComponent(text);
    switch (prefs.translator) {
      case "google": return `https://translate.google.com/?sl=en&tl=zh-CN&op=translate&text=${t}`;
      case "deepl": return `https://www.deepl.com/translator#en/zh-hans/${t}`;
      default: return `https://www.bing.com/translator?from=en&to=zh-Hans&text=${t}`;
    }
  }

  function renderList(reset = true) {
    const el = $("#list");
    if (reset) { S.shown = 0; el.innerHTML = ""; }
    if (!S.list.length) {
      el.innerHTML = `<div class="empty">${S.view === "stars" ? "还没有收藏。看到喜欢的论文点「☆ 收藏」。" : S.view === "insight" && !S.papers.some((p) => p.ins) ? "洞察正在后台生成，下一次更新后这里就会有内容。" : "没有符合条件的论文。"}</div>`;
      $("#more").textContent = "";
      return;
    }
    const next = S.list.slice(S.shown, S.shown + PAGE);
    el.insertAdjacentHTML("beforeend", next.map((p, i) => cardOf(p, S.shown + i)).join(""));
    fillAz(next);
    if (prefs.abs === "open") {
      for (const p of next) {
        if (p.ab || p.about) continue;
        loadAbs(p).then(() => {
          const c = document.querySelector(`.card[data-id="${CSS.escape(p.id)}"] .abs`);
          if (c && p.ab) c.innerHTML = hilite(p.ab);
        });
      }
    }
    S.shown += next.length;
    $("#more").textContent = S.shown < S.list.length ? `已显示 ${S.shown} / ${S.list.length}，继续下滑加载更多` : (S.list.length > 8 ? "到底了" : "");
  }

  function render() {
    if (!S.data) return;
    const trends = S.view === "trends";
    $("#filters").hidden = trends; $("#summary").hidden = trends; $("#list").hidden = trends; $("#more").hidden = trends;
    $("#trends").hidden = !trends;
    $("#star-count").textContent = Object.keys(stars).length || "";
    $("#hero").hidden = trends || S.view === "stars";
    if (trends) { renderTrends(); return; }
    if (S.view !== "stars") { renderHero(); countUp(); }
    const c = compute();
    S.focus = -1;
    renderFilters(c);
    renderSummary();
    renderList(true);
  }

  // ------------------------------------------------------------ 动向
  const STOP = new Set(("a an the of for and in on with via to from by at as is are be we our its into towards toward using based " +
    "learning model models method approach framework network networks deep data via new efficient effective large scale " +
    "image images visual vision video videos multimodal multi-modal language 3d task tasks through beyond without").split(" "));

  // 每个主题自身的定义词太显眼，不计入高频词
  const TOPIC_STOP = {
    mllm: ["mllm", "mllms", "llm", "llms", "vlm", "vlms", "lvlm", "lvlms", "vision-language", "multimodal large", "large language", "large vision-language"],
    depth: ["depth", "estimation", "depth estimation"],
    pano: ["panoramic", "panorama", "panoramas", "360", "360deg", "omnidirectional", "360-degree"],
    world: ["world", "model", "models", "world model", "world models"],
  };
  function topTerms(papers, k = 18, topic = null) {
    const stop = new Set(TOPIC_STOP[topic] || []);
    const cnt = new Map();
    for (const p of papers) {
      const words = p.t.replace(/[^A-Za-z0-9\- ]+/g, " ").split(/\s+/).filter(Boolean);
      const seen = new Set();
      for (let i = 0; i < words.length; i++) {
        const w1 = words[i].toLowerCase(), w2 = (words[i + 1] || "").toLowerCase();
        if (w1.length > 2 && !STOP.has(w1) && !/^\d+$/.test(w1)) seen.add(words[i].length <= 6 && words[i] === words[i].toUpperCase() && /[A-Z]/.test(words[i]) ? words[i] : w1);
        if (w2 && !STOP.has(w1) && !STOP.has(w2) && w1.length > 2 && w2.length > 2) seen.add(`${w1} ${w2}`);
      }
      for (const s of seen) if (!stop.has(s.toLowerCase())) cnt.set(s, (cnt.get(s) || 0) + 1);
    }
    return [...cnt.entries()].filter(([, n]) => n >= 2).sort((a, b) => b[1] - a[1] || a[0].length - b[0].length).slice(0, k);
  }

  function barList(rows, color, onClick, opts = {}) {
    const max = Math.max(1, ...rows.map((r) => Math.max(r.n, r.n2 || 0)));
    return `<div class="bars">${rows.map((r) => `
      <div class="bar" data-click="${esc(onClick ? onClick(r) : "")}" data-tip="${esc(r.tip || `${r.label}：${r.n} 篇`)}">
        <span class="lab">${esc(r.label)}</span>
        <span class="track">${r.n2 != null ? `<span class="fill ghost" style="width:${(r.n2 / max) * 100}%;background:${color}"></span>` : ""}<span class="fill" style="width:${(r.n / max) * 100}%;background:${color};${r.n2 != null ? "height:60%;top:20%" : ""}"></span></span>
        <span class="val">${opts.pct ? r.n.toFixed(0) + "%" : r.n}</span>
      </div>`).join("")}</div>`;
  }

  function weekStart(iso) {
    const d = new Date(iso + "T00:00:00Z");
    const day = (d.getUTCDay() + 6) % 7; // 周一为一周开始
    d.setUTCDate(d.getUTCDate() - day);
    return d.toISOString().slice(0, 10);
  }

  function weekBars(papers, color) {
    const weeks = new Map();
    const thisWeek = weekStart(new Date().toISOString().slice(0, 10));
    for (let i = 11; i >= 0; i--) {
      const d = new Date(thisWeek + "T00:00:00Z"); d.setUTCDate(d.getUTCDate() - 7 * i);
      weeks.set(d.toISOString().slice(0, 10), 0);
    }
    const first = [...weeks.keys()][0];
    for (const p of papers) { const w = weekStart(p.d); if (w >= first && weeks.has(w)) weeks.set(w, weeks.get(w) + 1); }
    // 只显示有数据覆盖的周（数据从第一次抓取开始积累）
    const earliest = papers.reduce((m, p) => (p.d < m ? p.d : m), "9999");
    const entries = [...weeks.entries()].filter(([w]) => w >= weekStart(earliest));
    if (!entries.length) return `<p class="desc">数据还不够。</p>`;
    const max = Math.max(1, ...entries.map(([, n]) => n));
    const last = entries.length - 1;
    const peak = entries.reduce((bi, e, i) => (e[1] > entries[bi][1] ? i : bi), 0);
    return `<div class="weeks">${entries.map(([w, n], i) => `
        <div class="wk" data-tip="${w} 这一周：${n} 篇${i === last ? "（本周进行中）" : ""}">
          ${i === last || i === peak ? `<span class="lbl">${n}</span>` : ""}
          <span class="col" style="height:${(n / max) * 100}%;background:${color};${i === last ? "opacity:.55" : ""}"></span>
        </div>`).join("")}</div>
      <div class="weeks-axis"><span>${entries[0][0].slice(5)}</span><span>本周</span></div>`;
  }

  function renderTrends() {
    const P = S.papers;
    const arx = P.filter((p) => p.src === "arxiv");
    const ven = P.filter((p) => p.src === "venue");
    const d7 = daysAgo(7), d14 = daysAgo(14), d30 = daysAgo(30);
    const kpi = (t) => {
      const has = (p) => (p.tp || []).includes(t);
      const a = arx.filter((p) => has(p) && p.d >= d7).length;
      const b = arx.filter((p) => has(p) && p.d >= d14 && p.d < d7).length;
      const delta = b ? Math.round(((a - b) / b) * 100) : null;
      return `<div class="kpi"><div class="k"><span class="dot" style="width:8px;height:8px;border-radius:50%;background:${topicColor(t)}"></span>${TOPIC_NAME[t]}</div>
        <div class="v">${a}</div><div class="d">近 7 天 arXiv 新论文${delta == null ? "" : ` · 比前一周 ${delta >= 0 ? "+" : ""}${delta}%`}</div></div>`;
    };
    let html = `<section class="panel"><h2>近况</h2><p class="desc">arXiv 每周新论文数（按提交日期）。点任意条目可跳到对应筛选。</p>
      <div class="kpis">${["mllm", "world", "depth", "pano"].map(kpi).join("")}</div></section>`;

    for (const t of ["mllm", "world", "depth", "pano"]) {
      const color = topicColor(t);
      const has = (p) => (p.tp || []).includes(t);
      const tv = ven.filter(has), ta = arx.filter(has);
      const recent = ta.filter((p) => p.d >= d30);
      // 各会议篇数
      const vrows = (S.data.venues || []).map((v) => ({ label: v, n: tv.filter((p) => p.v === v).length, v }))
        .filter((r) => r.n);
      // 细分方向：会议 vs 近 30 天 arXiv 占比
      const names = (S.data.subtags || {})[t] || [];
      const share = (arr, n) => (arr.length ? (arr.filter((p) => (p.sub || []).includes(`${t}:${n}`)).length / arr.length) * 100 : 0);
      const srows = names.map((n) => ({ label: n, n: share(recent, n), n2: share(tv, n), sub: `${t}:${n}`,
        tip: `${n}：近 30 天 arXiv ${share(recent, n).toFixed(0)}% · 顶会 ${share(tv, n).toFixed(0)}%` }))
        .filter((r) => r.n || r.n2).sort((a, b) => b.n - a.n);
      const terms = topTerms(recent, 18, t);
      html += `<section class="panel">
        <h2><span class="dot" style="background:${color}"></span>${TOPIC_NAME[t]}</h2>
        <p class="desc">顶会共 ${tv.length} 篇 · arXiv 近 30 天 ${recent.length} 篇</p>
        <div class="cols">
          <div><h3>arXiv 每周新论文</h3>${weekBars(ta, color)}</div>
          <div><h3>各会议篇数</h3>${vrows.length ? barList(vrows, color, (r) => `venue|${t}|${r.v}`) : `<p class="desc">暂无</p>`}</div>
          <div><h3>细分方向占比</h3>
            <div class="legend"><span><i style="background:${color}"></i>近 30 天 arXiv</span><span><i style="background:${color};opacity:.28"></i>顶会</span></div>
            ${srows.length ? barList(srows, color, (r) => `sub|${t}|${r.sub}`, { pct: true }) : `<p class="desc">暂无</p>`}</div>
          <div><h3>近 30 天 arXiv 标题高频词</h3>
            <div class="terms">${terms.map(([w, n]) => `<span data-click="q|${t}|${esc(w)}">${esc(w)}<i>${n}</i></span>`).join("") || `<span class="muted">暂无</span>`}</div></div>
        </div></section>`;
    }
    html += `<section class="panel"><h2>数据来源</h2><p class="desc">每个会议抓到的论文数 / 命中你关注方向的篇数</p>
      ${barList(Object.values(S.data.stats || {}).filter((s) => s.total).map((s) => ({ label: s.name, n: s.matched,
        tip: `${s.name}：共 ${s.total} 篇${s.abstracts != null ? `（已取得摘要 ${s.abstracts}）` : ""}，命中 ${s.matched} 篇` })), "var(--accent)")}</section>`;
    $("#trends").innerHTML = html;
  }

  // ------------------------------------------------------------ 交互
  function applyView(v, first = false) {
    if (!VIEW_KEYS.includes(v)) v = "feed";
    S.view = v; prefs.view = v; savePrefs();
    if (!first) { S.venue = null; S.sub = null; S.hl = false; S.it = null; }
    S.sort = null;
    document.querySelectorAll("#views button").forEach((b) => b.classList.toggle("on", b.dataset.view === v));
    render();
    if (!first) window.scrollTo({ top: 0 });
  }

  function toggleStar(id) {
    const p = S.byId.get(id) || (stars[id] && stars[id].p);
    if (!p) return;
    if (stars[id]) { delete stars[id]; toast("已取消收藏"); }
    else { stars[id] = { p: slim(p), at: Date.now() }; toast("已收藏"); }
    store.set("stars", stars);
    refreshCard(id);
    $("#star-count").textContent = Object.keys(stars).length || "";
  }
  function toggleRead(id, force) {
    const on = force ?? !read[id];
    if (on) read[id] = Date.now(); else delete read[id];
    store.set("read", read);
    refreshCard(id);
  }
  function refreshCard(id) {
    const el = document.querySelector(`.card[data-id="${CSS.escape(id)}"]`);
    if (!el) return;
    const idx = +el.dataset.idx;
    const p = S.list[idx] || S.byId.get(id);
    const wasOpen = el.querySelector(".abs")?.classList.contains("open");
    el.outerHTML = cardOf(p, idx);
    const nel = document.querySelector(`.card[data-id="${CSS.escape(id)}"]`);
    if (wasOpen) nel?.querySelector(".abs")?.classList.add("open");
  }

  function setFocus(i) {
    const cards = document.querySelectorAll(".card");
    if (!cards.length) return;
    i = Math.max(0, Math.min(i, S.list.length - 1));
    while (i >= S.shown && S.shown < S.list.length) renderList(false);
    document.querySelectorAll(".card.focus").forEach((c) => c.classList.remove("focus"));
    const el = document.querySelector(`.card[data-idx="${i}"]`);
    if (!el) return;
    S.focus = i;
    el.classList.add("focus");
    el.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }
  const focusedId = () => document.querySelector(".card.focus")?.dataset.id;

  function bindEvents() {
    $("#theme-btn").addEventListener("click", () => {
      const t = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
      prefs.theme = t; savePrefs(); applyTheme(t);
    });
    $("#hero").addEventListener("click", (e) => {
      const b = e.target.closest(".st"); if (!b) return;
      if (b.dataset.act === "digest") { S.onlyDigest = true; }
      else { S.topic = b.dataset.topic; S.sub = null; prefs.topic = S.topic; savePrefs(); }
      render();
      $("#filters").scrollIntoView({ block: "start", behavior: "smooth" });
    });
    $("#views").addEventListener("click", (e) => { const b = e.target.closest("button[data-view]"); if (b) applyView(b.dataset.view); });
    const dds = $("#dds");
    dds.addEventListener("click", (e) => {
      const b = e.target.closest(".dd-opt"); if (!b) return;
      if (b.dataset.topic !== undefined) { S.topic = b.dataset.topic; S.sub = null; prefs.topic = S.topic; savePrefs(); }
      else if (b.dataset.sub !== undefined) S.sub = b.dataset.sub || null;
      else if (b.dataset.venue !== undefined) S.venue = b.dataset.venue || null;
      else if (b.dataset.it !== undefined) S.it = b.dataset.it || null;
      else if (b.dataset.sort) S.sort = b.dataset.sort;
      b.closest("details").open = false;
      render();
    });
    dds.addEventListener("toggle", (e) => {  // 同一时间只开一个
      if (e.target.open) for (const d of dds.querySelectorAll("details[open]")) if (d !== e.target) d.open = false;
    }, true);
    document.addEventListener("click", (e) => {
      for (const d of document.querySelectorAll("details.dd[open]")) if (!d.contains(e.target)) d.open = false;
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") for (const d of document.querySelectorAll("details.dd[open]")) { d.open = false; d.querySelector("summary").focus(); }
    });
    dds.addEventListener("change", (e) => {
      const t = e.target;
      if (t.id === "only-hl") S.hl = t.checked;
      else if (t.id === "hide-read") { S.hideRead = t.checked; prefs.hideRead = S.hideRead; savePrefs(); }
      else if (t.id === "only-digest") S.onlyDigest = t.checked;
      else if (t.id === "only-new") {
        if (t.checked && !S.baseline) { toast("第一次访问，还没有「新增」的基准，明天再来看看"); t.checked = false; return; }
        S.onlyNew = t.checked;
      }
      render();
    });
    let qt;
    $("#q").addEventListener("input", (e) => { clearTimeout(qt); qt = setTimeout(() => { S.q = e.target.value.trim(); if (S.q) loadAllAbs(); render(); }, 180); });
    $("#summary").addEventListener("click", (e) => {
      const a = e.target.closest("[data-act]")?.dataset.act;
      if (a === "reset") { S.q = ""; $("#q").value = ""; S.sub = null; S.venue = null; S.it = null; S.topic = "all"; S.onlyNew = false; S.hl = false; render(); }
      if (a === "only-new") { S.onlyNew = true; render(); }
      if (a === "export-bib") exportBib();
    });
    $("#list").addEventListener("click", (e) => {
      const cardEl = e.target.closest(".card"); if (!cardEl) return;
      const id = cardEl.dataset.id;
      const actEl = e.target.closest("[data-act]");
      const act = actEl?.dataset.act;
      if (act === "star") toggleStar(id);
      else if (act === "read") toggleRead(id);
      else if (act === "abs") { if (!getSelection().toString()) toggleAbs(cardEl); }
      else if (act === "translate") {
        e.preventDefault();
        const p = S.byId.get(id) || stars[id]?.p;
        const w = window.open("about:blank", "_blank");
        loadAbs(p).then(() => { if (w) w.location = translateUrl(p); });
      }
      else if (act === "detail") openReader(id);
      else if (e.target.closest(".subs [data-sub]")) {
        const s = e.target.closest("[data-sub]").dataset.sub;
        S.topic = s.split(":")[0]; S.sub = s; render(); window.scrollTo({ top: 0 });
      }
      S.focus = +cardEl.dataset.idx;
      document.querySelectorAll(".card.focus").forEach((c) => c !== cardEl && c.classList.remove("focus"));
    });
    // 点开 PDF/arXiv 等链接视为已读
    $("#list").addEventListener("click", (e) => {
      const a = e.target.closest("a"); if (!a) return;
      const id = a.closest(".card")?.dataset.id;
      if (id && a.dataset.act !== "translate" && !read[id]) setTimeout(() => toggleRead(id, true), 300);
    });
    $("#trends").addEventListener("click", (e) => {
      const el = e.target.closest("[data-click]"); if (!el || !el.dataset.click) return;
      const [kind, t, val] = el.dataset.click.split("|");
      S.topic = t; S.sub = null; S.venue = null; S.q = ""; $("#q").value = "";
      if (kind === "venue") { applyView("venue"); S.topic = t; S.venue = val; render(); }
      else if (kind === "sub") { applyView("feed"); S.topic = t; S.sub = val; render(); }
      else if (kind === "q") { applyView("feed"); S.topic = t; S.q = val; $("#q").value = val; loadAllAbs(); render(); }
    });
    // 图表悬停提示
    const tip = document.createElement("div"); tip.className = "tip"; tip.hidden = true; document.body.appendChild(tip);
    $("#trends").addEventListener("mousemove", (e) => {
      const el = e.target.closest("[data-tip]");
      if (!el) { tip.hidden = true; return; }
      tip.textContent = el.dataset.tip; tip.hidden = false;
      tip.style.left = e.clientX + "px"; tip.style.top = e.clientY + "px";
    });
    $("#trends").addEventListener("mouseleave", () => { tip.hidden = true; });

    // 无限滚动
    new IntersectionObserver((es) => {
      if (es[0].isIntersecting && S.view !== "trends" && S.shown < S.list.length) renderList(false);
    }, { rootMargin: "600px" }).observe($("#more"));

    // 快捷键
    document.addEventListener("keydown", (e) => {
      if (e.target.matches("input, select, textarea") || e.metaKey || e.ctrlKey || e.altKey) {
        if (e.key === "Escape" && e.target.id === "q") e.target.blur();
        return;
      }
      if (document.querySelector("dialog[open]")) return;
      if (R.id) {
        const k = e.key;
        if (k === "Escape" || k === "x") closeReader();
        else if (k === "j" || k === "ArrowRight") stepReader(1);
        else if (k === "k" || k === "ArrowLeft") stepReader(-1);
        else if (k === "s") { toggleStar(R.id); updateReaderBar(); }
        else if (k === "o") { const p = S.byId.get(R.id) || stars[R.id]?.p; const u = p && (pdfOf(p) || p.l?.arxiv); if (u) window.open(u, "_blank"); }
        else return;
        e.preventDefault();
        return;
      }
      const id = focusedId();
      const k = e.key;
      if (k === "j") setFocus(S.focus + 1);
      else if (k === "k") setFocus(S.focus - 1);
      else if (k === "/") { e.preventDefault(); $("#q").focus(); }
      else if (k >= "1" && k <= "6") applyView(VIEW_KEYS[+k - 1]);
      else if (k === "?") $("#keys").showModal();
      else if (!id) return;
      else if (k === "s") toggleStar(id);
      else if (k === "r") toggleRead(id);
      else if (k === "x" || k === "Enter") {
        const c = document.querySelector(".card.focus");
        const p = S.byId.get(id) || stars[id]?.p;
        if (p?.dg) openReader(id); else if (c) toggleAbs(c);
      }
      else if (k === "o") { const p = S.byId.get(id) || stars[id]?.p; const u = p && (pdfOf(p) || p.l?.arxiv); if (u) { window.open(u, "_blank"); toggleRead(id, true); } }
      else if (k === "t") { const p = S.byId.get(id) || stars[id]?.p; if (p) { const w = window.open("about:blank", "_blank"); loadAbs(p).then(() => { if (w) w.location = translateUrl(p); }); } }
      else return;
      e.preventDefault();
    });

    // 设置
    $("#settings-btn").addEventListener("click", () => {
      $("#translator").value = prefs.translator; $("#abstract-mode").value = prefs.abs; $("#innov-mode").value = prefs.innov || "show";
      $("#settings").showModal();
    });
    $("#keys-btn").addEventListener("click", () => $("#keys").showModal());
    $("#translator").addEventListener("change", (e) => { prefs.translator = e.target.value; savePrefs(); render(); });
    $("#abstract-mode").addEventListener("change", (e) => { prefs.abs = e.target.value; savePrefs(); render(); });
    $("#innov-mode").addEventListener("change", (e) => { prefs.innov = e.target.value; savePrefs(); render(); });
    $("#export").addEventListener("click", exportState);
    $("#import").addEventListener("click", () => $("#import-file").click());
    $("#import-file").addEventListener("change", importState);
    $("#export-bib").addEventListener("click", exportBib);
  }

  // ------------------------------------------------------------ 导入导出
  function download(name, text, type) {
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([text], { type }));
    a.download = name; a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  }
  function exportState() {
    download(`论文速刷-记录-${new Date().toISOString().slice(0, 10)}.json`,
      JSON.stringify({ version: 1, stars, read, prefs }, null, 1), "application/json");
  }
  async function importState(e) {
    const f = e.target.files[0]; if (!f) return;
    try {
      const d = JSON.parse(await f.text());
      let ns = 0, nr = 0;
      for (const [k, v] of Object.entries(d.stars || {})) if (!stars[k]) { stars[k] = v; ns++; }
      for (const [k, v] of Object.entries(d.read || {})) if (!read[k]) { read[k] = v; nr++; }
      store.set("stars", stars); store.set("read", read);
      toast(`已导入：收藏 ${ns} 篇，已读 ${nr} 篇`); render();
    } catch { toast("文件格式不对"); }
    e.target.value = "";
  }
  function bibKey(p) {
    const last = ((p.au || [])[0] || "anon").split(/\s+/).pop().replace(/[^A-Za-z]/g, "").toLowerCase();
    const yr = ((p.v || "").match(/20\d\d/) || [(p.d || "").slice(0, 4)])[0];
    const w = (p.t.match(/[A-Za-z]{4,}/) || ["paper"])[0].toLowerCase();
    return `${last}${yr}${w}`;
  }
  function exportBib() {
    const list = Object.values(stars).map((s) => S.byId.get(s.p.id) || s.p);
    if (!list.length) { toast("还没有收藏"); return; }
    const bib = list.map((p) => {
      const yr = ((p.v || "").match(/20\d\d/) || [(p.d || "").slice(0, 4)])[0];
      const isConf = p.v && !/^(TPAMI|IJCV|TIP|TVCG|TMM|TCSVT|RA-L|TOG)/.test(p.v);
      const fields = [`  title = {${p.t}}`, `  author = {${(p.au || []).join(" and ")}}`, `  year = {${yr}}`];
      if (p.v) fields.push(isConf ? `  booktitle = {${p.v.replace(/\s*20\d\d.*/, "")}}` : `  journal = {${p.v.replace(/\s*20\d\d.*/, "")}}`);
      else if (p.l?.arxiv) fields.push(`  journal = {arXiv preprint arXiv:${p.l.arxiv.split("/abs/")[1]}}`);
      const url = p.l?.arxiv || p.l?.page || p.l?.openreview || p.l?.pdf;
      if (url) fields.push(`  url = {${url}}`);
      return `@${p.v ? (isConf ? "inproceedings" : "article") : "article"}{${bibKey(p)},\n${fields.join(",\n")}\n}`;
    }).join("\n\n");
    download("收藏.bib", bib, "text/plain");
  }

  applyTheme(document.documentElement.dataset.theme || "dark");
  bindEvents();
  bindReader();
  bindTilt();
  // 可以「安装」到桌面 / 主屏幕；离线时也能打开上次看过的内容
  if ("serviceWorker" in navigator && location.protocol === "https:") navigator.serviceWorker.register("sw.js").catch(() => {});
  load().then(() => {
    const m = location.hash.match(/^#read=(.+)$/);
    if (m) openReader(decodeURIComponent(m[1]), false);
  });
})();
