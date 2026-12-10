import json
import tempfile
import unittest
import unittest.mock
from datetime import datetime, timedelta
from pathlib import Path

from jc import config
from jc.datasource import specio
from jc.datasource.snapshot import snapshot_once
from jc.datasource.sporttery import SportteryClient
from jc.models import Match
from jc.storage.db import DB
from jc.tracker.settle import format_report, settle_pending, settle_range

ON_SALE = config.TESTS_DIR / "fixtures" / "on_sale_sample.json"
RESULTS = config.TESTS_DIR / "fixtures" / "results_sample.json"
UNSOLD = config.TESTS_DIR / "fixtures" / "results_unsold_sample.json"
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


# ---- BF-1：未开售场次（winFlag 为空）由比分推导结算（v0.3.3，docs/03 §9）----

def _stuck_match(match_id: str = "2042411") -> Match:
    """巴萨 vs 阿拉维斯（2026-11-01 04:00）：体彩挂出但未开售，无赔率、无赛果。"""
    return Match(match_id=match_id, match_num="周六027", league="西甲", league_id=62,
                 home="巴萨", away="阿拉维斯", home_rank=None, away_rank=None,
                 match_time=datetime(2026, 11, 1, 4, 0), single_sellable=None,
                 status="Selling")


class _CountingClient(SportteryClient):
    def __init__(self, **kw):
        super().__init__(**kw)
        self.calls = 0

    def fetch_results(self, date_from, date_to, max_pages=30):
        self.calls += 1
        return super().fetch_results(date_from, date_to, max_pages)


class TestBf1Parse(unittest.TestCase):
    def test_unsold_row_settled_from_score(self):
        rs = SportteryClient(save_raw=False, results_fixture=UNSOLD) \
            .fetch_results("2026-11-01", "2026-11-01")
        self.assertEqual(len(rs), 1)
        r = rs[0]
        self.assertEqual((r.match_id, r.score, r.outcome, r.half_score),
                         ("2042411", "6:1", "W", "4:0"))
        self.assertTrue(r.derived)                         # 标记为"由比分推导"
        self.assertEqual((r.closing_win, r.closing_draw, r.closing_lose),
                         (None, None, None))

    def test_sold_rows_unchanged(self):
        rs = SportteryClient(save_raw=False, results_fixture=RESULTS) \
            .fetch_results("2026-10-31", "2026-11-01")
        by_id = {r.match_id: r for r in rs}
        self.assertEqual(len(rs), 5)                       # 与既有用例期望一致
        self.assertEqual([by_id[i].outcome for i in
                          ("2042401", "2042402", "2042403", "2042404", "9990001")],
                         ["W", "L", "D", "L", "W"])
        self.assertFalse(any(r.derived for r in rs))      # 有 winFlag 的行不走推导
        self.assertEqual(by_id["2042401"].closing_win, 1.71)

    def test_unusable_score_is_still_skipped(self):
        def row(mid, score, flag):
            return {"matchId": mid, "matchNumStr": "周六001", "matchDate": "2026-11-01",
                    "sectionsNo1": "", "sectionsNo999": score, "winFlag": flag,
                    "h": "", "d": "", "a": ""}
        payload = {"errorCode": "0", "value": {"pages": 1, "matchResult": [
            row(1, "", ""),        # 没有比分（如延期未赛）→ 跳过
            row(2, "-", ""),       # 比分不可用 → 跳过
            row(3, "0:0", ""),     # 合法的 0:0 → 平局（推导）
            row(4, "2:1", "H"),    # 有 winFlag 时以 winFlag 为准，且不算推导
        ]}}
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            tmp = Path(td) / "r.json"
            tmp.write_text(json.dumps(payload), encoding="utf-8")
            rs = SportteryClient(save_raw=False, results_fixture=tmp) \
                .fetch_results("2026-11-01", "2026-11-01")
        self.assertEqual([(r.match_id, r.outcome, r.derived) for r in rs],
                         [("3", "D", True), ("4", "W", False)])

    def test_code_change_alone_is_not_enough(self):
        """回归：只改代码、不改 spec（win_flag 仍在必填里）时，这一行依然被丢弃。"""
        real_load = specio.load_spec

        def old_spec(name, spec_dir=None):
            spec = real_load(name, spec_dir)
            if name == "sporttery_results" and "win_flag" not in spec["required_fields"]:
                spec = {**spec, "required_fields": spec["required_fields"] + ["win_flag"]}
            return spec

        with unittest.mock.patch.object(specio, "load_spec", old_spec):
            rs = SportteryClient(save_raw=False, results_fixture=UNSOLD) \
                .fetch_results("2026-11-01", "2026-11-01")
        self.assertEqual(rs, [])

    def test_spec_no_longer_requires_win_flag(self):
        spec = specio.load_spec("sporttery_results")
        self.assertNotIn("win_flag", spec["required_fields"])
        self.assertEqual(spec["required_fields"], ["match_id", "match_date", "score"])


class TestBf1Settle(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = DB(Path(self.tmp.name) / "t.db")

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_stuck_match_converges_and_stops_retriggering(self):
        self.db.upsert_match(_stuck_match())
        client = _CountingClient(save_raw=False, results_fixture=UNSOLD)
        r = settle_pending(self.db, client, now=AFTER_ALL)
        self.assertEqual(r["settled"], 1)
        self.assertEqual(r["derived"], 1)                  # 报告里能看到"这场是推导的"
        self.assertEqual(r["wdl"], {"W": 1, "D": 0, "L": 0})
        self.assertEqual((r["status_fixed"], r["pending_checked"], client.calls), (1, 1, 1))
        got = self.db.get_result("2042411")
        self.assertEqual((got.score, got.outcome), ("6:1", "W"))
        self.assertEqual(self.db.get_match("2042411").status, "Finished")
        self.assertIn("其中 1 场由比分推导", format_report(r))
        # 修复要解决的正是这一点：之后再跑不再为它调官方接口
        self.assertEqual(settle_pending(self.db, client, now=AFTER_ALL),
                         {"settled": 0, "pending_checked": 0})
        self.assertEqual(client.calls, 1)

    def test_sold_matches_settle_as_before(self):
        sold = _stuck_match("2042401")
        sold.status, sold.match_time = "Selling", datetime(2026, 10, 31, 20, 30)
        self.db.upsert_match(sold)
        self.db.upsert_match(_stuck_match())
        r = settle_range(self.db, _CountingClient(save_raw=False, results_fixture=RESULTS),
                         "2026-10-31", "2026-11-01")
        self.assertEqual((r["settled"], r["derived"]), (1, 0))
        self.assertEqual(self.db.get_result("2042401").outcome, "W")
        self.assertIsNone(self.db.get_result("2042411"))   # 这份报文里没有它
        self.assertEqual(settle_pending(self.db, _CountingClient(save_raw=False,
                                                                 results_fixture=UNSOLD),
                                        now=AFTER_ALL)["derived"], 1)


if __name__ == "__main__":
    unittest.main()
