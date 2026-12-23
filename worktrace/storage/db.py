"""Thread-safe SQLite WAL + FTS5 storage layer for WorkTrace."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

_CJK_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf\uf900-\ufaff]")

# Mapping from table name -> (timestamp column, search_index source_type)
_TABLE_META: dict[str, tuple[str, Optional[str]]] = {
    "window_events": ("started_at", "window"),
    "screen_ocr_records": ("captured_at", "screen_ocr"),
    "input_buffers": ("started_at", "input_buffer"),
    "clipboard_events": ("captured_at", "clipboard"),
    "ai_sessions": ("updated_at", "ai_session"),
    "im_activities": ("timestamp", "im_activity"),
    "git_and_file_events": ("timestamp", "git_file"),
    "work_cards": ("date", "work_card"),
    "saved_reports": ("report_date", "saved_report"),
}

_RAW_TABLES = [
    "window_events",
    "screen_ocr_records",
    "input_buffers",
    "clipboard_events",
    "git_and_file_events",
]

_SOURCE_ALIASES: dict[str, str] = {
    "window": "window",
    "ocr": "screen_ocr",
    "screen_ocr": "screen_ocr",
    "input": "input_buffer",
    "input_buffer": "input_buffer",
    "clipboard": "clipboard",
    "ai": "ai_session",
    "ai_session": "ai_session",
    "im": "im_activity",
    "feishu": "im_activity",
    "im_activity": "im_activity",
    "git": "git_file",
    "file": "git_file",
    "git_file": "git_file",
    "card": "work_card",
    "work_card": "work_card",
    "report": "saved_report",
    "saved_report": "saved_report",
}

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS window_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    ended_at TEXT NOT NULL,
    duration_sec REAL NOT NULL DEFAULT 0.0,
    process_name TEXT NOT NULL DEFAULT '',
    app_name TEXT NOT NULL DEFAULT '',
    window_title TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT 'other',
    is_afk INTEGER NOT NULL DEFAULT 0,
    project_hint TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_window_events_started_at ON window_events(started_at);

CREATE TABLE IF NOT EXISTS screen_ocr_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    captured_at TEXT NOT NULL,
    process_name TEXT NOT NULL DEFAULT '',
    window_title TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    capture_method TEXT NOT NULL DEFAULT 'uia_semantic',
    frame_hash TEXT NOT NULL DEFAULT '',
    ocr_text TEXT NOT NULL DEFAULT '',
    char_count INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_screen_ocr_captured_at ON screen_ocr_records(captured_at);

CREATE TABLE IF NOT EXISTS input_buffers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    ended_at TEXT NOT NULL,
    process_name TEXT NOT NULL DEFAULT '',
    window_title TEXT NOT NULL DEFAULT '',
    text_content TEXT NOT NULL DEFAULT '',
    flush_reason TEXT NOT NULL DEFAULT 'idle'
);
CREATE INDEX IF NOT EXISTS idx_input_buffers_started_at ON input_buffers(started_at);

CREATE TABLE IF NOT EXISTS clipboard_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    captured_at TEXT NOT NULL,
    process_name TEXT NOT NULL DEFAULT '',
    window_title TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL DEFAULT '',
    content_hash TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_clipboard_captured_at ON clipboard_events(captured_at);
CREATE INDEX IF NOT EXISTS idx_clipboard_hash ON clipboard_events(content_hash);

CREATE TABLE IF NOT EXISTS ai_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tool TEXT NOT NULL,
    external_id TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    workspace_path TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT '',
    source_file TEXT NOT NULL DEFAULT '',
    file_mtime REAL NOT NULL DEFAULT 0.0,
    turn_count INTEGER NOT NULL DEFAULT 0,
    UNIQUE(tool, external_id)
);
CREATE INDEX IF NOT EXISTS idx_ai_sessions_source_file ON ai_sessions(source_file);
CREATE INDEX IF NOT EXISTS idx_ai_sessions_updated_at ON ai_sessions(updated_at);

CREATE TABLE IF NOT EXISTS ai_turns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES ai_sessions(id) ON DELETE CASCADE,
    turn_index INTEGER NOT NULL,
    timestamp TEXT NOT NULL DEFAULT '',
    user_prompt TEXT NOT NULL DEFAULT '',
    assistant_reply TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_ai_turns_session_id ON ai_turns(session_id);

CREATE TABLE IF NOT EXISTS im_activities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    ended_at TEXT NOT NULL DEFAULT '',
    duration_sec REAL NOT NULL DEFAULT 0.0,
    platform TEXT NOT NULL DEFAULT 'feishu',
    source_mode TEXT NOT NULL DEFAULT 'local_uia',
    category TEXT NOT NULL DEFAULT 'chat',
    peer_or_channel TEXT NOT NULL DEFAULT '',
    summary_text TEXT NOT NULL DEFAULT '',
    direction TEXT NOT NULL DEFAULT 'mixed',
    external_id TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_im_activities_timestamp ON im_activities(timestamp);
CREATE INDEX IF NOT EXISTS idx_im_activities_ext_id ON im_activities(platform, external_id);

CREATE TABLE IF NOT EXISTS git_and_file_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    event_type TEXT NOT NULL,
    repo_or_root TEXT NOT NULL DEFAULT '',
    branch TEXT NOT NULL DEFAULT '',
    commit_hash TEXT NOT NULL DEFAULT '',
    author TEXT NOT NULL DEFAULT '',
    title_or_path TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_git_file_timestamp ON git_and_file_events(timestamp);
CREATE INDEX IF NOT EXISTS idx_git_file_commit_hash ON git_and_file_events(commit_hash);

CREATE TABLE IF NOT EXISTS work_cards (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL,
    start_time TEXT NOT NULL DEFAULT '',
    end_time TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT '',
    project TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    key_outputs_json TEXT NOT NULL DEFAULT '[]',
    source_refs_json TEXT NOT NULL DEFAULT '[]',
    generated_by TEXT NOT NULL DEFAULT 'rule',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_work_cards_date ON work_cards(date);

CREATE TABLE IF NOT EXISTS saved_reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    report_type TEXT NOT NULL DEFAULT 'daily',
    report_date TEXT NOT NULL,
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'manual',
    style TEXT NOT NULL DEFAULT 'concise',
    model TEXT NOT NULL DEFAULT '',
    prompt_used TEXT NOT NULL DEFAULT '',
    markdown TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_saved_reports_type_date ON saved_reports(report_type, report_date);
CREATE INDEX IF NOT EXISTS idx_saved_reports_range ON saved_reports(start_date, end_date);

CREATE TABLE IF NOT EXISTS app_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS search_index USING fts5(
    source_type,
    source_id UNINDEXED,
    timestamp UNINDEXED,
    title,
    body,
    metadata_json UNINDEXED,
    tokenize='unicode61'
);
"""


_NOISE_SIGNAL_PROCESSES: tuple[str, ...] = (
    "snipaste.exe",
    "explorer.exe",
    "searchhost.exe",
    "worktrace.exe",
    "shellexperiencehost.exe",
    "lockapp.exe",
    "startmenuexperiencehost.exe",
    "textinputhost.exe",
    "applicationframehost.exe",
)
_HHMM_RE = re.compile(r"^(\d{1,2}):(\d{2})$")


def _later_hhmm(old_val: str, new_val: str) -> str:
    old_s = (old_val or "").strip()
    new_s = (new_val or "").strip()
    if not new_s:
        return old_s
    if not old_s:
        return new_s
    m_old = _HHMM_RE.match(old_s)
    m_new = _HHMM_RE.match(new_s)
    if m_old and m_new:
        old_min = int(m_old.group(1)) * 60 + int(m_old.group(2))
        new_min = int(m_new.group(1)) * 60 + int(m_new.group(2))
        return new_s if new_min >= old_min else old_s
    return new_s if new_s >= old_s else old_s


def _parse_iso(ts: str) -> Optional[datetime]:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def _normalize_date_bound(bound: Optional[str], end_of_day: bool = False) -> Optional[str]:
    if not bound:
        return None
    s = bound.strip()
    if len(s) == 10 and s[4] == "-" and s[7] == "-":
        return f"{s}T23:59:59.999999" if end_of_day else f"{s}T00:00:00"
    return s


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _build_fts_query(query: str) -> Optional[str]:
    tokens = [t.strip() for t in re.split(r"\s+", query.strip()) if t.strip()]
    if not tokens:
        return None
    escaped = ['"' + tok.replace('"', '""') + '"' for tok in tokens]
    return " AND ".join(escaped)


