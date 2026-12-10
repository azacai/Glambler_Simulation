"""xG 预测的入库侧编排：读库 → 拟合 → 预测。分析层不触网，只依赖存储层与模型层。

一次拟合、多次预测：`analyze` 对当天全部场次共用同一个 XgModelSet。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from .. import config
from ..models import Match, Prob3, XgMatch, long_id
from .implied import implied_probs
from .xg_model import LeagueModel, blend_probs, expected_goals, fit_league, outcome_probs


@dataclass
class XgPrediction:
    match_id: str
    league: str                 # 以懂球帝赛事为准
    lambda_home: float          # 赛前预期进球
    lambda_away: float
    model_prob: Prob3           # 纯 xG 模型概率
    market_prob: Prob3 | None   # 去水市场概率（库内尚无赔率时为 None）
    fused_prob: Prob3 | None    # 模型与市场融合后的概率
    max_delta: float            # |模型 − 市场| 的最大方向差（0~1）；无市场概率时为 0
    note: str                   # 需要提示的情况（如同一场比赛两边状态不一致），无则 ""


class XgModelSet:
    """同一 as_of 下各联赛的模型。按 competition_id 取用。"""

    def __init__(self, models: dict[int, LeagueModel], as_of: datetime):
        self.models, self.as_of = models, as_of

    @classmethod
    def load(cls, db, as_of: datetime | None = None) -> "XgModelSet":
        """用库内全部可用 xG 场次拟合。取数与拟合两处都带防泄漏缺口，重复过滤无害。"""
        as_of = as_of or datetime.now()
        rows = db.get_xg_matches(before=as_of - timedelta(hours=config.XG_MIN_GAP_HOURS),
                                 with_xg_only=True, played_only=True)
        models: dict[int, LeagueModel] = {}
        for comp_id in sorted({x.competition_id for x in rows}):
            league_rows = [x for x in rows if x.competition_id == comp_id]
            model = fit_league(league_rows[0].league, league_rows, as_of)
            if model is not None:
                models[comp_id] = model
        return cls(models, as_of)

    def predict(self, x: XgMatch) -> tuple[float, float, Prob3] | None:
        """(λ主, λ客, 模型概率)；联赛或球队历史不足返回 None。"""
        model = self.models.get(x.competition_id)
        if model is None:
            return None
        lam = expected_goals(model, x.home_team_id, x.away_team_id)
        return None if lam is None else (lam[0], lam[1], outcome_probs(*lam))


def max_delta(a: Prob3, b: Prob3) -> float:
    """两组三向概率的最大方向差（绝对值）。"""
    return max(abs(x - y) for x, y in zip((a.win, a.draw, a.lose), (b.win, b.draw, b.lose)))


def predict_match(db, modelset: XgModelSet, match: Match) -> tuple[XgPrediction | None, str]:
    """对库内一场比赛出 xG 预测。

    成功时返回 (预测, 提示语)——提示语为空串表示无需人工关注；
    无法预测时返回 (None, 原因)。
    """
    dqd_id = db.get_ref_dqd_id(match.match_id)
    if not dqd_id:
        return None, "未映射懂球帝（先运行 jc xgsync）"
    x = db.get_xg_match(long_id(dqd_id))
    if x is None:
        return None, "未同步赛况（先运行 jc xgsync）"
    got = modelset.predict(x)
    if got is None:
        return None, "联赛或球队的历史 xG 场次不足"
    lambda_home, lambda_away, model_prob = got

    odds = db.latest_odds(match.match_id)
    market = implied_probs(odds.win, odds.draw, odds.lose) if odds else None
    fused = blend_probs(market, model_prob) if market else None
    note = ""
    if match.status == "Selling" and x.status != "Fixture":
        note = f"懂球帝该场状态为 {x.status}，与库内的在售状态不一致，请人工核对"
    return XgPrediction(
        match_id=match.match_id, league=x.league,
        lambda_home=lambda_home, lambda_away=lambda_away,
        model_prob=model_prob, market_prob=market, fused_prob=fused,
        max_delta=max_delta(model_prob, market) if market else 0.0,
        note=note,
    ), note
