import tempfile
import unittest
from pathlib import Path

from jc import config
from jc.datasource.dongqiudi import (
    DongqiudiClient,
    refsync_once,
)
from jc.datasource.snapshot import filter_big_five, snapshot_once
from jc.datasource.sporttery import SportteryClient
from jc.storage.db import DB

ON_SALE = config.TESTS_DIR / "fixtures" / "on_sale_sample.json"
INDEX_HTML = config.TESTS_DIR / "fixtures" / "dqd_index_sample.html"
ODDS_JSON = config.TESTS_DIR / "fixtures" / "dqd_odds_sample.json"


class TestIndexParse(unittest.TestCase):
    def test_parse_entries_and_skip_finished(self):
        client = DongqiudiClient(index_fixture=INDEX_HTML)
        entries = client.fetch_jc_index()
        tags = [e.tag for e in entries]
        # 已完赛的挪超行（<b> 内是比分）天然被 vs 模式排除
        self.assertNotIn("周六018", tags)
        self.assertEqual(tags, ["周二001", "周六006", "周日002", "周二301"])
        e = next(x for x in entries if x.tag == "周六006")
        self.assertEqual((e.dqd_id, e.league, e.home, e.away),
                         ("54473924", "英超", "切尔西", "曼联"))


class TestOddsParse(unittest.TestCase):
    def test_parse_euro_rows(self):
        client = DongqiudiClient(odds_fixture=ODDS_JSON)
        rows = client.fetch_euro_odds("54473924")
        by = {(r.bookmaker, r.stage): r for r in rows}
        # 竞彩官方/威廉/平均值/最高 各两阶段 + 北单仅即时(初盘0.00无效)；min=null 跳过
        self.assertEqual(len(rows), 9)
        jc_now = by[("竞彩官方", "now")]
        self.assertAlmostEqual(jc_now.win, 2.60)
        self.assertAlmostEqual(jc_now.kelly_lose, 0.86)
        bd_begin_absent = ("北单SP", "begin") not in by
        self.assertTrue(bd_begin_absent)
        # 凯利 "-" → None
        avg_now = by[("平均值", "now")]
        self.assertIsNone(avg_now.kelly_win)
        self.assertAlmostEqual(avg_now.draw, 3.57)


class TestRefsync(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = DB(Path(self.tmp.name) / "t.db")
        snapshot_once(SportteryClient(fixture=ON_SALE, save_raw=False), self.db)
        self.client = DongqiudiClient(index_fixture=INDEX_HTML,
                                      odds_fixture=ODDS_JSON)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_refsync_maps_and_stores(self):
        matches = filter_big_five(self.db.get_matches())   # 切尔西 + 尼斯
        r = refsync_once(self.db, self.client, matches)
        self.assertEqual(r["mapped"], 2)
        self.assertEqual(r["odds_rows"], 18)              # 2 场 × 9 行
        self.assertEqual(self.db.get_ref_dqd_id("2042401"), "54473924")
        self.assertEqual(self.db.get_ref_dqd_id("2042403"), "54643876")
        self.assertGreater(self.db.ref_odds_count(), 0)

    def test_refsync_idempotent(self):
        matches = filter_big_five(self.db.get_matches())
        refsync_once(self.db, self.client, matches)
        r2 = refsync_once(self.db, self.client, matches)
        self.assertEqual(r2["odds_rows"], 0)               # 同 ts 幂等去重


if __name__ == "__main__":
    unittest.main()
