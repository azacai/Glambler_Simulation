"""xG 泊松回归模型测试：已知真值还原、得分方程、缺口与窗口、锐化、Skellam 独立核对。"""
import math
import random
import unittest
from datetime import datetime, timedelta

from jc import config
from jc.analysis import xg_model
from jc.models import Prob3, XgMatch


def _center(xs):
    m = sum(xs) / len(xs)
    return [x - m for x in xs]


def _poisson(rnd, lam):
    """Knuth 法泊松抽样（λ 较小，足够用）。"""
    L, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rnd.random()
        if p <= L:
            return k
        k += 1


def synthetic_league(n_teams=10, round_robins=6, mu=0.20, gamma=0.22, seed=7, noise_shape=16.0):
    """生成一支已知真实参数的合成联赛：xG = λ × Gamma(k, 1/k) 噪声，进球 ~ Poisson(λ)。

    圈式轮转排完整单循环（n_teams−1 轮），重复 round_robins 遍以获得足够样本；
    n_teams 为偶数时每轮每队恰赛一场。
    """
    rnd = random.Random(seed)
    att = _center([rnd.gauss(0, 0.25) for _ in range(n_teams)])
    dfn = _center([rnd.gauss(0, 0.25) for _ in range(n_teams)])
    matches = []
    t0 = datetime(2026, 1, 1)
    seq = list(range(n_teams))
    k = 0
    for r in range(round_robins * (n_teams - 1)):
        half = n_teams // 2
        for i, (h, aw) in enumerate(zip(seq[:half], seq[half:])):
            if (r + i) % 2:
                h, aw = aw, h                 # 主客交替
            lam_h = math.exp(mu + gamma + att[h] + dfn[aw])
            lam_a = math.exp(mu + att[aw] + dfn[h])
            matches.append(XgMatch(
                dqd_match_id=str(k), league="英超", competition_id=4, season="2026/2027",
                gameweek=r + 1, kickoff=t0 + timedelta(days=7 * r, hours=k % 3),
                home_team_id=h + 1, away_team_id=aw + 1, home_name=f"T{h}", away_name=f"T{aw}",
                status="Played", home_goals=_poisson(rnd, lam_h), away_goals=_poisson(rnd, lam_a),
                home_xg=lam_h * rnd.gammavariate(noise_shape, 1 / noise_shape),
                away_xg=lam_a * rnd.gammavariate(noise_shape, 1 / noise_shape)))
            k += 1
        seq = [seq[0], seq[-1]] + seq[1:-1]   # 圈式轮转：固定首个，其余右移一位
    return matches, att, dfn, mu, gamma


def _no_decay():
    """关掉时间衰减/训练窗口影响，便于对照真值。"""
    config.XG_HALF_LIFE_DAYS, config.XG_MIN_GAP_HOURS = 1e9, 0.0
    config.XG_GOAL_BLEND, config.XG_RIDGE = 0.0, 1e-6
    config.XG_TRAIN_WINDOW_DAYS, config.XG_MIN_TEAM_MATCHES = 100000, 5
    config.XG_FUSE_WEIGHT, config.XG_SHARPEN = 0.2, 1.0


