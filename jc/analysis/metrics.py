"""概率预测的评分指标（纯函数，无 IO）。下标约定 0=主胜 1=平 2=客胜。"""
from __future__ import annotations

import math

from ..models import Prob3


def _triple(probs) -> tuple[float, float, float]:
    """Prob3 或任意三元序列 → (主胜, 平, 客胜)。"""
    return (probs.win, probs.draw, probs.lose) if isinstance(probs, Prob3) else tuple(probs)


def log_loss(probs, outcome: int) -> float:
    """对数损失（自然对数），越小越好。预测概率下限 1e-12 防止 log(0)。"""
    return -math.log(max(min(_triple(probs)[outcome], 1.0), 1e-12))


def brier_score(probs, outcome: int) -> float:
    """多类 Brier 分数：三向平方误差之和，范围 0~2，越小越好。"""
    return sum((p - (1.0 if k == outcome else 0.0)) ** 2 for k, p in enumerate(_triple(probs)))


def rps(probs, outcome: int) -> float:
    """有序 Ranked Probability Score（主胜<平<客胜），归一到 0~1，越小越好。

    结果按 主胜、平、客胜 排序；预测与结果的累积分布都从"主胜"端开始累加。
    """
    p = _triple(probs)
    acc = cum_p = 0.0
    for k in range(len(p) - 1):
        cum_p += p[k]
        acc += (cum_p - (1.0 if k >= outcome else 0.0)) ** 2
    return acc / (len(p) - 1)
