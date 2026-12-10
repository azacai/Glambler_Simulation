"""xG 模型与市场基线的对比评估（v0.4 退出标准的取证命令，也是常设监控）。

口径：
- 对象：库内已结算、且已同步 xG 身份的五大联赛场次；
- 模型：按开赛日期 as-of 拟合，只用更早的 xG 场次（同一天共用一次拟合）；
- 市场：体彩收盘赔率去水；另给出库内最早一条赔率快照去水（≈赛前早期赔率）；
- 指标：log-loss / Brier / RPS，越小越好。

样本量小，配对差必须连同标准误一起看：差异的 95% 区间跨 0，就不能当作结论。
"""
from __future__ import annotations

import math
from collections import Counter

from .. import config
from ..analysis import metrics
from ..analysis.implied import implied_probs
from ..analysis.xg_model import blend_probs
from ..analysis.xg_predict import XgModelSet, max_delta
from ..models import Prob3, long_id

OUTCOME_IDX = {"W": 0, "D": 1, "L": 2}
FUSE_WEIGHTS = (0.1, 0.2, 0.3)
BUCKETS = (("小 <8pp", 0.0, 0.08), ("中 8~15pp", 0.08, 0.15), ("大 ≥15pp", 0.15, 1.01))
SIDES = ("win", "draw", "lose")


def _score(prob: Prob3, outcome: int) -> tuple[float, float, float]:
    return (metrics.log_loss(prob, outcome), metrics.brier_score(prob, outcome), metrics.rps(prob, outcome))


def _mean(scores) -> tuple[float, float, float]:
    n = len(scores)
    return tuple(sum(s[i] for s in scores) / n for i in range(3))


def _paired(scores, ref) -> tuple[float, float]:
    """log-loss 配对差的 (均值, 标准误)。"""
    d = [a[0] - b[0] for a, b in zip(scores, ref)]
    n = len(d)
    m = sum(d) / n
    sd = math.sqrt(sum((v - m) ** 2 for v in d) / (n - 1)) if n > 1 else 0.0
    return m, sd / math.sqrt(n)


def _favourite(prob: Prob3) -> str:
    return max(SIDES, key=lambda side: getattr(prob, side))


def _market_prob(result, history) -> Prob3 | None:
    """收盘赔率优先；缺失时退回库内最新一条赔率快照。"""
    closing = (result.closing_win, result.closing_draw, result.closing_lose)
    if all(closing):
        return implied_probs(*closing)
    last = history[-1] if history else None
    return implied_probs(last.win, last.draw, last.lose) if last else None


