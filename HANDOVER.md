# 竞彩足球策略分析工具 · 交接文档（HANDOVER）

| 项 | 值 |
|---|---|
| 交接包 | `竞彩足球策略工具_交接包_v0.3.2_20261209.zip` |
| 软件版本 | v0.3.2（90 项 unittest 全绿） |
| 打包日期 | 2026-12-09 |
| 打包来源 | 采集机（Windows 10，v0.3.2 基线） |
| 数据快照 | 包内 `data/jingcai.db` 为 2026-12-09 20:06 的一致性在线备份 |
| 包内结构 | 两个顶层目录：`竞彩足球策略工具/`（项目）+ `竞彩足球策略工具_v0.4调研/`（v0.4 参考实现沙箱，已排除 77MB 原始抓取数据 raw/） |
| 本次去向 | **开发机**：Coding Agent 按 `docs/03` 施工 + 由开发机完成 GitHub 同步（指引见 §13） |
| 权威文档 | `docs/00-框架设计方案.md`（D1~D14+实测记录）、`docs/01-功能规格清单.md`（主线对照）、`docs/02`（xG 选型）、`docs/03`（v0.4 施工图） |

---

## 0. 开发机 5 分钟部署

```bat
1. 安装 Python 3.11 或更高（安装时勾选 "Add python.exe to PATH"）
2. 解压交接包到任意目录（路径可含中文）
3. 打开 CMD 验证工程完整：
   cd /d "<解压目录>\竞彩足球策略工具"
   python -m jc selftest        ← 应显示 Ran 90 tests ... OK（全量离线，不打网络）
   python -m jc list --date all ← 场次一览（基于包内数据快照，无需联网）
4. Coding Agent 开工前阅读顺序：AGENTS.md（当前状态）→ docs/03（施工图，含
   已通过 76 项测试的参考实现全文）→ docs/02（数据源结论与三个"必须知道"）
```

零第三方依赖（纯 Python 标准库：sqlite3/urllib/csv/unittest），无需 pip install 任何东西。

---

## 1. 项目是什么

中国体育彩票**竞彩足球**投注策略分析工具。

- **边界**：投注标的仅限体彩官方在售场次；玩法仅**胜平负**（不让球）；分析范围仅**五大联赛**（英超/西甲/意甲/德甲/法甲）。境外平台赔率（懂球帝聚合，已接入）仅作分析参考，不构成投注标的。
- **预算约束**：单次投注 ≤15 元（≤7 注，1 注=2 元）；串关上限 4 串。
- **目标输出**（v0.5，策略层）：每日 17:00 生成三套方案（稳健/平衡/进取）的 Markdown 日报——投哪几场、押什么、单场还是 N 串、各几注、为什么。
- **当前主线**（v0.4，用户指定）：**xG 回归模型**——以两队预期进球为锚点，泊松分布→比分矩阵→胜平负概率，与市场去水概率互为参照。调研已完成（docs/02），施工图已确认（docs/03，D15/D16/D18 + BF-1 已确认，仅 D17 待用户拍板）。
- **无前端页面**（决策 D8）：CLI + Markdown 文件交付；可视化 ≥v2.0 再议。
- **期望管理**：竞彩赔率隐含返还率约 88%，即按去水概率投注长期期望约 **-12%~-13%/注**。实测 xG 模型与市场概率精度几乎一致——模型是**参考锚点，不是投注信号**。工具价值 = 纪律化 + 信息整合 + 负 EV 过滤，**不承诺盈利**。

---

## 2. 机器协作模式（重要）

**采集机（打包来源）**：**唯一采集器**。计划任务 `JC-Autopoll` 每 30 分钟执行 `run_autopoll.bat`（采集+新场次巡检+自动赛果结算）。日志：`data\autopoll.log`。

**开发机（本次交接目标）**：Coding Agent 按 `docs/03` 改代码 + **GitHub 同步**（§13）。**不要**在开发机注册采集任务——两台机器同时采集会产生分叉数据库，当前无合并工具；开发机上 `jc selftest` 全部离线（fixtures），不受影响。

**数据同步（单向：采集机 → 开发机）**：
```bat
采集机：双击 run_backup.bat（或 python -m jc backup）
        → data\backups\jingcai_日期时间.db（在线备份，不停采集）
拷贝到开发机，覆盖其 data\jingcai.db
开发机：python -m jc list / analyze / export 即基于最新数据
```
频率：按需（建议每周或联调前）。SQLite backup API 保证任意时刻为一致性副本。

