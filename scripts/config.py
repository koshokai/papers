"""论文速刷的抓取配置：会议来源、主题关键词、细分标签。

改完关键词后推送到仓库即可：工作流会用缓存重新分类，不需要重新下载。
所有正则都对「标题 + 摘要 + 关键词」做不区分大小写的匹配。
"""

# ---------------------------------------------------------------- 会议来源
# cvf:     openaccess.thecvf.com 上的会议名（论文列表、PDF、摘要）
# virtual: 会议官网（站点, 数据名），提供录用列表、Oral/Spotlight/Highlight 状态，部分带摘要
# cv:      True 表示纯视觉会议；ICLR/NeurIPS/ICML 里的大模型论文还要求和视觉相关
# 想加新的会议（比如 CVPR 2027 出来后），照着格式加一行即可，排在前面的显示在前面。
VENUES = [
    {"key": "NeurIPS2026", "name": "NeurIPS 2026", "virtual": ("https://neurips.cc", "neurips-2026"),
     "date": "2026-12-06", "cv": False},
    {"key": "ECCV2026", "name": "ECCV 2026", "virtual": ("https://eccv.ecva.net", "eccv-2026"),
     "date": "2026-09-08", "cv": True},
    {"key": "ICML2026", "name": "ICML 2026", "virtual": ("https://icml.cc", "icml-2026"),
     "date": "2026-07-06", "cv": False},
    {"key": "CVPR2026", "name": "CVPR 2026", "cvf": "CVPR2026", "virtual": ("https://cvpr.thecvf.com", "cvpr-2026"),
     "date": "2026-06-03", "cv": True},
    {"key": "ICLR2026", "name": "ICLR 2026", "virtual": ("https://iclr.cc", "iclr-2026"),
     "date": "2026-04-23", "cv": False},
    {"key": "WACV2026", "name": "WACV 2026", "cvf": "WACV2026", "date": "2026-03-06", "cv": True},
    {"key": "NeurIPS2025", "name": "NeurIPS 2025", "virtual": ("https://neurips.cc", "neurips-2025"),
     "date": "2025-12-02", "cv": False},
    {"key": "ICCV2025", "name": "ICCV 2025", "cvf": "ICCV2025", "virtual": ("https://iccv.thecvf.com", "iccv-2025"),
     "date": "2025-10-19", "cv": True},
]
# 每次运行最多补抓多少篇摘要（第一次运行需要的多，会分几天补完）
ABSTRACT_BUDGET = 12000

# arXiv：每天抓 cs.CV（含交叉投稿）的最新论文，再加几条跨分类的定向检索
ARXIV_LOOKBACK_DAYS = 10        # 平时每次回看多少天（偶尔失败也能补上）
ARXIV_FIRST_RUN_DAYS = 30       # 第一次运行回看多少天
ARXIV_KEEP_DAYS = 120           # 预印本在页面上保留多少天（已录用的会一直保留）
ARXIV_EXTRA_QUERIES = [         # 不在 cs.CV 里、但和你方向相关的论文（arXiv 检索语法）
    'abs:panoramic OR abs:panorama OR abs:omnidirectional OR abs:equirectangular OR ti:360',
    'abs:"depth estimation" OR abs:"stereo matching" OR abs:"depth completion"',
    'abs:"world model" OR abs:"world models" OR abs:"world simulator" OR ti:"world model"',
]

