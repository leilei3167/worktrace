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
        """Close all open SQLite connections managed by this instance."""
        with self._conn_lock:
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

            if last is not None and (
                last["process_name"] == process_name
                and last["window_title"] == window_title
                and last["url"] == url
                and last["is_afk"] == afk_int
            ):
                last_end_dt = _parse_iso(last["ended_at"])
                cur_dt = _parse_iso(timestamp)
                start_dt = _parse_iso(last["started_at"])
                if last_end_dt and cur_dt and start_dt:
                    gap = (cur_dt - last_end_dt).total_seconds()
                    if -2.0 <= gap <= heartbeat_gap_sec:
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
    # AI sessions & turns
    # ------------------------------------------------------------------
    def get_ai_session_mtime(self, source_file: str) -> Optional[float]:
        conn = self._get_conn()
        row = conn.execute(
            "SELECT file_mtime FROM ai_sessions WHERE source_file = ? LIMIT 1",
            (source_file,),
        ).fetchone()
        return float(row["file_mtime"]) if row is not None else None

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

    def get_item_detail(self, source: str, item_id: int) -> Optional[dict[str, Any]]:
        """Return full detail record for a given source type and row ID."""
        norm = (source or "").strip().lower()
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

    def get_item_detail(self, source: str, item_id: int) -> Optional[dict[str, Any]]:
        """Return full detail record for a given source type and row ID."""
        norm = (source or "").strip().lower()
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
                start_val = start_iso[:10] if table == "work_cards" else start_iso
                end_val = end_iso[:10] if table == "work_cards" else end_iso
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