> ⚠️ v0.5 起开发机可能产生自有数据（如生成的日报），届时"整库覆盖"需换增量方案（P11 已规划）。现阶段开发机不产生自有数据，整库覆盖无风险。

---

## 3. 运行环境

| 项 | 要求 |
|---|---|
| Python | 3.11+（3.10 也可，需支持 `TemporaryDirectory(ignore_cleanup_errors=True)`） |
| 第三方依赖 | **无** |
| 操作系统 | Windows（当前）/ macOS / Linux 均可 |
| 网络 | 仅采集/同步命令（autopoll/snapshot/refsync/settle/heal）触网；list/analyze/export/selftest 全离线 |
| 数据库 | SQLite 单文件 `data/jingcai.db`，Python 内置，无需安装任何软件 |
| 已知坑 | 本采集机实测：Python 标准库访问个别 Let's Encrypt 证书站点失败（Windows 旧版本证书链问题）；当前三个数据源（sporttery webapi、dongqiudi CDN、DeepSeek API）均不受影响，若开发机遇类似报错先想到这里 |

---

## 4. 命令手册（`python -m jc <命令>`，均需先 cd 到项目目录）

| 命令 | 作用 | 引入版本 |
|------|------|---------|
| `autopoll` | **采集主入口**：单个智能周期=新场次巡检(30min节奏)+到期的全量快照(4h基础/开赛前8h内2h)+到期赛果自动结算；接口失效自动尝试 LLM 自愈（不中断） | v0.2.0，v0.3.0/v0.3.1 增强 |
| `watch` | 常驻采集（同 autopoll 逻辑的前台循环，Ctrl+C 退出） | v0.2.0 |
| `snapshot` | 手动全量快照（忽略节奏立即全量，含信号落库） | v0.1 |
| `list` | 场次列表（默认今日起3天五大联赛；`--date all`/`--all-leagues`/`--all-status`） | v0.1 |
| `analyze` | 每场：去水概率/返奖率/轨迹信号（open_move/steady_drop/late_shift）+ xG 模型行（v0.4 起） | v0.1 |
| `xgsync` | xG 数据同步：竞彩编号映射+逐场赛况 xG+球队整季赛程；四步幂等可随时重跑续上；`--backfill N` 历史回填；请求预算+连续失败熔断+异常只进报告 | v0.4.0 |
| `xgratings` | 五大联赛球队攻防参数表（xG 泊松回归原值，未锐化） | v0.4.1 |
| `xgeval` | xG 模型 vs 市场基线评估（log-loss/Brier/RPS+配对 95% 区间；`--from/--to` 限定开赛日期） | v0.4.1 |
| `selftest` | **全量 159 项测试**（版本收尾必跑，离线）；`--only db,collector` 开发中定向 | v0.1，v0.3.2 分级 |
| `selftest-fast` | 秒级快测：纯函数用例（implied+signals），开发中高频使用 | v0.3.2 |
| `export` | SQLite→CSV（`--table odds_full` 宽表/`match_results`/`ref_odds`/`xg_matches` 等 10 表；utf-8-sig，Excel 直开） | v0.2.1 |
| `backup` | 数据库在线安全备份（`--out 路径` 可指定文件名） | v0.2.3 |
| `settle` | 赛果结算（默认自动回补全部到期未结算；`--date`/`--from --to` 指定区间；autopoll 亦自动结算；未开售场次由比分推导，报告单列） | v0.3.0，v0.3.3 修复 |
| `refsync` | 懂球帝参考源同步（竞彩编号映射+欧赔/凯利入库，仅分析参考） | v0.3.0 |
| `heal` | LLM spec 自愈（`--status` 状态+日志 / 默认自检实跑 / `--apply <候选>` 人工应用） | v0.3.1 |
| `recommend` | 17:00 三方案策略日报（**占位**，目标 v0.5） | v0.5 |
| `stats` | 命中率/ROI 统计（占位，目标 v0.6） | v0.6 |

双击入口（资源管理器）：`run_autopoll.bat`（单次采集）、`run_export.bat`（导出+打开目录）、`run_backup.bat`（备份+打开目录）。

---

## 5. 代码工程逐文件说明

