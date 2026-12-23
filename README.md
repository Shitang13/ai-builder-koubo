# ai-builder-koubo

AI 圈热点/大咖雷达 + 情绪口播（人设「老K」）。**只需要一个 DeepSeek API Key**：取素材全部用公开、免 key 的源，不需要 X API、不需要 X 小号 Cookie、不需要任何其它账号。事件驱动、不设每日配额：抓到爆火话题或大咖/头部公司新动作就出稿，不够热就保持安静；一天可以 0 篇，也可以多篇。

## 目录结构

```
ai-builder-koubo/
├── agent.py                  独立入口：巡检 → 警报 → 调 DeepSeek 出稿 → 校验落盘（可循环，--vertical ai|tech）
├── ui_server.py + ui/index.html  本地网页工作台（选方向 / 扫描热点 / 生成文案 / 预览）
├── run_agent.bat / run_agent_once.bat   Windows 双击运行（常驻 10 分钟一轮 / 跑一轮）
├── run_tech.bat / run_ui.bat  科技圈常驻巡检 / 启动网页工作台
├── .env.example              只需填 KOUBO_API_KEY（默认 DeepSeek）
├── config.json               字数、源清单、VIP 名单、阈值、门控、缓存与超时预算、LLM
├── prompts/
│   ├── koubo-flash.md        60 秒快反（AI 圈）：自然聊天口吻 + 评论区焦点 + 条件式所以呢
│   ├── koubo-90s.md          90 秒深聊（AI 圈，按需）
│   └── koubo-tech.md         科技圈 60 秒：不强制所以呢，可讲自己观点/转述他人观点
├── references/case-notes.md  抖音等平台爆款案例 + 成功口播的表达特征
└── scripts/
    ├── sources.py            HN(含高赞评论)、Google News 中英文、HF、GitHub；run_jobs 并发限时器
    ├── watch.py              一手雷达：官方 RSS/Anthropic 官网(带缓存)/YouTube/VIP 快讯/HN 8h 快讯
    ├── articles.py           抓重点文章正文（限时、并发、跳过已有正文）
    ├── events.py             热度/争议评分、事件聚类、门控、警报（VIP 优先）
    ├── fetch_feeds.py        全源并发汇总 → brief.json（含 vip_signals、gate、timing）
    ├── build_prompt.py       brief → prompt
    └── save_output.py        校验（字数/钩子/人设/口语/舆论/链接）→ 落盘
```

## 快速开始（3 步）