# ---------------------------------------------------------------- 主题
# 每条规则 (正则, 权重)。标题命中得 3×权重，摘要里每出现一次得 1×权重（同一条规则最多算 2 次），
# 总分 ≥ threshold 归入该主题。正则默认不区分大小写，(?-i:...) 里的部分区分大小写（用于缩写）。
TOPICS = {
    "mllm": {
        "name": "大模型×视觉",
        "threshold": 3,
        "rules": [
            (r"\bmulti-?modal large language models?\b", 3),
            (r"(?-i:\b(?:M|V|LV|MM)?LLMs?\b|\b(?:V|LV)LMs?\b|\bLMMs?\b)", 2),
            (r"\blarge (language|vision[- ]language|multimodal) models?\b", 2),
            (r"\bvision[- ]language models?\b", 2),
            (r"\bvision[- ]language[- ]action\b|(?-i:\bVLAs?\b)", 2),
            (r"\blarge (multi-?modal|vision) models?\b", 2),
            (r"\b(GPT-?4o?|GPT-?5|Gemini|Claude|Qwen\d?(\.\d)?-?VL|LLaVA|InternVL|DeepSeek)\b", 1),
            (r"\bvisual instruction[- ]tuning\b|\binstruction[- ]tun(ed|ing)\b", 1),
            (r"\bchain[- ]of[- ]thought\b|\breasoning models?\b|\bGRPO\b", 1),
            (r"\b(multi-?modal|visual|GUI|embodied) agents?\b", 2),
            (r"\bfoundation models?\b", 1),
        ],
    },
    "depth": {
        "name": "深度估计",
        "threshold": 3,
        "rules": [
            (r"\bdepth estimat", 3),
            (r"\b(monocular|metric|relative|video|stereo|multi-?view|self-supervised|zero-shot) depth\b", 3),
            (r"\bdepth (prediction|completion|map|super-?resolution|foundation|model)s?\b", 2),
            (r"\bstereo matching\b|\bdisparity estimation\b|\bdisparity\b", 2),
            (r"\bmulti-?view stereo\b|(?-i:\bMVS\b)", 2),
            (r"\bDepth ?Anything\b|\bMarigold\b|\bDepthPro\b|\bUniDepth\b|\bMetric3D\b|\bVGGT\b", 3),
            (r"\bdepth\b", 0.5),  # 单独一个 depth 只算弱信号
        ],
    },
    "pano": {
        "name": "全景·360°",
        "threshold": 3,
        "rules": [
            (r"\bpanoram", 3),
            (r"\bomni-?directional\b", 3),
            (r"\bequirectangular\b|(?-i:\bERP\b)|\bcube-?map\b", 3),
            (r"\b360(°|-degree| degree|°| ?deg)?\s*(images?|video|views?|panoram|scene|camera|field)", 3),
            (r"\b360°", 2),
            (r"\bspherical (images?|cameras?|video|convolution)", 2),
            (r"\bfish-?eye\b", 1),
            (r"\bfull field[- ]of[- ]view\b|\bwide field[- ]of[- ]view\b", 1),
        ],
    },
    "world": {
        "name": "世界模型",
        "threshold": 4,  # 摘要里只顺带提一次 world model 不算
        "rules": [
            (r"\bworld[- ]models?\b", 3),
            (r"\bworld (simulators?|simulation|foundation models?)\b|\bgenerative (world|simulator|game engine)s?\b", 3),
            (r"\b(interactive|playable|controllable|action-conditioned) (video|world|game|environment) (generation|models?|simulat)", 3),
            (r"\bneural (game )?engines?\b|\b(game|driving|robot) (world )?simulat(or|ion) with (video )?diffusion", 2),
            (r"\b(Genie[- ]?\d?|Cosmos|DreamerV?\d?|V-?JEPA ?\d?|GAIA-?\d|WorldDreamer|DriveDreamer|UniSim)\b", 2),
            (r"\bvideo (prediction|forecasting)\b|\bfuture (frame|video|scene|occupancy) (prediction|generation|forecasting)", 2),
            (r"\b(4D|occupancy) (world|forecasting|generation)\b|\bphysical (understanding|plausibility|reasoning|laws?)\b", 1),
            (r"\b(model-based|latent) (reinforcement learning|planning|dynamics)\b|\blatent dynamics\b", 1),
            (r"\bembodied\b|\bautonomous driving\b|\brobot(ic|s)? (manipulation|learning|policy)", 0.5),
        ],
    },
}

# 非纯视觉会议（ICLR/NeurIPS/ICML）里的大模型、世界模型论文必须和视觉相关，否则会混进大量纯 NLP 论文。
# 满足任一条即可：会议给的研究领域是视觉/多模态/机器人；标题里有视觉相关词；摘要里多次提到视觉/多模态。
VISION_AREA = r"vision|multimodal|multi-modal|robot|image|video|3d"
VISION_GATE = (r"\b(MLLMs?|VLMs?|LVLMs?|LMMs?|VLAs?|vision|visual|visually|images?|videos?|multi-?modal|omni-?modal|"
               r"3D|4D|spatial|embodied|robot\w*|scenes?|GUI|OCR|charts?|egocentric|perception|pixels?|cameras?|"
               r"driving|manipulation|segmentation|depth|panoram\w*|caption\w*|grounding|VQA|seeing)\b")
VISION_ABSTRACT = r"\b(MLLMs?|VLMs?|LVLMs?|LMMs?|VLAs?|vision[- ]language|multi-?modal|visual|images?|videos?)\b"