```
竞彩足球策略工具/
├── HANDOVER.md              ← 本文档
├── AGENTS.md                ← 跨会话/跨设备交接入口（滚动更新"当前状态"）
├── README.md                ← 快速上手 + 计划任务注册命令
├── run_autopoll.bat / run_export.bat / run_backup.bat   ← 双击入口（%~dp0 自定位，全 ASCII）
├── .gitignore               ← data/、exports/、__pycache__/、specs/candidates/ 均已忽略
├── docs/
│   ├── 00-框架设计方案.md    ← 唯一权威设计文档：架构/接口/决策 D1~D18/路线/实测(§12)/确认历史(§13)
│   ├── 01-功能规格清单.md     ← 主线对照表：F/P 编号、偏离审计、逐版总结存档（治理机制）
│   ├── 02-xG数据源选型报告.md ← v0.4 选型结论与实测证据（§9=决策确认状态，含 D17 解释）
│   └── 03-v0.4开发指令书.md   ← v0.4 施工图（已执行完毕；§7 超参依据/§9 BF-1 仍是权威参考）
├── jc/                      ← 主包（所有代码，见下表）
├── tests/                   ← 159 项 unittest（fixtures=真实报文裁剪，全程不打网络）
├── data/                    ← 运行数据：jingcai.db（快照）+ autopoll.log + last_onsale.json
│                               （**llm_secret.json 与 healer.log 已按规范从包内排除**）
├── exports/                 ← CSV 输出（可随时再生成；包内为空目录，git 忽略）
└── reports/                 ← 每日策略报告输出目录（v0.5 起使用）

竞彩足球策略工具_v0.4调研/            ← 包内第二个顶层目录（参考沙箱，已排除 raw/ 共 77MB）
├── _scripts/  ← 调研期脚本（抓取/校验/建模实验，51 文件）
├── proto/     ← 参考实现原件（42 文件；docs/03 已全文收录，此为可运行原件）
├── fixtures_ref/ ← 参考测试夹具
└── out/       ← 调研产出（对比矩阵/实验结果等）
```

### `jc/` 包内逐模块

