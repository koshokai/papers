# 论文速刷

一个只给自己用的论文阅读页：每天自动收集计算机视觉顶会 / 顶刊已发表论文和 arXiv 最新论文，
按「大模型×视觉」「世界模型」「深度估计」「全景·360°」四个方向分类，打开就能刷。
每篇论文还可以有一份中文解读：一句话「这是关于…」、创新点、网络结构图、方法介绍、中英文摘要。

网址：<https://koshokai.github.io/papers/>（开启 GitHub Pages 后可用，见下文）

## 收录范围

| 来源 | 内容 |
| --- | --- |
| CVPR 2026、ICCV 2025、WACV 2026 | CVF Open Access 全部论文 + 摘要，Oral / Highlight 状态来自会议官网 |
| ECCV 2026、ICLR 2026、ICML 2026、NeurIPS 2025、NeurIPS 2026 | 会议官网的录用列表 + 摘要（ICLR/NeurIPS/ICML 只收和视觉相关的） |
| arXiv | 每天抓 cs.CV 最新论文，另外跨分类检索全景、深度估计、世界模型；作者在评论里写了「Accepted to CVPR 2026 / TPAMI …」的会标成「已录用」 |

顶刊（TPAMI、IJCV、TIP 等）没有统一的开放数据源，目前靠 arXiv 评论 / journal-ref 识别。

## 第一次使用：开启网页

1. 打开仓库 **Settings → Pages**
2. **Build and deployment → Source** 选 **Deploy from a branch**
3. Branch 选 **`claude/bold-feynman-tf64tu`**，目录 **`/ (root)`**，点 **Save**
4. 等一两分钟，访问 <https://koshokai.github.io/papers/>

## 论文解读（默认关闭，不花钱）

中文解读要调用 Claude API，是付费的，**默认关闭**：不会调用 API，也不会产生任何费用。
页面照常显示英文摘要，可以一键翻译（免费的网页翻译）。

想开启时：把 `scripts/config.py` 里 `DIGEST` 的 `"enabled"` 改成 `True`，按下面的方法加 API Key，
再取消 `.github/workflows/update.yml` 里第二条 cron 的注释。


解读由 [`scripts/digest.py`](scripts/digest.py) 生成：先取 arXiv 的 HTML 全文（没有就下载 PDF），
直接用论文自己的原图——arXiv 版用原始图片文件，只有 PDF 的从页面上截下来——挑出网络结构图（Overview / Pipeline / Architecture…）和 Figure 1；
再把标题、摘要、正文（前 4.5 万字符）连同这两张图一起交给 Claude，让它看着图写解读，输出固定格式的 JSON。

点卡片上的「阅读解读」进入阅读页（左侧目录，`j`/`k` 翻篇，`Esc` 返回），内容依次是：

| 部分 | 内容 |
| --- | --- |
| 标题区 | 分类路径、阅读建议（必读 / 精读 / 略读 / 了解）和理由、一句话「这是关于…」、Figure 1 |
| 精髓 | 最核心的洞见：作者看到了什么、凭什么能 work |
| 问题与动机 | 要解决什么、现有方法卡在哪 |
| 方法 | 原网络结构图 + 图解、方法总览、按数据流拆成 3–6 步 |
| 创新点 | 每条带小标题和说明 |
| 实验结果 | 按数据集列关键数字（数字加粗） |
| 与已有工作 | 和代表性工作的本质区别 |
| 局限与疑问 | 论文承认的 + 可能的问题 |
| 对我的启发 | 结合大模型×视觉 / 深度估计 / 全景方向的可借鉴点 |
| 摘要 | 中文 / English / 中英对照 三种看法 |
| 术语 | 关键术语的中英文和解释 |

设置方法（Key 只放在 GitHub 的加密 Secret 里，不要写进代码或发给任何人）：

1. 在 <https://console.anthropic.com> 创建 API Key
2. 仓库 **Settings → Secrets and variables → Actions → New repository secret**
3. Name 填 `ANTHROPIC_API_KEY`，Secret 填刚才的 Key，保存

没有开启或没有 Key 时一切照常，只是没有解读。

### 费用和数量

默认设置在 `scripts/config.py` 的 `DIGEST` 里：每天最多新解读 60 篇，用 Message Batches（半价，结果下一轮取回）。
按每篇约 1.5 万输入 token（正文 + 两张图）、4 千输出 token 估算：

| 模型 | 每篇 | 每天 60 篇 | 每月 |
| --- | --- | --- | --- |
| `claude-opus-5-5`（默认） | ≈ $0.07 | ≈ $4.5 | ≈ $135 |
| `claude-sonnet-5-5` | ≈ $0.035 | ≈ $2.2 | ≈ $65 |
| `claude-haiku-5-5` | ≈ $0.002 | ≈ $0.1 | ≈ $3 |

改 `model` 换模型，改 `daily_limit` 控制每天篇数。优先解读：深度估计 / 全景 > 跨方向 > Oral/Spotlight > 最新 arXiv。
已经解读过的不会重复花钱（结果存在 `data/digest/`）。

### 先试跑（不花钱）

**Actions → 更新论文 → Run workflow**，mode 选 `digest`，dry_run 填 `8`：只下载 8 篇论文、提取正文和网络图，
不调用 API，也不提交；截出来的图在这次运行页面底部的 Artifacts 里（`dry-run-figs`）。

## 自动更新

- `.github/workflows/update.yml` 每天北京时间 09:37 左右更新一次（arXiv 每日更新之后），一次约 20 分钟，
  私有仓库每月免费的 2000 分钟 Actions 额度足够用。
- 想立刻更新：**Actions → 更新论文 → Run workflow**。
- 会议论文和摘要缓存在 `cache/`，只下载一次；第一次运行要补几千篇摘要，可能分两三天补完。

## 调整关注方向

所有关键词都在 [`scripts/config.py`](scripts/config.py)：

- `TOPICS`：四个主题的匹配规则（正则 + 权重），改阈值或加词即可。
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
- **解读**：有解读的卡片直接显示阅读建议、分类、一句话和创新点，点「阅读解读」进入阅读页；
  筛选里可以「只看有解读」，设置里可以把卡片上的创新点收起来。
- 没有解读的论文仍显示英文摘要，可一键翻译（设置里可选必应 / Google / DeepL）。
- 快捷键：`j`/`k` 上下篇，`x`/`Enter` 打开解读（没有解读时展开摘要），`s` 收藏，`r` 已读，`o` 打开 PDF，`t` 翻译，`/` 搜索，`1`–`5` 切页签。

收藏和已读记录保存在浏览器本地（localStorage）。换设备时在「设置 / 同步」里导出，再在另一台设备导入（合并，不覆盖）。

## 隐私

GitHub Pages 的网址本身是公开的：知道网址的人可以打开，页面设置了 `noindex`，不会被搜索引擎收录。
私有仓库开 Pages 需要 GitHub Pro；免费账号需要把仓库设为公开（仓库里没有任何个人信息，API Key 在 Secret 里不会公开）。
页面上只有公开论文信息和模型生成的解读；你的收藏、已读只存在你自己的浏览器里，不会上传。

解读由模型自动生成，可能有错，重要的地方以原文为准（展开后都附有英文原文和原图注）。
