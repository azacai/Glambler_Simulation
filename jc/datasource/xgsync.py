"""xG 数据同步编排（v0.4，D15~D17）。

一个同步周期做四件事，全部幂等，可随时中断、重跑续上：
  1) 映射：体彩场次 → 竞彩日日期页 → 按竞彩编号找到懂球帝比赛 ID → ref_matches
  2) 赛况：已映射且需要刷新的场次 → xg_matches
  3) 赛程：窗口内场次涉及的球队的本赛季赛程 → 新出现的已完赛联赛场次 → 赛况
  4) 回填（仅显式 --backfill N）：沿对手做闭包遍历到联赛全部球队，再取本赛季及此前 N 个赛季

保护措施（xG 同步挂在体彩采集之后，绝不能拖垮主线）：
- 请求预算（次数 + 时间）；
- 连续失败熔断：对方接口异常时不空打；
- 任何失败只记入报告，不向上抛。
日常模式（第 3 步）不做对手闭包：只取"有待预测场次的球队"的赛程，否则每次都会走遍整个联赛。
"""
from __future__ import annotations

import time
from collections import defaultdict
from datetime import datetime, timedelta

from .. import config
from .dongqiudi_xg import jc_day, long_id
from .specio import SpecError

KEY_LAST_XG_SYNC = "last_xg_sync"
XG_NO_DATA_RETRY_HOURS = 48      # 已完赛但暂无 xG 的场次，只在此时间内继续尝试（懂球帝 2025-12 前无 xG）


class BudgetExhausted(Exception):
    """请求预算（次数或时间）用尽：本轮到此为止，下次续跑。"""


class _Abort(Exception):
    """连续失败达到上限，中止本轮。"""


class Budget:
    """请求预算。每次真实请求前 spend() 一次；超限抛 BudgetExhausted。"""

    def __init__(self, max_requests: int, time_budget_sec: float | None = None, clock=time.monotonic):
        self.max_requests, self.time_budget_sec, self.clock = max_requests, time_budget_sec, clock
        self.used, self._t0 = 0, clock()

    def spend(self) -> None:
        if self.used >= self.max_requests:
            raise BudgetExhausted
        if self.time_budget_sec is not None and self.clock() - self._t0 > self.time_budget_sec:
            raise BudgetExhausted
        self.used += 1

    @property
    def elapsed_sec(self) -> float:
        return round(self.clock() - self._t0, 1)


def needs_refresh(row, now: datetime) -> bool:
    """该场次的 xg_matches 行是否需要（重新）拉取赛况。"""
    if row is None:
        return True
    if row.status != "Played":
        return True                                   # 未完赛：等终值
    if row.has_xg:
        return False                                  # 已有 xG：终态
    return now - row.kickoff < timedelta(hours=XG_NO_DATA_RETRY_HOURS)   # 已完赛暂无 xG：有限次重试


def _fail(st: dict, message: str) -> None:
    st["failed"].append(message)
    st["consecutive"] += 1
    if st["consecutive"] >= config.XG_MAX_CONSECUTIVE_FAILURES:
        raise _Abort(f"连续失败 {st['consecutive']} 次，中止本轮")


def _ok(st: dict) -> None:
    st["consecutive"] = 0


def map_matches(db, client, matches, budget: Budget, st: dict) -> dict:
    """把尚未映射的场次按竞彩日分页对齐到懂球帝比赛 ID，写入 ref_matches。一个竞彩日一次请求。"""
    todo = [m for m in matches if not db.get_ref_dqd_id(m.match_id)]
    by_day: dict[str, list] = defaultdict(list)
    for m in todo:
        by_day[jc_day(m.match_time)].append(m)
    r = {"candidates": len(todo), "mapped": 0, "no_page_days": [], "not_found": []}
    for day, ms in sorted(by_day.items()):
        budget.spend()
        try:
            entries = {e.tag: e for e in client.fetch_jc_day(day)}
        except SpecError as e:
            if str(e).startswith("HTTP 404"):
                r["no_page_days"].append(day)         # 该日尚无页面（如未来的竞彩日）：正常情况
            else:
                _fail(st, f"日期页 {day}: {e}")
            continue
        _ok(st)
        for m in ms:
            e = entries.get(m.match_num)
            if e is None:
                r["not_found"].append(m.match_num)
                continue
            db.upsert_ref_match(m.match_id, e.dqd_id, e.tag, e.league, e.home, e.away)
            r["mapped"] += 1
    return r


def sync_situations(db, client, dqd_match_ids, now: datetime, budget: Budget, st: dict, count: dict) -> None:
    """拉取需要刷新的场次的赛况并入库；计数累加进 count（requested/inserted/updated）。"""
    for mid in sorted({long_id(i) for i in dqd_match_ids}):
        if not needs_refresh(db.get_xg_match(mid), now):
            continue
        budget.spend()
        count["requested"] += 1
        try:
            result = db.upsert_xg_match(client.fetch_situation(mid))
        except SpecError as e:
            _fail(st, f"赛况 {mid}: {e}")
            continue
        _ok(st)
        if result in count:
            count[result] += 1