class TestFit(unittest.TestCase):
    def setUp(self):
        _no_decay()
        self.matches, self.att, self.dfn, self.mu, self.gamma = synthetic_league()
        self.model = xg_model.fit_league("英超", self.matches, as_of=datetime(2027, 12, 1))
        self.assertEqual(len(self.matches), 6 * 9 * 5)          # 6 遍单循环 × 9 轮 × 5 场

    def test_recovers_known_parameters(self):
        m = self.model
        est_att = [m.ratings[t + 1].attack for t in range(10)]
        est_dfn = [m.ratings[t + 1].defense for t in range(10)]
        for true, est, name in ((self.att, est_att, "进攻"), (self.dfn, est_dfn, "防守")):
            mt, me = sum(true) / len(true), sum(est) / len(est)
            cov = sum((a - mt) * (b - me) for a, b in zip(true, est))
            corr = cov / math.sqrt(sum((a - mt) ** 2 for a in true) * sum((b - me) ** 2 for b in est))
            self.assertGreater(corr, 0.9, f"{name}参数与真值相关性过低")
            self.assertLess(max(abs(a - b) for a, b in zip(true, est)), 0.2, f"{name}参数最大偏差过大")

    def test_base_and_home_advantage(self):
        m = self.model
        self.assertAlmostEqual(m.base, self.mu, delta=0.06)
        self.assertAlmostEqual(m.home_adv, self.gamma, delta=0.06)

    def test_sum_to_zero(self):
        m = self.model
        self.assertAlmostEqual(sum(r.attack for r in m.ratings.values()), 0.0, places=9)
        self.assertAlmostEqual(sum(r.defense for r in m.ratings.values()), 0.0, places=9)

    def test_score_equations_hold_at_optimum(self):
        """极大似然解的加权得分方程应≈0（和为零约束下：基准/主场为 0，队参数组内相等）。"""
        m = self.model
        T = len(m.ratings)
        g = [0.0] * (2 + 2 * T)
        teams = sorted(m.ratings)
        ix = {t: i for i, t in enumerate(teams)}
        for x in self.matches:
            hi, ai = ix[x.home_team_id], ix[x.away_team_id]
            for (ti, oj, home, y) in ((hi, ai, 1, x.home_xg), (ai, hi, 0, x.away_xg)):
                mu = math.exp(m.base + m.home_adv * home + m.ratings[teams[ti]].attack
                              + m.ratings[teams[oj]].defense)
                g[0] += y - mu
                g[1] += (y - mu) * home
                g[2 + ti] += y - mu
                g[2 + T + oj] += y - mu
        att, dfn = g[2:2 + T], g[2 + T:]
        ma, md = sum(att) / T, sum(dfn) / T
        worst = max(abs(g[0]), abs(g[1]), max(abs(v - ma) for v in att), max(abs(v - md) for v in dfn))
        self.assertLess(worst, 1e-6)

    def test_insufficient_history_returns_none(self):
        self.assertIsNone(xg_model.fit_league("英超", self.matches[:10], as_of=datetime(2026, 12, 1)))

    def test_gap_excludes_recent_matches(self):
        config.XG_MIN_GAP_HOURS = 3.0
        as_of = self.matches[-1].kickoff + timedelta(hours=1)
        model = xg_model.fit_league("英超", self.matches, as_of=as_of)
        cutoff = as_of - timedelta(hours=3)
        used = [x for x in self.matches if x.kickoff < cutoff]
        self.assertLess(len(used), len(self.matches))          # 末段场次落在缺口内
        for team in (1, 2, 10):
            expect = sum(1 for x in used if team in (x.home_team_id, x.away_team_id))
            self.assertEqual(model.ratings[team].n_matches, expect)

    def test_window_excludes_old_matches(self):
        config.XG_TRAIN_WINDOW_DAYS = 100
        as_of = self.matches[-1].kickoff + timedelta(days=400)
        model = xg_model.fit_league("英超", self.matches, as_of=as_of)
        self.assertIsNone(model)          # 全部场次都早于窗口起点 → 样本不足

    def test_expected_goals_respects_home_advantage_and_defense(self):
        m = self.model
        t = 1
        lh, la = xg_model.expected_goals(m, t, t)
        self.assertAlmostEqual(lh / la, math.exp(m.home_adv), places=9)
        weak_attack = min(m.ratings, key=lambda k: m.ratings[k].attack)
        strong_attack = max(m.ratings, key=lambda k: m.ratings[k].attack)
        best_def = min(m.ratings, key=lambda k: m.ratings[k].defense)
        self.assertGreater(xg_model.expected_goals(m, strong_attack, best_def)[0],
                           xg_model.expected_goals(m, weak_attack, best_def)[0])

    def test_expected_goals_none_when_unknown_or_thin(self):
        m = self.model
        self.assertIsNone(xg_model.expected_goals(m, 999, 1))
        config.XG_MIN_TEAM_MATCHES = 99
        self.assertIsNone(xg_model.expected_goals(m, 1, 2))

    def test_sharpening_stretches_team_terms_only(self):
        """锐化只放大"相对联赛均值的偏离"：基准与主场优势不变。"""
        m = self.model
        lh0, la0 = xg_model.expected_goals(m, 1, 2)
        config.XG_SHARPEN = 2.0
        lh2, la2 = xg_model.expected_goals(m, 1, 2)
        r1, r2 = m.ratings[1], m.ratings[2]
        self.assertAlmostEqual(lh2, math.exp(m.base + m.home_adv + 2 * (r1.attack + r2.defense)), places=12)
        self.assertAlmostEqual(la2, math.exp(m.base + 2 * (r2.attack + r1.defense)), places=12)
        # 扣掉主场优势后，主客 λ 的对数差恰好翻倍
        self.assertAlmostEqual(math.log(lh2 / la2) - m.home_adv,
                                2 * (math.log(lh0 / la0) - m.home_adv), places=12)
        # 同一对手下，进攻强的队 λ 更大，且锐化不改变这个次序
        opp = 3
        strong = max(m.ratings, key=lambda k: m.ratings[k].attack)
        weak = min(m.ratings, key=lambda k: m.ratings[k].attack)
        self.assertGreater(xg_model.expected_goals(m, strong, opp)[0],
                           xg_model.expected_goals(m, weak, opp)[0])