| 文件 | 作用与目的 | 关键点 |
|------|-----------|--------|
| `__init__.py` | 版本号 | 当前 0.4.1 |
| `__main__.py` | `python -m jc` 入口 | |
| `config.py` | **全部可调参数**：五大联赛白名单、采集节奏（BASE=240/ACCEL=120/DISCOVERY=30、ACCEL_WINDOW_H=8、宽限 5min）、预算（15元/4串）、信号阈值、懂球帝间隔 1.5s、xG 数据线（竞彩日 12h 边界/同步窗口/预算/熔断）、xG 模型超参（半衰期 400/岭 1.0/纯 xG/锐化 1.4/融合 w=0.2，D18 定值） | 改配置不改代码 |
| `models.py` | 全部数据结构：Match/Odds3Way/MatchResult(含半场+收盘赔率+derived)/Prob3/Signal/Leg/Bet/Portfolio/**XgMatch**/long_id/short_id | Prob3.make 自动归一化；ID 长短归一统一走 long_id/short_id |
| `datasource/specio.py` | spec 机制通用件：加载/路径解析（通配符递归拍平）/HTTP GET+文本（浏览器头+按源最小间隔）/成功判据（equals/exists/not_empty）/**find_one** | SpecError 是接口失效的统一信号 |
| `datasource/sporttery.py` | 体彩适配器：在售+赛果两接口，解析完全由 spec 驱动；winFlag H/D/A→W/D/L；**winFlag 空时由比分推导（BF-1）**；自动翻页 | 离线 fixture 供测试；在售原始报文留档 last_onsale.json |
| `datasource/specs/*.json` | **四个接口规则**：sporttery_on_sale（在售+赔率+单关）/sporttery_results（赛果+收盘赔率，v2）/dongqiudi_odds（欧赔+凯利）/**dongqiudi_xg（赛况 xG+球队赛程）** | 接口变了改 spec 不改代码；candidates/ 为自愈产物（git 忽略） |
| `datasource/snapshot.py` | 手动全量快照：场次 upsert+赔率幂等入库+信号落库 | |
| `datasource/collector.py` | **智能采集调度核心**：节奏判定（4h/赛前8h内2h+宽限）/autopoll_once（一次请求同时做发现+到期全量+到期结算）/SpecError 时自动走 LLM 自愈 | 巡检只写新场次；调度状态存 collector_state |
| `datasource/dongqiudi.py` | 懂球帝参考源：竞彩频道 SSR 页按**竞彩编号 tag** 映射比赛ID；欧赔接口（各公司初盘/即时+凯利+平均/最高/最低，含"竞彩官方" cid=1129）；refsync_once | 仅分析参考，不构成标的 |
| `datasource/dongqiudi_xg.py` | **懂球帝 xG 适配器（v0.4）**：fetch_situation（单场身份+xG，未开赛空数组）/fetch_team_schedule（整季赛程，赛季参数连字符）/fetch_jc_day（竞彩日期页映射入口） | 竞彩日=(开赛−12h).date()；start_play UTC→北京时间；防串场校验 |
| `datasource/xgsync.py` | **xG 同步编排（v0.4）**：映射→赛况→窗口球队赛程→(显式)回填沿对手闭包；四步全幂等可续跑；请求预算+连续失败熔断+异常只进报告；auto_sync_if_due 无事时零请求 | D17 确认前 autopoll 不挂钩，xgsync 手动可用 |
| `datasource/healer.py` | **LLM spec 自愈**（P3）：密钥仅从 data/llm_secret.json 读（缺失即整体关闭）；模型锁定 deepseek-flash；每次调用写 data/healer.log；候选经结构校验+留档报文试解析+失败回传重试一次；写入 specs/candidates/ 待人工 apply（旧 spec 自动备份） | LLM 只产候选，绝不自动上线 |
| `storage/db.py` | SQLite 全部 10 张表的建表/迁移/读写；在线备份 backup_to；matches_without_result（结算候选）/ref 读写/**xg_matches 读写（upsert 三态：inserted/updated/same）** | 打开老库自动迁移（signals.basis_ts、match_results 收盘列、xg_matches 建表） |
| `storage/csv_export.py` | CSV 导出：odds_full 宽表 + 10 张表 | utf-8-sig（Excel 中文不乱码） |
| `analysis/implied.py` | 隐含概率数学：去水归一/返奖率/edge | 纯函数 |
| `analysis/signals.py` | 轨迹信号 v1：open_move/steady_drop/late_shift | 强度=幅度/15% 封顶；detail 是人话 |
| `analysis/persist.py` | 信号落库：全量轮后对全部有轨迹场次计算并持久化 | basis_ts 幂等去重，赔率演变留痕 |
| `analysis/metrics.py` | **评分指标（v0.4）**：log_loss/brier/rps（0~1 归一） | 纯函数；下限 1e-12 保护 |
| `analysis/xg_model.py` | **xG 泊松回归（v0.4）**：fit_league（手写 IRLS+时间衰减+岭收缩）/expected_goals（锐化只放大相对联赛均值偏离）/outcome_probs（比分矩阵截断 15 球）/blend_probs（对数线性融合） | 零第三方依赖；超参 D18 定值 |
| `analysis/xg_predict.py` | **预测编排（v0.4）**：XgModelSet.load 一次拟合多次预测；predict_match 返回 λ+模型概率+融合概率+状态提示 | 分析层不触网 |
| `analysis/model.py` | 概率融合模型占位（v0.5）：去水概率+信号修正±8pp | xG↔市场融合见 xg_model.blend_probs（已交付） |
| `tracker/settle.py` | 赛果结算：settle_range 显式区间 / settle_pending 自动（开赛+3h 且无果才触发，无候选零接口调用）；写 match_results+修正完赛 status；**derived 推导计数（BF-1）** | 挂在 autopoll 全量轮自动执行 |
| `tracker/xg_eval.py` | **基线评估（v0.4）**：已结算+已同步场次按开赛日 as-of 滚动拟合 vs 体彩收盘去水；log-loss/Brier/RPS+配对差 95% 区间；分歧分桶/按联赛/最大 12 场明细 | v0.4 退出标准取证+常设监控 |
| `strategy/` `report/` | 空占位包：v0.5 策略层 / v0.5 日报 | 设计文档 §4/§5 有接口契约 |
| `cli.py` | 命令行（argparse）：16 个子命令、智能日期解析（today/+N/YYYY-MM-DD/all）、分级 selftest；analyze 内嵌 xG 模型行 | stdout 强制 utf-8 |

### `tests/` 测试套件（159 项，分级执行约定见 D13）

| 文件 | 覆盖 |
|------|------|
| test_implied.py | 概率数学 |
| test_signals.py | 三类信号触发/阈值/排序 |
| test_db.py | 建表幂等/upsert/赔率去重/赛果 upsert/**备份一致性** |
| test_filter.py | 五大联赛过滤 |
| test_parse.py | spec 机制 + 在售报文解析（官方时戳/单关/无赔率场） |
| test_collector.py | 节奏判定/autopoll 全量与巡检/晚挂出捕获/状态跨重启/启动抖动回归/**自动结算** |
| test_persist.py | 信号落库幂等/演变留痕/老库迁移 |
| test_settle.py | 赛果解析（winFlag→W/D/L）/区间结算/幂等/自动模式/**BF-1 七用例（比分推导/只改代码无效回归/收敛不再触发）** |
| test_dongqiudi.py | SSR 映射解析（跳过已完赛行）/欧赔解析（无效赔率跳过）/refsync 幂等 |
| test_healer.py | 密钥加载四路径/禁用不写日志/模型锁定断言/候选校验拒绝/试解析/应用备份 |
| test_export.py | CSV 导出（宽表/BOM/非法表名拒绝） |
| test_snapshot_cli.py | CLI 端到端（list/analyze 含 xG 行/autopoll/export/settle/refsync/**xgsync 离线全链路**/selftest 分级） |
| test_dongqiudi_xg.py | **ID 长短往返/竞彩日 12h 边界/UTC→北京/三种判据/find_one/赛况已完赛-未开赛-防串场-缺 xG 行/赛程参数形状/日期页** |
| test_xg_store.py | **xg_matches 插入/更新/幂等三态/过滤条件/球队集合/赛季** |
| test_xgsync.py | **离线链路 4 请求/幂等重跑/请求与时间预算/连续失败熔断/404 不算失败/开赛不一致/非五大忽略/刷新规则/回填闭包/自动同步零请求** |
| test_metrics.py | **log-loss/Brier/RPS 已知值与上下限** |
| test_xg_model.py | **合成联赛已知真值还原/得分方程/和为零/缺口与窗口/锐化只拉队参数/Skellam 独立核对/截断可忽略/融合两端与中点** |
| test_xg_eval.py | **市场≡模型差异为 0/完美市场胜出/收盘缺失回退快照/未映射未结算跳过** |
| test_xg_predict.py | **主场优势不参与锐化/未知联赛球队/有-无市场概率/状态提示/无法预测原因** |