def sync_team_schedules(db, client, team_ids, season, now: datetime, budget: Budget, st: dict,
                        closure: bool = False) -> dict:
    """逐队拉整季赛程，找出需要取赛况的五大联赛已完赛场次。

    返回 {"teams": 实际请求的球队数, "need": 需刷新的比赛ID集合, "seen": 涉及的全部球队ID}。
    closure=True 时沿对手继续遍历（回填用：走到联赛全部球队，含已降级的）。
    """
    queue, visited = sorted({int(t) for t in team_ids}), set()
    need, seen = set(), set()
    while queue:
        tid = queue.pop(0)
        if tid in visited:
            continue
        visited.add(tid)
        budget.spend()
        try:
            fixtures = client.fetch_team_schedule(tid, season)
        except SpecError as e:
            _fail(st, f"赛程 球队{tid} {season or '本赛季'}: {e}")
            continue
        _ok(st)
        for f in fixtures:
            if client.league_of(f.competition_id) is None:
                continue                               # 只要五大联赛
            seen.update((f.home_team_id, f.away_team_id))
            if f.status == "Played" and needs_refresh(db.get_xg_match(f.dqd_match_id), now):
                need.add(f.dqd_match_id)
            if closure:
                queue.extend((f.home_team_id, f.away_team_id))
    return {"teams": len(visited), "need": need, "seen": seen}


def previous_seasons(n: int, current: str) -> list[str]:
    """"2026/2027" 的前 n 个赛季 → ["2025-2026", "2024-2025", ...]（接口要求的连字符写法）。"""
    try:
        start = int(str(current)[:4])
    except ValueError:
        return []
    return [f"{start - i - 1}-{start - i}" for i in range(n)]


def default_window(db, now: datetime) -> list:
    """自动同步窗口内的五大联赛在售场次：开赛后 12h 内（取终值）~ 未来 4 天。"""
    lo = now - timedelta(hours=config.XG_SYNC_BACK_HOURS)
    hi = now + timedelta(days=config.XG_SYNC_AHEAD_DAYS)
    return [m for m in db.get_matches(leagues=list(config.BIG_FIVE), status="Selling")
            if lo <= m.match_time <= hi]


def xgsync_once(db, client, now: datetime | None = None, matches=None, backfill: int = 0,
                max_requests: int = 5000, time_budget_sec: float | None = None) -> dict:
    """执行一个 xG 同步周期。matches 缺省取自动同步窗口；backfill>0 时追加历史回填。

    不抛异常：预算用尽 / 熔断 / 单次失败都体现在返回的报告里。
    """
    now = now or datetime.now()
    if matches is None:
        matches = default_window(db, now)
    matches = [m for m in matches if m.league in config.BIG_FIVE]
    budget = Budget(max_requests, time_budget_sec)
    st = {"failed": [], "consecutive": 0}
    report = {
        "ran_at": now.isoformat(timespec="seconds"), "matches": len(matches), "backfill": backfill,
        "map": None, "situation": {"requested": 0, "inserted": 0, "updated": 0},
        "schedule_teams": 0, "backfill_teams": 0, "kickoff_mismatch": [],
        "requests": 0, "elapsed_sec": 0.0, "budget_exhausted": False, "aborted": "",
    }
    try:
        report["map"] = map_matches(db, client, matches, budget, st)
        mapped = [(m, db.get_ref_dqd_id(m.match_id)) for m in matches]
        sync_situations(db, client, [long_id(i) for _, i in mapped if i], now, budget, st,
                        report["situation"])
        window_teams: set[int] = set()
        for m, i in mapped:
            x = db.get_xg_match(long_id(i)) if i else None
            if x is None:
                continue                               # 赛况取失败的场次：下轮再试
            window_teams.update((x.home_team_id, x.away_team_id))
            if abs(x.kickoff - m.match_time) > timedelta(hours=24):
                report["kickoff_mismatch"].append(m.match_num)   # 页面串行或比赛改期，需人工看一眼
        sched = sync_team_schedules(db, client, window_teams, None, now, budget, st)
        report["schedule_teams"] = sched["teams"]
        sync_situations(db, client, sched["need"], now, budget, st, report["situation"])

        if backfill > 0:
            current = db.latest_xg_season()
            if current is None:
                raise _Abort("回填需要先同步到本赛季数据（xg_matches 为空）")
            all_teams = db.xg_team_ids() | sched["seen"]
            for season in [None] + previous_seasons(backfill, current):
                r = sync_team_schedules(db, client, all_teams, season, now, budget, st, closure=True)
                all_teams |= r["seen"]
                report["backfill_teams"] = max(report["backfill_teams"], r["teams"])
                sync_situations(db, client, r["need"], now, budget, st, report["situation"])
    except BudgetExhausted:
        report["budget_exhausted"] = True
    except _Abort as e:
        report["aborted"] = str(e)
    report["failed"] = st["failed"]
    report["requests"] = budget.used
    report["elapsed_sec"] = budget.elapsed_sec
    return report


def auto_sync_if_due(db, now: datetime, client=None) -> dict | None:
    """autopoll 全量轮后的自动同步：未到间隔、或窗口内没有在售的五大联赛场次时，返回 None 且零请求。"""
    last = db.get_state_dt(KEY_LAST_XG_SYNC)
    if last is not None and now - last < timedelta(hours=config.XG_SYNC_MIN_INTERVAL_H):
        return None
    matches = default_window(db, now)
    if not matches:
        return None
    if client is None:
        from .dongqiudi_xg import DongqiudiXgClient
        client = DongqiudiXgClient()
    report = xgsync_once(db, client, now=now, matches=matches,
                         max_requests=config.XG_SYNC_MAX_REQUESTS,
                         time_budget_sec=config.XG_SYNC_TIME_BUDGET_SEC)
    db.set_state(KEY_LAST_XG_SYNC, now.isoformat(timespec="seconds"))
    return report