def evaluate(db, date_from: str | None = None, date_to: str | None = None) -> dict:
    """跑一遍评估。date_from / date_to 为 YYYY-MM-DD（按开赛日期，含两端），可只给其一。"""
    skipped: Counter = Counter()
    rows = []
    modelsets: dict = {}
    for m in db.get_matches(leagues=list(config.BIG_FIVE)):
        day = m.match_time.strftime("%Y-%m-%d")
        if (date_from and day < date_from) or (date_to and day > date_to):
            continue
        result = db.get_result(m.match_id)
        if result is None or result.outcome not in OUTCOME_IDX:
            skipped["无赛果"] += 1
            continue
        dqd_id = db.get_ref_dqd_id(m.match_id)
        x = db.get_xg_match(long_id(dqd_id)) if dqd_id else None
        if x is None:
            skipped["未同步xG"] += 1
            continue
        if day not in modelsets:
            modelsets[day] = XgModelSet.load(db, as_of=m.match_time)   # 用当日首场的开赛时刻
        got = modelsets[day].predict(x)
        if got is None:
            skipped["模型历史不足"] += 1
            continue
        history = db.get_odds_history(m.match_id)
        market = _market_prob(result, history)
        if market is None:
            skipped["无赔率"] += 1
            continue
        rows.append({
            "num": m.match_num, "league": x.league, "kickoff": m.match_time, "score": result.score,
            "lambda": got[0:2], "model": got[2], "market": market,
            "early": implied_probs(history[0].win, history[0].draw, history[0].lose) if history else None,
            "outcome": OUTCOME_IDX[result.outcome], "delta": max_delta(got[2], market),
        })

    report: dict = {
        "n": len(rows), "skipped": dict(skipped),
        "params": {"half_life_days": config.XG_HALF_LIFE_DAYS, "ridge": config.XG_RIDGE,
                   "goal_blend": config.XG_GOAL_BLEND, "sharpen": config.XG_SHARPEN,
                   "min_team_matches": config.XG_MIN_TEAM_MATCHES, "fuse_weight": config.XG_FUSE_WEIGHT}}
    if not rows:
        return report
    report["date_range"] = (min(r["kickoff"] for r in rows).strftime("%Y-%m-%d"),
                            max(r["kickoff"] for r in rows).strftime("%Y-%m-%d"))

    market_s = [_score(r["market"], r["outcome"]) for r in rows]
    model_s = [_score(r["model"], r["outcome"]) for r in rows]
    report["market"], report["model"] = _mean(market_s), _mean(model_s)
    report["fused"] = {}
    for w in FUSE_WEIGHTS:
        s = [_score(blend_probs(r["market"], r["model"], w), r["outcome"]) for r in rows]
        report["fused"][w] = {"score": _mean(s), "paired": _paired(s, market_s)}

    deltas = sorted(r["delta"] for r in rows)
    report["delta"] = {"mean": sum(deltas) / len(deltas), "median": deltas[len(deltas) // 2],
                       "p90": deltas[int(len(deltas) * 0.9)], "max": deltas[-1]}
    report["agree"] = sum(1 for r in rows if _favourite(r["model"]) == _favourite(r["market"]))
    report["buckets"] = []
    for label, lo, hi in BUCKETS:
        v = [(a[0], b[0]) for r, a, b in zip(rows, market_s, model_s) if lo <= r["delta"] < hi]
        if v:
            report["buckets"].append((label, len(v), sum(a for a, _ in v) / len(v),
                                      sum(b for _, b in v) / len(v)))
    report["by_league"] = []
    for league in config.BIG_FIVE:
        v = [(a[0], b[0]) for r, a, b in zip(rows, market_s, model_s) if r["league"] == league]
        if v:
            report["by_league"].append((league, len(v), sum(a for a, _ in v) / len(v),
                                        sum(b for _, b in v) / len(v)))

    early_rows = [r for r in rows if r["early"] is not None]
    report["early_n"] = len(early_rows)
    report["early"] = None
    if early_rows:
        early_s = [_score(r["early"], r["outcome"]) for r in early_rows]
        fused = {}
        for w in FUSE_WEIGHTS:
            s = [_score(blend_probs(r["early"], r["model"], w), r["outcome"]) for r in early_rows]
            fused[w] = {"score": _mean(s), "paired": _paired(s, early_s)}
        report["early"] = {"market": _mean(early_s), "fused": fused}

    report["top"] = sorted(rows, key=lambda r: -r["delta"])[:12]
    return report


def _fmt(prob: Prob3) -> str:
    return f"{prob.win:.3f}/{prob.draw:.3f}/{prob.lose:.3f}"


def format_report(r: dict) -> str:
    p = r["params"]
    lines = [f"xG 模型 vs 市场基线：{r['n']} 场"
             + (f"（{r['date_range'][0]} ~ {r['date_range'][1]}）" if r.get("date_range") else "")
             + f"；跳过 {r['skipped'] or '无'}",
             f"参数：半衰期 {p['half_life_days']:.0f} 天 / 岭 {p['ridge']} / 训练目标 xG 权重 {1 - p['goal_blend']:.2f}"
             f" / 锐化 {p['sharpen']} / 球队最少场次 {p['min_team_matches']}"]
    if not r["n"]:
        return "\n".join(lines)

    def line(label: str, s, tail: str = "") -> str:
        return f"   {label:<24} logloss {s[0]:.4f}  brier {s[1]:.4f}  rps {s[2]:.4f}{tail}"

    lines.append(line("市场（体彩收盘去水）", r["market"]))
    lines.append(line("纯 xG 模型", r["model"]))
    for w, v in r["fused"].items():
        m, se = v["paired"]
        lines.append(line(f"融合 市场+模型 w={w:.1f}", v["score"],
                          f"   较市场 {m:+.4f} ± {1.96 * se:.4f}（{'显著' if abs(m) > 1.96 * se else '不显著'}）"))
    if r.get("early"):
        lines.append(f"   赛前早期赔率（{r['early_n']} 场有快照）：早期市场 logloss {r['early']['market'][0]:.4f}；"
                     + "，".join(f"融合 w={w:.1f} {v['score'][0]:.4f}" for w, v in r["early"]["fused"].items()))
    d = r["delta"]
    lines.append(f"可度量差异（模型 vs 市场，单场最大方向差）：均值 {d['mean']:.1%}  中位 {d['median']:.1%}  "
                 f"P90 {d['p90']:.1%}  最大 {d['max']:.1%}；最可能结果一致 {r['agree']}/{r['n']}")
    lines.append("分歧大小 vs 谁更准（logloss，越小越准）：" + "；".join(
        f"{label} n={n} 市场 {a:.4f}/模型 {b:.4f}" for label, n, a, b in r["buckets"]))
    lines.append("按联赛：" + "，".join(f"{lg} n={n} 市场 {a:.4f}/模型 {b:.4f}" for lg, n, a, b in r["by_league"]))
    lines.append("提示：样本量下，融合差异的 95% 区间跨 0 即不能当作结论；"
                 "模型与市场分歧大的场次，平均而言是市场更准——模型大幅偏离市场不能当作价值信号。")
    lines.append("分歧最大的场次（市场/模型 概率 = 主胜/平/客胜）：")
    for e in r["top"]:
        lines.append(f"   {e['num']} {e['league']} λ {e['lambda'][0]:.2f}/{e['lambda'][1]:.2f} | "
                     f"市场 {_fmt(e['market'])} → 模型 {_fmt(e['model'])} | 比分 {e['score']}")
    return "\n".join(lines)
