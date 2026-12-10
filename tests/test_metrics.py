"""概率评分指标测试：已知值、上下限。"""
import math
import unittest

from jc.analysis import metrics


class TestMetrics(unittest.TestCase):
    def test_known_values(self):
        p = (0.5, 0.3, 0.2)
        self.assertAlmostEqual(metrics.log_loss(p, 0), -math.log(0.5))
        self.assertAlmostEqual(metrics.brier_score(p, 0), 0.25 + 0.09 + 0.04)
        self.assertAlmostEqual(metrics.rps(p, 0), (0.25 + 0.04) / 2)
        self.assertAlmostEqual(metrics.rps(p, 2), ((0.5 - 0) ** 2 + (0.8 - 0) ** 2) / 2)

    def test_perfect_and_floor(self):
        self.assertEqual(metrics.log_loss((1.0, 0.0, 0.0), 0), 0.0)
        self.assertEqual(metrics.brier_score((1.0, 0.0, 0.0), 0), 0.0)
        self.assertEqual(metrics.rps((1.0, 0.0, 0.0), 0), 0.0)
        self.assertAlmostEqual(metrics.log_loss((0.0, 1.0, 0.0), 0), -math.log(1e-12))   # 下限保护
        self.assertAlmostEqual(metrics.rps((0.0, 1.0, 0.0), 0), 0.5)      # 预测平、实际主胜
        self.assertAlmostEqual(metrics.rps((0.0, 0.0, 1.0), 0), 1.0)      # 最差：预测客胜、实际主胜


if __name__ == "__main__":
    unittest.main()