约定（D13，2026-11-11 更新）：**开发中只跑受影响模块（--only / selftest-fast），全量仅版本收尾执行且必须全绿**。

---

## 6. 数据库表（`data/jingcai.db`，10 张）

| 表 | 内容 | 填充者 |
|----|------|--------|
| `matches` | 全部在售过场次（含非五大，分析时过滤）：编号/联赛/主客/排名/开赛时间/单关标识/状态 | 采集自动 |
| `odds_snapshots` | 赔率轨迹；**ts=官方最后调整时间**，UNIQUE(match_id,ts) 幂等 | 采集自动 |
| `match_results` | 赛果：全场比分+W/D/L+**半场比分+收盘赔率** | settle 自动/回补 |
| `signals` | 轨迹信号；basis_ts=计算依据快照时戳，UNIQUE(场次,类型,方向,basis_ts) | 全量轮自动 |
| `ref_matches` | 竞彩场次↔懂球帝比赛ID 映射（按竞彩编号 tag 对齐） | refsync / xgsync |
| `ref_odds` | 懂球帝各公司欧赔/凯利（begin/now 两阶段，now 随 ts 推进留轨迹） | refsync |
| `xg_matches` | **懂球帝侧逐场身份+xG（v0.4）**：联赛/competition_id/赛季/轮次/球队（短ID）/比分/xG；**NULL xG=尚无（未完赛或 2025-12-03 之前），不是 0** | xgsync |
| `recommendations` | 每日推荐方案 | v0.5 |
| `bet_outcomes` | 逐注结算明细 | v0.5/v0.6 |
| `collector_state` | 采集调度状态（上次全量时间 / 上次 xG 同步），断电重启不丢节奏 | 采集自动 |

**包内快照数据量（2026-12-09 20:06）**：514 场（五大 197，已完赛 471）/ **1929 条赔率快照**（跨度 10-29 ~ 12-09）/ **2842 条信号** / **471 场赛果**（自动结算持续运行）/ 323 行参考欧赔。轨迹缺口仅 10-31、11-01 两天（见 §10）。

---

## 7. 版本记录

