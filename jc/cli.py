"""命令行入口：python -m jc <command>."""

from __future__ import annotations

import argparse
import sys
import unittest
from datetime import date, timedelta
from pathlib import Path

from . import __version__, config
from .datasource.snapshot import filter_big_five, snapshot_once
from .datasource.sporttery import SportteryClient
from .storage.db import DB


def _ensure_utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass


def _parse_dates(spec: str) -> list[str]:
    """'today,+1,+2' / 'all' / '2026-10-31,2026-11-01' → 日期串列表。+N=今天起第N天。"""
    today = date.today()
    out: list[str] = []
    for part in spec.split(","):
        part = part.strip().lower()
        if part == "all":
            return []
        if part == "today":
            out.append(today.isoformat())
        elif part == "tomorrow":
            out.append((today + timedelta(days=1)).isoformat())
        elif part == "yesterday":
            out.append((today - timedelta(days=1)).isoformat())
        elif part.startswith("+") and part[1:].isdigit():
            out.append((today + timedelta(days=int(part[1:]))).isoformat())
        else:
            out.append(part)  # 原样作为 YYYY-MM-DD
    return out


def cmd_snapshot(args) -> int:
    client = SportteryClient(fixture=args.fixture)
    db = DB(config.DB_PATH)
    try:
        report = snapshot_once(client, db)
    finally:
        db.close()
    print(f"快照完成 @ {report['ran_at']}")
    print(f"  场次: 拉取 {report['fetched_matches']}"
          f"（新增 {report['new_matches']}，更新 {report['updated_matches']}）")
    print(f"  赔率: 新增快照 {report['odds_snapshots_added']} 条"
          f"（同时间戳自动去重）；新增信号 {report['signals_added']} 条")
    if report["official_last_update"]:
        print(f"  官方赔率最后更新时间: {report['official_last_update']}")
    return 0


def cmd_list(args) -> int:
    db = DB(config.DB_PATH)
    dates = _parse_dates(args.date)
    leagues = None if args.all_leagues else list(config.BIG_FIVE)
    matches = db.get_matches(dates=dates or None, leagues=leagues,
                             status=None if args.all_status else "Selling")
    if not matches:
        db.close()
        print("（无匹配场次；试试 --all-leagues / --all-status / --date all）")
        return 0
    print(f"{'场次':<7}{'联赛':<5}{'主队':<10}{'客队':<10}{'开赛':<17}"
          f"{'胜':>5}{'平':>5}{'负':>5}{'返奖率':>7}{'单关':>4}{'快照':>4}")
    for m in matches:
        odds = db.latest_odds(m.match_id)
        if odds:
            from .analysis.implied import payout_ratio
            pr = payout_ratio(odds.win, odds.draw, odds.lose)
            odds_str = f"{odds.win:>5.2f}{odds.draw:>5.2f}{odds.lose:>5.2f}{pr:>7.1%}"
        else:
            odds_str = f"{'-':>5}{'-':>5}{'-':>5}{'-':>7}"
        single = {True: "是", False: "否", None: "?"}[m.single_sellable]
        snaps = db.snapshot_count(m.match_id)
        print(f"{m.match_num:<7}{m.league:<5}{m.home:<10}{m.away:<10}"
              f"{m.match_time.strftime('%m-%d %H:%M'):<17}{odds_str}{single:>4}{snaps:>4}")
    print(f"\n共 {len(matches)} 场（五大联赛: {'/'.join(config.BIG_FIVE)}）")
    db.close()
    return 0


