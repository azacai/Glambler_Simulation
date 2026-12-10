"""合成数据工具：test_xg_eval.py 与 test_xg_predict.py 共用（不依赖项目库数据）。

设计：用已知参数生成一支合成联赛写入 xg_matches，把最后几轮当作"库内已结算场次"。
场景 A：收盘赔率由模型自身概率反推 → 市场 ≡ 模型 → 差异必须为 0、融合等于市场；
场景 B：把收盘赔率换成"完美市场"（命中项概率≈1）→ 市场 logloss 远小于模型。
"""
import math
import random
from datetime import datetime, timedelta

from jc.models import Odds3Way, Prob3, XgMatch, long_id

ROUNDS, TEST_ROUNDS = 54, 8            # 6 遍 10 队单循环 = 54 轮；最后 8 轮作为评估对象
T0 = datetime(2026, 1, 5, 20, 0)


def poisson(rnd, lam):
    """Knuth 法泊松抽样（λ 较小，足够用）。"""
    L, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rnd.random()
        if p <= L:
            return k
        k += 1


def build(db) -> list[XgMatch]:
    """生成合成联赛并全部写入 xg_matches；返回最后 TEST_ROUNDS 轮的场次。"""
    rnd = random.Random(11)
    mean = sum(rnd.gauss(0, 0.3) for _ in range(10)) / 10
    att = [rnd.gauss(0, 0.3) - mean for _ in range(10)]
    dfn_base = [rnd.gauss(0, 0.3) for _ in range(10)]
    md = sum(dfn_base) / 10
    dfn = [v - md for v in dfn_base]
    seq, k, all_rows = list(range(10)), 0, []
    for r in range(ROUNDS):
        for i, (h, a) in enumerate(zip(seq[:5], seq[5:])):
            if (r + i) % 2:
                h, a = a, h
            lam_h = math.exp(0.2 + 0.22 + att[h] + dfn[a])
            lam_a = math.exp(0.2 + att[a] + dfn[h])
            gh, ga = poisson(rnd, lam_h), poisson(rnd, lam_a)
            all_rows.append(XgMatch(
                dqd_match_id=long_id(100000 + k), league="英超", competition_id=4, season="2025/2026",
                gameweek=r + 1, kickoff=T0 + timedelta(days=7 * r),   # 同一轮 5 场同时开赛
                home_team_id=h + 1, away_team_id=a + 1, home_name=f"T{h}", away_name=f"T{a}",
                status="Played", home_goals=gh, away_goals=ga,
                home_xg=lam_h * rnd.gammavariate(16, 1 / 16), away_xg=lam_a * rnd.gammavariate(16, 1 / 16)))
            k += 1
        seq = [seq[0], seq[-1]] + seq[1:-1]
    db.conn.executemany(
        "INSERT INTO xg_matches(dqd_match_id, league, competition_id, season, gameweek, kickoff, home_team_id,"
        " away_team_id, home_name, away_name, status, home_goals, away_goals, home_xg, away_xg, fetched_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [(x.dqd_match_id, x.league, x.competition_id, x.season, x.gameweek,
          x.kickoff.isoformat(timespec="seconds"), x.home_team_id, x.away_team_id, x.home_name, x.away_name,
          x.status, x.home_goals, x.away_goals, x.home_xg, x.away_xg, "t") for x in all_rows])
    db.conn.commit()
    return all_rows[-TEST_ROUNDS * 5:]


def add_fixture_rows(db, x: XgMatch, closing: Prob3, early: Prob3 | None) -> None:
    """把一场 xg_matches 里的比赛登记成库内"已结算场次"：场次行 + 赛果 + 赔率 + 映射。"""
    outcome = "W" if x.home_goals > x.away_goals else "D" if x.home_goals == x.away_goals else "L"
    mid = f"m{x.dqd_match_id}"
    db.conn.execute(
        "INSERT INTO matches(match_id, match_num, league, home, away, match_time, status, created_at, updated_at)"
        " VALUES(?,?,?,?,?,?, 'Finished','t','t')",
        (mid, f"周{'一二三四'[x.gameweek % 4]}{x.gameweek:03d}", x.league, x.home_name, x.away_name,
         x.kickoff.isoformat(timespec="seconds")))
    db.conn.execute(
        "INSERT INTO match_results(match_id, score, outcome, settled_at, closing_win, closing_draw, closing_lose)"
        " VALUES(?,?,?,'t',?,?,?)",
        (mid, f"{x.home_goals}:{x.away_goals}", outcome, *odds_of(closing)))
    if early:
        db.conn.execute(
            "INSERT INTO odds_snapshots(match_id, ts, odds_win, odds_draw, odds_lose) VALUES(?,?,?,?,?)",
            (mid, (x.kickoff - timedelta(days=1)).isoformat(timespec="seconds"), *odds_of(early)))
    db.conn.execute("INSERT INTO ref_matches(jc_match_id, dqd_id, tag, league, home, away, mapped_at)"
                    " VALUES(?,?,?,?,?,?,'t')",
                    (mid, x.dqd_match_id, x.league, x.league, x.home_name, x.away_name))


def odds_of(p: Prob3, payout: float = 0.88) -> tuple[float, float, float]:
    """由概率反推赔率：比例去水后恰好还原出原概率。"""
    return tuple(payout / v for v in (p.win, p.draw, p.lose))