class WorkTraceDB:
    """Thread-safe SQLite WAL + FTS5 database for WorkTrace."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._write_lock = threading.RLock()
        self._local = threading.local()
        self._connections: list[sqlite3.Connection] = []
        self._conn_lock = threading.Lock()
        self._init_schema()

    def _get_conn(self) -> sqlite3.Connection:
        conn: Optional[sqlite3.Connection] = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(
                str(self.db_path),
                check_same_thread=False,
                timeout=10.0,
            )
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA foreign_keys=ON;")
            conn.execute("PRAGMA busy_timeout=5000;")
            self._local.conn = conn
            with self._conn_lock:
                self._connections.append(conn)
        return conn

    def _init_schema(self) -> None:
        with self._write_lock:
            conn = self._get_conn()
            conn.executescript(_SCHEMA_SQL)
            conn.commit()

    def close(self) -> None:
        """Best-effort WAL checkpoint then close all open SQLite connections."""
        with self._write_lock:
            with self._conn_lock:
                if self._connections:
                    try:
                        self._connections[0].execute("PRAGMA wal_checkpoint(TRUNCATE);")
                    except sqlite3.Error:
                        pass
                for conn in self._connections:
                    try:
                        conn.close()
                    except sqlite3.Error:
                        pass
                self._connections.clear()
            if hasattr(self._local, "conn"):
                delattr(self._local, "conn")

    def _upsert_search_index(
        self,
        conn: sqlite3.Connection,
        source_type: str,
        source_id: int,
        timestamp: str,
        title: str,
        body: str,
        metadata: Optional[dict[str, Any]] = None,
    ) -> None:
        conn.execute(
            "DELETE FROM search_index WHERE source_type = ? AND source_id = ?",
            (source_type, source_id),
        )
        conn.execute(
            """
            INSERT INTO search_index (source_type, source_id, timestamp, title, body, metadata_json)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                source_type,
                source_id,
                timestamp,
                title or "",
                body or "",
                json.dumps(metadata or {}, ensure_ascii=False),
            ),
        )

    # ------------------------------------------------------------------
    # Window events (ActivityWatch-style heartbeat merging)
    # ------------------------------------------------------------------
    def upsert_window_heartbeat(
        self,
        timestamp: str,
        process_name: str,
        app_name: str = "",
        window_title: str = "",
        url: str = "",
        category: str = "other",
        is_afk: bool = False,
        project_hint: str = "",
        heartbeat_gap_sec: float = 30.0,
    ) -> int:
        """Insert or merge a consecutive identical window heartbeat."""
        afk_int = 1 if is_afk else 0
        with self._write_lock:
            conn = self._get_conn()
            last = conn.execute(
                "SELECT * FROM window_events ORDER BY id DESC LIMIT 1"
            ).fetchone()

            if last is not None:
                last_end_dt = _parse_iso(last["ended_at"])
                cur_dt = _parse_iso(timestamp)
                start_dt = _parse_iso(last["started_at"])
                same_window = (
                    last["process_name"] == process_name
                    and last["window_title"] == window_title
                    and last["url"] == url
                    and last["is_afk"] == afk_int
                )
                if last_end_dt and cur_dt and start_dt:
                    gap = (cur_dt - last_end_dt).total_seconds()
                    if same_window and -2.0 <= gap <= heartbeat_gap_sec:
                        new_end_dt = max(last_end_dt, cur_dt)
                        new_ended_at = (
                            timestamp if cur_dt >= last_end_dt else last["ended_at"]
                        )
                        duration = max(0.0, (new_end_dt - start_dt).total_seconds())
                        conn.execute(
                            """
                            UPDATE window_events
                            SET ended_at = ?,
                                duration_sec = ?,
                                app_name = CASE WHEN app_name = '' THEN ? ELSE app_name END,
                                category = CASE WHEN category = 'other' THEN ? ELSE category END,
                                project_hint = CASE WHEN project_hint = '' THEN ? ELSE project_hint END
                            WHERE id = ?
                            """,
                            (
                                new_ended_at,
                                duration,
                                app_name,
                                category,
                                project_hint,
                                last["id"],
                            ),
                        )
                        eff_app = last["app_name"] or app_name
                        eff_cat = category if last["category"] == "other" else last["category"]
                        eff_proj = last["project_hint"] or project_hint
                        self._upsert_search_index(
                            conn,
                            source_type="window",
                            source_id=int(last["id"]),
                            timestamp=last["started_at"],
                            title=window_title or eff_app or process_name,
                            body=" ".join(
                                p for p in (eff_app, process_name, window_title, url, eff_proj) if p
                            ),
                            metadata={
                                "process_name": process_name,
                                "app_name": eff_app,
                                "category": eff_cat,
                                "url": url,
                                "is_afk": is_afk,
                                "project_hint": eff_proj,
                            },
                        )
                        conn.commit()
                        return int(last["id"])
                    if not same_window and 0.0 < gap <= heartbeat_gap_sec:
                        closed_duration = max(0.0, (cur_dt - start_dt).total_seconds())
                        conn.execute(
                            "UPDATE window_events SET ended_at = ?, duration_sec = ? WHERE id = ?",
                            (timestamp, closed_duration, last["id"]),
                        )

            cur = conn.execute(
                """
                INSERT INTO window_events (
                    started_at, ended_at, duration_sec, process_name, app_name,
                    window_title, url, category, is_afk, project_hint
                ) VALUES (?, ?, 0.0, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    timestamp,
                    timestamp,
                    process_name,
                    app_name,
                    window_title,
                    url,
                    category,
                    afk_int,
                    project_hint,
                ),
            )
            row_id = int(cur.lastrowid)
            self._upsert_search_index(
                conn,
                source_type="window",
                source_id=row_id,
                timestamp=timestamp,
                title=window_title or app_name or process_name,
                body=" ".join(
                    p for p in (app_name, process_name, window_title, url, project_hint) if p
                ),
                metadata={
                    "process_name": process_name,
                    "app_name": app_name,
                    "category": category,
                    "url": url,
                    "is_afk": is_afk,
                    "project_hint": project_hint,
                },
            )
            conn.commit()
            return row_id

    def backfill_afk_window(
        self,
        *,
        before_id: int,
        now_iso: str,
        idle_sec: float,
        afk_threshold_sec: float,
        heartbeat_gap_sec: float = 30.0,
    ) -> int:
        """Reclassify trailing active wait-window events before ``before_id`` to AFK.

        Bounded by ``min(idle_sec, afk_threshold_sec)``, local day boundary of ``now_iso``,
        and any sleep gap ``> heartbeat_gap_sec``.
        """
        now_dt = _parse_iso(now_iso)
        window_sec = min(max(0.0, float(idle_sec or 0.0)), max(0.0, float(afk_threshold_sec or 0.0)))
        if now_dt is None or window_sec <= 0.0 or before_id <= 0:
            return 0

        day_start = now_dt.replace(hour=0, minute=0, second=0, microsecond=0)
        cutoff = max(now_dt - timedelta(seconds=window_sec), day_start)
        cutoff_iso = cutoff.isoformat()
        gap_limit = max(0.0, float(heartbeat_gap_sec or 30.0))

        affected = 0
        with self._write_lock:
            conn = self._get_conn()
            rows = conn.execute(
                "SELECT * FROM window_events WHERE id < ? ORDER BY id DESC LIMIT 100",
                (int(before_id),),
            ).fetchall()

            cursor_dt = now_dt
            for row in rows:
                if row["is_afk"]:
                    break
                ev_start = _parse_iso(row["started_at"])
                ev_end = _parse_iso(row["ended_at"])
                if ev_start is None or ev_end is None:
                    break
                if (cursor_dt - ev_end).total_seconds() > gap_limit:
                    break
                if ev_end <= cutoff:
                    break

                if ev_start >= cutoff:
                    conn.execute(
                        "UPDATE window_events SET is_afk = 1, category = 'afk' WHERE id = ?",
                        (row["id"],),
                    )
                    affected += 1
                    cursor_dt = ev_start
                else:
                    # Straddles cutoff: keep [ev_start, cutoff] active, split [cutoff, ev_end] to AFK.
                    active_dur = max(0.0, (cutoff - ev_start).total_seconds())
                    afk_dur = max(0.0, (ev_end - cutoff).total_seconds())
                    conn.execute(
                        "UPDATE window_events SET ended_at = ?, duration_sec = ? WHERE id = ?",
                        (cutoff_iso, active_dur, row["id"]),
                    )
                    conn.execute(
                        """
                        INSERT INTO window_events (
                            started_at, ended_at, duration_sec, process_name, app_name,
                            window_title, url, category, is_afk, project_hint
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, 'afk', 1, ?)
                        """,
                        (
                            cutoff_iso,
                            row["ended_at"],
                            afk_dur,
                            row["process_name"],
                            row["app_name"],
                            row["window_title"],
                            row["url"],
                            row["project_hint"],
                        ),
                    )
                    affected += 1
                    break

            if affected > 0:
                conn.commit()
        return affected

    # ------------------------------------------------------------------
    # OCR / UIA semantic records
    # ------------------------------------------------------------------
    def insert_ocr_record(
        self,
        captured_at: str,
        process_name: str,
        window_title: str,
        ocr_text: str,
        capture_method: str = "uia_semantic",
        url: str = "",
        frame_hash: str = "",
    ) -> int:
        char_count = len(ocr_text)
        with self._write_lock:
            conn = self._get_conn()
            cur = conn.execute(
                """
                INSERT INTO screen_ocr_records (
                    captured_at, process_name, window_title, url,
                    capture_method, frame_hash, ocr_text, char_count
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    captured_at,
                    process_name,
                    window_title,
                    url,
                    capture_method,
                    frame_hash,
                    ocr_text,
                    char_count,
                ),
            )
            row_id = int(cur.lastrowid)
            self._upsert_search_index(
                conn,
                source_type="screen_ocr",
                source_id=row_id,
                timestamp=captured_at,
                title=f"{process_name} - {window_title}".strip(" -"),
                body=ocr_text,
                metadata={
                    "process_name": process_name,
                    "capture_method": capture_method,
                    "url": url,
                },
            )
            conn.commit()
            return row_id

    # ------------------------------------------------------------------
    # Input buffers
    # ------------------------------------------------------------------
    def insert_input_buffer(
        self,
        started_at: str,
        ended_at: str,
        process_name: str,
        window_title: str,
        text_content: str,
        flush_reason: str = "idle",
    ) -> int:
        with self._write_lock:
            conn = self._get_conn()
            cur = conn.execute(
                """
                INSERT INTO input_buffers (
                    started_at, ended_at, process_name, window_title,
                    text_content, flush_reason
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    started_at,
                    ended_at,
                    process_name,
                    window_title,
                    text_content,
                    flush_reason,
                ),
            )
            row_id = int(cur.lastrowid)
            self._upsert_search_index(
                conn,
                source_type="input_buffer",
                source_id=row_id,
                timestamp=ended_at or started_at,
                title=f"{process_name} - {window_title}".strip(" -"),
                body=text_content,
                metadata={"process_name": process_name, "flush_reason": flush_reason},
            )
            conn.commit()
            return row_id

    # ------------------------------------------------------------------
    # Clipboard events (dedup by recent content_hash)
    # ------------------------------------------------------------------
    def insert_clipboard_event(
        self,
        captured_at: str,
        process_name: str,
        window_title: str,
        content: str,
        content_hash: Optional[str] = None,
        dedup_window_sec: float = 300.0,
    ) -> Optional[int]:
        if not content:
            return None
        digest = content_hash or hashlib.sha256(content.encode("utf-8")).hexdigest()
        with self._write_lock:
            conn = self._get_conn()
            last = conn.execute(
                "SELECT id, captured_at, content_hash FROM clipboard_events ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if last is not None and last["content_hash"] == digest:
                last_dt = _parse_iso(last["captured_at"])
                cur_dt = _parse_iso(captured_at)
                if last_dt is None or cur_dt is None:
                    return None
                if abs((cur_dt - last_dt).total_seconds()) <= dedup_window_sec:
                    return None

            cur = conn.execute(
                """
                INSERT INTO clipboard_events (
                    captured_at, process_name, window_title, content, content_hash
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (captured_at, process_name, window_title, content, digest),
            )
            row_id = int(cur.lastrowid)
            self._upsert_search_index(
                conn,
                source_type="clipboard",
                source_id=row_id,
                timestamp=captured_at,
                title=f"Clipboard ({process_name})" if process_name else "Clipboard",
                body=content,
                metadata={"process_name": process_name, "window_title": window_title},
            )
            conn.commit()
            return row_id

    # ------------------------------------------------------------------
    # AI sessions & turns
    # ------------------------------------------------------------------
    def get_ai_session_mtime(self, source_file: str, tool: Optional[str] = None) -> Optional[float]:
        conn = self._get_conn()
        if tool is not None:
            row = conn.execute(
                "SELECT file_mtime FROM ai_sessions WHERE source_file = ? AND tool = ? LIMIT 1",
                (source_file, tool),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT file_mtime FROM ai_sessions WHERE source_file = ? LIMIT 1",
                (source_file,),
            ).fetchone()
        return float(row["file_mtime"]) if row is not None else None

    def list_ai_session_tools(self) -> list[str]:
        """Return sorted distinct non-empty tool identifiers stored in ``ai_sessions``."""
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT DISTINCT tool FROM ai_sessions WHERE tool != '' ORDER BY tool ASC"
        ).fetchall()
        return [str(r["tool"]) for r in rows]

    def upsert_ai_session(
        self,
        tool: str,
        external_id: str,
        title: str = "",
        workspace_path: str = "",
        started_at: str = "",
        updated_at: str = "",
        source_file: str = "",
        file_mtime: float = 0.0,
        turn_count: int = 0,
    ) -> int:
        with self._write_lock:
            conn = self._get_conn()
            existing = conn.execute(
                "SELECT id FROM ai_sessions WHERE tool = ? AND external_id = ?",
                (tool, external_id),
            ).fetchone()
            if existing is not None:
                session_id = int(existing["id"])
                conn.execute(
                    """
                    UPDATE ai_sessions
                    SET title = ?, workspace_path = ?, started_at = ?,
                        updated_at = ?, source_file = ?, file_mtime = ?, turn_count = ?
                    WHERE id = ?
                    """,
                    (
                        title,
                        workspace_path,
                        started_at,
                        updated_at,
                        source_file,
                        file_mtime,
                        turn_count,
                        session_id,
                    ),
                )
            else:
                cur = conn.execute(
                    """
                    INSERT INTO ai_sessions (
                        tool, external_id, title, workspace_path,
                        started_at, updated_at, source_file, file_mtime, turn_count
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        tool,
                        external_id,
                        title,
                        workspace_path,
                        started_at,
                        updated_at,
                        source_file,
                        file_mtime,
                        turn_count,
                    ),
                )
                session_id = int(cur.lastrowid)
            conn.commit()
            return session_id

    def replace_ai_turns(
        self, session_id: int, turns: list[dict[str, Any]]
    ) -> int:
        with self._write_lock:
            conn = self._get_conn()
            conn.execute("DELETE FROM ai_turns WHERE session_id = ?", (session_id,))
            for idx, turn in enumerate(turns):
                conn.execute(
                    """
                    INSERT INTO ai_turns (
                        session_id, turn_index, timestamp,
                        user_prompt, assistant_reply, model
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        session_id,
                        turn.get("turn_index", idx),
                        turn.get("timestamp", ""),
                        turn.get("user_prompt", ""),
                        turn.get("assistant_reply", ""),
                        turn.get("model", ""),
                    ),
                )
            conn.execute(
                "UPDATE ai_sessions SET turn_count = ? WHERE id = ?",
                (len(turns), session_id),
            )

            sess = conn.execute(
                "SELECT * FROM ai_sessions WHERE id = ?", (session_id,)
            ).fetchone()
            if sess is not None:
                body_parts = []
                for t in turns:
                    if t.get("user_prompt"):
                        body_parts.append(f"User: {t['user_prompt']}")
                    if t.get("assistant_reply"):
                        body_parts.append(f"Assistant: {t['assistant_reply']}")
                self._upsert_search_index(
                    conn,
                    source_type="ai_session",
                    source_id=session_id,
                    timestamp=sess["updated_at"] or sess["started_at"],
                    title=f"[{sess['tool']}] {sess['title']}".strip(),
                    body="\n".join(body_parts),
                    metadata={
                        "tool": sess["tool"],
                        "workspace_path": sess["workspace_path"],
                        "external_id": sess["external_id"],
                    },
                )
            conn.commit()
            return len(turns)

    # ------------------------------------------------------------------
    # IM & Mail activities
    # ------------------------------------------------------------------
    def insert_im_activity(
        self,
        timestamp: str,
        platform: str = "feishu",
        source_mode: str = "local_uia",
        category: str = "chat",
        peer_or_channel: str = "",
        summary_text: str = "",
        direction: str = "mixed",
        ended_at: str = "",
        duration_sec: float = 0.0,
        external_id: str = "",
    ) -> Optional[int]:
        with self._write_lock:
            conn = self._get_conn()
            if external_id:
                dup = conn.execute(
                    "SELECT id FROM im_activities WHERE platform = ? AND external_id = ? LIMIT 1",
                    (platform, external_id),
                ).fetchone()
                if dup is not None:
                    return None

            cur = conn.execute(
                """
                INSERT INTO im_activities (
                    timestamp, ended_at, duration_sec, platform, source_mode,
                    category, peer_or_channel, summary_text, direction, external_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    timestamp,
                    ended_at or timestamp,
                    duration_sec,
                    platform,
                    source_mode,
                    category,
                    peer_or_channel,
                    summary_text,
                    direction,
                    external_id,
                ),
            )
            row_id = int(cur.lastrowid)
            self._upsert_search_index(
                conn,
                source_type="im_activity",
                source_id=row_id,
                timestamp=timestamp,
                title=f"[{platform}/{category}] {peer_or_channel}".strip(),
                body=summary_text,
                metadata={
                    "platform": platform,
                    "source_mode": source_mode,
                    "category": category,
                    "direction": direction,
                },
            )
            conn.commit()
            return row_id

    # ------------------------------------------------------------------
    # Git & Workspace file events
    # ------------------------------------------------------------------
    def insert_git_or_file_event(
        self,
        timestamp: str,
        event_type: str,
        repo_or_root: str = "",
        branch: str = "",
        commit_hash: str = "",
        author: str = "",
        title_or_path: str = "",
        detail: str = "",
    ) -> Optional[int]:
        with self._write_lock:
            conn = self._get_conn()
            if event_type == "git_commit" and commit_hash:
                dup = conn.execute(
                    "SELECT id FROM git_and_file_events WHERE event_type = 'git_commit' AND commit_hash = ? LIMIT 1",
                    (commit_hash,),
                ).fetchone()
                if dup is not None:
                    return None

            cur = conn.execute(
                """
                INSERT INTO git_and_file_events (
                    timestamp, event_type, repo_or_root, branch,
                    commit_hash, author, title_or_path, detail
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    timestamp,
                    event_type,
                    repo_or_root,
                    branch,
                    commit_hash,
                    author,
                    title_or_path,
                    detail,
                ),
            )
            row_id = int(cur.lastrowid)
            self._upsert_search_index(
                conn,
                source_type="git_file",
                source_id=row_id,
                timestamp=timestamp,
                title=f"[{event_type}] {title_or_path}".strip(),
                body=f"{repo_or_root} {branch} {detail}".strip(),
                metadata={
                    "event_type": event_type,
                    "repo_or_root": repo_or_root,
                    "branch": branch,
                    "commit_hash": commit_hash,
                },
            )
            conn.commit()
            return row_id

    # ------------------------------------------------------------------
    # Work cards
    # ------------------------------------------------------------------
    def insert_work_card(
        self,
        date: str,
        start_time: str = "",
        end_time: str = "",
        title: str = "",
        category: str = "",
        project: str = "",
        summary: str = "",
        key_outputs: Optional[list[Any]] = None,
        source_refs: Optional[list[Any]] = None,
        generated_by: str = "rule",
        created_at: Optional[str] = None,
    ) -> int:
        ts = created_at or datetime.now(timezone.utc).isoformat()
        outputs_json = json.dumps(key_outputs or [], ensure_ascii=False)
        refs_json = json.dumps(source_refs or [], ensure_ascii=False)
        with self._write_lock:
            conn = self._get_conn()
            cur = conn.execute(
                """
                INSERT INTO work_cards (
                    date, start_time, end_time, title, category, project,
                    summary, key_outputs_json, source_refs_json, generated_by, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    date,
                    start_time,
                    end_time,
                    title,
                    category,
                    project,
                    summary,
                    outputs_json,
                    refs_json,
                    generated_by,
                    ts,
                ),
            )
            row_id = int(cur.lastrowid)
            self._upsert_search_index(
                conn,
                source_type="work_card",
                source_id=row_id,
                timestamp=f"{date}T{start_time}" if start_time else date,
                title=title,
                body=f"{project} {summary}".strip(),
                metadata={"category": category, "project": project, "generated_by": generated_by},
            )
            conn.commit()
            return row_id

    def update_work_card(
        self,
        card_id: int,
        *,
        end_time: Optional[str] = None,
        title: Optional[str] = None,
        category: Optional[str] = None,
        project: Optional[str] = None,
        summary: Optional[str] = None,
        key_outputs: Optional[list[Any]] = None,
    ) -> bool:
        """Update an existing non-manual work card in place and refresh its search_index entry.

        HARD GUARD: returns False and makes no changes if the card does not exist or has
        ``generated_by == 'manual'``.
        """
        with self._write_lock:
            conn = self._get_conn()
            row = conn.execute(
                "SELECT * FROM work_cards WHERE id = ?",
                (int(card_id),),
            ).fetchone()
            if row is None or str(row["generated_by"] or "") == "manual":
                return False

            new_end_time = _later_hhmm(str(row["end_time"] or ""), end_time or "")
            new_title = title if (title is not None and title.strip()) else str(row["title"] or "")
            new_category = (
                category if (category is not None and category.strip()) else str(row["category"] or "")
            )
            new_project = project if project is not None else str(row["project"] or "")
            new_summary = summary if summary is not None else str(row["summary"] or "")
            if key_outputs is not None:
                outputs_json = json.dumps(key_outputs, ensure_ascii=False)
            else:
                outputs_json = str(row["key_outputs_json"] or "[]")

            conn.execute(
                """
                UPDATE work_cards
                SET end_time = ?,
                    title = ?,
                    category = ?,
                    project = ?,
                    summary = ?,
                    key_outputs_json = ?
                WHERE id = ?
                """,
                (
                    new_end_time,
                    new_title,
                    new_category,
                    new_project,
                    new_summary,
                    outputs_json,
                    int(card_id),
                ),
            )
            date_val = str(row["date"] or "")
            start_val = str(row["start_time"] or "")
            self._upsert_search_index(
                conn,
                source_type="work_card",
                source_id=int(card_id),
                timestamp=f"{date_val}T{start_val}" if start_val else date_val,
                title=new_title,
                body=f"{new_project} {new_summary}".strip(),
                metadata={
                    "category": new_category,
                    "project": new_project,
                    "generated_by": str(row["generated_by"] or ""),
                },
            )
            conn.commit()
            return True

    def get_latest_ai_card_created_at(self, date: str) -> Optional[str]:
        """Return MAX(created_at) for LLM-generated work cards on ``date``."""
        target_date = (date or "").strip()[:10]
        if not target_date:
            return None
        conn = self._get_conn()
        row = conn.execute(
            "SELECT MAX(created_at) FROM work_cards WHERE date = ? AND generated_by LIKE 'llm%'",
            (target_date,),
        ).fetchone()
        if row is None or not row[0]:
            return None
        return str(row[0])

    # ------------------------------------------------------------------
    # Persistent key-value app_state
    # ------------------------------------------------------------------
    def get_state(self, key: str, default: Optional[str] = None) -> Optional[str]:
        """Read a persisted key from ``app_state``."""
        conn = self._get_conn()
        row = conn.execute(
            "SELECT value FROM app_state WHERE key = ?",
            (str(key),),
        ).fetchone()
        if row is None:
            return default
        return str(row["value"])

    def set_state(self, key: str, value: str) -> None:
        """Upsert a persisted key-value pair into ``app_state``."""
        now_iso = datetime.now().astimezone().isoformat()
        with self._write_lock:
            conn = self._get_conn()
            conn.execute(
                """
                INSERT INTO app_state (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                (str(key), str(value), now_iso),
            )
            conn.commit()

    def delete_work_cards_for_date(
        self,
        date: str,
        generated_by_prefix: Optional[str] = None,
    ) -> int:
        """Delete non-manual work_cards for ``date`` (optionally filtered by generated_by prefix) and their search_index rows.

        Manually logged cards (``generated_by = 'manual'``) are ALWAYS excluded so
        automated/bulk date replacement can never wipe them.
        """
        target_date = (date or "").strip()[:10]
        if not target_date:
            return 0
        with self._write_lock:
            conn = self._get_conn()
            if generated_by_prefix is not None:
                pat = f"{_escape_like(generated_by_prefix)}%"
                rows = conn.execute(
                    "SELECT id FROM work_cards WHERE date = ? AND generated_by LIKE ? ESCAPE '\\' AND generated_by != 'manual'",
                    (target_date, pat),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id FROM work_cards WHERE date = ? AND generated_by != 'manual'",
                    (target_date,),
                ).fetchall()
            ids = [int(r["id"]) for r in rows]
            if not ids:
                return 0
            placeholders = ",".join("?" for _ in ids)
            conn.execute(
                f"DELETE FROM search_index WHERE source_type = 'work_card' AND source_id IN ({placeholders})",
                ids,
            )
            cur = conn.execute(
                f"DELETE FROM work_cards WHERE id IN ({placeholders})",
                ids,
            )
            conn.commit()
            return int(cur.rowcount)

    # ------------------------------------------------------------------
    # Full-text search (FTS5 + CJK substring fallback)
    # ------------------------------------------------------------------
    def search(
        self,
        query: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        sources: Optional[list[str]] = None,
        limit: int = 30,
    ) -> list[dict[str, Any]]:
        """Search across all indexed activities with FTS5 + CJK substring fallback."""
        q = (query or "").strip()
        if not q:
            return []

        conn = self._get_conn()
        start_bound = _normalize_date_bound(start_date, end_of_day=False)
        end_bound = _normalize_date_bound(end_date, end_of_day=True)

        norm_sources: list[str] = []
        if sources:
            for src in sources:
                mapped = _SOURCE_ALIASES.get(src.strip().lower(), src.strip().lower())
                if mapped and mapped not in norm_sources:
                    norm_sources.append(mapped)

        def _base_filters() -> tuple[str, list[Any]]:
            clauses: list[str] = []
            params: list[Any] = []
            if start_bound:
                clauses.append("timestamp >= ?")
                params.append(start_bound)
            if end_bound:
                clauses.append("timestamp <= ?")
                params.append(end_bound)
            if norm_sources:
                placeholders = ",".join("?" for _ in norm_sources)
                clauses.append(f"source_type IN ({placeholders})")
                params.extend(norm_sources)
            return (" AND ".join(clauses), params)

        filter_sql, filter_params = _base_filters()
        results_by_key: dict[tuple[str, int], dict[str, Any]] = {}

        # 1. FTS5 search
        fts_query = _build_fts_query(q)
        if fts_query:
            sql = "SELECT source_type, source_id, timestamp, title, body, metadata_json FROM search_index WHERE search_index MATCH ?"
            params: list[Any] = [fts_query]
            if filter_sql:
                sql += f" AND {filter_sql}"
                params.extend(filter_params)
            sql += " ORDER BY timestamp DESC LIMIT ?"
            params.append(limit)
            try:
                for row in conn.execute(sql, params).fetchall():
                    key = (row["source_type"], int(row["source_id"]))
                    results_by_key[key] = self._format_search_row(row)
            except sqlite3.OperationalError:
                pass

        # 2. CJK / substring fallback when CJK characters are present or FTS5 returned < limit
        has_cjk = bool(_CJK_RE.search(q))
        if has_cjk or len(results_by_key) < limit:
            terms = [t.strip() for t in re.split(r"\s+", q) if t.strip()]
            like_clauses = []
            like_params: list[Any] = []
            for term in terms:
                pat = f"%{_escape_like(term)}%"
                like_clauses.append("(title LIKE ? ESCAPE '\\' OR body LIKE ? ESCAPE '\\')")
                like_params.extend([pat, pat])

            if like_clauses:
                sql = "SELECT source_type, source_id, timestamp, title, body, metadata_json FROM search_index WHERE "
                sql += " AND ".join(like_clauses)
                params = list(like_params)
                if filter_sql:
                    sql += f" AND {filter_sql}"
                    params.extend(filter_params)
                sql += " ORDER BY timestamp DESC LIMIT ?"
                params.append(limit)
                for row in conn.execute(sql, params).fetchall():
                    key = (row["source_type"], int(row["source_id"]))
                    if key not in results_by_key:
                        results_by_key[key] = self._format_search_row(row)

        ordered = sorted(
            results_by_key.values(),
            key=lambda item: item["timestamp"],
            reverse=True,
        )
        return ordered[:limit]

    @staticmethod
    def _format_search_row(row: sqlite3.Row) -> dict[str, Any]:
        try:
            metadata = json.loads(row["metadata_json"] or "{}")
        except json.JSONDecodeError:
            metadata = {}
        return {
            "source_type": row["source_type"],
            "source_id": int(row["source_id"]),
            "timestamp": row["timestamp"],
            "title": row["title"],
            "body": row["body"],
            "metadata": metadata,
        }

    # ------------------------------------------------------------------
    # Table query helpers
    # ------------------------------------------------------------------
    def _query_table(
        self,
        table: str,
        ts_col: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        extra_clauses: Optional[list[str]] = None,
        extra_params: Optional[list[Any]] = None,
        order_desc: bool = True,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clauses = list(extra_clauses or [])
        params = list(extra_params or [])
        start_bound = _normalize_date_bound(start_date, end_of_day=False)
        end_bound = _normalize_date_bound(end_date, end_of_day=True)
        if start_bound:
            clauses.append(f"{ts_col} >= ?")
            params.append(start_bound)
        if end_bound:
            clauses.append(f"{ts_col} <= ?")
            params.append(end_bound)

        sql = f"SELECT * FROM {table}"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        direction = "DESC" if order_desc else "ASC"
        sql += f" ORDER BY {ts_col} {direction}, id {direction} LIMIT ?"
        params.append(limit)
        conn = self._get_conn()
        return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def query_window_events(
        self,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        include_afk: bool = True,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        clauses = [] if include_afk else ["is_afk = 0"]
        return self._query_table(
            "window_events", "started_at", start_date, end_date, clauses, limit=limit
        )

    def query_window_events_overlapping(
        self,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        include_afk: bool = True,
        limit: int = 5000,
    ) -> list[dict[str, Any]]:
        """Return window events whose interval overlaps ``[start_date, end_date]``."""
        clauses = [] if include_afk else ["is_afk = 0"]
        params: list[Any] = []
        start_bound = _normalize_date_bound(start_date, end_of_day=False)
        end_bound = _normalize_date_bound(end_date, end_of_day=True)
        if start_bound:
            clauses.append("ended_at >= ?")
            params.append(start_bound)
        if end_bound:
            clauses.append("started_at <= ?")
            params.append(end_bound)
        sql = "SELECT * FROM window_events"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY started_at DESC, id DESC LIMIT ?"
        params.append(limit)
        conn = self._get_conn()
        return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def query_ocr_records(
        self,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        capture_method: Optional[str] = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if capture_method:
            clauses.append("capture_method = ?")
            params.append(capture_method)
        return self._query_table(
            "screen_ocr_records",
            "captured_at",
            start_date,
            end_date,
            clauses,
            params,
            limit=limit,
        )

    def query_input_buffers(
        self,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        return self._query_table(
            "input_buffers", "started_at", start_date, end_date, limit=limit
        )

    def query_clipboard_events(
        self,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        return self._query_table(
            "clipboard_events", "captured_at", start_date, end_date, limit=limit
        )

    def query_ai_sessions(
        self,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        tool: Optional[str] = None,
        query: Optional[str] = None,
        limit: int = 50,
        include_turns: bool = True,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if tool:
            clauses.append("tool = ?")
            params.append(tool)
        if query:
            pat = f"%{_escape_like(query)}%"
            clauses.append(
                "(title LIKE ? ESCAPE '\\' OR workspace_path LIKE ? ESCAPE '\\' "
                "OR id IN (SELECT session_id FROM ai_turns WHERE user_prompt LIKE ? ESCAPE '\\' OR assistant_reply LIKE ? ESCAPE '\\'))"
            )
            params.extend([pat, pat, pat, pat])

        sessions = self._query_table(
            "ai_sessions",
            "updated_at",
            start_date,
            end_date,
            clauses,
            params,
            limit=limit,
        )
        if include_turns and sessions:
            conn = self._get_conn()
            for sess in sessions:
                turns = conn.execute(
                    "SELECT * FROM ai_turns WHERE session_id = ? ORDER BY turn_index ASC",
                    (sess["id"],),
                ).fetchall()
                sess["turns"] = [dict(t) for t in turns]
        return sessions

    def query_ai_turns_since(
        self,
        since_iso: str,
        end_date: Optional[str] = None,
        limit: int = 30,
    ) -> list[dict[str, Any]]:
        """Query AI conversation turns strictly after ``since_iso`` joined with their session metadata."""
        bound = (since_iso or "").strip()
        clauses = ["t.timestamp > ?"]
        params: list[Any] = [bound]
        end_bound = _normalize_date_bound(end_date, end_of_day=True)
        if end_bound:
            clauses.append("t.timestamp <= ?")
            params.append(end_bound)
        params.append(int(limit))
        sql = (
            "SELECT t.id, t.session_id, t.turn_index, t.timestamp, "
            "t.user_prompt, t.assistant_reply, t.model, "
            "s.tool, s.title AS session_title, s.workspace_path "
            "FROM ai_turns t JOIN ai_sessions s ON s.id = t.session_id "
            f"WHERE {' AND '.join(clauses)} "
            "ORDER BY t.timestamp DESC, t.id DESC LIMIT ?"
        )
        conn = self._get_conn()
        return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def query_im_activities(
        self,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        platform: Optional[str] = None,
        category: Optional[str] = None,
        query: Optional[str] = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if platform:
            clauses.append("platform = ?")
            params.append(platform)
        if category:
            clauses.append("category = ?")
            params.append(category)
        if query:
            pat = f"%{_escape_like(query)}%"
            clauses.append(
                "(peer_or_channel LIKE ? ESCAPE '\\' OR summary_text LIKE ? ESCAPE '\\')"
            )
            params.extend([pat, pat])
        return self._query_table(
            "im_activities",
            "timestamp",
            start_date,
            end_date,
            clauses,
            params,
            limit=limit,
        )

    def query_git_and_file_events(
        self,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        event_type: Optional[str] = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if event_type:
            clauses.append("event_type = ?")
            params.append(event_type)
        return self._query_table(
            "git_and_file_events",
            "timestamp",
            start_date,
            end_date,
            clauses,
            params,
            limit=limit,
        )

    def query_work_cards(
        self,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if start_date:
            clauses.append("date >= ?")
            params.append(start_date[:10])
        if end_date:
            clauses.append("date <= ?")
            params.append(end_date[:10])
        sql = "SELECT * FROM work_cards"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY date DESC, start_time DESC, id DESC LIMIT ?"
        params.append(limit)
        conn = self._get_conn()
        return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def find_related_records(
        self,
        query: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        limit: int = 15,
    ) -> dict[str, Any]:
        """Cross-source topic and location lookup across AI turns, cards, git/files, windows, IM, and OCR/clipboard."""
        q = (query or "").strip()
        s_date = (start_date or "").strip() or None
        e_date = (end_date or "").strip() or None
        empty_res: dict[str, Any] = {
            "query": q,
            "start_date": s_date,
            "end_date": e_date,
            "discovered_locations": {
                "workspace_paths": [],
                "urls": [],
                "projects": [],
            },
            "ai_matches": [],
            "work_cards": [],
            "git_and_files": [],
            "windows": [],
            "im_records": [],
            "other_hits": [],
        }
        if not q:
            return empty_res

        terms = [t.strip() for t in re.split(r"\s+", q) if t.strip()]
        if not terms:
            return empty_res

        capped_limit = max(1, min(int(limit or 15), 100))
        start_bound = _normalize_date_bound(s_date, end_of_day=False)
        end_bound = _normalize_date_bound(e_date, end_of_day=True)
        conn = self._get_conn()
        url_re = re.compile(r"https?://[^\s<>\"'）)】\]]+", re.IGNORECASE)

        def _term_clause(columns: list[str], use_or: bool) -> tuple[str, list[Any]]:
            per_term_sql: list[str] = []
            params: list[Any] = []
            for term in terms:
                pat = f"%{_escape_like(term)}%"
                col_expr = " OR ".join(f"{col} LIKE ? ESCAPE '\\'" for col in columns)
                per_term_sql.append(f"({col_expr})")
                params.extend([pat] * len(columns))
            joiner = " OR " if use_or else " AND "
            return "(" + joiner.join(per_term_sql) + ")", params

        def _run_lookup(use_or: bool) -> tuple[
            list[dict[str, Any]],
            list[dict[str, Any]],
            list[dict[str, Any]],
            list[dict[str, Any]],
            list[dict[str, Any]],
            list[dict[str, Any]],
        ]:
            # 1. ai_turns joined with ai_sessions
            ai_clauses: list[str] = []
            ai_params: list[Any] = []
            tc, tp = _term_clause(
                ["t.user_prompt", "t.assistant_reply", "s.title", "s.workspace_path"],
                use_or,
            )
            ai_clauses.append(tc)
            ai_params.extend(tp)
            if start_bound:
                ai_clauses.append("COALESCE(NULLIF(t.timestamp, ''), s.updated_at) >= ?")
                ai_params.append(start_bound)
            if end_bound:
                ai_clauses.append("COALESCE(NULLIF(t.timestamp, ''), s.updated_at) <= ?")
                ai_params.append(end_bound)
            ai_params.append(capped_limit)
            ai_rows = conn.execute(
                f"""
                SELECT
                    t.id AS turn_id,
                    t.session_id,
                    t.turn_index,
                    t.timestamp,
                    t.user_prompt,
                    t.assistant_reply,
                    s.tool,
                    s.title AS session_title,
                    s.workspace_path,
                    s.source_file
                FROM ai_turns t
                JOIN ai_sessions s ON s.id = t.session_id
                WHERE {' AND '.join(ai_clauses)}
                ORDER BY COALESCE(NULLIF(t.timestamp, ''), s.updated_at) DESC, t.id DESC
                LIMIT ?
                """,
                ai_params,
            ).fetchall()
            ai_matches = [
                {
                    "turn_id": int(r["turn_id"]),
                    "session_id": int(r["session_id"]),
                    "tool": str(r["tool"] or ""),
                    "session_title": str(r["session_title"] or ""),
                    "workspace_path": str(r["workspace_path"] or ""),
                    "source_file": str(r["source_file"] or ""),
                    "timestamp": str(r["timestamp"] or ""),
                    "turn_index": int(r["turn_index"] or 0),
                    "user_prompt": str(r["user_prompt"] or "")[:300],
                    "assistant_reply": str(r["assistant_reply"] or "")[:300],
                }
                for r in ai_rows
            ]

            # 2. work_cards
            wc_clauses: list[str] = []
            wc_params: list[Any] = []
            tc, tp = _term_clause(["title", "summary", "project", "key_outputs_json"], use_or)
            wc_clauses.append(tc)
            wc_params.extend(tp)
            if s_date:
                wc_clauses.append("date >= ?")
                wc_params.append(s_date[:10])
            if e_date:
                wc_clauses.append("date <= ?")
                wc_params.append(e_date[:10])
            wc_params.append(capped_limit)
            wc_rows = conn.execute(
                f"""
                SELECT * FROM work_cards
                WHERE {' AND '.join(wc_clauses)}
                ORDER BY date DESC, end_time DESC, start_time DESC, id DESC
                LIMIT ?
                """,
                wc_params,
            ).fetchall()
            work_cards: list[dict[str, Any]] = []
            for r in wc_rows:
                try:
                    outputs = json.loads(r["key_outputs_json"] or "[]")
                    if not isinstance(outputs, list):
                        outputs = []
                except (json.JSONDecodeError, TypeError):
                    outputs = []
                work_cards.append(
                    {
                        "id": int(r["id"]),
                        "date": str(r["date"] or ""),
                        "start_time": str(r["start_time"] or ""),
                        "end_time": str(r["end_time"] or ""),
                        "title": str(r["title"] or ""),
                        "category": str(r["category"] or ""),
                        "project": str(r["project"] or ""),
                        "summary": str(r["summary"] or "")[:300],
                        "key_outputs": [str(x) for x in outputs[:6]],
                        "generated_by": str(r["generated_by"] or ""),
                        "is_manual": str(r["generated_by"] or "") == "manual",
                    }
                )

            # 3. git_and_file_events
            gf_clauses: list[str] = []
            gf_params: list[Any] = []
            tc, tp = _term_clause(["repo_or_root", "title_or_path", "detail", "branch"], use_or)
            gf_clauses.append(tc)
            gf_params.extend(tp)
            if start_bound:
                gf_clauses.append("timestamp >= ?")
                gf_params.append(start_bound)
            if end_bound:
                gf_clauses.append("timestamp <= ?")
                gf_params.append(end_bound)
            gf_params.append(capped_limit)
            gf_rows = conn.execute(
                f"""
                SELECT * FROM git_and_file_events
                WHERE {' AND '.join(gf_clauses)}
                ORDER BY timestamp DESC, id DESC
                LIMIT ?
                """,
                gf_params,
            ).fetchall()
            git_and_files = [
                {
                    "id": int(r["id"]),
                    "timestamp": str(r["timestamp"] or ""),
                    "event_type": str(r["event_type"] or ""),
                    "repo_or_root": str(r["repo_or_root"] or ""),
                    "branch": str(r["branch"] or ""),
                    "commit_hash": str(r["commit_hash"] or ""),
                    "title_or_path": str(r["title_or_path"] or ""),
                    "detail": str(r["detail"] or "")[:300],
                }
                for r in gf_rows
            ]

            # 4. window_events (grouped/deduped by (url or window_title, project_hint))
            win_clauses: list[str] = []
            win_params: list[Any] = []
            tc, tp = _term_clause(["window_title", "url", "project_hint", "app_name"], use_or)
            win_clauses.append(tc)
            win_params.extend(tp)
            if start_bound:
                win_clauses.append("started_at >= ?")
                win_params.append(start_bound)
            if end_bound:
                win_clauses.append("started_at <= ?")
                win_params.append(end_bound)
            win_params.append(capped_limit * 5)
            win_rows = conn.execute(
                f"""
                SELECT id, started_at, ended_at, duration_sec, app_name, process_name,
                       window_title, url, project_hint
                FROM window_events
                WHERE {' AND '.join(win_clauses)}
                ORDER BY started_at DESC, id DESC
                LIMIT ?
                """,
                win_params,
            ).fetchall()
            grouped_win: dict[tuple[str, str], dict[str, Any]] = {}
            for r in win_rows:
                w_url = str(r["url"] or "").strip()
                w_title = str(r["window_title"] or "").strip()
                w_proj = str(r["project_hint"] or "").strip()
                key = (w_url or w_title, w_proj)
                ts = str(r["ended_at"] or r["started_at"] or "")
                dur = float(r["duration_sec"] or 0.0)
                existing = grouped_win.get(key)
                if existing is None:
                    grouped_win[key] = {
                        "id": int(r["id"]),
                        "app_name": str(r["app_name"] or r["process_name"] or ""),
                        "window_title": w_title,
                        "url": w_url,
                        "project_hint": w_proj,
                        "latest_timestamp": ts,
                        "total_duration_sec": round(dur, 1),
                        "hit_count": 1,
                    }
                else:
                    existing["total_duration_sec"] = round(
                        existing["total_duration_sec"] + dur, 1
                    )
                    existing["hit_count"] += 1
                    if ts > existing["latest_timestamp"]:
                        existing["latest_timestamp"] = ts
            windows = sorted(
                grouped_win.values(),
                key=lambda x: x["latest_timestamp"],
                reverse=True,
            )[:capped_limit]

            # 5. im_activities
            im_clauses: list[str] = []
            im_params: list[Any] = []
            tc, tp = _term_clause(["peer_or_channel", "summary_text"], use_or)
            im_clauses.append(tc)
            im_params.extend(tp)
            if start_bound:
                im_clauses.append("timestamp >= ?")
                im_params.append(start_bound)
            if end_bound:
                im_clauses.append("timestamp <= ?")
                im_params.append(end_bound)
            im_params.append(capped_limit)
            im_rows = conn.execute(
                f"""
                SELECT id, timestamp, platform, category, peer_or_channel, summary_text, direction
                FROM im_activities
                WHERE {' AND '.join(im_clauses)}
                ORDER BY timestamp DESC, id DESC
                LIMIT ?
                """,
                im_params,
            ).fetchall()
            im_records = [
                {
                    "id": int(r["id"]),
                    "timestamp": str(r["timestamp"] or ""),
                    "platform": str(r["platform"] or ""),
                    "category": str(r["category"] or ""),
                    "peer_or_channel": str(r["peer_or_channel"] or ""),
                    "summary_text": str(r["summary_text"] or "")[:300],
                    "direction": str(r["direction"] or ""),
                }
                for r in im_rows
            ]

            # 6. FTS5 / CJK hits across screen_ocr, input_buffer, clipboard
            other_sources = ["screen_ocr", "input_buffer", "clipboard"]
            seen_other: set[tuple[str, int]] = set()
            other_hits: list[dict[str, Any]] = []
            search_queries = terms if use_or else [q]
            for sq in search_queries:
                for hit in self.search(
                    query=sq,
                    start_date=s_date,
                    end_date=e_date,
                    sources=other_sources,
                    limit=capped_limit,
                ):
                    key = (str(hit.get("source_type") or ""), int(hit.get("source_id") or 0))
                    if key in seen_other:
                        continue
                    seen_other.add(key)
                    other_hits.append(hit)
            other_hits.sort(key=lambda x: str(x.get("timestamp") or ""), reverse=True)
            other_hits = other_hits[:capped_limit]

            return ai_matches, work_cards, git_and_files, windows, im_records, other_hits

        ai_matches, work_cards, git_and_files, windows, im_records, other_hits = _run_lookup(
            use_or=False
        )
        total_hits = (
            len(ai_matches)
            + len(work_cards)
            + len(git_and_files)
            + len(windows)
            + len(im_records)
            + len(other_hits)
        )
        if total_hits == 0 and len(terms) > 1:
            ai_matches, work_cards, git_and_files, windows, im_records, other_hits = _run_lookup(
                use_or=True
            )

        # Extract deduplicated discovered_locations
        ws_scores: dict[str, tuple[int, str]] = {}
        url_scores: dict[str, tuple[int, str]] = {}
        proj_scores: dict[str, tuple[int, str]] = {}

        def _bump(bucket: dict[str, tuple[int, str]], val: str, ts: str) -> None:
            v = (val or "").strip()
            if not v:
                return
            cnt, latest = bucket.get(v, (0, ""))
            bucket[v] = (cnt + 1, ts if ts > latest else latest)

        for m in ai_matches:
            _bump(ws_scores, m.get("workspace_path", ""), m.get("timestamp", ""))
        for g in git_and_files:
            repo = g.get("repo_or_root", "")
            ts = g.get("timestamp", "")
            _bump(ws_scores, repo, ts)
            if repo:
                _bump(proj_scores, Path(repo).name, ts)
        for c in work_cards:
            _bump(proj_scores, c.get("project", ""), c.get("date", ""))
        for w in windows:
            ts = w.get("latest_timestamp", "")
            _bump(url_scores, w.get("url", ""), ts)
            _bump(proj_scores, w.get("project_hint", ""), ts)
        for h in other_hits:
            ts = str(h.get("timestamp") or "")
            txt = f"{h.get('title', '')} {h.get('body', '')}"
            for found_url in url_re.findall(txt):
                _bump(url_scores, found_url.rstrip(".,;:"), ts)

        def _ordered(bucket: dict[str, tuple[int, str]]) -> list[str]:
            return [
                k
                for k, _ in sorted(
                    bucket.items(),
                    key=lambda kv: (kv[1][1], kv[1][0]),
                    reverse=True,
                )
            ]

        return {
            "query": q,
            "start_date": s_date,
            "end_date": e_date,
            "discovered_locations": {
                "workspace_paths": _ordered(ws_scores),
                "urls": _ordered(url_scores),
                "projects": _ordered(proj_scores),
            },
            "ai_matches": ai_matches,
            "work_cards": work_cards,
            "git_and_files": git_and_files,
            "windows": windows,
            "im_records": im_records,
            "other_hits": other_hits,
        }

    def get_item_detail(self, source: str, item_id: int) -> Optional[dict[str, Any]]:
        """Return full detail record for a given source type and row ID."""
        norm = (source or "").strip().lower()
        if norm == "ai_turn":
            conn = self._get_conn()
            row = conn.execute(
                """
                SELECT
                    t.id,
                    t.session_id,
                    t.turn_index,
                    t.timestamp,
                    t.user_prompt,
                    t.assistant_reply,
                    t.model,
                    s.tool,
                    s.title AS session_title,
                    s.workspace_path,
                    s.external_id
                FROM ai_turns t
                JOIN ai_sessions s ON s.id = t.session_id
                WHERE t.id = ?
                """,
                (int(item_id),),
            ).fetchone()
            if row is None:
                return None
            item = dict(row)
            item["source_type"] = "ai_turn"
            return item

        source_map = {
            "window": ("window_events", "window"),
            "screen_ocr": ("screen_ocr_records", "screen_ocr"),
            "ocr": ("screen_ocr_records", "screen_ocr"),
            "input_buffer": ("input_buffers", "input_buffer"),
            "input": ("input_buffers", "input_buffer"),
            "clipboard": ("clipboard_events", "clipboard"),
            "ai_session": ("ai_sessions", "ai_session"),
            "ai": ("ai_sessions", "ai_session"),
            "im_activity": ("im_activities", "im_activity"),
            "im": ("im_activities", "im_activity"),
            "feishu": ("im_activities", "im_activity"),
            "git_file": ("git_and_file_events", "git_file"),
            "git": ("git_and_file_events", "git_file"),
            "file": ("git_and_file_events", "git_file"),
            "git_commit": ("git_and_file_events", "git_file"),
            "file_modified": ("git_and_file_events", "git_file"),
            "file_created": ("git_and_file_events", "git_file"),
            "file_deleted": ("git_and_file_events", "git_file"),
            "work_card": ("work_cards", "work_card"),
            "card": ("work_cards", "work_card"),
            "saved_report": ("saved_reports", "saved_report"),
            "report": ("saved_reports", "saved_report"),
        }
        entry = source_map.get(norm)
        if entry is None:
            return None
        table, canonical_source = entry
        conn = self._get_conn()
        row = conn.execute(
            f"SELECT * FROM {table} WHERE id = ?",
            (int(item_id),),
        ).fetchone()
        if row is None:
            return None
        item = dict(row)
        item["source_type"] = canonical_source
        if canonical_source == "ai_session":
            turns = conn.execute(
                "SELECT * FROM ai_turns WHERE session_id = ? ORDER BY turn_index ASC, id ASC",
                (int(item_id),),
            ).fetchall()
            item["turns"] = [dict(t) for t in turns]
        elif canonical_source == "work_card":
            for json_col, out_key in (
                ("key_outputs_json", "key_outputs"),
                ("source_refs_json", "source_refs"),
            ):
                try:
                    item[out_key] = json.loads(item.get(json_col) or "[]")
                except (json.JSONDecodeError, TypeError):
                    item[out_key] = []
        return item

    # ------------------------------------------------------------------
    # Stats, time-range deletion, and retention cleanup
    # ------------------------------------------------------------------
    def delete_work_card(self, card_id: int) -> bool:
        """Delete a single work card by id and its search_index row. Return True if deleted."""
        with self._write_lock:
            conn = self._get_conn()
            conn.execute(
                "DELETE FROM search_index WHERE source_type = 'work_card' AND source_id = ?",
                (int(card_id),),
            )
            cur = conn.execute(
                "DELETE FROM work_cards WHERE id = ?",
                (int(card_id),),
            )
            conn.commit()
            return int(cur.rowcount) > 0

    # ------------------------------------------------------------------
    # Saved reports (daily / weekly persistence & calendar history)
    # ------------------------------------------------------------------
    def insert_saved_report(
        self,
        *,
        report_type: str,
        report_date: str,
        start_date: str,
        end_date: str,
        markdown: str,
        source: str = "manual",
        style: str = "concise",
        model: str = "",
        prompt_used: str = "",
        created_at: Optional[str] = None,
    ) -> int:
        rtype = (report_type or "daily").strip().lower()
        rdate = (report_date or start_date or "").strip()[:10]
        sdate = (start_date or rdate).strip()[:10]
        edate = (end_date or sdate).strip()[:10]
        src = (source or "manual").strip() or "manual"
        st = (style or "concise").strip() or "concise"
        mdl = (model or "").strip()
        prompt_str = str(prompt_used or "")
        md_str = str(markdown or "")
        now_iso = created_at or datetime.now().astimezone().isoformat()
        label = "周报" if rtype == "weekly" else "日报"
        with self._write_lock:
            conn = self._get_conn()
            cur = conn.execute(
                """
                INSERT INTO saved_reports (
                    report_type, report_date, start_date, end_date,
                    source, style, model, prompt_used, markdown,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rtype,
                    rdate,
                    sdate,
                    edate,
                    src,
                    st,
                    mdl,
                    prompt_str,
                    md_str,
                    now_iso,
                    now_iso,
                ),
            )
            row_id = int(cur.lastrowid)
            self._upsert_search_index(
                conn,
                source_type="saved_report",
                source_id=row_id,
                timestamp=rdate,
                title=f"[{label}] {rdate}",
                body=md_str,
                metadata={
                    "report_type": rtype,
                    "report_date": rdate,
                    "start_date": sdate,
                    "end_date": edate,
                    "source": src,
                    "style": st,
                    "model": mdl,
                },
            )
            conn.commit()
            return row_id

    def update_saved_report(
        self,
        report_id: int,
        *,
        markdown: str,
        source: Optional[str] = None,
    ) -> bool:
        now_iso = datetime.now().astimezone().isoformat()
        md_str = str(markdown or "")
        with self._write_lock:
            conn = self._get_conn()
            existing = conn.execute(
                "SELECT * FROM saved_reports WHERE id = ?",
                (int(report_id),),
            ).fetchone()
            if existing is None:
                return False
            new_source = (source.strip() if isinstance(source, str) and source.strip() else str(existing["source"]))
            conn.execute(
                "UPDATE saved_reports SET markdown = ?, source = ?, updated_at = ? WHERE id = ?",
                (md_str, new_source, now_iso, int(report_id)),
            )
            rtype = str(existing["report_type"])
            rdate = str(existing["report_date"])
            label = "周报" if rtype == "weekly" else "日报"
            self._upsert_search_index(
                conn,
                source_type="saved_report",
                source_id=int(report_id),
                timestamp=rdate,
                title=f"[{label}] {rdate}",
                body=md_str,
                metadata={
                    "report_type": rtype,
                    "report_date": rdate,
                    "start_date": str(existing["start_date"]),
                    "end_date": str(existing["end_date"]),
                    "source": new_source,
                    "style": str(existing["style"]),
                    "model": str(existing["model"]),
                },
            )
            conn.commit()
            return True

    def delete_saved_report(self, report_id: int) -> bool:
        with self._write_lock:
            conn = self._get_conn()
            conn.execute(
                "DELETE FROM search_index WHERE source_type = 'saved_report' AND source_id = ?",
                (int(report_id),),
            )
            cur = conn.execute(
                "DELETE FROM saved_reports WHERE id = ?",
                (int(report_id),),
            )
            conn.commit()
            return int(cur.rowcount) > 0

    def get_saved_report(self, report_id: int) -> Optional[dict[str, Any]]:
        conn = self._get_conn()
        row = conn.execute(
            "SELECT * FROM saved_reports WHERE id = ?",
            (int(report_id),),
        ).fetchone()
        return dict(row) if row is not None else None

    def query_saved_reports(
        self,
        *,
        report_type: Optional[str] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        source: Optional[str] = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if report_type and report_type.strip():
            clauses.append("report_type = ?")
            params.append(report_type.strip().lower())
        if source and source.strip():
            clauses.append("source = ?")
            params.append(source.strip())
        if start_date and start_date.strip():
            clauses.append("end_date >= ?")
            params.append(start_date.strip()[:10])
        if end_date and end_date.strip():
            clauses.append("start_date <= ?")
            params.append(end_date.strip()[:10])
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, int(limit or 100)))
        conn = self._get_conn()
        rows = conn.execute(
            f"""
            SELECT * FROM saved_reports
            {where_sql}
            ORDER BY report_date DESC, updated_at DESC, id DESC
            LIMIT ?
            """,
            params,
        ).fetchall()
        return [dict(r) for r in rows]

    def has_saved_report_for_date(self, report_type: str, report_date: str) -> bool:
        rtype = (report_type or "daily").strip().lower()
        rdate = (report_date or "").strip()[:10]
        if not rdate:
            return False
        conn = self._get_conn()
        row = conn.execute(
            "SELECT 1 FROM saved_reports WHERE report_type = ? AND report_date = ? LIMIT 1",
            (rtype, rdate),
        ).fetchone()
        return row is not None

    def get_saved_reports_calendar(self, year_month: str) -> dict[str, Any]:
        ym = (year_month or "").strip()[:7]
        if len(ym) != 7 or ym[4] != "-":
            ym = datetime.now().astimezone().strftime("%Y-%m")
        conn = self._get_conn()
        rows = conn.execute(
            """
            SELECT id, report_type, report_date, start_date, end_date,
                   source, style, model, updated_at, markdown
            FROM saved_reports
            WHERE report_date LIKE ?
            ORDER BY report_date DESC, updated_at DESC, id DESC
            """,
            (f"{ym}-%",),
        ).fetchall()
        days: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            d = str(r["report_date"])
            preview = str(r["markdown"] or "")[:120]
            days.setdefault(d, []).append(
                {
                    "id": int(r["id"]),
                    "report_type": str(r["report_type"]),
                    "report_date": d,
                    "start_date": str(r["start_date"]),
                    "end_date": str(r["end_date"]),
                    "source": str(r["source"]),
                    "style": str(r["style"]),
                    "model": str(r["model"]),
                    "updated_at": str(r["updated_at"]),
                    "preview": preview,
                }
            )
        return {"month": ym, "days": days}

    def get_best_daily_reports_in_range(
        self, start_date: str, end_date: str
    ) -> list[dict[str, Any]]:
        s = (start_date or "").strip()[:10]
        e = (end_date or "").strip()[:10]
        if not s or not e:
            return []
        conn = self._get_conn()
        rows = conn.execute(
            """
            SELECT * FROM saved_reports
            WHERE report_type = 'daily' AND report_date >= ? AND report_date <= ?
            ORDER BY report_date ASC,
                     CASE WHEN source = 'manual' THEN 0 ELSE 1 END ASC,
                     updated_at DESC,
                     id DESC
            """,
            (s, e),
        ).fetchall()
        best_by_date: dict[str, dict[str, Any]] = {}
        for r in rows:
            d = str(r["report_date"])
            if d not in best_by_date:
                best_by_date[d] = dict(r)
        return [best_by_date[k] for k in sorted(best_by_date.keys())]

    def count_activities_since(self, since_iso: str) -> int:
        """Count new meaningful activity records created/updated strictly after ``since_iso``."""
        bound = (since_iso or "").strip()
        if not bound:
            return 0
        conn = self._get_conn()
        queries = (
            ("SELECT COUNT(*) FROM window_events WHERE is_afk = 0 AND duration_sec >= 5 AND started_at > ?", (bound,)),
            ("SELECT COUNT(*) FROM screen_ocr_records WHERE captured_at > ?", (bound,)),
            ("SELECT COUNT(*) FROM input_buffers WHERE started_at > ?", (bound,)),
            ("SELECT COUNT(*) FROM im_activities WHERE timestamp > ?", (bound,)),
            ("SELECT COUNT(*) FROM git_and_file_events WHERE timestamp > ?", (bound,)),
            ("SELECT COUNT(*) FROM ai_sessions WHERE updated_at > ?", (bound,)),
        )
        total = 0
        for sql, params in queries:
            row = conn.execute(sql, params).fetchone()
            if row is not None:
                total += int(row[0] or 0)
        return total

    def get_activity_signal_snapshot(self, since_iso: str) -> dict[str, Any]:
        """Compute weighted activity signal metrics and context-switch state strictly after ``since_iso``."""
        bound = (since_iso or "").strip()
        empty = {
            "git_commits": 0,
            "ai_turns": 0,
            "im_activities": 0,
            "unique_files": 0,
            "focused_minutes": 0.0,
            "input_buffers": 0,
            "distinct_ocr": 0,
            "signal_score": 0,
            "meaningful_events": 0,
            "context_switched": False,
            "prev_context": "",
            "curr_context": "",
        }
        if not bound:
            return empty

        conn = self._get_conn()
        noise_placeholders = ",".join("?" for _ in _NOISE_SIGNAL_PROCESSES)

        git_commits = int(
            (
                conn.execute(
                    "SELECT COUNT(*) FROM git_and_file_events "
                    "WHERE event_type = 'git_commit' AND timestamp > ?",
                    (bound,),
                ).fetchone()
                or (0,)
            )[0]
            or 0
        )
        ai_turns = int(
            (
                conn.execute(
                    "SELECT COUNT(*) FROM ai_turns "
                    "WHERE timestamp > ? AND length(trim(user_prompt)) > 0",
                    (bound,),
                ).fetchone()
                or (0,)
            )[0]
            or 0
        )
        im_activities = int(
            (
                conn.execute(
                    "SELECT COUNT(*) FROM im_activities "
                    "WHERE timestamp > ? "
                    "  AND length(trim(summary_text)) >= 6 "
                    "  AND (direction IN ('sent', 'mixed') OR (category IN ('doc', 'meeting') AND duration_sec >= 60))",
                    (bound,),
                ).fetchone()
                or (0,)
            )[0]
            or 0
        )
        unique_files = int(
            (
                conn.execute(
                    "SELECT COUNT(DISTINCT title_or_path) FROM git_and_file_events "
                    "WHERE event_type != 'git_commit' AND timestamp > ?",
                    (bound,),
                ).fetchone()
                or (0,)
            )[0]
            or 0
        )
        focused_sec = float(
            (
                conn.execute(
                    f"SELECT COALESCE(SUM(duration_sec), 0.0) FROM window_events "
                    f"WHERE is_afk = 0 AND duration_sec >= 30 "
                    f"AND lower(process_name) NOT IN ({noise_placeholders}) "
                    f"AND (started_at > ? OR ended_at > ?)",
                    (*_NOISE_SIGNAL_PROCESSES, bound, bound),
                ).fetchone()
                or (0.0,)
            )[0]
            or 0.0
        )
        focused_minutes = focused_sec / 60.0
        input_buffers = int(
            (
                conn.execute(
                    "SELECT COUNT(*) FROM input_buffers "
                    "WHERE started_at > ? AND length(trim(text_content)) >= 4",
                    (bound,),
                ).fetchone()
                or (0,)
            )[0]
            or 0
        )
        distinct_ocr = int(
            (
                conn.execute(
                    "SELECT COUNT(DISTINCT COALESCE(NULLIF(frame_hash, ''), CAST(id AS TEXT))) "
                    "FROM screen_ocr_records WHERE captured_at > ? AND char_count >= 20",
                    (bound,),
                ).fetchone()
                or (0,)
            )[0]
            or 0
        )

        # Weighted capped signal score
        raw_score = (
            git_commits * 35.0
            + min(80.0, ai_turns * 20.0)
            + min(54.0, im_activities * 18.0)
            + min(40.0, unique_files * 10.0)
            + min(60.0, focused_minutes * 5.0)
            + min(24.0, input_buffers * 4.0)
            + min(20.0, distinct_ocr * 2.0)
        )
        signal_score = int(round(raw_score))
        meaningful_events = self.count_activities_since(bound)

        # Context switch detection on non-AFK, non-noise window events >= 20s
        win_rows = conn.execute(
            f"SELECT project_hint, app_name, process_name, duration_sec "
            f"FROM window_events "
            f"WHERE is_afk = 0 AND duration_sec >= 20 "
            f"AND lower(process_name) NOT IN ({noise_placeholders}) "
            f"AND (started_at > ? OR ended_at > ?) "
            f"ORDER BY started_at ASC, id ASC",
            (*_NOISE_SIGNAL_PROCESSES, bound, bound),
        ).fetchall()

        context_switched = False
        prev_context = ""
        curr_context = ""
        if win_rows:
            segments: list[tuple[str, float]] = []
            for r in win_rows:
                ctx = (
                    str(r["project_hint"] or "").strip()
                    or str(r["app_name"] or "").strip()
                    or str(r["process_name"] or "").strip()
                ).lower()
                if not ctx:
                    continue
                dur = float(r["duration_sec"] or 0.0)
                if segments and segments[-1][0] == ctx:
                    segments[-1] = (ctx, segments[-1][1] + dur)
                else:
                    segments.append((ctx, dur))

            if len(segments) >= 2:
                latest_ctx, latest_dur = segments[-1]
                # Walk backwards to check if latest context totals >= 60s
                # and an earlier different context accumulated >= 180s
                earlier_totals: dict[str, float] = {}
                for ctx, dur in segments[:-1]:
                    if ctx != latest_ctx:
                        earlier_totals[ctx] = earlier_totals.get(ctx, 0.0) + dur
                if latest_dur >= 60.0 and earlier_totals:
                    best_prev_ctx, best_prev_dur = max(
                        earlier_totals.items(), key=lambda kv: kv[1]
                    )
                    if best_prev_dur >= 180.0:
                        context_switched = True
                        prev_context = best_prev_ctx
                        curr_context = latest_ctx
                if not curr_context:
                    curr_context = latest_ctx
            elif segments:
                curr_context = segments[-1][0]

        return {
            "git_commits": git_commits,
            "ai_turns": ai_turns,
            "im_activities": im_activities,
            "unique_files": unique_files,
            "focused_minutes": round(focused_minutes, 1),
            "input_buffers": input_buffers,
            "distinct_ocr": distinct_ocr,
            "signal_score": signal_score,
            "meaningful_events": meaningful_events,
            "context_switched": context_switched,
            "prev_context": prev_context,
            "curr_context": curr_context,
        }

    def get_stats(self) -> dict[str, Any]:
        conn = self._get_conn()
        counts: dict[str, int] = {}
        for table in list(_TABLE_META.keys()) + ["ai_turns"]:
            row = conn.execute(f"SELECT COUNT(*) AS cnt FROM {table}").fetchone()
            counts[table] = int(row["cnt"]) if row is not None else 0
        db_size = self.db_path.stat().st_size if self.db_path.exists() else 0
        return {
            "tables": counts,
            "db_size_bytes": db_size,
            "db_path": str(self.db_path),
        }

    def delete_range(
        self,
        start_iso: str,
        end_iso: str,
        tables: Optional[list[str]] = None,
        include_manual_cards: bool = False,
    ) -> dict[str, int]:
        """Delete records within [start_iso, end_iso] across selected (or all) tables.

        Manual work cards (``generated_by = 'manual'``) are preserved unless
        ``include_manual_cards=True``.
        """
        target_tables = (
            [t for t in tables if t in _TABLE_META]
            if tables is not None
            else list(_TABLE_META.keys())
        )
        deleted: dict[str, int] = {}
        with self._write_lock:
            conn = self._get_conn()
            for table in target_tables:
                ts_col, source_type = _TABLE_META[table]
                start_val = start_iso[:10] if table in ("work_cards", "saved_reports") else start_iso
                end_val = end_iso[:10] if table in ("work_cards", "saved_reports") else end_iso
                extra_where = (
                    " AND generated_by != 'manual'"
                    if (table == "work_cards" and not include_manual_cards)
                    else ""
                )

                rows = conn.execute(
                    f"SELECT id FROM {table} WHERE {ts_col} >= ? AND {ts_col} <= ?{extra_where}",
                    (start_val, end_val),
                ).fetchall()
                ids = [int(r["id"]) for r in rows]
                if ids and source_type:
                    placeholders = ",".join("?" for _ in ids)
                    conn.execute(
                        f"DELETE FROM search_index WHERE source_type = ? AND source_id IN ({placeholders})",
                        [source_type, *ids],
                    )
                cur = conn.execute(
                    f"DELETE FROM {table} WHERE {ts_col} >= ? AND {ts_col} <= ?{extra_where}",
                    (start_val, end_val),
                )
                deleted[table] = int(cur.rowcount)
            conn.commit()
        return deleted

    def cleanup_old_raw_data(self, retention_days: int) -> dict[str, int]:
        """Delete raw activity records older than ``retention_days``."""
        if retention_days <= 0:
            return {}
        cutoff = (
            datetime.now(timezone.utc) - timedelta(days=retention_days)
        ).isoformat()
        deleted: dict[str, int] = {}
        with self._write_lock:
            conn = self._get_conn()
            for table in _RAW_TABLES:
                ts_col, source_type = _TABLE_META[table]
                rows = conn.execute(
                    f"SELECT id FROM {table} WHERE {ts_col} < ?",
                    (cutoff,),
                ).fetchall()
                ids = [int(r["id"]) for r in rows]
                if ids and source_type:
                    placeholders = ",".join("?" for _ in ids)
                    conn.execute(
                        f"DELETE FROM search_index WHERE source_type = ? AND source_id IN ({placeholders})",
                        [source_type, *ids],
                    )
                cur = conn.execute(
                    f"DELETE FROM {table} WHERE {ts_col} < ?",
                    (cutoff,),
                )
                deleted[table] = int(cur.rowcount)
            conn.commit()
        return deleted
