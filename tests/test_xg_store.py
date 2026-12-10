"""xg_matches 存储测试：插入/更新/幂等/过滤条件/球队集合/赛季。"""
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from jc.models import XgMatch
from jc.storage.db import DB


class TestStore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = DB(Path(self.tmp.name) / "t.db")
        self.x = XgMatch(dqd_match_id="54483581", league="英超", competition_id=4, season="2026/2027",
                         gameweek=11, kickoff=datetime(2026, 11, 21, 20, 30), home_team_id=529,
                         away_team_id=520, home_name="曼城", away_name="富勒姆", status="Played",
                         home_goals=1, away_goals=1, home_xg=1.87, away_xg=0.74)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_upsert_insert_update_same(self):
        self.assertEqual(self.db.upsert_xg_match(self.x), "inserted")
        self.assertEqual(self.db.upsert_xg_match(self.x), "same")             # 幂等命中
        later = XgMatch(**{**self.x.__dict__, "home_xg": 1.9, "status": "Played"})
        self.assertEqual(self.db.upsert_xg_match(later), "updated")
        got = self.db.get_xg_match("54483581")
        self.assertEqual((got.home_xg, got.kickoff), (1.9, datetime(2026, 11, 21, 20, 30)))
        self.assertEqual(self.db.xg_count(), 1)

    def test_filters(self):
        self.db.upsert_xg_match(self.x)
        old = XgMatch(**{**self.x.__dict__, "dqd_match_id": "1", "kickoff": datetime(2025, 6, 1),
                         "home_xg": None, "away_xg": None, "competition_id": 3, "league": "西甲",
                         "season": "2025/2026"})
        self.db.upsert_xg_match(old)
        self.assertEqual(self.db.xg_count(), 2)
        self.assertEqual(self.db.xg_count(with_xg=True), 1)
        self.assertEqual([m.dqd_match_id for m in self.db.get_xg_matches()], ["1", "54483581"])   # 按时间升序
        self.assertEqual(len(self.db.get_xg_matches(before=datetime(2026, 1, 1))), 1)
        self.assertEqual(len(self.db.get_xg_matches(with_xg_only=True)), 1)
        self.assertEqual(len(self.db.get_xg_matches(competitions=[3])), 1)
        self.assertEqual(self.db.xg_team_ids(), {529, 520})
        self.assertEqual(self.db.xg_team_names(), {529: "曼城", 520: "富勒姆"})
        self.assertEqual(self.db.latest_xg_season(), "2026/2027")


if __name__ == "__main__":
    unittest.main()
