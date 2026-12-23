# v6：去掉 X 依赖 + 采集提速与稳定性改造（2026-12-22 20:00–20:25）

## 一、需求（先确认再改）

1. 用户**只需要提供 DeepSeek API Key**；不再需要 X API 或 X 小号 Cookie。
2. 没有 X 也要快速采集、快速出稿：目标是在代理抖动环境下把巡检控制在 ~30 秒级，完整“巡检→出稿”≤ 2 分钟。
3. 稳定：任何源失败/超时不能拖住整轮；断网、502、无热点、无 Key 都要优雅降级；循环不退出。
4. 改完自我挑战：找反例、边界条件、性能退化和逻辑错误，实测并同步修掉。

## 二、改动清单

- **X 默认关闭**：`watch.x_watch.enabled=false`；`collect_watch` 在关闭时不创建 X 任务（不加载、不计失败源、不产生 warning、不占时间）。`.env.example` / README / 需要你提供清单只保留 `KOUBO_API_KEY`；默认 LLM 改为 DeepSeek 官方端点与 `deepseek-chat`；错误提示改成“填 DeepSeek API Key 即可”。X 模块代码保留为可选高级能力。
- **三阶段并发**：`prepare_feeds` 把 follow-builders（3 路）、一手雷达（watch）、扩展源（extra）放进同一个 `run_jobs` 并发阶段，墙上时间 = 最慢一路；再串行做正文深读与打分。
- **run_jobs 并发限时器**（`sources.py`）：`ThreadPoolExecutor` + `wait(timeout=)`；到点取消排队任务并 `shutdown(wait=False)`，不等待慢线程收尾。每个源同时受单请求 8 秒超时与最多 1 次重试约束；超时的源写进 `warnings` 且记 `status: timeout`。
- **超时收紧**：watch/sources 默认单请求 8 秒、最多 1 次重试（原 15–25 秒 × 2 次）；follow-builders feed 10 秒 × 1 次重试；HN 查询窗口 12 秒、评论 8 秒；Anthropic 文章页 8 秒；enrich 正文 8 秒、并发 6、上限 6 篇。
- **缓存**：follow-builders 三路 feed 增加 20 分钟 TTL（`runtime.feed_cache_minutes`）与原子写；Anthropic 文章页缓存 `output/.cache/shared/anthropic_pages.json`（6 小时内不重抓，超出回看窗口的直接跳过），每轮通常只拉 1 次列表页。
- **配置**：新增 `runtime`（`stage_deadline_s=40`、`feeds_deadline_s=25`、`enrich_deadline_s=15`、`feed_cache_minutes=20`、`anthropic_cache_hours=6`）；新增信息源 The Information RSS（媒体）；VIP 快讯新增 Karpathy/LeCun/Sutskever 研究员组与中文科技快讯组（`lang=zh`）。
- **LLM 调用**：`chat()` 超时 90 秒、最多 4 次尝试、短退避（1.5/3/4.5 秒）；明确校验空回复并重试；单次运行遇到异常输出友好 JSON（含“未保存文案、未消耗冷却”提示），不再抛裸 traceback；返工提示修正为“五个标签全部保留”。
- **循环与可观测**：`agent.py` 循环保持固定周期；每轮摘要与 dry-run 输出 `collectSeconds`、`timing`、`stats`；`brief.json` 写入各阶段耗时；X 状态仅在显式启用时出现。

## 三、实测数据（同一台机器，2026-12-22 20:00–20:20，代理抖动期）

