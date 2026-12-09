import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from jc import config
from jc.datasource.snapshot import snapshot_once
from jc.datasource.sporttery import SportteryClient
from jc.storage.db import DB
from jc.tracker.settle import settle_pending, settle_range

ON_SALE = config.TESTS_DIR / "fixtures" / "on_sale_sample.json"
RESULTS = config.TESTS_DIR / "fixtures" / "results_sample.json"
# fixture 场次开赛在 10-31/11-01，此时间点之后它们都已开赛
AFTER_ALL = datetime(2026, 11, 2, 12, 0, 0)


class TestFetchResults(unittest.TestCase):
    def test_parse_results_fixture(self):
        client = SportteryClient(results_fixture=RESULTS, save_raw=False)
        rs = client.fetch_results("2026-10-31", "2026-11-01")
        self.assertEqual(len(rs), 5)
        by_id = {r.match_id: r for r in rs}
        self.assertEqual(by_id["2042401"].outcome, "W")     # 切尔西 2:1 主胜
        self.assertEqual(by_id["2042402"].outcome, "L")     # 阿贾克斯 2:3 客胜=主队视角负
        self.assertEqual(by_id["2042403"].outcome, "D")     # 尼斯 1:1
        self.assertEqual(by_id["2042403"].half_score, "0:0")
        self.assertAlmostEqual(by_id["2042401"].closing_win, 1.71)
        self.assertAlmostEqual(by_id["2042401"].closing_lose, 3.60)
        self.assertEqual(by_id["2042401"].league, "英超")


class TestSettle(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = DB(Path(self.tmp.name) / "t.db")
        snapshot_once(SportteryClient(fixture=ON_SALE, save_raw=False), self.db)
        self.client = SportteryClient(results_fixture=RESULTS, save_raw=False)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_settle_range(self):
        r = settle_range(self.db, self.client, "2026-10-31", "2026-11-01")
        self.assertEqual(r["settled"], 4)                 # 5 条赛果中 1 条不在库
        self.assertEqual(r["skipped_unknown"], 1)
        self.assertEqual(r["big5_settled"], 2)            # 英超切尔西 + 法甲尼斯
        self.assertEqual(r["wdl"], {"W": 1, "D": 1, "L": 2})
        self.assertEqual(r["status_fixed"], 4)
        # 状态修正 + 赛果内容
        self.assertEqual(self.db.get_match("2042401").status, "Finished")
        got = self.db.get_result("2042401")
        self.assertEqual((got.score, got.outcome), ("2:1", "W"))
        self.assertAlmostEqual(got.closing_draw, 3.62)
        # 无赔率的葡超场（2042404）也能正常结算（客胜=主队视角 L）
        self.assertEqual(self.db.get_result("2042404").outcome, "L")

    def test_settle_idempotent(self):
        settle_range(self.db, self.client, "2026-10-31", "2026-11-01")
        r = settle_range(self.db, self.client, "2026-10-31", "2026-11-01")
        self.assertEqual(r["settled"], 0)
        self.assertEqual(r["already"], 4)
        self.assertEqual(r["status_fixed"], 0)            # 已是 Finished

    def test_settle_pending_auto(self):
        r = settle_pending(self.db, self.client, now=AFTER_ALL)
        self.assertEqual(r["pending_checked"], 4)
        self.assertEqual(r["settled"], 4)
        # 再跑：无待结算 → 零结算（内部零接口调用）
        r2 = settle_pending(self.db, self.client, now=AFTER_ALL)
        self.assertEqual(r2, {"settled": 0, "pending_checked": 0})

    def test_future_matches_not_pending(self):
        pend = self.db.matches_without_result(AFTER_ALL - timedelta(days=3))
        self.assertEqual(len(pend), 0)                    # 10-29 时全部未开赛


if __name__ == "__main__":
    unittest.main()