1. 复制 `.env.example` 为 `.env`，把 `KOUBO_API_KEY` 换成你的 DeepSeek API Key（默认 `https://api.deepseek.com`、`deepseek-chat`；其他 OpenAI 兼容网关可改 `KOUBO_BASE_URL`、`KOUBO_MODEL`）。
2. 双击 `run_agent_once.bat` 跑一轮，或双击 `run_agent.bat` 常驻（约每 10 分钟巡检一次，有热点才写稿）。
3. 看 `output\ai-koubo\flash\` 里的成品文案（`index.json` 是清单，`agent.log` 是每轮摘要）。

命令行等价写法：

```bash
python agent.py --dry-run --out-dir ./output/ai-koubo      # 只巡检，不调用大模型（看 timing/gate/alerts）
python agent.py --mode auto --out-dir ./output/ai-koubo    # 有警报→逐个出 60s 快反；无警报且门控通过→出 90s 深聊
python agent.py --loop --interval 600 --out-dir ./output/ai-koubo   # 常驻，固定 ~10 分钟节奏
```

Windows 需 Python 3.10+，仅标准库，无需 `pip install` 任何包。校验不通过会把告警回传给模型自动返工（最多 2 轮）。

## v11 多平台归类、更自然的文案与精简（当前生效）

- **多平台热榜扩展**：`extra_sources.hot_boards` 统一配置，一个 `fetch_hot_board` 支持 抖音热榜 / 头条热榜 / 百度热搜 / 贴吧热榜 / 同花顺热股榜；科技圈 5 个全开，AI 圈开抖音/头条/百度/贴吧（按各自 `hot_keywords` 过滤）。实测全部可达；**微博、小红书**直连被 403/需登录签名，第三方聚合被代理 502，暂未接入（`hot_boards` 加一条即可扩展）。
- **跨平台归类**：事件带 `category`（分类）与 `platforms`（平台列表）；AI 圈新增「新模型发布与上新」「AI 应用与工具」类，科技圈 14 个标签各带分类（航天/汽车/芯片半导体/消费电子/机器人/能源/互联网/政策监管…）；同一件事在不同平台的素材自动并进同一个事件（实测星舰事件 = HN+Ars+TechCrunch+爱范儿+头条+百度+贴吧 7 平台）。页面顶部有分类筛选按钮。
- **文案更自然**：三条共用规则抽到 `prompts/_common.md`，新增"更像人"条款（句长交错、少用书面连接词、别反复"我觉着"、多用具体细节、结尾不升华）；校验器同步禁用“更值得聊的是/说到底/换句话说/本质上”等并拦截重复“我觉着/我看下来”。
- **代码瘦身**：6282 → 4296 行（-32%）：删除不再需要的 X 可选模块 `x_watch.py`（-443）、`selftest` 829→265、`ui/index.html` 588→253、`ui_server.py` 630→405、`monitor.py` 210→114、`run_daily.py` 156→78、`save_output.py` 413→309、`build_prompt.py` 216→174、`articles.py` 165→120、提示词 186→143，同时在 sources/events 增加了 3 个新平台与分类逻辑。**没有删到一半**：剩下的是双方向采集/校验/UI 必需逻辑，继续砍就要牺牲功能。

## v10 实时看板 + 流式生成（当前推荐入口）

`run_ui.bat`（或 `python ui_server.py --port 8765 --open`）打开的就是 v10 工作台：

- **热点自动更新，不用点**：服务内每个方向各有一个后台线程，每 30 秒（`--refresh-seconds` 可调）走一遍"快车道"巡检（跳过正文抓取与评论抓取，只做热榜/RSS/HN 列表 + 聚类），通过 SSE 推给页面；首屏直接用磁盘上最后一次快照，实测首帧 15ms；手动只有「立即刷新」一个可选项。
- **选热点 → 定篇数 → 出稿**：点左侧任一事件卡片即选中（并按需补抓该事件的评论/原文，限时 3–4 秒）；右侧选 1/2/3/5 篇，点生成即可，同一热点并行出多篇不同切入角度（最多 2 篇并发），不再"按榜单自动跑"。
- **流式输出 + 思考过程可见**：生成走 SSE 流式（`agent.chat_stream`），把 DeepSeek 的 `reasoning_content` 也转发到界面，实测 4.3 秒出现思考过程（此前要等 35–50 秒才有第一个字）；输出过程中逐字增长、实时字数。
- **计时准确**：所有时间用服务器 epoch（任务 `started/ended`、快照 `updated`），每次 SSE 心跳校准时钟，前端每 100ms 刷新一次，显示 `mm:ss.d`；不再依赖 1.5 秒轮询导致跳秒。
- **接口**：`GET /api/stream?vertical=`（SSE：snapshot/status/tick/reason/token/item/job）、`GET /api/event?vertical=&id=`、`POST /api/generate {vertical,event_id,count}`、`POST /api/refresh`、`GET /api/state`、`GET /api/file`。

## 科技圈分支（--vertical tech）与网页工作台（v9）

**两个方向，互不干扰，输出分目录：**

| 方向 | 命令 | 输出 | 定位 |
|---|---|---|---|
| AI 圈（默认） | `python agent.py --mode auto` | `output/ai-koubo/` | 模型/大咖动态/争议，保留评论区焦点 + 条件式「所以呢」 |
| 科技圈 | `python agent.py --vertical tech --mode auto --out-dir ./output/tech-koubo`（或 `run_tech.bat`） | `output/tech-koubo/` | 泛科技/商业/航天/汽车/芯片/消费电子热点；**不强制回答「所以呢」**，可讲自己的观点，也可把媒体/分析师/网友的观点用自己的话转述并说明是谁说的 |

科技圈素材源（全部免 key）：头条热榜（按科技关键词过滤）、同花顺热股榜（只保留带真实催化标题或知名科技公司的条目，例如“嘉美包装：京东注资追觅+实控人俞浩”）、IT之家 / 新浪科技 / 钛媒体 / 爱范儿 / 少数派 / TechCrunch / The Verge / Ars Technica / Electrek RSS、Hacker News 科技关键词；纯 AI 议题在科技圈会被排除。事件标签见 `config.json -> verticals.tech.canon`（星舰/特斯拉/国产新能源车/芯片/苹果/华为/小米/机器人/电池光伏/消费电子/中国互联网/美国巨头/科技政策/京东追觅）。

**网页工作台**：双击 `run_ui.bat`（或 `python ui_server.py --port 8765 --open`），浏览器打开 `http://127.0.0.1:8765`：
- 顶部选「AI 圈 / 科技圈」；
- 「扫描热点」只抓素材与聚类、不调模型（约 10–30 秒）；「生成口播文案」调用你的 DeepSeek 出稿并落盘（约 1–3 分钟，任务在后台跑、页面轮询进度）；
- 左侧热点事件榜（热度、争议、平台、素材、评论原声，可展开），右侧已生成稿件列表与全文预览（可复制），顶部显示模型就绪状态；
- 接口：`GET /api/state?vertical=`、`POST /api/scan`、`POST /api/generate`、`GET /api/job?id=`、`GET /api/file?vertical=&path=`（路径限制在输出目录内）。