| 指标 | 改造前（X 已关，20:05–20:08） | 改造后（v6） |
|---|---|---|
| `prepare_feeds` 总耗时 | **70.19 秒** | **25.81 秒**（冷缓存 dry-run）/ 37.52 秒（暖缓存 dry-run，冷热差异见下） |
| 阶段耗时 | watch 结束 50.36 秒、enrich 19.81 秒（feeds→extra→watch 串行） | feeds 11.86 / watch 17.78 / extra 17.09 三路并发；enrich 8.0（首轮）；暖缓存 feeds 0.21 秒 |
| 成功源 | 4 / 21 | 15 / 21（同一时段代理导致 Google News、HF、YouTube 等大量超时） |
| 素材量 | extra 23 / watch 5 / vipSignals 0 | extra 79 / watch 39 / vipSignals 12 |
| warnings | 27 | 15 |
| 端到端实跑 | — | 采集 35.4 秒 + 2 条快反（两次 DeepSeek 调用+校验），20:17:21 开始、20:18 / 20:19 先后落盘，**均 0 告警**，exit 0 |
| 自测 | 14 项（前版） | **15/15 通过**（新增 run_jobs 限时、TTL 缓存与回退、X 默认不建任务、Anthropic 缓存、阶段异常降级） |

实跑产物：`output/ai-koubo/flash/2026-12-22-2017-1.md`（261 字，0 告警）、`2026-12-22-2017-2.md`（231 字，0 告警）。

## 四、自我挑战：发现的问题与修复

1. **空缓存被当成有效 feed**：TTL 判断只检查 `isinstance(dict)`，若远端曾返回 `{}` 会被缓存 20 分钟不再刷新 → 改为要求非空 dict。
2. **VIP 快讯达到 60 条时 `return`**：会跳过后面还没执行的查询（新加的“中文科技快讯”可能永远跑不到）→ 改为 `break` 两层循环。
3. **返工提示仍是“四个标签”**：输出格式早已是五个标签（标题/口播文案/大咖原声/情绪设计/原文来源）+ 制作备注，模型按提示删标签的风险 → 改为明确列出五个标签与制作备注。
4. **LLM 偶发 502 直接崩溃**：实跑中 20:16 首次调用 DeepSeek 遇到代理 `502 Bad Gateway`，重试 2 次仍失败后单次运行抛裸 traceback、exit 1 → 重试提升为 4 次短退避、超时 240→90 秒（最坏约 6 分钟），单次运行改为输出 JSON 错误并说明“未保存、未消耗冷却”。20:17 重跑成功。
5. **`_atomic_write_json` 在无目录路径下会抛错**：`os.makedirs("")` → 增加空目录判断。
6. **LLM 空内容**：只判断了 `choices[0]` 存在，content 为空时后续步骤才炸 → `chat()` 内直接判空并重试。
7. **HN 尾延迟**：查询 18 秒 + 评论 10 秒，最坏 28 秒，是 extra 阶段拖尾主因 → 收敛为 12 秒 + 8 秒。
8. **README 写了未证实的“10–20 秒”**：改为只写实测的 25.8–33.8 秒（抖动网络），注明正常网络会更快但未实测。
9. **边界检查（保留为已知限制，不声称已解决）**：
   - 代理抖动期 Google News/HF/YouTube/GitHub 经常超时，导致两轮 dry-run 的榜单与警报不同（例如第 1 轮出 Voyager+DeepSeek V4，第 2 轮出 Claude 5.6 + 网络安全）——属于源可用性差异，不是逻辑错误；
   - `run_jobs` 超时后未完成的工作线程仍会在后台跑到各自 8 秒 socket 超时；若遇 DNS 挂起可能更久，长时间循环下可能短暂累积线程；
   - 仅在 DeepSeek 实测过 LLM 调用；其它 OpenAI 兼容网关未测；`--loop` 长时稳定性只观察了两个周期；
   - 可选 X 模块（默认关闭）本轮未实盘回归，只保留 5 项单测。

## 五、结论

- “只需要 DS API Key”已落地：`.env` 只填 `KOUBO_API_KEY` 即可运行，本地 `.env` 里的 X 配置行已移除，X 凭据文件不再被读取。
- 采集从 70 秒降到约 26–38 秒（同一抖动网络），端到端 2 条快反约 2.5 分钟，全部校验 0 告警、exit 0。
- 仍存在的真实短板是当前网络代理对 Google News/YouTube/HF 等站点的可达性，而不是代码路径；网络恢复后这些源会自动回来，无需改配置。
