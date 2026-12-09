"""懂球帝参考源（P2，v0.3）。境外赔率仅作分析参考，不构成投注标的。

两个入口：
- fetch_jc_index()：竞彩频道 SSR 页 → 场次映射表。页面渲染的每一行是
  "竞彩编号(周二001) + 联赛 + 主客队 + 懂球帝比赛ID"，编号与我们库内的
  match_num 同源（都是体彩竞彩编号），直接对齐。
- fetch_euro_odds(dqd_id)：欧赔接口（spec 驱动）→ 各公司初盘/即时 +
  凯利指数，外加 平均值/最高/最低 三行汇总。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .. import config
from ..models import Match
from . import specio

JC_INDEX_URL = "https://m.dongdianqiu.com/jingcai"

# SSR 渲染行：已完赛行的 <b> 内是比分而非 "vs"，天然被此模式排除
_ROW_RE = re.compile(
    r'<a href="/jingcai/(\d+)"[^>]*><span class="tag"[^>]*>([^<]+)</span>'
    r'<span class="vs"[^>]*><i[^>]*>([^<]*)</i>([^<]*)<b[^>]*>vs</b>([^<]*)</span>'
)


@dataclass
class JcIndexEntry:
    dqd_id: str
    tag: str          # 竞彩编号，如 "周六006"
    league: str
    home: str
    away: str


@dataclass
class RefOddsRow:
    dqd_id: str
    bookmaker: str    # 公司名或 平均值/最高/最低（境外公司名被源站打码，以 cid 为准）
    cid: str | None
    stage: str        # begin / now
    win: float
    draw: float
    lose: float
    ts: str | None
    kelly_win: float | None
    kelly_draw: float | None
    kelly_lose: float | None


def _to_f(raw) -> float | None:
    if raw is None:
        return None
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


class DongqiudiClient:
    def __init__(self, index_fixture: Path | str | None = None,
                 odds_fixture: Path | str | None = None):
        self.spec = specio.load_spec("dongqiudi_odds")
        self.index_fixture = Path(index_fixture) if index_fixture else None
        self.odds_fixture = Path(odds_fixture) if odds_fixture else None

    # ---- 场次映射 ----
    def fetch_jc_index(self) -> list[JcIndexEntry]:
        if self.index_fixture is not None:
            html = self.index_fixture.read_text(encoding="utf-8")
        else:
            html = specio.http_get_text(
                JC_INDEX_URL, min_interval=config.DQD_REQUEST_MIN_INTERVAL_SEC)
        entries = []
        for dqd_id, tag, league, home, away in _ROW_RE.findall(html):
            entries.append(JcIndexEntry(dqd_id.strip(), tag.strip(),
                                        league.strip(), home.strip(), away.strip()))
        return entries

    # ---- 欧赔 ----
    def fetch_euro_odds(self, dqd_id: str) -> list[RefOddsRow]:
        if self.odds_fixture is not None:
            import json
            payload = json.loads(self.odds_fixture.read_text(encoding="utf-8"))
        else:
            req = dict(self.spec["request"])
            url = req["url"].format(dqd_id=dqd_id)
            payload = specio.http_get_json(
                url, params=req.get("params"), extra_headers=req.get("headers"),
                min_interval=config.DQD_REQUEST_MIN_INTERVAL_SEC)
        specio.check_success(payload, self.spec)

        spec = self.spec
        rows: list[RefOddsRow] = []
        entries = list(specio.resolve_list(payload, spec["bookmakers_path"]))
        for key in spec.get("summary_rows", []):
            v = payload.get(key) if isinstance(payload, dict) else None
            if v:
                entries.append(v)
        for e in entries:
            if not isinstance(e, dict):
                continue
            name = str(e.get("name") or "").strip()
            if not name:
                continue
            cid = e.get("cid")
            for stage in spec.get("stages", ["begin", "now"]):
                seg = e.get(stage) or {}
                win = _to_f(seg.get("homeWin"))
                draw = _to_f(seg.get("draw"))
                lose = _to_f(seg.get("awayWin"))
                if win is None or draw is None or lose is None:
                    continue        # 该阶段无有效赔率（如北单初盘 0.00）
                rows.append(RefOddsRow(
                    dqd_id=dqd_id, bookmaker=name,
                    cid=None if cid is None else str(cid),
                    stage=stage, win=win, draw=draw, lose=lose,
                    ts=(seg.get("ts") or None),
                    kelly_win=_to_f(seg.get("kelly_homeWin")),
                    kelly_draw=_to_f(seg.get("kelly_draw")),
                    kelly_lose=_to_f(seg.get("kelly_awayWin")),
                ))
        return rows


def refsync_once(db, client: DongqiudiClient, matches: list[Match]) -> dict:
    """把窗口内场次映射到懂球帝ID并抓取欧赔入库。幂等（UNIQUE 去重）。"""
    entries = client.fetch_jc_index()
    by_tag = {e.tag: e for e in entries}
    mapped = 0
    for m in matches:
        e = by_tag.get(m.match_num)
        if e is None:
            continue
        db.upsert_ref_match(m.match_id, e.dqd_id, e.tag, e.league, e.home, e.away)
        mapped += 1

    odds_rows = 0
    failed: list[str] = []
    for m in matches:
        dqd_id = db.get_ref_dqd_id(m.match_id)
        if not dqd_id:
            continue
        try:
            for row in client.fetch_euro_odds(dqd_id):
                odds_rows += db.add_ref_odds(row)
        except Exception as exc:  # 单场失败不拖垮整轮
            failed.append(f"{m.match_num}: {exc}")
    return {"matches": len(matches), "mapped": mapped,
            "odds_rows": odds_rows, "failed": failed}
