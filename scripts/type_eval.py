#!/usr/bin/env python3
"""用人工标注的 tests/type_gold.json 测「洞察归类」的准确率（只打印，不改数据）。"""
import collections
import concurrent.futures as cf
import json
import os
import sys
import time

import mt

T = os.path.join(os.path.dirname(__file__), "..", "tests")
GOLD = json.load(open(os.path.join(T, "type_gold.json"), encoding="utf-8"))        # 调方法用
HOLD = json.load(open(os.path.join(T, "type_holdout.json"), encoding="utf-8"))     # 验收用，不拿来调
F, B, Q, K, V = mt.INSIGHT_TYPES[0], mt.INSIGHT_TYPES[1], mt.INSIGHT_TYPES[2], mt.INSIGHT_TYPES[3], mt.INSIGHT_TYPES[4]
METHODS = {"正式方法": lambda o: mt.insight_type(o["text"])}   # 要比较新方法就往这里加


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
