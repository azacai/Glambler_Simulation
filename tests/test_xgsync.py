"""xG 同步编排测试（离线链路 / 幂等 / 预算 / 熔断 / 404 / 回填闭包 / 自动同步零请求）。

fixtures 为真实报文裁剪，全部离线，不触网。
"""
import functools
import tempfile
import unittest
import unittest.mock
from datetime import datetime, timedelta
from pathlib import Path

from jc import config
from jc.datasource import specio, xgsync
from jc.datasource.dongqiudi_xg import DongqiudiXgClient
from jc.datasource.specio import SpecError
from jc.models import Match
from jc.storage.db import DB

FIX = config.TESTS_DIR / "fixtures"
NOW = datetime(2026, 11, 25, 16, 20, 0)


def seed_match(db, match_id, match_num, match_time, league="英超", home="曼城", away="富勒姆",
               status="Selling") -> Match:
    """直插一行在售场次（xgsync 链路测试用的小工具）。"""
    m = Match(match_id=match_id, match_num=match_num, league=league, league_id=None, home=home,
              away=away, home_rank=None, away_rank=None, match_time=match_time,
              single_sellable=None, status=status)
    db.upsert_match(m)
    return m


class RecordingClient(DongqiudiXgClient):
    """真实解析逻辑 + 调用记录（离线 fixtures 对所有 ID 通用）。"""

    def __init__(self):
        super().__init__(day_fixture=FIX / "dqd_riqi_sample.html",
                         situation_fixture=FIX / "dqd_situation_played.json",
                         schedule_fixture=FIX / "dqd_schedule_sample.json")
        self.calls = []

    def fetch_jc_day(self, date):
        self.calls.append(("day", date))
        return super().fetch_jc_day(date)

    def fetch_situation(self, dqd_match_id):
        self.calls.append(("situation", str(dqd_match_id)))
        return super().fetch_situation(dqd_match_id)

    def fetch_team_schedule(self, team_id, season=None):
        self.calls.append(("schedule", int(team_id), season))
        return super().fetch_team_schedule(team_id, season)