def cmd_analyze(args) -> int:
    from .analysis.implied import implied_probs, payout_ratio
    from .analysis.signals import SIDE_CN, analyze_match

    db = DB(config.DB_PATH)
    try:
        dates = _parse_dates(args.date)
        matches = db.get_matches(dates=dates or None, leagues=list(config.BIG_FIVE),
                                 status=None if args.all_status else "Selling")
        if not matches:
            print("（无待分析场次，先运行 snapshot）")
            return 0
        modelset = _load_xg_models(db)
        for m in matches:
            odds = db.latest_odds(m.match_id)
            hist = db.get_odds_history(m.match_id)
            print(f"\n■ {m.match_num} {m.league} {m.home} vs {m.away}"
                  f"（{m.match_time.strftime('%m-%d %H:%M')} 开赛，快照 {len(hist)} 条）")
            print("\n".join(_xg_lines(db, modelset, m)))
            if odds is None:
                print("  无胜平负赔率")
                continue
            p = implied_probs(odds.win, odds.draw, odds.lose)
            print(f"  赔率 {odds.win:.2f}/{odds.draw:.2f}/{odds.lose:.2f}"
                  f"  返奖率 {payout_ratio(odds.win, odds.draw, odds.lose):.1%}")
            print(f"  去水概率 主胜 {p.win:.1%} | 平 {p.draw:.1%} | 客胜 {p.lose:.1%}")
            if len(hist) < 2:
                print("  快照不足（<2），暂无轨迹信号——继续积累")
                continue
            sigs = analyze_match(hist, m.match_time)
            if not sigs:
                print("  赔率轨迹平稳，无信号")
            for s in sigs:
                print(f"  [信号 {s.kind}/{SIDE_CN[s.side]} 强度{s.strength:.2f}] {s.detail}")
    finally:
        db.close()
    return 0


def cmd_export(args) -> int:
    """SQLite → CSV 导出（默认 odds_full 宽表 + 全部表，utf-8-sig 适配 Excel）。"""
    from .storage.csv_export import export_tables

    out_dir = Path(args.out) if args.out else config.ROOT / "exports"
    db = DB(config.DB_PATH)
    try:
        results = export_tables(db, [args.table] if args.table else None, out_dir)
    finally:
        db.close()
    for path, n in results:
        print(f"  {path}  ({n} 行)")
    print(f"\n导出完成 → {out_dir}")
    return 0


def cmd_backup(args) -> int:
    """SQLite 在线安全备份：采集运行中也可执行，用于双机同步/迁移。"""
    from datetime import datetime as _dt

    dest = Path(args.out) if args.out else (
        config.DATA_DIR / "backups" / f"jingcai_{_dt.now().strftime('%Y%m%d_%H%M%S')}.db")
    db = DB(config.DB_PATH)
    try:
        db.backup_to(dest)
    finally:
        db.close()
    print(f"备份完成 → {dest}（{dest.stat().st_size / 1024:.0f} KB）")
    return 0


def cmd_selftest(args) -> int:
    """全量回归（版本收尾必跑）；--only 做开发中定向验证（只跑匹配的测试文件）。"""
    import unittest

    loader = unittest.TestLoader()
    if args.only:
        names = [n.strip() for n in args.only.split(",") if n.strip()]
        matched = [f for f in sorted(config.TESTS_DIR.glob("test_*.py"))
                   if any(n in f.stem for n in names)]
        if not matched:
            print(f"没有匹配 {args.only!r} 的测试文件"
                  f"（可用：{'/'.join(f.stem for f in config.TESTS_DIR.glob('test_*.py'))}）")
            return 2
        suite = unittest.TestSuite()
        for f in matched:
            suite.addTests(loader.loadTestsFromName(f"tests.{f.stem}"))
        scope = f"定向 {len(matched)} 个文件：{'/'.join(f.stem for f in matched)}"
    else:
        suite = loader.discover(str(config.TESTS_DIR), pattern="test_*.py",
                                top_level_dir=str(config.ROOT))
        scope = "全量"
    print(f"[selftest] {scope}")
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    return 0 if result.wasSuccessful() else 1


def cmd_autopoll(args) -> int:
    """单个智能采集周期：供计划任务每 30 分钟调用（推荐部署方式）。"""
    from .datasource.collector import autopoll_once

    client = SportteryClient(fixture=args.fixture,
                             results_fixture=args.results_fixture)
    db = DB(config.DB_PATH)
    try:
        r = autopoll_once(client, db)
    finally:
        db.close()
    mode_cn = {"full": "全量快照", "discovery": "新场次巡检",
               "error": "采集失败"}[r["mode"]]
    if r["mode"] == "error":
        print(f"[{r['ran_at']}] {mode_cn}：{r['error']}")
        if r.get("heal_candidate"):
            print(f"  ★ LLM 自愈候选已生成：{r['heal_candidate']}"
                  f"（人工确认后 jc heal --apply 应用）")
        else:
            print("  （LLM 自愈未启用：无 data/llm_secret.json，或生成失败，"
                  "详见 data/healer.log）")
        return 1
    print(f"[{r['ran_at']}] {mode_cn}"
          f"（当前节奏 {r['interval_min']}min，下次全量约 {r['next_full_in_min']:.0f} 分钟后）")
    for m in r["new_matches"]:
        print(f"  ★ 新场次 {m.match_num} {m.league} {m.home} vs {m.away}"
              f"（{m.match_time.strftime('%m-%d %H:%M')} 开赛）")
    extra = f"；新结算赛果 {r['settled_matches']} 场" if r.get("settled_matches") else ""
    print(f"  新增赔率快照 {r['odds_added']} 条；新增信号 {r['signals_added']} 条{extra}")
    return 0


