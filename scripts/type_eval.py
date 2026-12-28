#!/usr/bin/env python3
"""用人工标注的 tests/type_gold.json 比较几种「洞察归类」方法的准确率（只打印，不改数据）。"""
import collections
import concurrent.futures as cf
import json
import os
import re
import sys
import time

import mt

T = os.path.join(os.path.dirname(__file__), "..", "tests")
GOLD = json.load(open(os.path.join(T, "type_gold.json"), encoding="utf-8"))        # 调方法用
HOLD = json.load(open(os.path.join(T, "type_holdout.json"), encoding="utf-8"))     # 验收用，不拿来调
F, B, Q, K, V = "发现现象", "找准瓶颈", "去繁就简", "跨界借用", "换个视角"

DEFS = """给一条论文洞察归类，五选一：
- 去繁就简：主张某个常用的模块、步骤、数据、标注或假设可以不要，现有的东西就够了。
- 跨界借用：主张把别的领域、别的任务、别的模型里已有的知识或能力搬过来用。
- 找准瓶颈：指出某件事做不好、失败或受限的具体原因。
- 换个视角：把问题、数据或任务重新定义成另一种东西，或者换一个标准来衡量它。
- 发现现象：陈述一条规律、性质或相关关系（什么随什么变化，什么里面含有什么）。
出现「而非」「关键」「本质」不代表是换个视角；只是在陈述事实或规律的，归发现现象。
只输出类型名。"""
SHOTS = [
    ("深层的大部分视觉token对回答几乎没有贡献，去掉它们也不影响结果", F),
    ("模型越大，对图像中细小文字的识别反而越不稳定", F),
    ("注意力图中的高响应区域与物体边界高度重合，说明模型内部已编码了分割信息", F),
    ("时间顺序的一致性比单帧清晰度更能决定长视频的观感质量", F),
    ("多视角重建失败的主要原因是相机位姿误差逐帧累积，而非特征匹配不准", B),
    ("模型答错空间问题，是因为训练数据里几乎没有距离标注", B),
    ("现有方法把几何与外观混在一起学习，导致换光照后性能大幅下降", B),
    ("检测任务不需要手工设计的锚框和后处理，直接预测集合就够了", Q),
    ("预训练特征本身已足够表达深度，无需额外的解码网络", Q),
    ("不用相机标定也能完成重建，标定信息可由网络自行推断", Q),
    ("图像生成模型学到的场景先验可以直接拿来估计深度", K),
    ("语言模型的思维链做法同样适用于机器人动作规划", K),
    ("把目标检测当作序列生成来做，就能直接用语言模型的框架", V),
    ("视频可以看作一个随时间变形的三维场景，而不是一串独立的图片", V),
    ("评价世界模型应看它能否支持决策，而不是看画面是否逼真", V),
]


def user(o, what=False):
    return f"洞察：{o['text']}" + (f"\n论文做法：{o['what'][:80]}" if what else "")


def ask(msgs, g):
    r = mt._chat(msgs, grammar=g, max_tokens=20)
    return r.strip()


def m_now(o):
    return mt.insight_type(o["text"], o["basis"], o["en"])


def shots(o, what):
    ms = [{"role": "system", "content": DEFS}]
    for t, k in SHOTS:
        ms += [{"role": "user", "content": f"洞察：{t}"}, {"role": "assistant", "content": k}]
    return ask(ms + [{"role": "user", "content": user(o, what)}], mt.TYPE_GRAMMAR)


YN = [  # 逐条问「是 / 否」，第一个「是」就定下来
    (Q, "这句话是不是主张：某个通常要用的模块、步骤、数据、标注或外部工具可以不要？"),
    (K, "这句话是不是主张：把别的领域、别的任务或别的模型里已有的知识、能力拿过来用？"),
    (B, "这句话是不是在解释：某件事为什么做不好、失败或受限制，并给出了原因？"),
    (V, "这句话是不是把问题、数据或任务重新定义成另一种东西，或主张换一个标准来衡量它？"),
]


def m_yesno(o):
    for k, q in YN:
        sysm = "判断下面这句论文洞察。问题：" + q + "\n要很明确才答「是」，否则答「否」。只输出一个字。"
        if ask([{"role": "system", "content": sysm}, {"role": "user", "content": o["text"]}], 'root ::= "是" | "否"') == "是":
            return k
    return F