class TestSync(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = DB(Path(self.tmp.name) / "t.db")
        self.client = RecordingClient()
        # 与 dqd_riqi_sample.html 的"周六005"及 dqd_situation_played.json 是同一场
        self.m = seed_match(self.db, "m1", "周六005", datetime(2026, 11, 21, 20, 30))

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_offline_chain(self):
        r = xgsync.xgsync_once(self.db, self.client, now=NOW, matches=[self.m])
        self.assertEqual(r["failed"], [])
        self.assertEqual(r["map"], {"candidates": 1, "mapped": 1, "no_page_days": [], "not_found": []})
        self.assertEqual(self.db.get_ref_dqd_id("m1"), "54483581")
        self.assertEqual(r["situation"], {"requested": 1, "inserted": 1, "updated": 0})
        x = self.db.get_xg_match("54483581")
        self.assertEqual((x.home_xg, x.away_xg), (1.87, 0.74))
        self.assertEqual(r["schedule_teams"], 2)        # 只取窗口场次涉及的两队（529、520），不做对手闭包
        self.assertEqual(r["requests"], 4)              # 日期页 1 + 赛况 1 + 赛程 2
        self.assertEqual(r["kickoff_mismatch"], [])
        self.assertEqual([c[1] for c in self.client.calls if c[0] == "day"], ["2026-11-21"])

    def test_idempotent_rerun(self):
        xgsync.xgsync_once(self.db, self.client, now=NOW, matches=[self.m])
        self.client.calls.clear()
        r = xgsync.xgsync_once(self.db, self.client, now=NOW, matches=[self.m])
        self.assertEqual(r["map"]["candidates"], 0)     # 已映射 → 不再请求日期页
        self.assertEqual(r["situation"]["requested"], 0)  # 已有 xG → 终态不再请求
        self.assertEqual(r["requests"], 2)               # 只剩两队本赛季赛程（刷新新完赛的比赛）
        self.assertEqual(r["failed"], [])

    def test_request_budget_stops_cleanly(self):
        r = xgsync.xgsync_once(self.db, self.client, now=NOW, matches=[self.m], max_requests=2)
        self.assertTrue(r["budget_exhausted"])
        self.assertEqual(r["requests"], 2)
        self.assertEqual(r["failed"], [])                # 预算用尽不是失败
        self.assertIsNotNone(self.db.get_xg_match("54483581"))   # 已完成的部分已落库

    def test_time_budget(self):
        # 可控时钟：t0=0；第 1 次请求前 0.5s（未超时）；第 2 次请求前 3.0s（超过 1s 预算）
        values = iter([0.0, 0.5, 3.0, 3.0, 3.0, 3.0, 3.0, 3.0])
        with unittest.mock.patch.object(
                xgsync, "Budget", functools.partial(xgsync.Budget, clock=lambda: next(values))):
            r = xgsync.xgsync_once(self.db, self.client, now=NOW, matches=[self.m], time_budget_sec=1.0)
        self.assertTrue(r["budget_exhausted"])
        self.assertEqual(r["requests"], 1)
        self.assertEqual(r["elapsed_sec"], 3.0)

    def test_consecutive_failures_abort(self):
        for i in range(7):                              # 7 个不同竞彩日 → 7 次日期页请求全部失败
            t = datetime(2026, 11, 1 + i, 20, 0)
            seed_match(self.db, f"bad{i}", f"周日00{i}", t)
        with unittest.mock.patch.object(RecordingClient, "fetch_jc_day",
                                        side_effect=SpecError("HTTP 500: down")):
            r = xgsync.xgsync_once(self.db, self.client, now=NOW,
                                   matches=self.db.get_matches())
        self.assertIn("连续失败", r["aborted"])
        self.assertEqual(len(r["failed"]), config.XG_MAX_CONSECUTIVE_FAILURES)
        self.assertEqual(r["requests"], config.XG_MAX_CONSECUTIVE_FAILURES)   # 熔断后不再空打

    def test_missing_day_page_is_not_a_failure(self):
        with unittest.mock.patch.object(RecordingClient, "fetch_jc_day",
                                        side_effect=SpecError("HTTP 404: no page")):
            r = xgsync.xgsync_once(self.db, self.client, now=NOW, matches=[self.m])
        self.assertEqual(r["map"]["no_page_days"], ["2026-11-21"])
        self.assertEqual(r["failed"], [])
        self.assertIsNone(self.db.get_ref_dqd_id("m1"))

    def test_kickoff_mismatch_reported(self):
        shifted = seed_match(self.db, "m2", "周六005", datetime(2026, 11, 19, 20, 30))
        r = xgsync.xgsync_once(self.db, self.client, now=NOW, matches=[shifted])
        self.assertEqual(r["kickoff_mismatch"], ["周六005"])

    def test_non_big_five_ignored(self):
        m = seed_match(self.db, "x1", "周六001", datetime(2026, 11, 21, 13, 0), league="日职联")
        r = xgsync.xgsync_once(self.db, self.client, now=NOW, matches=[m])
        self.assertEqual((r["matches"], r["requests"]), (0, 0))
        self.assertIsNone(self.db.get_ref_dqd_id("x1"))

    def test_needs_refresh_rules(self):
        from jc.models import XgMatch
        base = dict(league="英超", competition_id=4, season="2026/2027", gameweek=1,
                    home_team_id=1, away_team_id=2, home_name="a", away_name="b")

        def row(**over):
            return XgMatch(**{**base, "dqd_match_id": "1", "kickoff": NOW - timedelta(days=1),
                              "status": "Played", **over})
        self.assertTrue(xgsync.needs_refresh(None, NOW))
        self.assertTrue(xgsync.needs_refresh(row(status="Fixture"), NOW))
        self.assertTrue(xgsync.needs_refresh(row(home_xg=None, away_xg=None), NOW))            # 刚完赛：再试
        self.assertFalse(xgsync.needs_refresh(row(home_xg=1.1, away_xg=0.5), NOW))             # 终态
        stale = row(home_xg=None, away_xg=None, kickoff=NOW - timedelta(days=10))
        self.assertFalse(xgsync.needs_refresh(stale, NOW))                                    # 久远无 xG：不再重试

    def test_previous_seasons(self):
        self.assertEqual(xgsync.previous_seasons(1, "2026/2027"), ["2025-2026"])
        self.assertEqual(xgsync.previous_seasons(2, "2026/2027"), ["2025-2026", "2024-2025"])
        self.assertEqual(xgsync.previous_seasons(1, "坏数据"), [])

    def test_backfill_closes_over_opponents(self):
        xgsync.xgsync_once(self.db, self.client, now=NOW, matches=[self.m])
        self.client.calls.clear()
        r = xgsync.xgsync_once(self.db, self.client, now=NOW, matches=[self.m], backfill=1)
        self.assertEqual(r["failed"] + [r["aborted"]], [""])
        # 赛程 fixture 涉及 529/520/534/513 四队：本赛季闭包 + 上赛季闭包各请求一遍
        sched = [c for c in self.client.calls if c[0] == "schedule"]
        self.assertEqual(len(sched), 2 + 4 + 4)
        self.assertEqual({c[2] for c in sched[:6]}, {None})
        self.assertEqual({c[2] for c in sched[6:]}, {"2025-2026"})
        self.assertEqual(r["backfill_teams"], 4)
        self.assertEqual(r["requests"], 10)

    def test_backfill_without_any_data_is_reported(self):
        r = xgsync.xgsync_once(self.db, self.client, now=NOW, matches=[], backfill=1)
        self.assertIn("回填需要先同步到本赛季数据", r["aborted"])


class TestAutoSync(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = DB(Path(self.tmp.name) / "t.db")
        self.client = RecordingClient()

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_zero_requests_when_nothing_to_do(self):
        # 库里只有一场早已开赛、仍在售的非窗口场次
        seed_match(self.db, "old", "周六001", NOW - timedelta(days=3))
        seed_match(self.db, "far", "周六002", NOW + timedelta(days=9))
        self.assertIsNone(xgsync.auto_sync_if_due(self.db, NOW, client=self.client))
        self.assertEqual(self.client.calls, [])                      # 零请求：既有离线测试不会触网

    def test_runs_once_then_waits_for_interval(self):
        seed_match(self.db, "m1", "周六005", datetime(2026, 11, 26, 20, 30))     # 窗口内的在售场次
        r = xgsync.auto_sync_if_due(self.db, NOW, client=self.client)
        self.assertEqual(r["map"]["mapped"], 1)
        self.assertEqual(r["requests"], 4)                           # 日期页 1 + 赛况 1 + 赛程 2
        self.assertEqual(self.db.get_state_dt(xgsync.KEY_LAST_XG_SYNC), NOW)
        calls = len(self.client.calls)
        self.assertIsNone(xgsync.auto_sync_if_due(self.db, NOW + timedelta(hours=3), client=self.client))
        self.assertEqual(len(self.client.calls), calls)              # 6 小时内不再同步
        again = xgsync.auto_sync_if_due(self.db, NOW + timedelta(hours=7), client=self.client)
        self.assertEqual(again["requests"], 2)                       # 再跑：只剩两队赛程

    def test_uses_budget_limits_from_config(self):
        seed_match(self.db, "m1", "周六005", datetime(2026, 11, 26, 20, 30))     # 窗口内的在售场次
        with unittest.mock.patch.object(config, "XG_SYNC_MAX_REQUESTS", 1):
            r = xgsync.auto_sync_if_due(self.db, NOW, client=self.client)
        self.assertTrue(r["budget_exhausted"])
        self.assertEqual(r["requests"], 1)


if __name__ == "__main__":
    unittest.main()
