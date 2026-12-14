# 论文速刷

一个只给自己用的论文阅读页：每天自动收集计算机视觉顶会 / 顶刊已发表论文和 arXiv 最新论文，
按「大模型×视觉」「深度估计」「全景·360°」三个方向分类，打开就能刷。

网址：<https://koshokai.github.io/papers/>（开启 GitHub Pages 后可用，见下文）

## 收录范围

| 来源 | 内容 |
| --- | --- |
| CVPR 2026、ICCV 2025、WACV 2026 | CVF Open Access 全部论文 + 摘要，Oral / Highlight 状态来自会议官网 |
| ECCV 2026、ICLR 2026、ICML 2026、NeurIPS 2025、NeurIPS 2026 | 会议官网的录用列表 + 摘要（ICLR/NeurIPS/ICML 只收和视觉相关的） |
| arXiv | 每天抓 cs.CV 最新论文，另外跨分类检索全景、深度估计；作者在评论里写了「Accepted to CVPR 2026 / TPAMI …」的会标成「已录用」 |

顶刊（TPAMI、IJCV、TIP 等）没有统一的开放数据源，目前靠 arXiv 评论 / journal-ref 识别。

## 第一次使用：开启网页

1. 打开仓库 **Settings → Pages**
2. **Build and deployment → Source** 选 **Deploy from a branch**
3. Branch 选 **`claude/bold-feynman-tf64tu`**，目录 **`/ (root)`**，点 **Save**
4. 等一两分钟，访问 <https://koshokai.github.io/papers/>

## 自动更新

- `.github/workflows/update.yml` 每天北京时间 09:37 左右运行一次（arXiv 每日更新之后）。
- 想立刻更新：**Actions → 更新论文 → Run workflow**。
- 会议论文和摘要缓存在 `cache/`，只下载一次；第一次运行要补几千篇摘要，可能分两三天补完。

## 调整关注方向

所有关键词都在 [`scripts/config.py`](scripts/config.py)：

- `TOPICS`：三个主题的匹配规则（正则 + 权重），改阈值或加词即可。
- `SUBTAGS`：页面上的「细分」标签，比如深度估计下的「单目」「立体匹配」「视频深度」。
- `VENUES`：会议列表。CVPR 2027 等新会议出来后照格式加一行。

改完推送到仓库，工作流会自动重跑，并用缓存重新给所有论文分类。本地调试：

```bash
python3 scripts/fetch_papers.py --offline   # 只用缓存重新分类，不联网
```

## 页面功能

- **最新**：按收录时间排序，自上次访问后新收录的标「● 新」，可以「只看新增」。
- **顶会顶刊**：按会议筛选，可只看 Oral / Spotlight / Highlight。
- **arXiv**：最新预印本，按提交日期排序。
- **收藏**：☆ 收藏的论文会一直保留（即使它从数据里过期），可导出 BibTeX。
- **动向**：各方向每周论文数、各会议篇数、细分方向占比（arXiv 近 30 天 vs 顶会）、标题高频词。
- 摘要一键翻译（设置里可选必应 / Google / DeepL）。
- 快捷键：`j`/`k` 上下篇，`x` 展开摘要，`s` 收藏，`r` 已读，`o` 打开 PDF，`t` 翻译，`/` 搜索，`1`–`5` 切页签。

收藏和已读记录保存在浏览器本地（localStorage）。换设备时在「设置 / 同步」里导出，再在另一台设备导入（合并，不覆盖）。

## 隐私

仓库是私有的，但 GitHub Pages 的网址本身是公开的：知道网址的人可以打开，页面设置了 `noindex`，不会被搜索引擎收录。
页面上只有公开论文信息；你的收藏、已读只存在你自己的浏览器里，不会上传。