| 版本 | 日期 | 内容 | 测试 |
|------|------|------|------|
| v0.1.0 | 2026-10-30 | 骨架：六层架构、spec 驱动适配器、SQLite、隐含概率+轨迹信号、CLI；实机 55 场入库 | 42 |
| v0.2.0 | 2026-11-02 | **智能采集调度**：4h/赛前8h内2h/30min新场次巡检；调度状态持久化；采集上线；实机捕获 17 场晚挂出 | 53 |
| v0.2.1 | 2026-11-02 | `export` CSV（odds_full 宽表）+ run_export.bat | 59 |
| v0.2.2 | 2026-11-09 | **signals 落库接线**：basis_ts 幂等去重、演变留痕、老库迁移；存量回补 335 条 | 65 |
| v0.2.3 | 2026-11-09 | `backup` 在线备份 + 双机模式 + 交接包 v0.2.3；修复计划任务秒级抖动（5min 宽限） | 68 |
| v0.3.0 | 2026-11-09 | **P1 赛果结算**（spec 翻页/收盘赔率/自动结算，回补 169 场）+ **P2 懂球帝参考源**（tag 映射+欧赔/凯利，实机 323 行） | 80 |
| v0.3.1 | 2026-11-11 | **P3 LLM spec 自愈**：密钥仅存 data/llm_secret.json（缺失即关闭）、锁 deepseek-flash、healer.log、双重校验+重试、候选人工应用；实机 deepseek-flash 验证（含候选被拒→重试成功全链路） | 89 |
| v0.3.2 | 2026-11-11 | 测试分级（--only/selftest-fast，全量仅节点收尾）；采集工程收尾确认；**路线重排：xG 回归模型前移 v0.4，策略层顺延 v0.5** | 90 |
| —（调研） | 2026-11-24~26 | **v0.4 第一步调研选型（分析师完成，未改代码）**：主源懂球帝/备源 Fotmob/Understat 淘汰；xG 自 2025-12-03 起才有；模型≈市场（融合不显著）；产出 docs/02 + docs/03（含 76 项测试通过的参考实现）；发现缺陷 **BF-1**（待 v0.3.3 修复） | 沙箱 76 |
| v0.3.3 | 2026-12-10 | **BF-1 缺陷修复**：spec v2（win_flag 移出必填）+ 比分推导胜平负 + settle 报告推导计数；实机收敛 34 场（24 场推导） | 97 |
| v0.4.0 | 2026-12-10 | **xG 数据线**：dongqiudi_xg spec + DongqiudiXgClient + `xgsync`（四步幂等/预算/熔断/回填闭包）+ xg_matches 表 + specio 扩展；实网冒烟 25 场映射/17 场赛况零失败 | 97 |
| v0.4.1 | 2026-12-10 | **泊松回归模型**：xg_model（手写 IRLS/半衰期 400/岭 1.0/纯 xG/锐化 1.4）+ xg_predict + metrics + `xgeval` 基线评估 + analyze xG 行 + `xgratings`；如实记录：融合改善统计上不显著，模型=参考锚点（D18） | 159 |

版本关系：v0.1 骨架 → v0.2.x 采集与数据闭环 → v0.3.x 结算/参考源/自愈/测试分级 → v0.4（当前）xG 回归模型 → v0.5 策略层日报 → v0.6 复盘统计。

---

## 8. 核心工作要点（接手必读）

1. **官方 updateTime 做快照时戳**：每条赔率自带最后调整时间（`had.updateDate/updateTime`），快照用它入库——轨迹时点精度不受轮询间隔限制。信号体系的基石。
2. **单关标识** = `poolList[poolCode=="HAD"].single == 1`。
3. **接口规则外置 spec**（D12）：四个接口的端点/字段映射都在 `jc/datasource/specs/*.json`，代码只含通用解析。接口变更→改 spec；失效→按 `docs/00` §12 方法逆向（先抓官方页面 JS 找 XHR），或由 LLM 自愈生成候选 spec（人工确认后生效）。
4. **幂等去重**：赔率 UNIQUE(match_id,ts)；信号 UNIQUE(…,basis_ts)；参考欧赔 UNIQUE(公司,阶段,ts)；赛果 upsert；xg_matches upsert 三态（inserted/updated/same）——所有命令"随时重跑安全"。
5. **新场次巡检**（D14）：体彩存在"当天中午才挂出、当晚开赛"的场次，巡检只写新场次以尽快捕捉初赔，不扰乱已知轨迹节奏。
6. **赛果接口字段**：`matchId` 与在售接口同源；`sectionsNo999`=全场、`sectionsNo1`=半场；`winFlag` H/D/A→W/D/L；附带**收盘赔率** h/d/a（v0.5 价值分析的数据基础）。**坑：未开售比赛 winFlag 为空会被必填校验整行丢弃——即 BF-1，修复要求见 docs/03 §9（spec 与代码都要改）**。
7. **懂球帝映射只能走竞彩编号 tag**（比赛级），不能靠队名匹配（约 25% 队名不一致）；欧赔公司名被源站打码，以 cid 为稳定标识（竞彩官方 cid=1129）。
8. **xG 三个必须知道**（docs/02）：①懂球帝 xG **自 2025-12-03 起才有**，更早比赛没有；②实测模型与市场几乎一样准，融合改善统计上不显著——**模型是参考锚点，不是投注信号**；③映射只走竞彩编号。
9. **分级测试**（D13）：开发中 `selftest --only <模块>` / `selftest-fast`；全量仅版本收尾。
10. **请求礼貌**：官方接口浏览器 UA+Referer+同进程 ≥30s；懂球帝 1.5s；LLM 仅自愈触发时调用。
11. **设计决策 D1~D14 全表**在 `docs/00` §9；治理机制（每版总结/清单刷新/偏离判定）在 `docs/01` §4——改任何行为先看这两处，有冲突先确认（提纲确认制）。