## 源与速度（本机实测，2026-12-22）

| 层级 | 源 | 时效 |
|---|---|---|
| 官方一手 | OpenAI RSS、Anthropic 官网 HTML、DeepMind/Google AI/NVIDIA/HF 博客 | 发布后分钟–小时 |
| 大咖视频 | Lex Fridman、Y Combinator、Google DeepMind 的 YouTube RSS | 发布后分钟级 |
| VIP 快讯 | Google News `when:6h`：马斯克/xAI、Altman/OpenAI、Anthropic/Amodei、黄仁勋/纳德拉/扎克伯格/Hassabis、Karpathy/LeCun 等研究员、中文科技快讯 | 媒体跟进级（约 10 分钟–数小时） |
| 热点池 | follow-builders（X/播客/博客，日更）、HN 24h + 8h 快讯（含高赞评论）、Google News 中英文、HF Trending、GitHub 新星 | 分钟–小时 |
| 名博/媒体 | Simon Willison、Latent Space、Import AI、The Verge AI、WIRED AI、MIT Tech Review AI、The Information | 分钟–小时 |

**没有 X 凭证怎么盯大咖**：马斯克/Altman/Anthropic/OpenAI 等人的公开发声，走两条公开通道——Google News `when:6h` VIP 雷达（媒体级延迟）与 follow-builders 每日 feed（26 位 AI builder 的 X 帖子汇总）。我们不再依赖 X API 或 Cookie；Reddit/知乎/微博/抖音/百度/头条直连不可用，未纳入。

## 速度与稳定（v6）

- **三阶段并发**：follow-builders、一手雷达、扩展热点源在同一个并发阶段里跑，墙上时间 = 最慢一路，而不是三者之和；再叠加正文深读。
- **短超时 + 有限重试**：每个请求 8 秒超时、最多 1 次重试，代理抖动时快速失败而不是层层叠加 20 秒等待。
- **全局限时（run_jobs）**：`runtime.stage_deadline_s=40`、`enrich_deadline_s=15`；超时的源记入 `warnings` 并跳过，不阻塞其它源，也不等慢线程收尾。
- **缓存**：follow-builders 三路 feed 做 20 分钟 TTL 缓存（`feed_cache_minutes`）；Anthropic 文章页缓存在 `output/.cache/shared/anthropic_pages.json`（每轮通常只拉 1 次列表页）；每轮真实耗时写入 `brief.json -> timing`，循环摘要会打印 `collectSeconds`。
- **实测对比**（同一台机器、同一段代理抖动网络，2026-12-22 20:00–20:14）：改造前 `prepare_feeds` 70.2 秒、成功源 4/21、素材 23 条；改造后 25.7 秒（首轮）/ 33.8 秒（次轮，含缓存）/ 25.8 秒（dry-run 全链）、成功源 14–15/21、素材 74–79 条。网络正常时各源 1–3 秒级，会更接近上限以下。
- **优雅降级**：任一源失败、无热点、无 Key、断网都不崩溃；`--dry-run` 不调用模型不写文件；循环内异常记录后继续下一轮。

## 门控与警报

- 事件 `score` = 最高单条热度 + 平台/信源共振 + 条目数 + 争议加权 + VIP 加权（不封顶）；≥150 突发、≥125 高热、争议≥0.65 争议。
- 警报（`monitor`）：`alert_score=88`、`hot_signal_threshold=92`、`controversy_alert=0.65`、`cooldown_hours=4`、`max_alerts=2`；VIP/一手事件优先排序；同一事件冷却后升级 ≥12 分可再报；`--force` 忽略冷却。
- 90 秒门控（`gate`）：事件 ≥112，或新的一线一手发声（18h 内，过滤 tips/教程/周报类低价值帖），或多平台共振 ≥104；不通过就不写。

## 人设与校验（save_output.py）

