"""全局配置：所有阈值/白名单/路径集中于此，改配置不改代码。"""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
DB_PATH = DATA_DIR / "jingcai.db"
RAW_DIR = DATA_DIR                      # 原始报文留档（接口失效时供 LLM 自愈分析）
SPEC_DIR = Path(__file__).parent / "datasource" / "specs"
REPORTS_DIR = ROOT / "reports"
TESTS_DIR = ROOT / "tests"

# ---- 联赛与玩法（D1/D2）----
BIG_FIVE = ("英超", "西甲", "意甲", "德甲", "法甲")

# ---- 采集调度（D5/D14，2026-11-02 确认）----
BASE_INTERVAL_MIN = 240             # 基础全量快照：每 4 小时
ACCEL_INTERVAL_MIN = 120            # 任一在售场次开赛前 8 小时内：加密到每 2 小时
ACCEL_WINDOW_H = 8.0
DISCOVERY_INTERVAL_MIN = 30         # 新场次发现巡检：每 30 分钟（只写新出现场次）
FULL_DUE_GRACE_MIN = 5              # 全量到期宽限：吸收计划任务启动时刻的秒级抖动
REPORT_HOUR = 17                    # 每日 17:00 出投注建议
REQUEST_MIN_INTERVAL_SEC = 30       # 同进程内对官方接口的最小请求间隔
DQD_REQUEST_MIN_INTERVAL_SEC = 1.5  # 懂球帝参考源（CDN API，放宽）

# ---- 预算与串关（D4/D6）----
BET_UNIT_YUAN = 2.0
BUDGET_MAX_YUAN = 15.0                  # 单次投注预算上限（≈7 注）
MAX_PARLAY_LEGS = 4                     # 串关分析上限 4 串

# ---- 分析阈值（v1）----
MIN_EDGE = 0.03                         # 价值阈值：edge ≥ 3% 才出腿
SIGNAL_OPEN_MOVE = 0.03                 # 初赔→现赔变动 ≥3%
SIGNAL_STEADY_DROP = 0.05               # ≥3 次快照单调累计 ≥5%
SIGNAL_LATE_SHIFT = 0.04                # 开赛 3h 内相邻变动 ≥4%
SIGNAL_LATE_WINDOW_H = 3.0
SIGNAL_STRENGTH_FULL = 0.15             # 变动幅度达到 15% 记满强度 1.0
FUSE_MAX_ADJUST = 0.08                  # 概率融合修正上限 ±8 个百分点

# ---- HTTP ----
BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.sporttery.cn/",
    "Accept": "application/json, text/javascript, */*; q=0.01",
}
HTTP_TIMEOUT_SEC = 15

# ---- LLM spec 自愈（P3，v0.3.1）----
# 密钥不写在任何代码文件中：仅从 data/llm_secret.json 读取
# （该目录不进 git、不进交接包）。文件缺失/无 api_key → 自愈整体关闭。
# 模型锁定 deepseek-flash（healer.py 常量，配置文件不可覆盖）。

# ---- xG 数据线（v0.4，D15~D17）----
JC_DAY_BOUNDARY_HOURS = 12             # 竞彩"一日"= 当天 12:00 ~ 次日 12:00（北京时间；实测 328/328）
XG_SYNC_MIN_INTERVAL_H = 6.0           # autopoll 内自动 xG 同步的最短间隔
XG_SYNC_MAX_REQUESTS = 80              # 自动同步单次请求上限（保护体彩采集主线）
XG_SYNC_TIME_BUDGET_SEC = 150          # 自动同步单次时间预算
XG_SYNC_BACK_HOURS = 12.0              # 自动同步窗口：开赛后 12h 内的场次仍要取终值
XG_SYNC_AHEAD_DAYS = 4                 # 自动同步窗口：未来 4 天内的在售场次
XG_MAX_CONSECUTIVE_FAILURES = 5        # 连续失败达到该数即中止本轮（对方接口异常时不再空打）

# ---- xG 回归模型（D11/D18，v0.4.1）----
XG_HALF_LIFE_DAYS = 400.0         # 历史场次时间衰减半衰期（天）；实测 150~600 不敏感
XG_RIDGE = 1.0                    # 球队参数向联赛均值收缩的岭项；实测 0.2~1.0 不敏感
XG_GOAL_BLEND = 0.0               # 训练目标 = (1-b)·xG + b·进球；纯 xG 优于纯进球，取 0
XG_SHARPEN = 1.4                  # 预测时队参数差的放大系数；原始输出偏钝，1.3~1.5 为最优平台
XG_TRAIN_WINDOW_DAYS = 730        # 训练窗口（天）
XG_MIN_GAP_HOURS = 3.0            # 只用开赛早于 as_of − 3h 的场次（防泄漏）
XG_MAX_GOALS = 15                 # 比分矩阵单队截断进球数；λ≤4 时截断误差 <1e-5（截 10 球会丢 0.1%~0.4%）
XG_MIN_TEAM_MATCHES = 5          # 球队窗口内场次不足则不出模型概率
XG_FUSE_WEIGHT = 0.20             # 与市场融合时 xG 模型权重（对数线性融合）；取小值，见 docs/03 §7