---

## 9. 数据源与接口维护

| 用途 | 端点 | 状态 |
|------|------|------|
| 在售场次+赔率 | `GET webapi.sporttery.cn/gateway/jc/football/getMatchCalculatorV1.qry?poolCode=hhad,had&channel=c` | ✅ spec 驱动 |
| 赛果（按日期回查历史） | `GET webapi.sporttery.cn/gateway/uniform/football/getUniformMatchResultV1.qry?matchBeginDate=..&matchEndDate=..&leagueId=&pageSize=&pageNo=&isFix=0&matchPage=1&pcOrWap=1` | ✅ spec 驱动；**必须带**浏览器 UA + `Referer: https://www.sporttery.cn/jc/zqsgkj/` |
| 懂球帝欧赔/凯利 | `GET sport-data.dongqiudi.com/soccer/biz/dqd/v1/match/odds/index/{dqd_id}?app=dqd&lang=zh-cn&cmp_type=soccer&platform=android` | ✅ spec 驱动（v0.3.0 逆向自页面 JS） |
| 懂球帝竞彩映射页 | `GET m.dongdianqiu.com/jingcai`（SSR 渲染行含竞彩编号tag+比赛ID） | ✅ 正则解析，跳过已完赛行 |
| 懂球帝 xG 赛况 | `GET api.dongqiudi.com/mobile/match/situation/{比赛长ID}`（xG 在 `info.statistics.list[]` 的"预期进球(xG)"行；未开赛时 statistics 为空数组） | ✅ spec 驱动（v0.4.0，dongqiudi_xg） |
| 懂球帝球队整季赛程 | `GET sport-data.dongqiudi.com/soccer/biz/dqd/team/schedule/{球队长ID}`（**历史赛季参数用连字符**，斜杠静默返回空） | ✅ spec 驱动（v0.4.0） |
| 懂球帝竞彩日期页 | `GET m.dongdianqiu.com/jingcai/riqi/YYYY-MM-DD`（SSR；竞彩日=当天 12:00~次日 12:00） | ✅ 正则解析（v0.4.0 映射入口） |

LLM 自愈（v0.3.1，可选功能默认关闭）：启用条件=项目 `data/` 下存在 `llm_secret.json`（含 api_key）。密钥**只存该文件**——不进代码、不进 git、**交接打包必须排除**；文件缺失即功能整体关闭，不影响采集主流程。模型锁定 `deepseek-flash`；每次实际调用写 `data/healer.log`；命令：`jc heal --status` / `jc heal`（自检）/ `jc heal --apply <候选>`。

---

## 10. 已知问题与注意事项

1. ~~**BF-1（已确认待修，v0.3.3 第一项）**~~ **已修复（v0.3.3，2026-12-10）**：未开售场次已改为由比分推导结算（`jc settle` 实机收敛 24 场，之后不再触发）；推迟/取消场次（官方无赛果）保持不结算，行为正确。根因与修法存档见 `docs/03` §9。
2. **10-31、11-01 两天轨迹缺失**：计划任务 11-02 才注册；赔率轨迹不可回补（官方无历史赔率接口）。这两天**赛果已由 settle 回补**，不影响结果类分析。
3. **"四串三"不是官方过关方式**：v0.5 策略层按官网过关表映射（预算内：4串1=2元、4串5=10元、4串6=12元）。
4. **返奖率口径**：`list` 显示的 ~87.8% 是单场赔率组合的数学隐含返还率；政策口径 ~73% 含发行费等。单注 EV 计算以前者为准。
5. ~~CLI 占位文案滞后~~ 已在 v0.4.1 顺带修正（`recommend`→v0.5、`stats`→v0.6）。
6. Windows 下直接复制使用中的 `.db` 可能碰到句柄占用——**同步一律用 `jc backup` 产物**。
7. **交接/打包必须排除**：`data/llm_secret.json`（密钥）、`data/healer.log`、`jc/datasource/specs/candidates/`（自愈产物）、`data/backups/`、`exports/`、`__pycache__/`、沙箱 `raw/`（77MB 原始抓取，可再生成）。
8. 采集 bat 用 `%~dp0` 自定位且全 ASCII——移动/改目录名、路径含中文均不受影响；**不要**在 bat 里硬编码路径。

