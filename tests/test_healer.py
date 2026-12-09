import tempfile
import unittest
import unittest.mock
from pathlib import Path

from jc import config
from jc.datasource import healer


def _patch_dirs(td: str):
    """把 data 目录与 specs 目录指到临时区（隔离真实密钥与候选目录）。"""
    data = Path(td) / "data"
    data.mkdir(parents=True, exist_ok=True)
    spec_dir = Path(td) / "specs"
    spec_dir.mkdir(parents=True, exist_ok=True)
    return (unittest.mock.patch.object(config, "DATA_DIR", data),
            unittest.mock.patch.object(config, "SPEC_DIR", spec_dir))


class TestSecretLoading(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.p1, self.p2 = _patch_dirs(self.tmp.name)
        self.p1.start(); self.p2.start()

    def tearDown(self):
        self.p1.stop(); self.p2.stop()
        self.tmp.cleanup()

    def test_missing_file_disables(self):
        self.assertIsNone(healer.load_llm_config())

    def test_invalid_json_disables(self):
        healer.secret_path().write_text("{bad json", encoding="utf-8")
        self.assertIsNone(healer.load_llm_config())

    def test_no_api_key_disables(self):
        healer.secret_path().write_text('{"base_url": "x"}', encoding="utf-8")
        self.assertIsNone(healer.load_llm_config())

    def test_valid_file(self):
        healer.secret_path().write_text(
            '{"api_key": "sk-test", "base_url": "https://api.deepseek.com/v1"}',
            encoding="utf-8")
        cfg = healer.load_llm_config()
        self.assertEqual(cfg.api_key, "sk-test")
        self.assertEqual(cfg.base_url, "https://api.deepseek.com/v1")


GOOD_CANDIDATE = {
    "name": "sporttery_on_sale",
    "request": {"url": "https://example.com/new", "method": "GET",
                "params": {}, "headers": {}},
    "days_path": "value.days.*",
    "matches_path": "items.*",
    "field_map": {"match_id": "id", "home": "homeName", "away": "awayName"},
}

GOOD_PAYLOAD = {"value": {"days": [{"items":
                                    [{"id": 1, "homeName": "A", "awayName": "B"}]}]}}


class TestHealPipeline(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.p1, self.p2 = _patch_dirs(self.tmp.name)
        self.p1.start(); self.p2.start()
        healer.secret_path().write_text(
            '{"api_key": "sk-test", "model": "deepseek-flash"}', encoding="utf-8")

    def tearDown(self):
        self.p1.stop(); self.p2.stop()
        self.tmp.cleanup()

    def test_heal_uses_locked_model_and_logs(self):
        seen = {}

        def fake_transport(cfg, body):
            seen["model"] = body["model"]
            return {"choices": [{"message": {"content":
                    __import__("json").dumps(GOOD_CANDIDATE)}}]}

        out = healer.heal("sporttery_on_sale", "HTTP 403", GOOD_PAYLOAD,
                          transport=fake_transport)
        self.assertIsNotNone(out)
        self.assertEqual(seen["model"], healer.MODEL_NAME)   # 锁定 deepseek-flash
        self.assertTrue(out.exists())
        log = healer.healer_log_path().read_text(encoding="utf-8")
        self.assertIn("调用自愈", log)                        # 调用必有日志
        self.assertIn("成功：候选已生成", log)

    def test_disabled_by_missing_secret_returns_none(self):
        healer.secret_path().unlink()
        self.assertIsNone(healer.heal("sporttery_on_sale", "HTTP 403"))
        # 未启用=未调用=无日志
        self.assertFalse(healer.healer_log_path().exists())

    def test_bad_candidate_rejected(self):
        def bad_transport(cfg, body):
            return {"choices": [{"message": {"content": "{\"request\": 1}"}}]}

        self.assertIsNone(healer.heal("sporttery_on_sale", "HTTP 403",
                                      GOOD_PAYLOAD, transport=bad_transport))
        log = healer.healer_log_path().read_text(encoding="utf-8")
        self.assertIn("候选未通过本地校验", log)

    def test_dry_check_catches_wrong_paths(self):
        problems = healer.dry_check_against_payload(GOOD_CANDIDATE, GOOD_PAYLOAD)
        self.assertEqual(problems, [])
        broken = dict(GOOD_CANDIDATE, days_path="value.nothere.*")
        problems = healer.dry_check_against_payload(broken, GOOD_PAYLOAD)
        self.assertTrue(any("列表路径" in p for p in problems))


class TestApplyCandidate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.p1, self.p2 = _patch_dirs(self.tmp.name)
        self.p1.start(); self.p2.start()
        # 先放一个"旧 spec"，应用后应产生备份
        old = {"name": "sporttery_on_sale", "request": {"url": "https://old"},
               "field_map": {"a": "b"}}
        (config.SPEC_DIR / "sporttery_on_sale.json").write_text(
            __import__("json").dumps(old), encoding="utf-8")

    def tearDown(self):
        self.p1.stop(); self.p2.stop()
        self.tmp.cleanup()

    def test_apply_backs_up_old(self):
        cand = Path(self.tmp.name) / "cand_sporttery_on_sale_1.json"
        cand.write_text(__import__("json").dumps(GOOD_CANDIDATE), encoding="utf-8")
        target = healer.apply_candidate(cand)
        self.assertEqual(target, config.SPEC_DIR / "sporttery_on_sale.json")
        backups = list((config.SPEC_DIR / "candidates").glob("backup_*.json"))
        self.assertEqual(len(backups), 1)
        applied = __import__("json").loads(target.read_text(encoding="utf-8"))
        self.assertEqual(applied["request"]["url"], "https://example.com/new")


if __name__ == "__main__":
    unittest.main()