def cmd_watch(args) -> int:
    """常驻模式：新场次巡检每 30 分钟，全量按 4h/赛前8h内2h 自适应。"""
    import time

    from .datasource.collector import minutes_until_full_due

    print(f"常驻采集：基础 {config.BASE_INTERVAL_MIN}min / 开赛前{config.ACCEL_WINDOW_H:.0f}h内 "
          f"{config.ACCEL_INTERVAL_MIN}min，新场次巡检 {config.DISCOVERY_INTERVAL_MIN}min。Ctrl+C 退出。")
    while True:
        try:
            cmd_autopoll(args)
        except Exception as e:  # 单轮失败不退出常驻进程
            print(f"本轮采集失败（继续下一轮）: {e}", file=sys.stderr)
        db = DB(config.DB_PATH)
        try:
            nap = minutes_until_full_due(db)
        finally:
            db.close()
        sleep_min = max(1.0, min(config.DISCOVERY_INTERVAL_MIN,
                                 nap if nap > 0 else config.DISCOVERY_INTERVAL_MIN))
        print(f"  休眠 {sleep_min:.0f} 分钟…")
        try:
            time.sleep(sleep_min * 60)
        except KeyboardInterrupt:
            print("已停止。")
            return 0


def cmd_settle(args) -> int:
    """赛果结算：默认自动结算全部到期未结算场次；--date/--from--to 指定区间。"""
    from .tracker.settle import format_report, settle_pending, settle_range

    client = SportteryClient(results_fixture=args.fixture)
    db = DB(config.DB_PATH)
    try:
        if args.date:
            r = settle_range(db, client, args.date, args.date)
        elif args.frm and args.to:
            r = settle_range(db, client, args.frm, args.to)
        else:
            r = settle_pending(db, client)
    finally:
        db.close()
    print(format_report(r))
    return 0


def cmd_refsync(args) -> int:
    """懂球帝参考源同步：映射窗口内五大联赛场次 → 抓欧赔入库。"""
    from .datasource.dongqiudi import DongqiudiClient, refsync_once

    client = DongqiudiClient(index_fixture=args.index_fixture,
                             odds_fixture=args.odds_fixture)
    db = DB(config.DB_PATH)
    try:
        dates = _parse_dates(args.date)
        matches = db.get_matches(dates=dates or None, leagues=list(config.BIG_FIVE),
                                 status=None if args.all_status else "Selling")
        r = refsync_once(db, client, matches)
    finally:
        db.close()
    print(f"窗口内场次 {r['matches']}：映射成功 {r['mapped']}，"
          f"欧赔入库新增 {r['odds_rows']} 行（含各公司初盘/即时+平均值/最高/最低）")
    for f in r["failed"]:
        print(f"  失败：{f}")
    return 0 if not r["failed"] else 1


