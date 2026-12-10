"""懂球帝 xG 数据源（v0.4，D15/D16）。预期进球仅作分析用，不构成投注标的。

三个入口（前两个由 spec `dongqiudi_xg` 驱动；第三个是 SSR 页面，规则与现有欧赔索引页一样留在代码里）：
- fetch_situation(dqd_match_id)：单场赛况 → 身份（联赛/赛季/轮次/双方球队）+ 全场 xG
- fetch_team_schedule(team_id, season)：球队整季赛程 → 枚举历史比赛（训练数据）
- fetch_jc_day(date)：竞彩"按日期"页 → 竞彩编号 ↔ 懂球帝比赛 ID（映射入口）

实测要点（2026-11-24，详见 docs/02）：
- xG 统计项名恒为"预期进球(xG)"（与 lang 参数无关）；未开赛时 info.statistics 是空数组；
- 球队/比赛 ID 有长短两态：长 = "5" + 短 ID 左补零到 7 位（529 ↔ 50000529）；
- start_play 是 UTC；历史赛季参数用连字符（斜杠写法会静默返回空）；
- 接口不挑请求头与参数，仍按项目约定带浏览器头。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from .. import config
from ..models import XgMatch, long_id, short_id   # noqa: F401 - long_id/short_id 供同步层与测试从此处导入
from . import specio
from .specio import SpecError

__all__ = ["DongqiudiXgClient", "JcDayEntry", "TeamFixture", "jc_day", "to_beijing", "long_id", "short_id"]

JC_DAY_INDEX_URL = "https://m.dongdianqiu.com/jingcai/riqi/{date}"   # 竞彩按日期页（SSR）

# 按日期页的一行：<b> 内是比分（已完赛）或 "vs"（未开赛），结构与竞彩首页行相同
_DAY_ROW_RE = re.compile(r'<a href="/jingcai/(\d+)"[^>]*>(.*?)</a>', re.S)
_DAY_FIELD_RE = re.compile(
    r'<span class="tag"[^>]*>([^<]+)</span>.*?<i[^>]*>([^<]*)</i>([^<]*)<b[^>]*>(.*?)</b>([^<]*)</span>', re.S)


@dataclass
class JcDayEntry:
    dqd_id: str          # 懂球帝比赛 ID（长 ID 形态）
    tag: str             # 竞彩编号，如 "周六005"
    league: str          # 页面显示的联赛名
    home: str
    away: str
    middle: str          # 已完赛为比分 "1-1"，未开赛为 "vs"


@dataclass
class TeamFixture:
    """球队赛程中的一场比赛。kickoff 为北京时间；未开赛时比分与进球为 None。"""

    dqd_match_id: str
    competition_id: int
    gameweek: int | None
    kickoff: datetime | None
    home_team_id: int
    away_team_id: int
    home_name: str
    away_name: str
    home_goals: int | None
    away_goals: int | None
    status: str          # Played / Fixture / ...


def to_beijing(utc_text) -> datetime | None:
    """懂球帝 start_play 是 UTC（"2026-11-21 12:30:00"）→ 北京时间 20:30，与 matches.match_time 同口径。"""
    if not utc_text:
        return None
    try:
        return datetime.strptime(str(utc_text), "%Y-%m-%d %H:%M:%S") + timedelta(hours=8)
    except ValueError:
        return None


def jc_day(match_time: datetime) -> str:
    """竞彩日（日期页的键）：(开赛时间 − 12h) 所在日期。竞彩"一日"= 当天 12:00 ~ 次日 12:00。"""
    return (match_time - timedelta(hours=config.JC_DAY_BOUNDARY_HOURS)).strftime("%Y-%m-%d")


def _to_float(raw) -> float | None:
    if raw in (None, ""):
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _to_int(raw) -> int | None:
    try:
        return int(str(raw))
    except (TypeError, ValueError):
        return None


def _goals(raw) -> int | None:
    """比分字段：未开赛为 ""；点球大战等非数字比分不当作进球数。"""
    return int(raw) if str(raw).isdigit() else None


class DongqiudiXgClient:
    """懂球帝 xG 客户端。三个 fixture 参数任一提供即对该入口走离线模式（测试用，不触网）；
    同一入口的不同 ID 共用同一个报文。"""

    def __init__(self, day_fixture: Path | str | None = None,
                 situation_fixture: Path | str | None = None,
                 schedule_fixture: Path | str | None = None):
        self.spec = specio.load_spec("dongqiudi_xg")
        self.league_ids = {str(v): k for k, v in self.spec["league_ids"].items()}   # competition_id → 标准联赛名
        self.day_fixture = Path(day_fixture) if day_fixture else None
        self.situation_fixture = Path(situation_fixture) if situation_fixture else None
        self.schedule_fixture = Path(schedule_fixture) if schedule_fixture else None

    def league_of(self, competition_id) -> str | None:
        """五大联赛返回标准名，其它赛事返回 None。"""
        return self.league_ids.get(str(competition_id))

    # ---- 映射入口：竞彩按日期页 ----
    def fetch_jc_day(self, date: str) -> list[JcDayEntry]:
        """某竞彩日的全部场次。该日尚无页面时抛 SpecError（"HTTP 404: ..."）。"""
        if self.day_fixture is not None:
            html = self.day_fixture.read_text(encoding="utf-8")
        else:
            html = specio.http_get_text(
                JC_DAY_INDEX_URL.format(date=date), extra_headers={"Referer": "https://m.dongdianqiu.com/"},
                min_interval=config.DQD_REQUEST_MIN_INTERVAL_SEC)
        entries = []
        for dqd_id, inner in _DAY_ROW_RE.findall(html):
            f = _DAY_FIELD_RE.search(inner)
            if not f:
                continue
            tag, meta, home, middle, away = (x.strip() for x in f.groups())
            entries.append(JcDayEntry(dqd_id, tag, meta.split()[0] if meta else "", home, away, middle))
        return entries

    # ---- 赛况（xG） ----
    def fetch_situation(self, dqd_match_id) -> XgMatch:
        ep = self.spec["endpoints"]["situation"]
        mid = long_id(dqd_match_id)
        if self.situation_fixture is not None:
            payload = json.loads(self.situation_fixture.read_text(encoding="utf-8"))
        else:
            req = ep["request"]
            payload = specio.http_get_json(
                req["url"].format(dqd_match_id=mid), params=req.get("params"),
                extra_headers=req.get("headers"), min_interval=config.DQD_REQUEST_MIN_INTERVAL_SEC)
        specio.check_success(payload, ep)
        return self._parse_situation(payload, ep, mid)

    def _parse_situation(self, payload: dict, ep: dict, mid: str) -> XgMatch:
        vals = {k: specio.resolve(payload, src) for k, src in ep["field_map"].items()}
        missing = [k for k in ep["required_fields"] if vals.get(k) in (None, "")]
        if missing:
            raise SpecError(f"赛况缺字段{missing}: dqd_match_id={mid}")
        if long_id(vals["dqd_match_id"]) != mid:
            # 防串场：请求的比赛与返回的比赛必须是同一场
            raise SpecError(f"赛况与请求不符: 请求 {mid}，返回 {vals['dqd_match_id']!r}")
        kickoff = to_beijing(vals["kickoff_utc"])
        if kickoff is None:
            raise SpecError(f"开赛时间无法解析: {vals['kickoff_utc']!r}; dqd_match_id={mid}")
        comp_id = int(vals["competition_id"])
        stat = specio.find_one(payload, ep["stats_path"], {"type": ep["xg_stat_type"]}) or {}
        return XgMatch(
            dqd_match_id=mid,
            league=self.league_of(comp_id) or str(vals.get("competition_name") or comp_id),
            competition_id=comp_id,
            season=str(vals.get("season") or ""),
            gameweek=_to_int(vals.get("gameweek")),
            kickoff=kickoff,
            home_team_id=short_id(vals["home_team_id"]),
            away_team_id=short_id(vals["away_team_id"]),
            home_name=str(vals["home_name"]),
            away_name=str(vals["away_name"]),
            status=str(vals["status"]),
            home_goals=_goals(vals.get("home_goals")),
            away_goals=_goals(vals.get("away_goals")),
            home_xg=_to_float(specio.resolve(stat, ep["xg_home_path"])),
            away_xg=_to_float(specio.resolve(stat, ep["xg_away_path"])),
        )

    # ---- 球队整季赛程 ----
    def fetch_team_schedule(self, team_id, season: str | None = None) -> list[TeamFixture]:
        """球队整季赛程（含杯赛、友谊赛；由调用方按联赛过滤）。season 形如 "2025/2026" 或 "2025-2026"，
        省略时为当前赛季。"""
        ep = self.spec["endpoints"]["team_schedule"]
        req = ep["request"]
        params = dict(req.get("params") or {})
        if season:
            params["season"] = str(season).replace("/", "-")   # 实测：必须连字符，斜杠会静默返回空
        else:
            params.pop("season", None)
        if self.schedule_fixture is not None:
            payload = json.loads(self.schedule_fixture.read_text(encoding="utf-8"))
        else:
            payload = specio.http_get_json(
                req["url"].format(team_long_id=long_id(team_id)), params=params,
                extra_headers=req.get("headers"), min_interval=config.DQD_REQUEST_MIN_INTERVAL_SEC)
        specio.check_success(payload, ep)
        out: list[TeamFixture] = []
        for raw in specio.resolve_list(payload, ep["matches_path"]):
            if not isinstance(raw, dict):
                continue
            vals = {k: specio.resolve(raw, src) for k, src in ep["field_map"].items()}
            if any(vals.get(k) in (None, "") for k in ep["required_fields"]):
                continue
            out.append(TeamFixture(
                dqd_match_id=long_id(vals["dqd_match_id"]),
                competition_id=int(vals["competition_id"]),
                gameweek=_to_int(vals.get("gameweek")),
                kickoff=to_beijing(vals.get("kickoff_utc")),
                home_team_id=short_id(vals["home_team_id"]),
                away_team_id=short_id(vals["away_team_id"]),
                home_name=str(vals.get("home_name") or ""),
                away_name=str(vals.get("away_name") or ""),
                home_goals=_goals(vals.get("home_goals")),
                away_goals=_goals(vals.get("away_goals")),
                status=str(vals["status"]),
            ))
        return out
