"""懂球帝 xG 数据源测试：ID 归一化、竞彩日边界、UTC→北京、specio 扩展、适配器解析。

全部离线（fixtures 为真实报文裁剪），不触网。
"""
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from jc import config
from jc.datasource import specio
from jc.datasource.dongqiudi_xg import DongqiudiXgClient, jc_day, long_id, short_id, to_beijing
from jc.datasource.specio import SpecError

FIX = config.TESTS_DIR / "fixtures"


class TestHelpers(unittest.TestCase):
    def test_long_short_roundtrip(self):
        for short, long_ in ((529, "50000529"), ("529", "50000529"), (8568, "50008568"),
                            (4483581, "54483581"), ("4483581", "54483581"), (1068, "50001068")):
            self.assertEqual(long_id(short), long_)
            self.assertEqual(short_id(long_), int(short))
            self.assertEqual(long_id(long_), long_)          # 已是长 ID 原样返回
        self.assertIsNone(short_id("abc"))
        self.assertEqual(long_id(None), "")

    def test_jc_day_boundary(self):
        d = lambda *a: datetime(2026, 11, *a)  # noqa: E731
        self.assertEqual(jc_day(d(1, 4, 0)), "2026-10-31")      # 周日 04:00 属于周六的竞彩日
        self.assertEqual(jc_day(d(1, 11, 59)), "2026-10-31")
        self.assertEqual(jc_day(d(1, 12, 0)), "2026-11-01")     # 12:00 起属于当天
        self.assertEqual(jc_day(d(21, 20, 30)), "2026-11-21")
        self.assertEqual(jc_day(d(22, 11, 0)), "2026-11-21")

    def test_to_beijing(self):
        self.assertEqual(to_beijing("2026-11-21 12:30:00"), datetime(2026, 11, 21, 20, 30))
        self.assertIsNone(to_beijing(""))
        self.assertIsNone(to_beijing("not a date"))
        self.assertIsNone(to_beijing(None))


class TestSpecio(unittest.TestCase):
    def test_success_check_kinds(self):
        payload = {"match": {"id": "1"}, "data": [1], "success": True}
        specio.check_success(payload, {"success_checks": [
            {"path": "match.id", "exists": True}, {"path": "data", "not_empty": True},
            {"path": "success", "equals": True}]})
        with self.assertRaises(SpecError):
            specio.check_success({"match": {}}, {"success_checks": [{"path": "match.id", "exists": True}]})
        with self.assertRaises(SpecError):
            specio.check_success({"data": []}, {"success_checks": [{"path": "data", "not_empty": True}]})
        with self.assertRaises(SpecError):
            specio.check_success({"success": False}, {"success_checks": [{"path": "success", "equals": True}]})

    def test_find_one(self):
        payload = {"info": {"statistics": {"list": [
            {"type": "射门", "team_A": {"value": 15}},
            {"type": "预期进球(xG)", "team_A": {"value": 1.87}, "team_B": {"value": 0.74}}]}}}
        hit = specio.find_one(payload, "info.statistics.list.*", {"type": "预期进球(xG)"})
        self.assertEqual(specio.resolve(hit, "team_B.value"), 0.74)
        self.assertIsNone(specio.find_one(payload, "info.statistics.list.*", {"type": "不存在"}))
        # 未开赛时 statistics 是空数组而不是对象
        self.assertIsNone(specio.find_one({"info": {"statistics": []}}, "info.statistics.list.*", {"type": "x"}))