def cmd_xgsync(args) -> int:
    """xG 数据同步：场次映射 + 赛况 xG + 球队赛程；--backfill N 追加历史回填。幂等，随时重跑续上。"""
    from .datasource.dongqiudi_xg import DongqiudiXgClient
    from .datasource.xgsync import xgsync_once

    client = DongqiudiXgClient(day_fixture=args.day_fixture,
                               situation_fixture=args.situation_fixture,
                               schedule_fixture=args.schedule_fixture)
    db = DB(config.DB_PATH)
    try:
        dates = [] if (args.backfill or args.date == "all") else _parse_dates(args.date)
        matches = db.get_matches(dates=dates or None, leagues=list(config.BIG_FIVE))
        r = xgsync_once(db, client, matches=matches, backfill=args.backfill,
                        max_requests=args.max_requests)
        total, with_xg = db.xg_count(), db.xg_count(with_xg=True)
    finally:
        db.close()
    m, s = r["map"], r["situation"]
    print(f"xG 同步 @ {r['ran_at']}")
    print(f"  映射：待映射 {m['candidates']} 场，新映射 {m['mapped']}"
          + (f"，该日无页面 {len(m['no_page_days'])} 天" if m["no_page_days"] else "")
          + (f"，页上未找到 {len(m['not_found'])} 场" if m["not_found"] else ""))
    print(f"  赛况：请求 {s['requested']}，新增 {s['inserted']}，刷新 {s['updated']}")
    print(f"  赛程：窗口场次涉及球队 {r['schedule_teams']} 支")
    if r["backfill"]:
        print(f"  回填：本赛季及此前 {r['backfill']} 个赛季，遍历 {r['backfill_teams']} 支球队")
    print(f"  库内 xG 场次 {with_xg}/{total}；合计请求 {r['requests']} 次，耗时 {r['elapsed_sec']} 秒")
    if r["kickoff_mismatch"]:
        print(f"  ⚠ 开赛时间与懂球帝不一致：{'、'.join(r['kickoff_mismatch'])}（页面串行或比赛改期，请核对）")
    if r["budget_exhausted"]:
        print("  请求预算用尽，本轮到此为止；重跑即可续上")
    if r["aborted"]:
        print(f"  已中止：{r['aborted']}")
    for f in r["failed"]:
        print(f"  失败：{f}")
    return 0 if not (r["failed"] or r["budget_exhausted"] or r["aborted"]) else 1


