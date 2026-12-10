"""xG 泊松回归模型（D11，v0.4.1）。纯函数，无 IO。

链路：历史逐场 xG → 加权泊松回归（对数联结 + IRLS）得球队攻防参数
      → 赛前预期进球 λ → 泊松比分矩阵 → 胜平负概率 → 与市场去水概率融合。

约定：
- 按联赛独立拟合；队参数在联赛内和为零（均值并入联赛基准）；
- 历史场次按年龄指数衰减加权，并向联赛均值做轻微收缩（岭项），
  样本少的球队不会被外推成离谱的参数；
- 预测时把队参数差放大 XG_SHARPEN 倍：原始回归输出偏钝（实测各概率档
  一致被低估），锐化后校准才对得上；
- 模型只陈述"以历史 xG 为锚"的概率，不含伤停、轮换、战意等信息，
  定位是市场概率的修正项（D18），不单独作为投注依据。
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta

from .. import config
from ..models import Prob3, XgMatch

MIN_LEAGUE_MATCHES = 20          # 联赛历史场次少于该数不出模型


@dataclass
class TeamRating:
    team_id: int
    attack: float       # 对数尺度，0 = 联赛平均
    defense: float      # 对数尺度，越低防守越好
    n_matches: int      # 训练窗口内该队已完赛场次数


@dataclass
class LeagueModel:
    league: str
    base: float         # 联赛基准（对数尺度）
    home_adv: float     # 主场优势（对数尺度）
    ratings: dict[int, TeamRating]
    as_of: datetime


def _solve(A: list[list[float]], b: list[float]) -> list[float]:
    """线性方程组 Ax=b：列主元高斯消元（规模 ≤ 2×20 队 + 2，纯 Python 足够）。"""
    n = len(b)
    M = [row[:] + [b[i]] for i, row in enumerate(A)]
    for c in range(n):
        piv = max(range(c, n), key=lambda r: abs(M[r][c]))
        if abs(M[piv][c]) < 1e-13:
            M[c][c] += 1e-9          # 奇异保护（有岭项时不会走到）
        else:
            M[c], M[piv] = M[piv], M[c]
        inv = 1.0 / M[c][c]
        for r in range(c + 1, n):
            f = M[r][c] * inv
            if f != 0.0:
                rc, rr = M[c], M[r]
                for k in range(c, n + 1):
                    rr[k] -= f * rc[k]
    x = [0.0] * n
    for r in range(n - 1, -1, -1):
        s = M[r][n]
        for k in range(r + 1, n):
            s -= M[r][k] * x[k]
        x[r] = s / M[r][r]
    return x


def fit_poisson(rows, n_teams: int, ridge: float | None = None,
                max_iter: int = 60, tol: float = 1e-9) -> tuple[list[float], bool]:
    """加权泊松回归（对数联结，IRLS）。返回 (参数向量, 是否收敛)。

    rows: [(球队下标, 对手下标, 是否主场, y, 权重)]；y 可为非整数（xG）。
        log λ = 基准 + 主场·I(主) + 进攻(球队) + 防守(对手)
    参数布局 [基准, 主场, 进攻×T, 防守×T]；每轮迭代后进攻、防守中心化（和为零）。
    ridge 只作用于球队参数（向 0 = 联赛均值收缩），缺省取 config.XG_RIDGE。
    """
    ridge = config.XG_RIDGE if ridge is None else ridge
    T = n_teams
    P = 2 + 2 * T
    beta = [0.0] * P
    tot_w = sum(w for *_, w in rows)
    beta[0] = math.log(max(sum(y * w for *_, y, w in rows) / tot_w, 0.05))
    converged = False
    for _ in range(max_iter):
        A = [[0.0] * P for _ in range(P)]
        b = [0.0] * P
        for ti, oj, is_home, y, w in rows:
            idx = [0, 2 + ti, 2 + T + oj] + ([1] if is_home else [])
            eta = min(sum(beta[k] for k in idx), 4.0)      # 防溢出
            mu = math.exp(eta)
            wi = w * mu
            z = eta + (y - mu) / mu
            for a in idx:
                b[a] += wi * z
                Aa = A[a]
                for c in idx:
                    Aa[c] += wi
        for j in range(2, P):
            A[j][j] += ridge
        new = _solve(A, b)
        ma = sum(new[2:2 + T]) / T
        md = sum(new[2 + T:]) / T
        for t in range(T):
            new[2 + t] -= ma
            new[2 + T + t] -= md
        new[0] += ma + md
        delta = max(abs(n - o) for n, o in zip(new, beta))
        beta = new
        if delta < tol:
            converged = True
            break
    return beta, converged


def fit_league(league: str, matches: list[XgMatch], as_of: datetime | None = None) -> LeagueModel | None:
    """用一个联赛的历史逐场 xG 拟合模型；样本不足返回 None。

    只使用 kickoff 落在 [as_of − 训练窗口, as_of − XG_MIN_GAP_HOURS) 且已有 xG 的已完赛场次。
    """
    as_of = as_of or datetime.now()
    window_start = as_of - timedelta(days=config.XG_TRAIN_WINDOW_DAYS)
    cutoff = as_of - timedelta(hours=config.XG_MIN_GAP_HOURS)
    hist = [x for x in matches
            if x.has_xg and x.played and window_start <= x.kickoff < cutoff]
    if len(hist) < MIN_LEAGUE_MATCHES:
        return None

    teams = sorted({x.home_team_id for x in hist} | {x.away_team_id for x in hist})
    ix = {t: i for i, t in enumerate(teams)}
    n_by_team = dict.fromkeys(teams, 0)
    blend = config.XG_GOAL_BLEND
    rows = []
    for x in hist:
        age_days = (as_of - x.kickoff).total_seconds() / 86400.0
        w = 0.5 ** (age_days / config.XG_HALF_LIFE_DAYS)
        y_home = (1 - blend) * x.home_xg + blend * (x.home_goals or 0)
        y_away = (1 - blend) * x.away_xg + blend * (x.away_goals or 0)
        rows.append((ix[x.home_team_id], ix[x.away_team_id], 1, y_home, w))
        rows.append((ix[x.away_team_id], ix[x.home_team_id], 0, y_away, w))
        n_by_team[x.home_team_id] += 1
        n_by_team[x.away_team_id] += 1

    beta, _ = fit_poisson(rows, len(teams))
    T = len(teams)
    return LeagueModel(
        league=league, base=beta[0], home_adv=beta[1],
        ratings={t: TeamRating(t, beta[2 + i], beta[2 + T + i], n_by_team[t]) for t, i in ix.items()},
        as_of=as_of,
    )


def expected_goals(model: LeagueModel, home_team_id: int, away_team_id: int) -> tuple[float, float] | None:
    """赛前预期进球 (λ主, λ客)；任一球队不在模型内或历史场次不足返回 None。

    只放大"相对联赛均值的偏离"（进攻 + 对手防守），联赛基准与主场优势不放大。
    """
    h, a = model.ratings.get(home_team_id), model.ratings.get(away_team_id)
    if h is None or a is None or min(h.n_matches, a.n_matches) < config.XG_MIN_TEAM_MATCHES:
        return None
    k = config.XG_SHARPEN
    lambda_home = math.exp(model.base + model.home_adv + k * (h.attack + a.defense))
    lambda_away = math.exp(model.base + k * (a.attack + h.defense))
    return lambda_home, lambda_away


def poisson_pmf(lam: float, k: int) -> float:
    if lam <= 0:
        return 1.0 if k == 0 else 0.0
    return math.exp(-lam + k * math.log(lam) - math.lgamma(k + 1))


def outcome_probs(lambda_home: float, lambda_away: float, max_goals: int | None = None) -> Prob3:
    """两队进球相互独立的泊松比分矩阵 → (主胜, 平, 客胜)。"""
    max_goals = config.XG_MAX_GOALS if max_goals is None else max_goals
    ph = [poisson_pmf(lambda_home, i) for i in range(max_goals + 1)]
    pa = [poisson_pmf(lambda_away, j) for j in range(max_goals + 1)]
    w = d = l = 0.0
    for i, pi in enumerate(ph):
        for j, pj in enumerate(pa):
            if i > j:
                w += pi * pj
            elif i == j:
                d += pi * pj
            else:
                l += pi * pj
    return Prob3.make(w, d, l)


def blend_probs(market: Prob3, model: Prob3, weight: float | None = None) -> Prob3:
    """对数线性融合（几何加权后归一）：weight=0 → 纯市场，1 → 纯模型。缺省取 config.XG_FUSE_WEIGHT。"""
    weight = config.XG_FUSE_WEIGHT if weight is None else weight
    m, x = (market.win, market.draw, market.lose), (model.win, model.draw, model.lose)
    raw = [math.exp((1 - weight) * math.log(max(mk, 1e-12)) + weight * math.log(max(xk, 1e-12)))
           for mk, xk in zip(m, x)]
    return Prob3.make(*raw)
