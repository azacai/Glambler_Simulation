"""赛果结算（P1，v0.3）。

- settle_range：按日期区间拉官方赛果 → 落库 match_results（含收盘赔率）
  → 同步把完赛场次 status 修正为 Finished。
- settle_pending：自动模式，结算所有"已开赛超过 lag 且无赛果"的场次
  （无待结算时零接口调用）；挂在 autopoll 全量轮后自动执行。
- 幂等：重复结算只刷新已有记录，不产生副作用。
"""

from __future__ import annotations

from datetime import datetime, timedelta

from .. import config
from ..datasource.sporttery import SportteryClient
from ..models import Match

SETTLE_LAG_HOURS = 3.0      # 开赛后 3 小时才尝试结算（等官方出结果）
FINISHED = "Finished"


def _apply_results(db, results, big_five: tuple[str, ...]) -> dict:
    settled = already = skipped_unknown = big5_cnt = status_fixed = derived_cnt = 0
    wdl = {"W": 0, "D": 0, "L": 0}
    for r in results:
        m: Match | None = db.get_match(r.match_id)
        if m is None:
            skipped_unknown += 1        # 不在库（从未采集过）→ 只跳过不落库
            continue
        existed = db.get_result(r.match_id) is not None
        db.save_match_result(r)
        if existed:
            already += 1
        else:
            settled += 1
            wdl[r.outcome] = wdl.get(r.outcome, 0) + 1
            if m.league in big_five:
                big5_cnt += 1
            if r.derived:
                derived_cnt += 1
        if m.status != FINISHED and db.set_match_status(r.match_id, FINISHED):
            status_fixed += 1
    return {"settled": settled, "already": already,
            "skipped_unknown": skipped_unknown, "big5_settled": big5_cnt,
            "status_fixed": status_fixed, "wdl": wdl, "derived": derived_cnt}


def settle_range(db, client: SportteryClient, date_from: str, date_to: str) -> dict:
    """显式区间结算/回补（YYYY-MM-DD）。"""
    results = client.fetch_results(date_from, date_to)
    report = _apply_results(db, results, config.BIG_FIVE)
    report.update({"date_from": date_from, "date_to": date_to, "fetched": len(results)})
    return report


def settle_pending(db, client: SportteryClient,
                   now: datetime | None = None) -> dict:
    """自动模式：结算全部到期未结算场次；无候选时零接口调用。"""
    now = now or datetime.now()
    pending = db.matches_without_result(now - timedelta(hours=SETTLE_LAG_HOURS))
    if not pending:
        return {"settled": 0, "pending_checked": 0}
    date_from = min(m.match_time for m in pending).date().isoformat()
    date_to = max(m.match_time for m in pending).date().isoformat()
    report = settle_range(db, client, date_from, date_to)
    report["pending_checked"] = len(pending)
    return report


def format_report(r: dict) -> str:
    lines = []
    if "date_from" in r:
        lines.append(f"区间 {r['date_from']} ~ {r['date_to']}：拉取赛果 {r['fetched']} 条")
    wdl = r.get("wdl") or {"W": 0, "D": 0, "L": 0}
    lines.append(
        f"新结算 {r['settled']} 场（主胜 {wdl['W']} / 平 {wdl['D']}"
        f" / 客胜 {wdl['L']}；五大联赛 {r.get('big5_settled', 0)} 场）")
    if r.get("already"):
        lines.append(f"已有记录刷新 {r['already']} 条")
    if r.get("derived"):
        lines.append(f"其中 {r['derived']} 场由比分推导（体彩未开售，官方无胜平负标志）")
    if r.get("skipped_unknown"):
        lines.append(f"跳过未采集场次 {r['skipped_unknown']} 条")
    if r.get("status_fixed"):
        lines.append(f"完赛状态修正 {r['status_fixed']} 场")
    if r.get("pending_checked") is not None:
        lines.append(f"待结算检查 {r['pending_checked']} 场")
    return "\n".join(lines)