class TestOutcomeProbs(unittest.TestCase):
    def setUp(self):
        config.XG_MAX_GOALS = 15

    def test_sums_to_one_and_is_symmetric(self):
        p = xg_model.outcome_probs(1.4, 1.4)
        self.assertAlmostEqual(p.win + p.draw + p.lose, 1.0, places=9)
        self.assertAlmostEqual(p.win, p.lose, places=9)

    def test_matches_independent_skellam_formula(self):
        """用 Skellam 分布的级数独立复核（不依赖比分矩阵实现）。"""
        l1, l2 = 1.5, 1.0
        half_z = math.sqrt(l1 * l2)

        def bessel_i(k, z_half_log, terms=120):
            # I_k(z) = Σ (z/2)^(2m+k) / (m! (m+k)!)，用对数计算避免大数溢出
            return sum(math.exp((2 * m + k) * z_half_log - math.lgamma(m + 1) - math.lgamma(m + k + 1))
                      for m in range(terms))

        zl = math.log(half_z)
        p_draw = math.exp(-(l1 + l2)) * bessel_i(0, zl)
        diff = math.exp(-(l1 + l2)) * sum(
            ((l1 / l2) ** (k / 2) - (l2 / l1) ** (k / 2)) * bessel_i(k, zl) for k in range(1, 60))
        p_home, p_away = (1 - p_draw + diff) / 2, (1 - p_draw - diff) / 2
        p = xg_model.outcome_probs(l1, l2)
        self.assertAlmostEqual(p.win, p_home, places=4)
        self.assertAlmostEqual(p.draw, p_draw, places=4)
        self.assertAlmostEqual(p.lose, p_away, places=4)

    def test_favourite_and_draw_ordering(self):
        p = xg_model.outcome_probs(2.2, 0.8)
        self.assertGreater(p.win, p.draw)
        self.assertGreater(p.draw, p.lose)

    def test_max_goals_truncation_negligible(self):
        """截断到 15 球：概率和为 1；λ 高达 4.0 时与截到 25 球的结果一致到 1e-5。"""
        p15 = xg_model.outcome_probs(4.0, 1.5, max_goals=15)
        p25 = xg_model.outcome_probs(4.0, 1.5, max_goals=25)
        self.assertAlmostEqual(p15.win + p15.draw + p15.lose, 1.0, places=9)
        for a, b in zip((p15.win, p15.draw, p15.lose), (p25.win, p25.draw, p25.lose)):
            self.assertAlmostEqual(a, b, places=5)

    def test_config_default_max_goals_is_safe(self):
        """定稿配置下，极端 λ（4.5 对 4.5）的截断误差也必须 < 1e-4。"""
        p_def = xg_model.outcome_probs(4.5, 4.5)
        p_big = xg_model.outcome_probs(4.5, 4.5, max_goals=30)
        self.assertLess(abs(p_def.draw - p_big.draw), 1e-4)

    def test_poisson_pmf(self):
        self.assertAlmostEqual(xg_model.poisson_pmf(1.5, 0), math.exp(-1.5))
        self.assertAlmostEqual(xg_model.poisson_pmf(1.5, 3), math.exp(-1.5) * 1.5 ** 3 / 6)
        self.assertEqual(xg_model.poisson_pmf(0.0, 0), 1.0)
        self.assertEqual(xg_model.poisson_pmf(0.0, 2), 0.0)


class TestBlend(unittest.TestCase):
    MARKET, MODEL = Prob3(0.60, 0.25, 0.15), Prob3(0.40, 0.30, 0.30)

    def test_weight_extremes(self):
        self.assertEqual(xg_model.blend_probs(self.MARKET, self.MODEL, 0.0), self.MARKET)
        f1 = xg_model.blend_probs(self.MARKET, self.MODEL, 1.0)
        for a, b in zip((f1.win, f1.draw, f1.lose), (0.40, 0.30, 0.30)):
            self.assertAlmostEqual(a, b, places=12)

    def test_midpoint_lies_between_and_normalised(self):
        config.XG_FUSE_WEIGHT = 0.2
        f = xg_model.blend_probs(self.MARKET, self.MODEL)
        self.assertAlmostEqual(f.win + f.draw + f.lose, 1.0, places=12)
        self.assertLess(f.win, self.MARKET.win)
        self.assertGreater(f.win, self.MODEL.win)
        self.assertGreater(f.draw, self.MARKET.draw)
        # 几何加权：主胜 ∝ 0.60^0.8 × 0.40^0.2
        raw = [0.60 ** 0.8 * 0.40 ** 0.2, 0.25 ** 0.8 * 0.30 ** 0.2, 0.15 ** 0.8 * 0.30 ** 0.2]
        s = sum(raw)
        self.assertAlmostEqual(f.win, raw[0] / s, places=12)


if __name__ == "__main__":
    unittest.main()
