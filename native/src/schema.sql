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
