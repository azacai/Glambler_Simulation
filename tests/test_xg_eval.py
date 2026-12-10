"""基线评估的确定性合成测试：市场≡模型→差异为0；完美市场胜出；快照回退；跳过统计。"""
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from jc.analysis.xg_predict import XgModelSet
from jc.models import Prob3
from jc.storage.db import DB
from jc.tracker import xg_eval
from tests import xg_synthetic as S


class TestEvalSynthetic(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = DB(Path(self.tmp.name) / "s.db")
        self.rows = S.build(self.db)
        for x in self.rows:
            ms = XgModelSet.load(self.db, as_of=x.kickoff)          # 与 xg_eval 的 as-of 口径一致
            S.add_fixture_rows(self.db, x, closing=ms.predict(x)[2], early=None)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_market_equal_model_implies_zero_difference(self):
        r = xg_eval.evaluate(self.db)
        self.assertEqual(r["n"], len(self.rows))
        self.assertEqual(r["skipped"], {})
        for a, b in zip(r["market"], r["model"]):                  # 市场 ≡ 模型
            self.assertAlmostEqual(a, b, delta=1e-9)
        for w, v in r["fused"].items():                             # 融合等于市场
            for a, b in zip(v["score"], r["market"]):
                self.assertAlmostEqual(a, b, delta=1e-9)
            m, se = v["paired"]
            self.assertAlmostEqual(m, 0.0, delta=1e-9)
        self.assertAlmostEqual(r["delta"]["mean"], 0.0, delta=1e-9)
        self.assertEqual(r["agree"], r["n"])
        self.assertEqual([b[0] for b in r["buckets"]], ["小 <8pp"])
        text = xg_eval.format_report(r)
        self.assertIn(f"xG 模型 vs 市场基线：{r['n']} 场", text)
        self.assertIn("不显著", text)

    def test_perfect_market_beats_model(self):
        perfect = {"W": Prob3(0.99, 0.005, 0.005), "D": Prob3(0.005, 0.99, 0.005), "L": Prob3(0.005, 0.005, 0.99)}
        for x in self.rows:                                         # 把收盘赔率换成"完美市场"
            letter = "W" if x.home_goals > x.away_goals else "D" if x.home_goals == x.away_goals else "L"
            self.db.conn.execute(
                "UPDATE match_results SET closing_win=?, closing_draw=?, closing_lose=? WHERE match_id=?",
                (*S.odds_of(perfect[letter]), f"m{x.dqd_match_id}"))
        self.db.conn.commit()
        r = xg_eval.evaluate(self.db)
        self.assertLess(r["market"][0], 0.05)
        self.assertGreater(r["model"][0], 0.5)
        big = next(b for b in r["buckets"] if b[0].startswith("大"))
        self.assertLess(big[2], big[3])                             # 大分歧桶里市场更准

    def test_falls_back_to_latest_snapshot_and_reports_early(self):
        for x in self.rows:                                         # 去掉收盘赔率，只留一条赛前快照
            ms = XgModelSet.load(self.db, as_of=x.kickoff)
            self.db.conn.execute(
                "INSERT INTO odds_snapshots(match_id, ts, odds_win, odds_draw, odds_lose) VALUES(?,?,?,?,?)",
                (f"m{x.dqd_match_id}", (x.kickoff - timedelta(days=1)).isoformat(timespec="seconds"),
                 *S.odds_of(ms.predict(x)[2])))
            self.db.conn.execute("UPDATE match_results SET closing_win=NULL, closing_draw=NULL, closing_lose=NULL"
                                 " WHERE match_id=?", (f"m{x.dqd_match_id}",))
        self.db.conn.commit()
        r = xg_eval.evaluate(self.db)
        self.assertEqual(r["n"], len(self.rows))
        self.assertEqual(r["early_n"], len(self.rows))              # 早期赔率段生效
        self.assertIsNotNone(r["early"])

    def test_skips_unmapped_and_unsettled(self):
        x = self.rows[0]
        self.db.conn.execute("DELETE FROM ref_matches WHERE jc_match_id=?", (f"m{x.dqd_match_id}",))
        y = self.rows[1]
        self.db.conn.execute("DELETE FROM match_results WHERE match_id=?", (f"m{y.dqd_match_id}",))
        self.db.conn.commit()
        r = xg_eval.evaluate(self.db)
        self.assertEqual(r["n"], len(self.rows) - 2)
        self.assertEqual(r["skipped"], {"未同步xG": 1, "无赛果": 1})


if __name__ == "__main__":
    unittest.main()
