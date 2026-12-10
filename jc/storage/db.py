"""SQLite 存储层。纯标准库 sqlite3，库文件单文件可携带。"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

from ..models import Match, MatchResult, Odds3Way, XgMatch

SCHEMA = """
CREATE TABLE IF NOT EXISTS matches(
    match_id TEXT PRIMARY KEY,
    match_num TEXT NOT NULL,
    league TEXT NOT NULL,
    league_id INTEGER,
    home TEXT NOT NULL,
    away TEXT NOT NULL,
    home_rank INTEGER,
    away_rank INTEGER,
    match_time TEXT NOT NULL,
    single_sellable INTEGER,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS odds_snapshots(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    match_id TEXT NOT NULL,
    ts TEXT NOT NULL,
    odds_win REAL NOT NULL,
    odds_draw REAL NOT NULL,
    odds_lose REAL NOT NULL,
    goal_line TEXT,
    hhad_win REAL, hhad_draw REAL, hhad_lose REAL,
    UNIQUE(match_id, ts)
);

CREATE TABLE IF NOT EXISTS match_results(
    match_id TEXT PRIMARY KEY,
    score TEXT NOT NULL,
    outcome TEXT NOT NULL,
    settled_at TEXT NOT NULL,
    half_score TEXT NULL,
    closing_win REAL NULL,
    closing_draw REAL NULL,
    closing_lose REAL NULL
);

CREATE TABLE IF NOT EXISTS signals(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    match_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    side TEXT NOT NULL,
    strength REAL NOT NULL,
    detail TEXT NOT NULL,
    basis_ts TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS recommendations(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL,
    style TEXT NOT NULL,
    portfolio_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS bet_outcomes(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    recommendation_id INTEGER NOT NULL REFERENCES recommendations(id),
    match_id TEXT NOT NULL,
    legs_json TEXT NOT NULL,
    stake_bets INTEGER NOT NULL,
    result TEXT NOT NULL DEFAULT 'pending',
    payout REAL,
    settled_at TEXT
);

CREATE TABLE IF NOT EXISTS collector_state(
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ref_matches(
    jc_match_id TEXT PRIMARY KEY,      -- 我们的 match_id（体彩 matchId）
    dqd_id TEXT NOT NULL UNIQUE,       -- 懂球帝比赛ID
    tag TEXT, league TEXT, home TEXT, away TEXT,
    mapped_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ref_odds(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dqd_id TEXT NOT NULL,
    bookmaker TEXT NOT NULL,           -- 公司名或 平均值/最高/最低
    cid TEXT NULL,
    stage TEXT NOT NULL,               -- begin / now（now 随 ts 推进留轨迹）
    odds_win REAL NOT NULL, odds_draw REAL NOT NULL, odds_lose REAL NOT NULL,
    ts TEXT NULL,
    kelly_win REAL NULL, kelly_draw REAL NULL, kelly_lose REAL NULL,
    fetched_at TEXT NOT NULL,
    UNIQUE(dqd_id, bookmaker, stage, ts)
);

CREATE TABLE IF NOT EXISTS xg_matches(
    dqd_match_id TEXT PRIMARY KEY,        -- 懂球帝比赛ID（长ID形态，如 54483581）
    league TEXT NOT NULL,                 -- 英超/西甲/意甲/德甲/法甲
    competition_id INTEGER NOT NULL,     -- 懂球帝 competition_id（英超4/西甲3/德甲5/意甲9/法甲12）
    season TEXT NOT NULL,                 -- "2026/2027"
    gameweek INTEGER,
    kickoff TEXT NOT NULL,                -- 开赛时间（北京时间，与 matches.match_time 同口径）
    home_team_id INTEGER NOT NULL,        -- 懂球帝球队ID（短ID）
    away_team_id INTEGER NOT NULL,
    home_name TEXT, away_name TEXT,
    status TEXT NOT NULL,                 -- Played / Fixture / ...
    home_goals INTEGER, away_goals INTEGER,
    home_xg REAL, away_xg REAL,           -- NULL = 尚无 xG（未完赛或未覆盖），不是 0
    fetched_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_xg_matches_kickoff ON xg_matches(kickoff);
"""


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


class DB:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.path))
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self._migrate()
        self.conn.commit()

    def _migrate(self) -> None:
        """轻量迁移：老库补列/补索引（按版本逐项幂等）。"""
        sig_cols = {r[1] for r in self.conn.execute("PRAGMA table_info(signals)")}
        if "basis_ts" not in sig_cols:
            self.conn.execute("ALTER TABLE signals ADD COLUMN basis_ts TEXT")
            self.conn.execute(
                "UPDATE signals SET basis_ts=created_at WHERE basis_ts IS NULL")
        self.conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_signals "
            "ON signals(match_id, kind, side, basis_ts)")
        # v0.3: match_results 增加半场比分与收盘赔率
        mr_cols = {r[1] for r in self.conn.execute("PRAGMA table_info(match_results)")}
        for col, ddl in (("half_score", "TEXT"), ("closing_win", "REAL"),
                         ("closing_draw", "REAL"), ("closing_lose", "REAL")):
            if col not in mr_cols:
                self.conn.execute(f"ALTER TABLE match_results ADD COLUMN {col} {ddl}")

    def close(self) -> None:
        self.conn.close()

    def backup_to(self, dest: Path | str) -> Path:
        """在线安全备份（sqlite backup API）：不锁库、不中断采集，得到一致性副本。"""
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        target = sqlite3.connect(str(dest))
        try:
            self.conn.backup(target)
        finally:
            target.close()
        return dest

    # ---------- 场次 ----------
    def upsert_match(self, m: Match) -> None:
        now = _now_iso()
        self.conn.execute(
            """
            INSERT INTO matches(match_id, match_num, league, league_id, home, away,
                                home_rank, away_rank, match_time, single_sellable,
                                status, created_at, updated_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(match_id) DO UPDATE SET
                match_num=excluded.match_num, league=excluded.league,
                league_id=excluded.league_id, home=excluded.home, away=excluded.away,
                home_rank=excluded.home_rank, away_rank=excluded.away_rank,
                match_time=excluded.match_time,
                single_sellable=excluded.single_sellable,
                status=excluded.status, updated_at=excluded.updated_at
            """,
            (m.match_id, m.match_num, m.league, m.league_id, m.home, m.away,
             m.home_rank, m.away_rank, m.match_time.isoformat(timespec="seconds"),
             None if m.single_sellable is None else int(m.single_sellable),
             m.status, now, now),
        )
        self.conn.commit()

    def _row_to_match(self, r: sqlite3.Row) -> Match:
        return Match(
            match_id=r["match_id"],
            match_num=r["match_num"],
            league=r["league"],
            league_id=r["league_id"],
            home=r["home"],
            away=r["away"],
            home_rank=r["home_rank"],
            away_rank=r["away_rank"],
            match_time=datetime.fromisoformat(r["match_time"]),
            single_sellable=None if r["single_sellable"] is None else bool(r["single_sellable"]),
            status=r["status"],
        )

    def get_match(self, match_id: str) -> Match | None:
        r = self.conn.execute(
            "SELECT * FROM matches WHERE match_id=?", (match_id,)).fetchone()
        return self._row_to_match(r) if r else None

    def get_matches(self, dates: list[str] | None = None, leagues: list[str] | None = None,
                    status: str | None = None) -> list[Match]:
        sql, args = "SELECT * FROM matches WHERE 1=1", []
        if dates:
            sql += f" AND substr(match_time,1,10) IN ({','.join('?' * len(dates))})"
            args += dates
        if leagues:
            sql += f" AND league IN ({','.join('?' * len(leagues))})"
            args += leagues
        if status:
            sql += " AND status=?"
            args.append(status)
        sql += " ORDER BY match_time, match_num"
        return [self._row_to_match(r) for r in self.conn.execute(sql, args)]

    def match_ids(self) -> set[str]:
        return {r["match_id"] for r in
                self.conn.execute("SELECT match_id FROM matches")}

    # ---------- 调度状态 ----------
    def get_state_dt(self, key: str) -> datetime | None:
        r = self.conn.execute(
            "SELECT value FROM collector_state WHERE key=?", (key,)).fetchone()
        if r is None:
            return None
        try:
            return datetime.fromisoformat(r["value"])
        except ValueError:
            return None

    def set_state(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO collector_state(key, value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value))
        self.conn.commit()

    # ---------- 赔率快照 ----------
    def add_odds(self, o: Odds3Way) -> int:
        """幂等追加（UNIQUE(match_id, ts)）；返回实际新增行数 0/1。"""
        cur = self.conn.execute(
            """
            INSERT OR IGNORE INTO odds_snapshots(
                match_id, ts, odds_win, odds_draw, odds_lose,
                goal_line, hhad_win, hhad_draw, hhad_lose)
            VALUES(?,?,?,?,?,?,?,?,?)
            """,
            (o.match_id, o.ts.isoformat(timespec="seconds"), o.win, o.draw, o.lose,
             o.goal_line, o.hhad_win, o.hhad_draw, o.hhad_lose),
        )
        self.conn.commit()
        return cur.rowcount

    def _row_to_odds(self, r: sqlite3.Row) -> Odds3Way:
        return Odds3Way(
            match_id=r["match_id"],
            ts=datetime.fromisoformat(r["ts"]),
            win=r["odds_win"], draw=r["odds_draw"], lose=r["odds_lose"],
            goal_line=r["goal_line"],
            hhad_win=r["hhad_win"], hhad_draw=r["hhad_draw"], hhad_lose=r["hhad_lose"],
        )

    def get_odds_history(self, match_id: str) -> list[Odds3Way]:
        rows = self.conn.execute(
            "SELECT * FROM odds_snapshots WHERE match_id=? ORDER BY ts", (match_id,)
        ).fetchall()
        return [self._row_to_odds(r) for r in rows]

    def latest_odds(self, match_id: str) -> Odds3Way | None:
        r = self.conn.execute(
            "SELECT * FROM odds_snapshots WHERE match_id=? ORDER BY ts DESC LIMIT 1",
            (match_id,)).fetchone()
        return self._row_to_odds(r) if r else None

    def snapshot_count(self, match_id: str) -> int:
        r = self.conn.execute(
            "SELECT COUNT(*) AS c FROM odds_snapshots WHERE match_id=?",
            (match_id,)).fetchone()
        return int(r["c"])

    # ---------- 赛果 ----------
    def save_match_result(self, r: MatchResult) -> None:
        self.conn.execute(
            """
            INSERT INTO match_results(match_id, score, outcome, settled_at,
                                      half_score, closing_win, closing_draw, closing_lose)
            VALUES(?,?,?,?,?,?,?,?)
            ON CONFLICT(match_id) DO UPDATE SET
                score=excluded.score, outcome=excluded.outcome,
                settled_at=excluded.settled_at, half_score=excluded.half_score,
                closing_win=excluded.closing_win,
                closing_draw=excluded.closing_draw,
                closing_lose=excluded.closing_lose
            """,
            (r.match_id, r.score, r.outcome, _now_iso(),
             r.half_score, r.closing_win, r.closing_draw, r.closing_lose),
        )
        self.conn.commit()

    def get_result(self, match_id: str) -> MatchResult | None:
        r = self.conn.execute(
            "SELECT * FROM match_results WHERE match_id=?", (match_id,)).fetchone()
        if r is None:
            return None
        return MatchResult(
            match_id=r["match_id"], score=r["score"], outcome=r["outcome"],
            half_score=r["half_score"],
            closing_win=r["closing_win"], closing_draw=r["closing_draw"],
            closing_lose=r["closing_lose"],
        )

    def matches_without_result(self, before: datetime) -> list[Match]:
        """已开赛（早于 before）且尚无赛果的场次——结算候选。"""
        rows = self.conn.execute(
            """
            SELECT m.* FROM matches m
            LEFT JOIN match_results r ON r.match_id = m.match_id
            WHERE r.match_id IS NULL AND m.match_time < ?
            ORDER BY m.match_time
            """,
            (before.isoformat(timespec="seconds"),),
        ).fetchall()
        return [self._row_to_match(r) for r in rows]

    def set_match_status(self, match_id: str, status: str) -> bool:
        cur = self.conn.execute(
            "UPDATE matches SET status=?, updated_at=? WHERE match_id=?",
            (status, _now_iso(), match_id))
        self.conn.commit()
        return cur.rowcount > 0

    # ---------- 懂球帝参考源（P2）----------
    def upsert_ref_match(self, jc_match_id: str, dqd_id: str, tag: str,
                         league: str, home: str, away: str) -> None:
        self.conn.execute(
            """
            INSERT INTO ref_matches(jc_match_id, dqd_id, tag, league, home, away, mapped_at)
            VALUES(?,?,?,?,?,?,?)
            ON CONFLICT(jc_match_id) DO UPDATE SET
                dqd_id=excluded.dqd_id, tag=excluded.tag, league=excluded.league,
                home=excluded.home, away=excluded.away, mapped_at=excluded.mapped_at
            """,
            (jc_match_id, dqd_id, tag, league, home, away, _now_iso()),
        )
        self.conn.commit()

    def get_ref_dqd_id(self, jc_match_id: str) -> str | None:
        r = self.conn.execute(
            "SELECT dqd_id FROM ref_matches WHERE jc_match_id=?",
            (jc_match_id,)).fetchone()
        return r["dqd_id"] if r else None

    def add_ref_odds(self, row) -> int:
        """幂等追加（UNIQUE(dqd_id,bookmaker,stage,ts)）；返回实际新增 0/1。"""
        cur = self.conn.execute(
            """
            INSERT OR IGNORE INTO ref_odds(dqd_id, bookmaker, cid, stage,
                odds_win, odds_draw, odds_lose, ts,
                kelly_win, kelly_draw, kelly_lose, fetched_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (row.dqd_id, row.bookmaker, row.cid, row.stage,
             row.win, row.draw, row.lose, row.ts,
             row.kelly_win, row.kelly_draw, row.kelly_lose, _now_iso()),
        )
        self.conn.commit()
        return cur.rowcount

    def ref_odds_count(self) -> int:
        return int(self.conn.execute(
            "SELECT COUNT(*) AS c FROM ref_odds").fetchone()["c"])

    # ---------- xG 数据（v0.4）----------
    # 判定"内容未变"的比较字段（不含 fetched_at）
    _XG_SAME_FIELDS = ("league", "competition_id", "season", "gameweek", "kickoff",
                       "home_team_id", "away_team_id", "home_name", "away_name",
                       "status", "home_goals", "away_goals", "home_xg", "away_xg")

    def upsert_xg_match(self, x: XgMatch) -> str:
        """插入或刷新一场比赛的身份与 xG（幂等）。返回 "inserted" / "updated" / "same"。"""
        old = self.get_xg_match(x.dqd_match_id)
        if old is not None and all(getattr(old, f) == getattr(x, f) for f in DB._XG_SAME_FIELDS):
            return "same"
        self.conn.execute(
            """
            INSERT INTO xg_matches(dqd_match_id, league, competition_id, season, gameweek, kickoff,
                                   home_team_id, away_team_id, home_name, away_name, status,
                                   home_goals, away_goals, home_xg, away_xg, fetched_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(dqd_match_id) DO UPDATE SET
                league=excluded.league, competition_id=excluded.competition_id, season=excluded.season,
                gameweek=excluded.gameweek, kickoff=excluded.kickoff,
                home_team_id=excluded.home_team_id, away_team_id=excluded.away_team_id,
                home_name=excluded.home_name, away_name=excluded.away_name, status=excluded.status,
                home_goals=excluded.home_goals, away_goals=excluded.away_goals,
                home_xg=excluded.home_xg, away_xg=excluded.away_xg, fetched_at=excluded.fetched_at
            """,
            (x.dqd_match_id, x.league, x.competition_id, x.season, x.gameweek,
             x.kickoff.isoformat(timespec="seconds"), x.home_team_id, x.away_team_id,
             x.home_name, x.away_name, x.status, x.home_goals, x.away_goals,
             x.home_xg, x.away_xg, _now_iso()),
        )
        self.conn.commit()
        return "updated" if old is not None else "inserted"

    def _row_to_xg(self, r) -> XgMatch:
        return XgMatch(
            dqd_match_id=r["dqd_match_id"], league=r["league"],
            competition_id=r["competition_id"], season=r["season"],
            gameweek=r["gameweek"], kickoff=datetime.fromisoformat(r["kickoff"]),
            home_team_id=r["home_team_id"], away_team_id=r["away_team_id"],
            home_name=r["home_name"] or "", away_name=r["away_name"] or "",
            status=r["status"], home_goals=r["home_goals"], away_goals=r["away_goals"],
            home_xg=r["home_xg"], away_xg=r["away_xg"],
        )

    def get_xg_match(self, dqd_match_id) -> XgMatch | None:
        r = self.conn.execute("SELECT * FROM xg_matches WHERE dqd_match_id=?",
                              (str(dqd_match_id),)).fetchone()
        return self._row_to_xg(r) if r else None

    def get_xg_matches(self, before: datetime | None = None, competitions=None,
                       with_xg_only: bool = False, played_only: bool = False) -> list[XgMatch]:
        """按条件取 xG 场次（按开赛时间升序）。before = 只取此时刻之前开赛的。"""
        sql, args = "SELECT * FROM xg_matches WHERE 1=1", []
        if before is not None:
            sql += " AND kickoff < ?"
            args.append(before.isoformat(timespec="seconds"))
        if competitions:
            sql += f" AND competition_id IN ({','.join('?' * len(competitions))})"
            args += list(competitions)
        if with_xg_only:
            sql += " AND home_xg IS NOT NULL AND away_xg IS NOT NULL"
        if played_only:
            sql += " AND status = 'Played'"
        sql += " ORDER BY kickoff, dqd_match_id"
        return [self._row_to_xg(r) for r in self.conn.execute(sql, args)]

    def xg_team_ids(self) -> set[int]:
        rows = self.conn.execute(
            "SELECT home_team_id AS t FROM xg_matches "
            "UNION SELECT away_team_id FROM xg_matches").fetchall()
        return {r["t"] for r in rows}

    def xg_team_names(self) -> dict[int, str]:
        """球队ID → 名称（取自 xg_matches 两侧；以懂球帝名称为准）。"""
        rows = self.conn.execute(
            "SELECT home_team_id AS t, home_name AS n FROM xg_matches "
            "UNION SELECT away_team_id, away_name FROM xg_matches").fetchall()
        return {r["t"]: r["n"] for r in rows if r["n"]}

    def xg_count(self, with_xg: bool = False) -> int:
        sql = "SELECT COUNT(*) AS c FROM xg_matches"
        if with_xg:
            sql += " WHERE home_xg IS NOT NULL AND away_xg IS NOT NULL"
        return int(self.conn.execute(sql).fetchone()["c"])

    def latest_xg_season(self) -> str | None:
        r = self.conn.execute(
            "SELECT season FROM xg_matches WHERE season != '' "
            "ORDER BY kickoff DESC LIMIT 1").fetchone()
        return r["season"] if r else None

    # ---------- 信号 ----------
    def add_signal(self, match_id: str, kind: str, side: str,
                   strength: float, detail: str, basis_ts: str) -> int:
        """幂等追加（UNIQUE(match_id,kind,side,basis_ts)）；返回实际新增 0/1。

        basis_ts = 计算信号所依据的最新赔率快照时间戳：赔率再变时
        同类信号会以新 basis_ts 留下演变记录，重复计算不产生重复行。
        """
        cur = self.conn.execute(
            "INSERT OR IGNORE INTO signals(match_id, kind, side, strength,"
            " detail, basis_ts, created_at) VALUES(?,?,?,?,?,?,?)",
            (match_id, kind, side, strength, detail, basis_ts, _now_iso()),
        )
        self.conn.commit()
        return cur.rowcount

    def count_signals(self, match_id: str | None = None) -> int:
        if match_id is None:
            r = self.conn.execute("SELECT COUNT(*) AS c FROM signals").fetchone()
        else:
            r = self.conn.execute(
                "SELECT COUNT(*) AS c FROM signals WHERE match_id=?",
                (match_id,)).fetchone()
        return int(r["c"])
