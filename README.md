# 竞彩足球策略分析工具

中国体育彩票竞彩足球投注策略分析工具。**仅五大联赛、仅胜平负玩法**，数据全部来自体彩官方接口，投注标的仅限官方在售场次。设计文档见 [docs/00-框架设计方案.md](docs/00-框架设计方案.md)。

> 现实约束：竞彩长期随机投注期望为负（按赔率隐含口径约 -12%~-13%/注）。本工具的价值在纪律化、信息整合与负 EV 过滤，不承诺盈利。**本项目不含前端页面**（远期 ≥v2.0 再议）。

## 环境

- Python 3.11+，纯标准库，零第三方依赖
- Windows / macOS / Linux 均可

## 快速开始

```bash
cd 竞彩足球策略工具
python -m jc autopoll        # 一键智能采集（推荐日常入口）
python -m jc list            # 今日起3天五大联赛场次一览
python -m jc analyze         # 隐含概率 + 赔率轨迹信号
python -m jc selftest        # 全量测试（159项）
```

## 数据说明（克隆后首次使用）

`data/` 目录（SQLite 数据库、采集日志、原始报文留档、LLM 密钥）**不入 Git**——克隆后没有任何历史数据：

- `python -m jc selftest`：离线可跑，验证环境（测试 fixture 自带真实报文裁剪样本）；
- `python -m jc autopoll`：联网采集一次官方在售场次+赔率（含自动赛果结算），之后 `list` / `analyze` / `export` 即可出数；
- 赔率轨迹靠自建快照积累（官方无历史赔率接口），轨迹信号（open_move 等）需要至少 2 条快照才会出现，建议注册定时采集持续积累；
- 多机使用与数据同步原则见 [HANDOVER.md](HANDOVER.md) §2。

## 采集调度（v0.2）

`autopoll` 单次执行一个智能周期，逻辑：

| 机制 | 节奏 | 说明 |
|------|------|------|
| 全量快照 | 基础每 **4 小时**；任一在售场次**开赛前 8 小时内**加密到每 **2 小时** | 已知场次的赔率轨迹采样 |
| 新场次发现 | 每 **30 分钟**巡检 | 同一官方接口，但**只写入新挂出场次**的数据（应对临开售才挂出的比赛，尽快捕捉初赔） |
| 状态持久化 | SQLite `collector_state` | 计划任务/断电/重启不丢调度节奏 |

部署二选一：

- **计划任务（推荐）**：每 30 分钟跑一次 `autopoll`（见下）
- **常驻进程**：`python -m jc watch`（同样逻辑，前台循环）

## 命令一览

| 命令 | 说明 | 版本 |
|------|------|------|
| `autopoll [--fixture xx.json]` | 单周期智能采集（发现+按节奏全量） | v0.2 ✅ |
| `watch` | 常驻采集（同上逻辑循环执行） | v0.2 ✅ |
| `snapshot [--fixture xx.json]` | 手动全量快照（忽略节奏，立即全量） | v0.1 ✅ |
| `list [--date today,+1,+2\|all] [--all-leagues] [--all-status]` | 场次列表（含赔率/返奖率/单关/快照数） | v0.1 ✅ |
| `analyze [--date ...]` | 去水概率 + 赔率轨迹信号（open_move/steady_drop/late_shift）+ xG 模型行 | v0.1 ✅ |
| `xgsync [--date ...] [--backfill N]` | xG 数据同步：竞彩编号映射 + 逐场赛况 xG + 球队整季赛程；幂等可随时重跑续上 | v0.4 ✅ |
| `xgratings` | 五大联赛球队攻防参数表（xG 泊松回归） | v0.4 ✅ |
| `xgeval [--from --to]` | xG 模型 vs 市场基线（log-loss/Brier/RPS + 配对显著性） | v0.4 ✅ |
| `selftest [--only xx]` | 运行测试套件（全量 159 项 / 定向子集） | v0.1 ✅ |
| `export [--table xx] [--out 目录]` | SQLite → CSV 导出（odds_full 赔率宽表+全部表，Excel 友好） | v0.2 ✅ |
| `backup [--out 文件.db]` | 数据库在线安全备份（不停采集，双机同步/迁移用） | v0.2 ✅ |
| `settle [--date/--from/--to]` | 赛果结算（默认自动回补全部到期未结算；autopoll 亦自动结算） | v0.3 ✅ |
| `refsync [--date today,+1,+2]` | 懂球帝参考源同步（场次映射+欧赔/凯利入库，仅分析参考） | v0.3 ✅ |
| `heal [--status/--spec/--apply]` | LLM spec 自愈（状态/自检实跑/人工应用候选） | v0.3 ✅ |
| `recommend` | 每日 17:00 投注策略日报（三方案，预算≤15元） | v0.5 |
| `stats` | 命中率/ROI 统计 | v0.6 |

## 定时采集（Windows 计划任务，每 30 分钟）

先建 `run_autopoll.bat`（仓库已附带，`cd /d` 后的路径按实际部署位置调整）：

```bat
@echo off
cd /d "C:\your\path\竞彩足球策略工具"
python -m jc autopoll >> data\autopoll.log 2>&1
```