# ---------------------------------------------------------------- 细分标签（页面上的小筛选标签）
SUBTAGS = {
    "mllm": [
        ("空间推理", r"\bspatial (reasoning|intelligence|understanding|relation)|\b3D (understanding|reasoning|grounding)\b"),
        ("视频理解", r"\bvideo (understanding|question|LLM|MLLM|reasoning|language)|\blong[- ]video\b"),
        ("具身/VLA", r"\bembodied\b|\bvision[- ]language[- ]action\b|\bVLA\b|\brobot(ic|s)? (manipulation|policy|learning)"),
        ("智能体", r"\bagent(s|ic)?\b|\bGUI\b|\btool[- ]use\b"),
        ("推理/RL", r"\breinforcement learning\b|\bGRPO\b|\bRLHF\b|\breasoning\b|\bchain[- ]of[- ]thought\b|\bR1\b"),
        ("幻觉", r"\bhallucinat"),
        ("高效/Token压缩", r"\btoken (pruning|compression|merging|reduction)|\befficient (inference|MLLM|VLM)|\bvisual tokens?\b"),
        ("生成/编辑", r"\b(image|video) (generation|editing|synthesis)\b|\bunified (multimodal )?(model|understanding and generation)|\btext-to-(image|video)\b"),
        ("分割/定位", r"\b(referring|reasoning) segmentation\b|\bvisual grounding\b|\bgrounding\b|\bopen-vocabulary\b"),
        ("基准/评测", r"\bbenchmark\b"),
        ("医学", r"\bmedical\b|\bclinical\b|\bradiolog"),
        ("自动驾驶", r"\bautonomous driving\b|\bdriving\b"),
    ],
    "depth": [
        ("单目", r"\bmonocular\b"),
        ("度量深度", r"\bmetric depth\b|\bmetric[- ]scale\b|\babsolute depth\b"),
        ("视频深度", r"\bvideo depth\b|\btemporal(ly)? consisten"),
        ("立体匹配", r"\bstereo\b|\bdisparity\b"),
        ("多视图/MVS", r"\bmulti-?view stereo\b|\bMVS\b|\bmulti-?view\b"),
        ("深度补全", r"\bdepth completion\b|\bsparse depth\b|\bLiDAR\b"),
        ("扩散/生成式", r"\bdiffusion\b|\bgenerative\b|\bflow matching\b"),
        ("前馈3D重建", r"\bfeed-?forward\b|\bpoint ?maps?\b|\bDUSt3R\b|\bMASt3R\b|\bVGGT\b|\b3D reconstruction\b"),
        ("透明/反光", r"\btransparent\b|\bspecular\b|\breflective\b|\bmirror"),
        ("自监督", r"\bself-supervised\b|\bunsupervised\b"),
        ("事件/热成像", r"\bevent cameras?\b|\bthermal\b|\binfrared\b|\bradar\b"),
    ],
    "pano": [
        ("全景深度/3D", r"\bdepth\b|\b3D\b|\blayout\b|\breconstruction\b|\bGaussian\b|\bNeRF\b"),
        ("全景生成", r"\bgenerat|\boutpaint|\bdiffusion\b|\bsynthes"),
        ("分割/检测", r"\bsegmentation\b|\bdetection\b|\bsaliency\b|\bscene understanding\b"),
        ("360视频", r"\b360(°|-degree| degree)? video\b|\bomnidirectional video\b|\bpanoramic video\b|\bviewport\b"),
        ("质量评价/压缩", r"\bquality assessment\b|(?-i:\b(?:O|OD|B)?IQA\b)|\bcompression\b|\bcoding\b|\bsuper-?resolution\b"),
        ("全景拼接", r"\bstitch"),
        ("鱼眼/畸变", r"\bfish-?eye\b|\bdistortion\b"),
        ("大模型", r"\bLLM|\bMLLM|\bVLM|\bvision[- ]language\b"),
    ],
    "world": [
        ("视频生成式", r"\bvideo (generation|diffusion|generative)|\bdiffusion\b|\bautoregressive\b"),
        ("交互/可控", r"\binteractive\b|\bplayable\b|\baction-conditioned\b|\bcontrollable\b|\bgame\b"),
        ("自动驾驶", r"\bdriving\b|\bautonomous vehicles?\b|\boccupancy\b"),
        ("具身/机器人", r"\bembodied\b|\brobot\w*\b|\bmanipulation\b|\bVLA\b|\bpolicy\b"),
        ("3D/4D 场景", r"\b3D\b|\b4D\b|\bGaussian\b|\bNeRF\b|\bscene generation\b|\bpoint clouds?\b"),
        ("表征/预测", r"\bJEPA\b|\blatent (space|dynamics)\b|\bself-supervised\b|\brepresentation learning\b|\bprediction\b"),
        ("物理/推理", r"\bphysic\w*\b|\bcausal\b|\breasoning\b|\bcommonsense\b"),
        ("强化学习/规划", r"\breinforcement learning\b|\bplanning\b|\bmodel-based\b|\bMPC\b"),
        ("基准/评测", r"\bbenchmark\b|\bevaluat"),
    ],
}

