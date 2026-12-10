"""预测编排的合成数据测试：主场优势不参与锐化、未知联赛/球队、有/无市场概率、状态提示。"""
import math
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from jc.analysis import xg_predict
from jc.models import Prob3, XgMatch, long_id
from jc.storage.db import DB
from tests import xg_synthetic as S

AS_OF = S.T0 + timedelta(days=7 * S.ROUNDS, hours=3)      # 全部合成场次之后
MARKET = Prob3(0.45, 0.27, 0.28)


class TestPredictSynthetic(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = DB(Path(self.tmp.name) / "p.db")
        self.rows = S.build(self.db)
        self.ms = xg_predict.XgModelSet.load(self.db, as_of=AS_OF)
        # 两场登记为库内场次，都在 xg_matches 里记为"已完赛"：
        #   一场按"已结算 + 赛前赔率快照"登记（正常情况）；
        #   一场标成"在售"且无赔率（用于验证状态提示与无市场概率）。
        self.x_odds, self.x_no_odds = self.rows[-1], self.rows[-2]
        for x in (self.x_odds, self.x_no_odds):
            S.add_fixture_rows(self.db, x, closing=MARKET, early=None)
            self.db.conn.execute("DELETE FROM match_results WHERE match_id=?", (f"m{x.dqd_match_id}",))
        self.db.conn.execute("UPDATE matches SET status='Selling' WHERE match_id=?",
                             (f"m{self.x_no_odds.dqd_match_id}",))
        self.db.conn.execute(
            "INSERT INTO odds_snapshots(match_id, ts, odds_win, odds_draw, odds_lose) VALUES(?,?,?,?,?)",
            (f"m{self.x_odds.dqd_match_id}",
             (self.x_odds.kickoff - timedelta(days=1)).isoformat(timespec="seconds"),
             *S.odds_of(MARKET)))
        self.db.conn.commit()
        self.m_odds = self.db.get_match(f"m{self.x_odds.dqd_match_id}")
        self.m_no_odds = self.db.get_match(f"m{self.x_no_odds.dqd_match_id}")

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_modelset_and_home_advantage_not_sharpened(self):
        self.assertEqual(sorted(self.ms.models), [4])
        x = self.rows[-1]
        lam_h, lam_a, p = self.ms.predict(x)
        self.assertGreater(min(lam_h, lam_a), 0.0)
        self.assertAlmostEqual(p.win + p.draw + p.lose, 1.0, places=9)
        # 主客互换：原客队作主，λ 恰好放大 e^(主场优势)；原主队作客，恰好缩小 —— 主场优势不参与锐化
        adv = math.exp(self.ms.models[4].home_adv)
        swapped = XgMatch(**{**x.__dict__, "home_team_id": x.away_team_id, "away_team_id": x.home_team_id})
        self.assertAlmostEqual(self.ms.predict(swapped)[0], lam_a * adv, places=9)
        self.assertAlmostEqual(self.ms.predict(swapped)[1], lam_h / adv, places=9)

    def test_unknown_league_or_team_returns_none(self):
        cup = XgMatch(**{**self.rows[0].__dict__, "competition_id": 6, "league": "欧冠"})
        self.assertIsNone(self.ms.predict(cup))
        stranger = XgMatch(**{**self.rows[0].__dict__, "home_team_id": 424242})
        self.assertIsNone(self.ms.predict(stranger))

    def test_predict_match_with_market(self):
        pred, note = xg_predict.predict_match(self.db, self.ms, self.m_odds)
        self.assertEqual(note, "")                                        # 已结算场次：无提示
        self.assertEqual(pred.league, "英超")
        self.assertAlmostEqual(sum((pred.market_prob.win, pred.market_prob.draw, pred.market_prob.lose)),
                               1.0, places=9)
        self.assertAlmostEqual(sum((pred.fused_prob.win, pred.fused_prob.draw, pred.fused_prob.lose)),
                               1.0, places=9)
        self.assertAlmostEqual(pred.market_prob.win, 0.45, delta=1e-9)     # 反推赔率还原出原概率
        self.assertAlmostEqual(pred.max_delta, xg_predict.max_delta(pred.model_prob, pred.market_prob))
        self.assertEqual(pred.note, "")                                    # 已结算场次：无提示

    def test_predict_match_without_odds(self):
        pred, _ = xg_predict.predict_match(self.db, self.ms, self.m_no_odds)
        self.assertIsNotNone(pred)                                       # 没有赔率也能出纯模型预测
        self.assertIsNone(pred.market_prob)
        self.assertIsNone(pred.fused_prob)
        self.assertEqual(pred.max_delta, 0.0)

    def test_status_mismatch_note(self):
        # 库内标"在售"、懂球帝已完赛：必须提示人工核对
        mid = self.m_no_odds.match_id
        pred, note = xg_predict.predict_match(self.db, self.ms, self.db.get_match(mid))
        self.assertIn("状态为 Played", note)
        self.assertEqual(pred.note, note)
        self.db.conn.execute("UPDATE matches SET status='Finished' WHERE match_id=?", (mid,))
        self.db.conn.commit()
        pred, note = xg_predict.predict_match(self.db, self.ms, self.db.get_match(mid))
        self.assertEqual(note, "")                                        # 已完赛对已完赛：不提示

    def test_predict_match_reasons(self):
        self.db.conn.execute(
            "INSERT INTO matches(match_id, match_num, league, home, away, match_time, status,"
            " created_at, updated_at) VALUES('unmapped','周六099','英超','A','B',?,'Selling','t','t')",
            (AS_OF.isoformat(timespec="seconds"),))
        self.db.conn.commit()
        m = self.db.get_match("unmapped")
        self.assertTrue(xg_predict.predict_match(self.db, self.ms, m)[1].startswith("未映射懂球帝"))
        self.db.conn.execute("INSERT INTO ref_matches(jc_match_id, dqd_id, tag, league, home, away, mapped_at)"
                             " VALUES('unmapped',?,'周六099','英超','A','B','t')", (long_id(7),))
        self.db.conn.commit()
        self.assertTrue(xg_predict.predict_match(self.db, self.ms, m)[1].startswith("未同步赛况"))
        self.db.upsert_xg_match(XgMatch(long_id(7), "英超", 4, "2025/2026", 1, AS_OF, 424242, 1, "A", "B", "Fixture"))
        self.assertIn("历史", xg_predict.predict_match(self.db, self.ms, m)[1])


if __name__ == "__main__":
    unittest.main()