---

## 11. 路线图与待办

| 版本 | 内容 | 前置条件 | 状态 |
|------|------|---------|------|
| v0.3.3 | 缺陷修复 BF-1（docs/03 §9，4 处修改） | 无 | ✅ 2026-12-10 |
| v0.4.0 | xG 数据线：懂球帝 xG 适配入库（docs/03 T01~T09/T11/T12） | v0.3.3 | ✅ 2026-12-10 |
| v0.4.1 | 泊松回归模型：预期进球→比分矩阵→胜平负概率→与市场对照（T13~T20） | v0.4.0 | ✅ 2026-12-10 |
| —（收尾） | **历史回填**：`xgsync --backfill 1`（约 2390 请求/86 分钟，可分次跑） | v0.4.0 已交付 | ⏳ 归采集机执行 |
| —（收尾） | **T10 自动同步挂钩**（autopoll 全量轮后 auto_sync_if_due） | **D17 用户确认** | ⏳ 确认后补做，代码路径已就绪 |
| v0.5 | 策略层（原 v0.4 内容 P4~P11）：概率融合→价值检测→组合生成→15元注分配→**17:00 三方案日报**→跨源背离→增量同步 | v0.4.1（概率基准） | 待开工 |
| v0.6 | 复盘统计：命中率/ROI/分串关档位 | v0.5 | 待开工 |
| v1.0+ | 概率融合升级（xG 权重，xgeval ≥300 场后议）+（可选）历史赔率回补回测 | — | 远期 |

**仍待用户确认的一项：D17**（xG 同步是否挂进 autopoll；通俗解释见 docs/02 §9）。D17 确认前 docs/03 的 T10 暂缓，`xgsync` 手动命令不受影响。

---

## 12. 文档索引

- `README.md` — 上手 + 计划任务注册/删除命令
- `AGENTS.md` — 滚动交接入口（新会话先读它）
- `docs/00-框架设计方案.md` — 权威设计：架构/接口/表结构/决策 D1~D18/路线/实测记录(§12)/确认历史(§13)
- `docs/01-功能规格清单.md` — 主线对照表：F/P 编号/偏离审计/版本总结存档（治理机制，每版必刷）
- `docs/02-xG数据源选型报告.md` — v0.4 选型结论与实测证据（§9 决策确认状态）
- `docs/03-v0.4开发指令书.md` — v0.4 施工图：20 条修改指令+参考实现全文+验收标准+BF-1
- 本文档 — 完整快照（打包时点），日常滚动更新看 AGENTS.md

---

## 13. GitHub 同步指引（开发机执行）

**入库范围**（.gitignore 已配好，直接 add 即可）：
- ✅ `git add`：`jc/ tests/ docs/ *.md *.bat .gitignore`（代码+测试+文档+双击入口）
- ❌ 自动被忽略（.gitignore）：`data/`（**含密钥与数据库，绝不上库**）、`exports/`、`__pycache__/`、`*.pyc`、`jc/datasource/specs/candidates/`（自愈产物）
- ❌ 不入库：沙箱目录 `竞彩足球策略工具_v0.4调研/`（参考实现全文已在 docs/03；原件留开发机本地）

首次建库建议流程：
```bat
cd /d "<解压目录>\竞彩足球策略工具"
git init
git add jc tests docs *.md *.bat .gitignore
git status        ← 自查：不得出现 data/ 下任何文件（尤其 llm_secret.json）、exports/、candidates/
git commit -m "v0.3.2 baseline: collection+settle+refsource+LLM-healer, 90 tests green"
git remote add origin <仓库地址>
git push -u origin main          ← 建议建仓时默认分支 main
```

分支约定：`main` 为可运行基线（每版收尾且 90 项全绿后才并入）；v0.4 开发在 `feature/v0.4` 分支进行，按 docs/03 的 T 系列逐步提交。**每次向 main 合并前跑一次全量 selftest**（治理机制 D13 的节点收尾要求）。

密钥红线：`data/llm_secret.json` 在本交接包中已被排除；开发机若要启用 LLM 自愈，须自建该文件（格式见 README"LLM spec 自愈"节），**该文件永远不进 git**（`data/` 整目录已忽略，双保险）。