- 人设「老K」：也在用这些 AI 工具、踩过坑捡过便宜的普通人；不演主播、不喊麦、不搞“毒舌人设”，就是刚看到消息顺手讲给朋友听。
- **v8 自然交流写法（当前生效；v7 的“钩子四选一/对立句/记住金句/二选一口令”模板已废弃）**：
  - 像发语音/同事午休聊天：句子可长可短，可停顿改口；**不固定开头和结尾，不强制提问、不强制评论口令、不强制金句**。
  - **AI 口播套话黑名单**（校验器逐条拦截）：“看了三遍/读了三遍/愣了两秒/你品品/细品/我直说/说白了/讲真/我跟你说/说句可能挨骂的/记住：/多数人以为……其实……/有人鼓掌也有人冷笑/吃肉喝汤/不装懂/样本太少/评论没拿到/这波/这操作/离谱/赛道/赋能/抓手/闭环/信息差/底层逻辑”；「不是 A，是 B」整篇最多 1 次。
  - **受众与影响（保留）**：观众是知道 GPT/DeepSeek/Claude、会用但不了解行业里层的普通人；**禁止 HN 分数、点赞数、评论数、热度值**（标题/正文都不行）；行业词翻成人话；落到具体生活场景（写周报、做 PPT、改代码、接单、账号受限、免费额度变少）；有实在建议就顺口说，没有别硬凑。
  - **v8.1 利他性 /「所以呢」（条件式，不是每篇都要）**：写前先读素材里的「评论区高赞」归纳关注点（没有样本就写“评论样本不足”，不编），再判断这条要不要回答“所以呢”——有普通人会在意的选择/风险/门槛/利益才回答，落到具体的人和做法；纯行业内部动态、人事、纯科研就讲清楚即止，不硬拔高。判断结果必须写进【情绪设计】：`评论区焦点` + `「所以呢」判断：要/不要 —— 理由`（要的话写出那句回答）。校验器：缺`评论区焦点`或`所以呢`判断告警；判断为“要”但正文无回应或没写回答则告警；判断为“不要”不强制。
  - **反书面转述/反通稿**：正文禁写“博客里说/文章里说/报道里说/推文里说”，改说“他们自己公告里写的/官方发的/创始人发帖说”；别照搬机制描述（如“走一个叫某某的早期试用通道”），先说谁先用上、谁用不上、大家在争什么。
  - **v9.1 确定性表达 + 问句必自答**：正文禁止“素材没说/没写”“我不瞎猜/不乱猜”“不确定/不好说/没法判断”“样本不足/评论没拿到”“待观察/看后续”等任何免责或不确定措辞；素材没交代的原因/后续，要么跳过不提，要么转述素材里媒体/分析师/博主/网友的说法并说明是谁的观点。正文中每个问句（含标题问句）下一句必须紧跟答案，自答不能还是问句；最好少用问号。校验器新增 `UNCERTAINTY_PATTERNS` 与问句自答检查。
  - 【情绪设计】四条：给谁讲、怎么讲 + 评论区焦点 + 「所以呢」判断 + 事实边界（素材明说 vs 单方观点/推测）。
  - 校验器对 AI 套话黑名单、圈内热度数字、缺普通人影响、缺事实边界、模板腔、Markdown 污染、长度/标签等告警；告警触发返工。
  - 可以狠不许脏：不骂人、不编内幕、不制造焦虑、不承诺收益、不把复杂事说成单一阴谋。
- 字数：flash 230–300（约 60 秒）、daily 350–420（约 90 秒），按 4.4 字/秒。
- 必含 `【标题】【口播文案】【大咖原声】【情绪设计】【原文来源】`；【大咖原声】≥2–3 条带链接；正文禁 Markdown/链接/列表。
- 告警不阻断保存但必须清零（`--strict` 有告警返回码 2）。

## 内容升级：大咖原声 + 影响判断

素材阶段会抓取重点文章正文（OpenAI/Anthropic 官方页、名博、HN 外链等，最多 6 篇、每篇约 1400 字）写入 prompt 的「原文节选」。输出格式要求 `【大咖原声】`（人物（身份）+ 原话/观点 + 链接）与【情绪设计】里的「影响判断」；校验器缺项会告警并触发重写。

## 关于 X / Twitter 直连

v11 起已移除 X 直连模块（`scripts/x_watch.py`），整套流程**不依赖 X API 或 Cookie**。X 上的大咖动态通过 Google News 中英文快讯、VIP 关键词雷达、HN 等公开源间接覆盖；`.env.example` 中保留的 `X_*` 行仅为兼容旧配置，代码不会读取。

## 自定义

改 `config.json` 调字数、阈值、源开关、VIP 名单与查询、缓存/超时预算；改 `prompts/*.md` 调人设、口头禅、开场方式；改 `references/case-notes.md` 查依据。

## 商业化

见 `docs/商业化与交付指南.md`（随包 `docs/`）：四种卖法、定价区间、交付清单、合规红线、上线前检查表；客户只需准备一个 DeepSeek API Key。