# arXiv 评论 / journal-ref 里识别「已录用」的会议和期刊
ACCEPT_VENUES = [
    "CVPR", "ICCV", "ECCV", "NeurIPS", "NIPS", "ICLR", "ICML", "AAAI", "IJCAI", "WACV", "BMVC", "3DV",
    "ACM ?MM", "SIGGRAPH Asia", "SIGGRAPH", "ICRA", "IROS", "CoRL", "RSS", "ACL", "EMNLP",
    "TPAMI", "T-PAMI", "PAMI", "IJCV", "TIP", "TVCG", "TMM", "TCSVT", "RA-L", "RAL", "TOG",
    "Pattern Analysis and Machine Intelligence", "International Journal of Computer Vision",
    "Transactions on Image Processing", "Transactions on Visualization and Computer Graphics",
]
# 会议数据多久重新检查一次（天）。会议论文发表后基本不变，没必要天天下载
VENUE_REFRESH_DAYS = 7

# ---------------------------------------------------------------- 中文解读（需要在仓库 Secrets 里配置 ANTHROPIC_API_KEY）
# ---------------------------------------------------------------- 论文速览（免费）
# 从正文里摘出作者自己写的一句话、贡献点、方法开头、结论、局限，连同摘要和图注
# 用开源模型翻成中文；网络结构图直接取原文。全部在 GitHub Actions 里跑，不花钱。
BRIEF = {
    "per_run": 3000,              # 每次运行最多处理多少篇（实际多半先到时间上限）
    "time_budget_min": 110,       # 每次运行最多花多少分钟（到点就停，下次接着做；工作流里会按仓库是否公开覆盖）
    "arxiv_title_search": 300,    # 每次最多为多少篇会议论文按标题查找 arXiv 版本（拿全文和原图）
    "workers": 4,                 # 同时下载几篇
    "arxiv_title_search_shard": 40,  # 多台机器并行时，每台的按标题查找次数（避免 arXiv 限流）
    "workers_shard": 2,
}
TRANSLATE = {
    "backend": "llm",             # llm = 开源小模型 Qwen（翻得好，慢一些）；marian = opus-mt（快，术语常翻错）
    # 2026-12 从 Qwen2.5-3B 换成 Qwen3-4B-Instruct-2507（不带思考模式），故事线的「主张」写得更准；慢约 1.3 倍
    "gguf_repo": "unsloth/Qwen3-4B-Instruct-2507-GGUF",
    "gguf_file": "Qwen3-4B-Instruct-2507-Q4_K_M.gguf",
    "parallel": 4,                # 同时翻几篇（llama-server 的并行槽位数）
    "marian_model": "Helsinki-NLP/opus-mt-en-zh",
}

# ---------------------------------------------------------------- Claude 解读（付费，默认关闭）
DIGEST = {
    "enabled": False,             # 中文解读要调用 Claude API（付费），默认关闭；开启方法见 README
    "model": "claude-opus-5-5",   # 想省钱可换 "claude-sonnet-5-5" 或 "claude-haiku-5-5"
    "effort": "low",              # 解读任务不需要深度推理，low 最省
    "per_run": 60,                # 每次运行最多提交多少篇
    "daily_limit": 60,            # 每天最多新解读多少篇（控制费用，见 README 的估算）
    "use_batch": True,            # 用 Message Batches：价格减半，结果在下一次运行时取回
    "max_chars": 45000,           # 每篇送给模型的正文上限（约 1 万 token，够覆盖引言+方法+实验）
    "arxiv_title_search": 60,     # 每次最多为多少篇会议论文按标题查找 arXiv 版本（拿正文和网络图）
}
