#!/usr/bin/env python3
"""用人工标注的 tests/type_gold.json 比较几种「洞察归类」方法的准确率（只打印，不改数据）。"""
import collections
import concurrent.futures as cf
import json
import os
import sys
import time

import mt

GOLD = json.load(open(os.path.join(os.path.dirname(__file__), "..", "tests", "type_gold.json"), encoding="utf-8"))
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


METHODS = {"A 现在的": m_now, "B 例子": lambda o: shots(o, False), "C 例子+做法": lambda o: shots(o, True), "D 逐条是否": m_yesno}


def main():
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
    print("RESULT " + json.dumps(res, ensure_ascii=False))


if __name__ == "__main__":
    main()