DIAG = re.compile(mt._DIAG.pattern + r"|(?:核心|主要|真正|关键|根本)原因|(?:真正|根本)(?:限制|制约)|短板(?:是|在于)|之所以.{0,20}因为|难以.{0,25}是因为")
YN2 = [  # 收紧「换个视角」、放宽「跨界借用」，每问带几个例子
    (Q, "这句话是不是主张：某个通常要用的模块、步骤、数据、标注或外部工具可以不要，现有的就够了？",
     [("检测任务不需要手工设计的锚框，直接预测集合就够了", 1), ("预训练特征已足够表达深度，无需额外的解码网络", 1),
      ("深层视觉token冗余较高，需要按层动态剪枝", 0), ("关键在于数据多样性，而非模型规模", 0)]),
    (B, "这句话是不是在解释：某件事为什么做不好、失败或受限制，并给出了具体原因？",
     [("把几何与外观混在一起学习，导致换光照后性能大幅下降", 1), ("模型答错空间问题，是因为训练数据里没有距离标注", 1),
      ("注意力图的高响应区域与物体边界高度重合", 0), ("图像生成模型学到的场景先验可以拿来估计深度", 0)]),
    (K, "这句话是不是在说：一个已有的模型、领域或任务所具备的知识、能力或方法，可以拿来解决另一个任务？",
     [("图像生成模型学到的场景先验可以拿来估计深度", 1), ("语言模型的思维链做法同样适用于机器人动作规划", 1),
      ("视频相邻帧的特征高度相似，可以缓存重用", 0), ("模型的隐藏状态里包含了物体位置信息", 0)]),
    (V, "这句话是不是在说：应该把 A 看作 B、把 A 转化成 B，或者应该换一个标准来评价它？",
     [("把目标检测当作序列生成来做，就能直接用语言模型的框架", 1), ("评价世界模型应看它能否支持决策，而不是画面是否逼真", 1),
      ("空间理解取决于几何线索，而非语言能力", 0), ("多视角之间的一致性是提升重建质量的关键", 0)]),
]


def yn2(o, order=(Q, B, K, V)):
    if DIAG.search(o["text"]):
        return B
    for k in order:
        q, ex = next((q, ex) for kk, q, ex in YN2 if kk == k)
        ms = [{"role": "system", "content": "判断一句论文洞察。问题：" + q + "\n要很明确才答「是」，否则答「否」。只输出一个字。"}]
        for t, y in ex:
            ms += [{"role": "user", "content": t}, {"role": "assistant", "content": "是" if y else "否"}]
        if ask(ms + [{"role": "user", "content": o["text"]}], 'root ::= "是" | "否"') == "是":
            return k
    return F


def m_mix(o):
    """第一版提问，但「换个视角」要两版都同意；都不沾边时再用带例子的五选一补「跨界借用」。"""
    if DIAG.search(o["text"]):
        return B
    a = m_yesno(o)
    if a == V and yn2(o, (V,)) != V:
        a = F
    if a == F and shots(o, False) == K:
        a = K
    return a


METHODS = {"D 逐条是否": m_yesno, "E 收紧+例子": yn2, "F 混合": m_mix}


def main():
    for title, data in (("调试集", GOLD), ("验收集", HOLD)):
        run(title, data)


def run(title, GOLD):
    print(f"######## {title} {len(GOLD)} 条，线上现有归类可接受 {sum(o['old'] in o['gold'] for o in GOLD)}")
    res = {}
    for name, fn in METHODS.items():
        t0 = time.time()
        with cf.ThreadPoolExecutor(4) as ex:
            res[name] = list(ex.map(fn, GOLD))
        r = res[name]
        print(f"== {name}：首选一致 {sum(a == o['gold'][0] for a, o in zip(r, GOLD))}/{len(GOLD)}，"
              f"可接受 {sum(a in o['gold'] for a, o in zip(r, GOLD))}/{len(GOLD)}，{time.time() - t0:.0f}s  {dict(collections.Counter(r))}")
        for k in (F, B, Q, K, V):
            g = [a for a, o in zip(r, GOLD) if o["gold"][0] == k]
            p = [k in o["gold"] for a, o in zip(r, GOLD) if a == k]
            print(f"     {k}：标注 {len(g)} 找回 {sum(a == k for a in g)}；判成它的 {len(p)} 可接受 {sum(p)}")
        sys.stdout.flush()
    print("RESULT " + title + " " + json.dumps(res, ensure_ascii=False))


if __name__ == "__main__":
    main()