class TestAdapter(unittest.TestCase):
    def test_situation_played(self):
        client = DongqiudiXgClient(situation_fixture=FIX / "dqd_situation_played.json")
        x = client.fetch_situation("54483581")
        self.assertEqual(x.dqd_match_id, "54483581")
        self.assertEqual((x.league, x.competition_id, x.season, x.gameweek), ("英超", 4, "2026/2027", 11))
        self.assertEqual(x.kickoff, datetime(2026, 11, 21, 20, 30))          # UTC 12:30 → 北京 20:30
        self.assertEqual((x.home_team_id, x.home_name, x.home_goals), (529, "曼城", 1))
        self.assertEqual((x.away_team_id, x.away_name, x.away_goals), (520, "富勒姆", 1))
        self.assertEqual((x.home_xg, x.away_xg), (1.87, 0.74))
        self.assertTrue(x.played and x.has_xg)
        # 短 ID 也能请求，归一为长 ID
        self.assertEqual(client.fetch_situation("4483581").dqd_match_id, "54483581")

    def test_situation_unplayed_has_no_xg(self):
        client = DongqiudiXgClient(situation_fixture=FIX / "dqd_situation_unplayed.json")
        x = client.fetch_situation(54577335)
        self.assertEqual(x.status, "Fixture")
        self.assertIsNone(x.home_xg)                 # 空值不是 0
        self.assertIsNone(x.away_goals)
        self.assertFalse(x.played or x.has_xg)
        self.assertEqual(x.league, "欧冠")           # 非五大联赛：回落到页面名称
        self.assertIsNone(client.league_of(x.competition_id))

    def test_situation_rejects_mismatched_match(self):
        client = DongqiudiXgClient(situation_fixture=FIX / "dqd_situation_played.json")
        with self.assertRaises(SpecError):
            client.fetch_situation("9999")           # 报文是 54483581，与请求不符 → 拒绝

    def test_situation_without_xg_row(self):
        payload = json.loads((FIX / "dqd_situation_played.json").read_text(encoding="utf-8"))
        payload["info"]["statistics"]["list"] = [s for s in payload["info"]["statistics"]["list"]
                                                 if s["type"] != "预期进球(xG)"]
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            tmp = Path(td) / "s.json"
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            x = DongqiudiXgClient(situation_fixture=tmp).fetch_situation("54483581")
        self.assertTrue(x.played)
        self.assertFalse(x.has_xg)                   # 已完赛但无 xG：合法状态

    def test_team_schedule(self):
        client = DongqiudiXgClient(schedule_fixture=FIX / "dqd_schedule_sample.json")
        rows = client.fetch_team_schedule(529)
        self.assertEqual(len(rows), 5)
        r = rows[0]
        self.assertEqual(r.dqd_match_id, "54483581")
        self.assertEqual((r.home_team_id, r.away_team_id), (529, 520))        # 长 ID → 短 ID
        self.assertEqual((r.home_goals, r.away_goals, r.status), (1, 1, "Played"))
        self.assertEqual(r.kickoff, datetime(2026, 11, 21, 20, 30))
        unplayed = next(x for x in rows if x.dqd_match_id == "54483621")
        self.assertEqual((unplayed.status, unplayed.home_goals, unplayed.away_goals, unplayed.gameweek),
                         ("Fixture", None, None, 12))
        self.assertEqual((unplayed.home_team_id, unplayed.away_team_id), (513, 529))
        cups = [x for x in rows if client.league_of(x.competition_id) is None]
        self.assertEqual(sorted(x.competition_id for x in cups), [6, 643])   # 欧冠、友谊赛

    def test_team_schedule_request_shape(self):
        client = DongqiudiXgClient()
        payload = json.loads((FIX / "dqd_schedule_sample.json").read_text(encoding="utf-8"))
        seen = []

        def fake(url, params=None, extra_headers=None, min_interval=None, timeout=None):
            seen.append((url, dict(params or {})))
            return payload

        import unittest.mock
        with unittest.mock.patch.object(specio, "http_get_json", fake):
            client.fetch_team_schedule(529, "2025/2026")      # 斜杠写法 → 连字符
            client.fetch_team_schedule(529)                    # 当前赛季：不带 season
        self.assertEqual(seen[0][0].rsplit("/", 1)[-1], "50000529")
        self.assertEqual(seen[0][1]["season"], "2025-2026")
        self.assertEqual(seen[0][1]["version"], "0")
        self.assertNotIn("season", seen[1][1])

    def test_team_schedule_empty_data_rejected(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            tmp = Path(td) / "empty.json"
            tmp.write_text(json.dumps({"season_list": [], "data": []}), encoding="utf-8")
            with self.assertRaises(SpecError):              # 赛季参数写错时接口静默返回空 → 必须拦住
                DongqiudiXgClient(schedule_fixture=tmp).fetch_team_schedule(529, "2025/2026")

    def test_jc_day_page(self):
        client = DongqiudiXgClient(day_fixture=FIX / "dqd_riqi_sample.html")
        entries = {e.tag: e for e in client.fetch_jc_day("2026-11-21")}
        self.assertEqual(len(entries), 8)
        e = entries["周六005"]
        self.assertEqual((e.dqd_id, e.league, e.home, e.away, e.middle), ("54483581", "英超", "曼城", "富勒姆", "1-1"))
        self.assertEqual(entries["周六001"].league, "日职联")
        self.assertEqual(entries["周六315"].middle, "97-96")                  # 篮球行同样可解析


if __name__ == "__main__":
    unittest.main()