管理员 CMD 注册任务（09:00 起每 30 分钟，全天 48 次）：

```bat
schtasks /Create /TN "JC-Autopoll" /TR "\"C:\your\path\竞彩足球策略工具\run_autopoll.bat\"" /SC MINUTE /MO 30 /ST 09:00 /F
```

删除任务：`schtasks /Delete /TN "JC-Autopoll" /F`

## xG 数据线与模型（v0.4）

以"期望进球"为锚的第二条概率来源：懂球帝逐场 xG → 泊松回归（球队攻防参数）→ 赛前预期进球 λ → 比分矩阵 → 胜平负概率，与体彩去水概率对照（`analyze` 可见）并以 w=0.2 对数线性融合。

```bash
python -m jc xgsync                    # 日常：映射+赛况+窗口球队赛程（幂等，随时重跑续上）
python -m jc xgsync --backfill 1       # 历史回填：约 2390 次请求 / 86 分钟 / 52MB，可分多次跑
python -m jc xgratings                 # 各联赛攻防表（进攻/防守为对数尺度原值，未锐化）
python -m jc xgeval                    # 模型 vs 市场基线评估（含配对显著性，样本小时区间跨 0 即不显著）
```

已知边界（使用前必读）：

- **xG 历史从 2025-12-03 开始**，更早的比赛没有（不是抓取失败，不要重试）；
- 场次对齐只走**竞彩编号 → 懂球帝比赛 ID** 的比赛级映射（约 25% 队名不一致，禁止队名对齐）；
- 模型只用联赛比赛（不含杯赛/伤停/轮换/战意）；新球队攒够 5 场前不出预测；
- **实测结论（如实记录）**：模型与市场几乎一样准，融合改善统计上不显著；**模型大幅偏离市场时，出错的多半是模型**——偏离提示不能当投注信号（决策 D18，详见 `docs/03` §7）；
- 懂球帝接口无文档，可能变更：端点与字段路径都在 `jc/datasource/specs/dongqiudi_xg.json`，变更改 spec 不改代码；
- 备源 Fotmob 与懂球帝 xG 数值同源但 ID 体系完全不同，切换需重做映射与回填，不是改一个 spec 就能切。

## 数据导出 CSV

```bash
python -m jc export                       # 全部表 + odds_full 赔率宽表 → exports/
python -m jc export --table odds_full     # 只导赔率轨迹宽表（含场次信息）
python -m jc export --out D:\某目录        # 指定输出目录
```

编码 utf-8-sig，Excel 双击打开中文不乱码。`odds_full` 是人工分析最常用的宽表：场次编号/联赛/主客队/开赛时间 JOIN 全部赔率快照，按开赛时间和快照时间排序。

## 备份与双机同步

```bash
python -m jc backup                 # 在线安全备份 → data/backups/jingcai_时间戳.db
```

双击 `run_backup.bat` 效果相同并自动打开备份目录。SQLite backup API 保证任意时刻执行都得到一致性副本，不锁库、不停采集。跨机器同步/迁移的完整操作说明见 [HANDOVER.md](HANDOVER.md) §2（原则：采集机唯一，备份文件单向覆盖）。

## LLM spec 自愈（可选功能，默认关闭）

接口失效时自动调用 DeepSeek 重新生成候选 spec（仅生成候选，人工确认后生效）。启用条件：项目 `data/` 目录下存在 `llm_secret.json`：

```json
{"api_key": "sk-你的DeepSeek密钥", "base_url": "https://api.deepseek.com/v1"}
```

- 密钥**只存在这个文件里**，不进任何代码文件、不进 git、**交接打包时必须排除**；文件删除即整体关闭，关闭不影响采集主流程。
- 模型锁定 `deepseek-flash`（配置不可覆盖）；每次实际调用写入 `data/healer.log`。
- `python -m jc heal --status` 看状态与日志尾部；`jc heal` 自检实跑；`jc heal --apply <候选文件>` 应用（旧 spec 自动备份）。

## 目录结构

```
jc/            主包（datasource/storage/analysis/strategy/tracker/report/cli）
data/          jingcai.db（SQLite）+ last_onsale.json（原始报文留档）+ 采集日志
docs/          设计文档
reports/       每日策略报告（v0.4 起）
tests/         unittest 套件（fixtures 为真实报文裁剪，不打网络）
```

## 工程约定

1. **接口规则不写进代码**：端点/字段映射在 `jc/datasource/specs/*.json`；接口变更改 spec，失效时由 LLM 自愈流程重生成候选（人工确认后生效）。
2. **分级测试**（D13）：开发中只跑受影响模块——`python -m jc selftest --only db,collector`（逗号分隔文件名子串）或 `python -m jc selftest-fast`（纯函数秒级快测）；**全量回归只在关键节点收尾（版本交付）执行**且必须全绿。
3. 快照时间戳优先用官方"赔率最后调整时间"，赔率轨迹精度不受轮询间隔限制。
4. 采集节奏参数集中在 `jc/config.py`（BASE/ACCEL/DISCOVERY），改配置不改代码。
