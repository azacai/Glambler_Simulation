import contextlib
import io
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from jc import config
from jc.cli import main
from jc.datasource.snapshot import snapshot_once
from jc.datasource.sporttery import SportteryClient
from jc.storage.db import DB

FIXTURE = config.TESTS_DIR / "fixtures" / "on_sale_sample.json"


class TestSnapshotPipeline(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = DB(Path(self.tmp.name) / "t.db")

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def _snap(self) -> dict:
        client = SportteryClient(fixture=FIXTURE, save_raw=False)
        return snapshot_once(client, self.db)

    def test_first_snapshot(self):
        report = self._snap()
        self.assertEqual(report["fetched_matches"], 4)
        self.assertEqual(report["new_matches"], 4)
        self.assertEqual(report["odds_snapshots_added"], 3)   # 葡超无赔率

    def test_repeat_snapshot_dedupes(self):
        self._snap()
        report = self._snap()
        self.assertEqual(report["new_matches"], 0)
        self.assertEqual(report["updated_matches"], 4)
        self.assertEqual(report["odds_snapshots_added"], 0)   # 官方时间戳未变 → 不重复入库
        self.assertEqual(self.db.snapshot_count("2042401"), 1)


class TestCli(unittest.TestCase):
    def setUp(self):
        # Windows 下 SQLite 文件句柄释放有延迟，清理失败不影响测试结论
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._patch = unittest.mock.patch.object(config, "DB_PATH",
                                                 Path(self.tmp.name) / "t.db")
        self._patch.start()
        db = DB(config.DB_PATH)
        client = SportteryClient(fixture=FIXTURE, save_raw=False)
        snapshot_once(client, db)
        db.close()

    def tearDown(self):
        self._patch.stop()
        self.tmp.cleanup()

    def _run(self, *argv) -> str:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = main(list(argv))
        self.assertEqual(code, 0)
        return buf.getvalue()

    def test_list_shows_matches(self):
        out = self._run("list", "--date", "all", "--all-leagues", "--all-status")
        self.assertIn("切尔西", out)
        self.assertIn("英超", out)
        self.assertIn("1.71", out)
        self.assertIn("单关", out)

    def test_list_default_filters_big_five(self):
        out = self._run("list", "--date", "all", "--all-status")
        self.assertIn("尼斯", out)        # 法甲
        self.assertNotIn("阿贾克斯", out)  # 荷甲被过滤

    def test_analyze_single_snapshot_notes_insufficient_history(self):
        out = self._run("analyze", "--date", "all", "--all-status")
        self.assertIn("切尔西", out)
        self.assertIn("快照不足", out)
        self.assertIn("去水概率", out)

    def test_analyze_appends_xg_model_lines(self):
        # v0.4：analyze 每场追加 xG 模型行；库内未映射时给出可读原因，既有输出不变
        out = self._run("analyze", "--date", "all", "--all-status")
        self.assertIn("xG模型：", out)
        self.assertIn("未映射懂球帝", out)
        self.assertIn("去水概率", out)

    def test_autopoll_offline(self):
        results = config.TESTS_DIR / "fixtures" / "results_sample.json"
        out = self._run("autopoll", "--fixture", str(FIXTURE),
                        "--results-fixture", str(results))
        self.assertIn("全量快照", out)          # 尚无调度状态 → 首轮必为全量
        self.assertIn("下次全量", out)
        self.assertIn("新结算赛果 4 场", out)   # 自动结算挂钩生效

    def test_settle_command(self):
        results = config.TESTS_DIR / "fixtures" / "results_sample.json"
        out = self._run("settle", "--fixture", str(results))
        self.assertIn("新结算 4 场", out)
        self.assertIn("主胜 1", out)

    def test_refsync_command(self):
        out = self._run("refsync", "--date", "all", "--all-status",
                        "--index-fixture",
                        str(config.TESTS_DIR / "fixtures" / "dqd_index_sample.html"),
                        "--odds-fixture",
                        str(config.TESTS_DIR / "fixtures" / "dqd_odds_sample.json"))
        self.assertIn("映射成功 2", out)
        self.assertIn("欧赔入库新增 18 行", out)

    def test_xgsync_command(self):
        # 预置一场窗口内未映射的五大联赛在售场次，离线跑通 映射→赛况→赛程 全链路
        from datetime import datetime

        from jc.models import Match
        db = DB(config.DB_PATH)
        db.upsert_match(Match(match_id="m1", match_num="周六005", league="英超", league_id=25,
                              home="曼城", away="富勒姆", home_rank=None, away_rank=None,
                              match_time=datetime(2026, 11, 21, 20, 30), single_sellable=True,
                              status="Selling"))
        db.close()
        f = config.TESTS_DIR / "fixtures"
        out = self._run("xgsync", "--date", "all",
                        "--day-fixture", str(f / "dqd_riqi_sample.html"),
                        "--situation-fixture", str(f / "dqd_situation_played.json"),
                        "--schedule-fixture", str(f / "dqd_schedule_sample.json"))
        self.assertIn("新映射 1", out)
        self.assertIn("新增 1", out)
        db = DB(config.DB_PATH)
        try:
            self.assertEqual(db.ref_odds_count(), 0)          # xgsync 不动欧赔表
            x = db.get_xg_match("54483581")
            self.assertIsNotNone(x)
            self.assertEqual((x.home_xg, x.away_xg), (1.87, 0.74))
            self.assertEqual(self._count_rows(db, "ref_matches"), 1)
            self.assertEqual(self._count_rows(db, "xg_matches"), 1)
        finally:
            db.close()

    @staticmethod
    def _count_rows(db, table) -> int:
        return int(db.conn.execute(f"SELECT COUNT(*) AS c FROM {table}").fetchone()["c"])

    def test_selftest_only_targets_subset(self):
        # 分级测试：--only 只跑匹配文件，全量不在每次改动时执行（用户 2026-11-11 指定）
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            code = main(["selftest", "--only", "implied"])
        self.assertEqual(code, 0)
        out = buf.getvalue()
        self.assertIn("定向 1 个文件：test_implied", out)
        self.assertIn("test_sum_inverse", out)
        self.assertNotIn("test_upsert", out)      # 其他文件的用例未执行

    def test_export_command(self):
        out_dir = Path(self.tmp.name) / "exports"
        out = self._run("export", "--table", "odds_full", "--out", str(out_dir))
        self.assertIn("导出完成", out)
        self.assertTrue((out_dir / "odds_full.csv").exists())

    def test_unknown_command_exits(self):
        with self.assertRaises(SystemExit):
            main(["no-such-command"])


if __name__ == "__main__":
    unittest.main()