def cmd_heal(args) -> int:
    """LLM spec 自愈：状态 / 自检实跑 / 人工应用候选。"""
    import json

    from .datasource import healer

    if args.status:
        cfg = healer.load_llm_config()
        if cfg is None:
            print(f"LLM 自愈：未启用（{healer.secret_path()} 缺失或无 api_key）")
        else:
            print(f"LLM 自愈：已启用（端点 {cfg.base_url}，模型锁定 {healer.MODEL_NAME}）")
        log = healer.healer_log_path()
        if log.exists():
            tail = log.read_text(encoding="utf-8").splitlines()[-5:]
            print(f"--- {log} 最近记录 ---")
            for line in tail:
                print(" ", line)
        else:
            print(f"（日志 {log} 尚无记录：自愈从未被调用）")
        return 0

    if args.apply:
        target = healer.apply_candidate(args.apply)
        print(f"已应用候选 → {target}（旧 spec 已备份于 candidates/）")
        print("建议立即执行 python -m jc snapshot 验证新 spec")
        return 0

    # 默认：自检——用留档报文对当前 spec 实跑一次自愈管线（生成候选不生效）
    cfg = healer.load_llm_config()
    if cfg is None:
        print(f"LLM 自愈未启用：{healer.secret_path()} 缺失或无 api_key。"
              "功能关闭不影响采集主流程。")
        return 2
    raw_path = config.DATA_DIR / "last_onsale.json"
    try:
        raw_payload = json.loads(raw_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        raw_payload = None
    print(f"自检：spec={args.spec}，模型={healer.MODEL_NAME}，"
          f"留档报文={'有' if raw_payload else '无'}")
    candidate = healer.heal(args.spec, "自检：模拟接口结构校验失败", raw_payload)
    if candidate:
        print(f"管线正常，候选已生成 → {candidate}（未生效；--apply 应用）")
        return 0
    print("管线失败，详见 data/healer.log")
    return 1


def cmd_xgeval(args) -> int:
    """xG 模型与市场基线对比（退出标准取证 + 常设监控）。"""
    from .tracker.xg_eval import evaluate, format_report

    db = DB(config.DB_PATH)
    try:
        r = evaluate(db, date_from=args.frm, date_to=args.to)
    finally:
        db.close()
    print(format_report(r))
    return 0


def cmd_xgratings(args) -> int:
    """五大联赛球队的攻防参数（xG 泊松回归的原值，未锐化），按"进攻 − 防守"排序。"""
    import math

    from .analysis.xg_predict import XgModelSet

    db = DB(config.DB_PATH)
    try:
        ms = XgModelSet.load(db)
        names = db.xg_team_names()
    finally:
        db.close()
    if not ms.models:
        print("（尚无足够的历史 xG 数据，先运行 jc xgsync）")
        return 0
    print(f"as-of {ms.as_of:%Y-%m-%d %H:%M}；半衰期 {config.XG_HALF_LIFE_DAYS:.0f} 天 / 岭 {config.XG_RIDGE}")
    for model in sorted(ms.models.values(), key=lambda m: -len(m.ratings)):
        print(f"\n■ {model.league}（{len(model.ratings)} 队；场均 xG {2 * math.exp(model.base):.2f}；"
              f"主场优势 ×{math.exp(model.home_adv):.2f}）")
        print(f"  {'球队':<14}{'场次':>4}{'进攻':>8}{'防守':>8}{'攻−防':>8}")
        for t in sorted(model.ratings.values(), key=lambda r: -(r.attack - r.defense)):
            print(f"  {names.get(t.team_id, str(t.team_id)):<14}{t.n_matches:>4}"
                  f"{t.attack:>+8.2f}{t.defense:>+8.2f}{t.attack - t.defense:>+8.2f}")
    return 0


def _load_xg_models(db):
    """拟合一次、全部场次共用；失败不影响 analyze 的既有输出。"""
    try:
        from .analysis.xg_predict import XgModelSet
        return XgModelSet.load(db)
    except Exception:              # noqa: BLE001
        return None


def _xg_lines(db, modelset, m) -> list[str]:
    """v0.4：xG 模型行（analyze 只追加，不改既有输出）。"""
    if modelset is None:
        return ["  xG模型：历史 xG 数据不足（先运行 jc xgsync）"]
    from .analysis.xg_predict import predict_match
    pred, text = predict_match(db, modelset, m)
    if pred is None:
        return [f"  xG模型：{text}"]
    p = pred.model_prob
    line = (f"  xG模型 λ 主{pred.lambda_home:.2f}/客{pred.lambda_away:.2f} → "
            f"主胜 {p.win:.1%} | 平 {p.draw:.1%} | 客胜 {p.lose:.1%}")
    if pred.fused_prob is not None:
        f = pred.fused_prob
        line += (f"（融合 主胜 {f.win:.1%} | 平 {f.draw:.1%} | 客胜 {f.lose:.1%}；"
                 f"与市场最大差 {pred.max_delta:.0%}）")
    return [line] + ([f"  ⚠ {text}"] if text else "")


def cmd_not_implemented(version: str):
    def handler(args) -> int:
        print(f"该命令按版本路线在 {version} 交付（见 docs/00-框架设计方案.md 第 10 节）。")
        return 2
    return handler


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="jc", description="竞彩足球策略分析工具（五大联赛·胜平负）")
    p.add_argument("--version", action="version", version=f"jc {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("snapshot", help="手动全量快照（在售场次+全部最新赔率）")
    sp.add_argument("--fixture", default=None, help="离线模式：指定报文 JSON（测试用）")
    sp.set_defaults(func=cmd_snapshot)

    sp = sub.add_parser("autopoll", help="单个智能采集周期（计划任务每30分钟调用）")
    sp.add_argument("--fixture", default=None, help="离线模式：在售报文 JSON（测试用）")
    sp.add_argument("--results-fixture", dest="results_fixture", default=None,
                    help="离线模式：赛果报文 JSON（测试用）")
    sp.set_defaults(func=cmd_autopoll)

    sp = sub.add_parser("watch", help="常驻采集（巡检30min + 全量4h/赛前8h内2h）")
    sp.add_argument("--fixture", default=None)
    sp.add_argument("--results-fixture", dest="results_fixture", default=None)
    sp.set_defaults(func=cmd_watch)

    sp = sub.add_parser("list", help="列出在售场次（默认今日起3天五大联赛）")
    sp.add_argument("--date", default="today,+1,+2",
                    help="today,+1,+2 / YYYY-MM-DD / all")
    sp.add_argument("--all-leagues", action="store_true", help="不限于五大联赛")
    sp.add_argument("--all-status", action="store_true", help="含非在售状态")
    sp.set_defaults(func=cmd_list)

    sp = sub.add_parser("analyze", help="隐含概率+赔率轨迹信号")
    sp.add_argument("--date", default="today,+1,+2")
    sp.add_argument("--all-status", action="store_true")
    sp.set_defaults(func=cmd_analyze)

    sp = sub.add_parser("selftest", help="全量测试（版本收尾必跑）")
    sp.add_argument("--only", default=None,
                    help="定向：逗号分隔的文件名子串，如 'db,collector'（开发中用）")
    sp.set_defaults(func=cmd_selftest)

    def _selftest_fast(args) -> int:
        args.only = "implied,signals"     # 纯函数快测，秒级
        return cmd_selftest(args)

    sub.add_parser("selftest-fast", help="快测：只跑 implied/signals 纯函数用例").set_defaults(
        func=_selftest_fast)

    sp = sub.add_parser("export", help="SQLite 数据导出 CSV（Excel 友好）")
    sp.add_argument("--table", default=None,
                    help="只导这张表：odds_full(赔率宽表)/matches/odds_snapshots/...；缺省=全部")
    sp.add_argument("--out", default=None, help="输出目录（缺省 exports/）")
    sp.set_defaults(func=cmd_export)

    sp = sub.add_parser("backup", help="数据库在线安全备份（不停采集，双机同步用）")
    sp.add_argument("--out", default=None, help="备份文件路径（缺省 data/backups/jingcai_时间戳.db）")
    sp.set_defaults(func=cmd_backup)

    sub.add_parser("recommend", help="生成投注策略日报（v0.5）") \
        .set_defaults(func=cmd_not_implemented("v0.5"))
    sp = sub.add_parser("settle", help="赛果结算（默认自动回补全部到期未结算）")
    sp.add_argument("--date", default=None, help="只结算某天 YYYY-MM-DD")
    sp.add_argument("--from", dest="frm", default=None, help="区间起点 YYYY-MM-DD")
    sp.add_argument("--to", dest="to", default=None, help="区间终点 YYYY-MM-DD")
    sp.add_argument("--fixture", default=None, help="离线模式：赛果报文 JSON（测试用）")
    sp.set_defaults(func=cmd_settle)

    sp = sub.add_parser("refsync", help="懂球帝参考源同步（映射+欧赔入库）")
    sp.add_argument("--date", default="today,+1,+2")
    sp.add_argument("--all-status", action="store_true")
    sp.add_argument("--index-fixture", dest="index_fixture", default=None,
                    help="离线：竞彩频道页 HTML（测试用）")
    sp.add_argument("--odds-fixture", dest="odds_fixture", default=None,
                    help="离线：欧赔报文 JSON（测试用）")
    sp.set_defaults(func=cmd_refsync)

    sp = sub.add_parser("heal", help="LLM spec 自愈（状态/自检/应用候选）")
    sp.add_argument("--status", action="store_true", help="显示启用状态与日志尾部")
    sp.add_argument("--spec", default="sporttery_on_sale", help="目标 spec 名")
    sp.add_argument("--apply", default=None, help="应用候选 spec 文件（人工确认后）")
    sp.set_defaults(func=cmd_heal)

    sp = sub.add_parser("xgsync", help="xG 数据同步（映射+赛况 xG+球队赛程；幂等可重跑）")
    sp.add_argument("--date", default="yesterday,today,+1,+2",
                    help="同步窗口 today,+1,+2 / YYYY-MM-DD / all")
    sp.add_argument("--backfill", type=int, default=0, metavar="N",
                    help="回填：遍历全部已知球队的本赛季及此前 N 个赛季（当前只有 N=1 有意义）")
    sp.add_argument("--max-requests", dest="max_requests", type=int, default=5000,
                    help="本轮请求上限")
    sp.add_argument("--day-fixture", dest="day_fixture", default=None,
                    help="离线：竞彩日期页 HTML（测试用）")
    sp.add_argument("--situation-fixture", dest="situation_fixture", default=None,
                    help="离线：赛况报文 JSON（测试用）")
    sp.add_argument("--schedule-fixture", dest="schedule_fixture", default=None,
                    help="离线：球队赛程报文 JSON（测试用）")
    sp.set_defaults(func=cmd_xgsync)

    sp = sub.add_parser("xgratings", help="五大联赛球队攻防参数（xG 泊松回归）")
    sp.set_defaults(func=cmd_xgratings)

    sp = sub.add_parser("xgeval", help="xG 模型 vs 市场基线（log-loss/Brier/RPS + 配对显著性）")
    sp.add_argument("--from", dest="frm", default=None, help="开赛日期起 YYYY-MM-DD")
    sp.add_argument("--to", default=None, help="开赛日期止 YYYY-MM-DD")
    sp.set_defaults(func=cmd_xgeval)

    sub.add_parser("stats", help="命中率/ROI 统计（v0.6）") \
        .set_defaults(func=cmd_not_implemented("v0.6"))
    return p


def main(argv: list[str] | None = None) -> int:
    _ensure_utf8()
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
