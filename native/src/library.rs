use axum::extract::{Query, State};
use axum::http::StatusCode;
use axum::response::{IntoResponse, Response};
use axum::routing::get;
use axum::{Json, Router};
use rusqlite::{Connection, Row, params_from_iter, types::Value};
use serde::{Deserialize, Serialize};
use serde_json::json;

use crate::storage::ReadDb;

#[derive(Default, Deserialize)]
pub(crate) struct DateRange {
    pub(crate) start_date: Option<String>,
    pub(crate) end_date: Option<String>,
}

#[derive(Default, Deserialize)]
pub(crate) struct AiQuery {
    #[serde(flatten)]
    pub(crate) dates: DateRange,
    pub(crate) tool: Option<String>,
    pub(crate) q: Option<String>,
    pub(crate) limit: Option<String>,
}

#[derive(Serialize)]
pub(crate) struct AiSession {
    pub(crate) id: i64,
    pub(crate) tool: String,
    external_id: String,
    pub(crate) title: String,
    pub(crate) workspace_path: String,
    pub(crate) started_at: String,
    pub(crate) updated_at: String,
    source_file: String,
    file_mtime: f64,
    pub(crate) turn_count: i64,
    pub(crate) turns: Vec<AiTurn>,
}

#[derive(Serialize)]
pub(crate) struct AiTurn {
    pub(crate) id: i64,
    session_id: i64,
    pub(crate) turn_index: i64,
    pub(crate) timestamp: String,
    pub(crate) user_prompt: String,
    pub(crate) assistant_reply: String,
    pub(crate) model: String,
}

#[derive(Default, Deserialize)]
pub(crate) struct ImQuery {
    #[serde(flatten)]
    pub(crate) dates: DateRange,
    pub(crate) platform: Option<String>,
    pub(crate) category: Option<String>,
    pub(crate) q: Option<String>,
    pub(crate) limit: Option<String>,
}

#[derive(Serialize)]
pub(crate) struct ImRecord {
    pub(crate) id: i64,
    pub(crate) timestamp: String,
    ended_at: String,
    pub(crate) duration_sec: f64,
    pub(crate) platform: String,
    pub(crate) source_mode: String,
    pub(crate) category: String,
    pub(crate) peer_or_channel: String,
    pub(crate) summary_text: String,
    pub(crate) direction: String,
    external_id: String,
}

#[derive(Default, Deserialize)]
pub(crate) struct GitQuery {
    #[serde(flatten)]
    pub(crate) dates: DateRange,
    pub(crate) event_type: Option<String>,
    pub(crate) limit: Option<String>,
}

#[derive(Serialize)]
pub(crate) struct GitEvent {
    pub(crate) id: i64,
    pub(crate) timestamp: String,
    pub(crate) event_type: String,
    pub(crate) repo_or_root: String,
    pub(crate) branch: String,
    pub(crate) commit_hash: String,
    pub(crate) author: String,
    pub(crate) title_or_path: String,
    pub(crate) detail: String,
}

pub fn routes(db: ReadDb) -> Router {
    Router::new()
        .route("/api/ai-sessions", get(ai_sessions))
        .route("/api/im-records", get(im_records))
        .route("/api/git-files", get(git_files))
        .with_state(db)
}

async fn ai_sessions(State(db): State<ReadDb>, Query(query): Query<AiQuery>) -> Response {
    let limit = match parse_limit(query.limit.as_deref(), 30, 200) {
        Ok(limit) => limit,
        Err(error) => return error.into_response(),
    };
    read_collection(db, "sessions", move |conn| select_ai(conn, query, limit)).await
}

async fn im_records(State(db): State<ReadDb>, Query(query): Query<ImQuery>) -> Response {
    let limit = match parse_limit(query.limit.as_deref(), 50, 500) {
        Ok(limit) => limit,
        Err(error) => return error.into_response(),
    };
    read_collection(db, "records", move |conn| select_im(conn, query, limit)).await
}

async fn git_files(State(db): State<ReadDb>, Query(query): Query<GitQuery>) -> Response {
    let limit = match parse_limit(query.limit.as_deref(), 100, 500) {
        Ok(limit) => limit,
        Err(error) => return error.into_response(),
    };
    read_collection(db, "events", move |conn| select_git(conn, query, limit)).await
}

pub(crate) struct InvalidLimit {
    input: String,
    reason: &'static str,
    message: String,
    bound: Option<(&'static str, i64)>,
}

impl IntoResponse for InvalidLimit {
    fn into_response(self) -> Response {
        let mut error = json!({
            "type": self.reason,
            "loc": ["query", "limit"],
            "msg": self.message,
            "input": self.input
        });
        if let Some((key, value)) = self.bound {
            error["ctx"] = json!({ (key): value });
        }
        (
            StatusCode::UNPROCESSABLE_ENTITY,
            Json(json!({"detail": [error]})),
        )
            .into_response()
    }
}

pub(crate) fn parse_limit(raw: Option<&str>, default: i64, max: i64) -> Result<i64, InvalidLimit> {
    let Some(input) = raw else { return Ok(default) };
    let (reason, message, bound) = match legacy_integer(input) {
        Some(limit) if limit < 1 => (
            "greater_than_equal",
            "Input should be greater than or equal to 1".to_owned(),
            Some(("ge", 1)),
        ),
        Some(limit) if limit > max => (
            "less_than_equal",
            format!("Input should be less than or equal to {max}"),
            Some(("le", max)),
        ),
        Some(limit) => return Ok(limit),
        None => (
            "int_parsing",
            "Input should be a valid integer, unable to parse string as an integer".to_owned(),
            None,
        ),
    };
    Err(InvalidLimit {
        input: input.to_owned(),
        reason,
        message,
        bound,
    })
}

fn legacy_integer(input: &str) -> Option<i64> {
    let input = input.trim();
    let unsigned = input.strip_prefix(['-', '+']).unwrap_or(input);
    let whole = match unsigned.split_once('.') {
        Some((whole, fraction)) if !fraction.is_empty() && fraction.bytes().all(|b| b == b'0') => {
            whole
        }
        Some(_) => return None,
        None => unsigned,
    };
    let mut number = 0_i64;
    for digits in whole.split('_') {
        if digits.is_empty() || !digits.bytes().all(|b| b.is_ascii_digit()) {
            return None;
        }
        for digit in digits.bytes() {
            number = number
                .saturating_mul(10)
                .saturating_add(i64::from(digit - b'0'));
        }
    }
    Some(if input.starts_with('-') {
        -number
    } else {
        number
    })
}

async fn read_collection<T: Serialize + Send + 'static>(
    db: ReadDb,
    key: &'static str,
    query: impl FnOnce(&Connection) -> rusqlite::Result<Vec<T>> + Send + 'static,
) -> Response {
    match tokio::task::spawn_blocking(move || query(&db.connect()?)).await {
        Ok(Ok(rows)) => Json(json!({"count": rows.len(), (key): rows})).into_response(),
        _ => (
            StatusCode::INTERNAL_SERVER_ERROR,
            Json(json!({"detail": "Cannot read the legacy database"})),
        )
            .into_response(),
    }
}

pub(crate) fn select_ai(
    conn: &Connection,
    query: AiQuery,
    limit: i64,
) -> rusqlite::Result<Vec<AiSession>> {
    let mut filters = Filters::new(query.dates, "updated_at");
    filters.equal("tool", query.tool);
    filters.contains(
        "(title LIKE ? ESCAPE '!' OR workspace_path LIKE ? ESCAPE '!' OR id IN (
            SELECT session_id FROM ai_turns WHERE user_prompt LIKE ? ESCAPE '!' OR assistant_reply LIKE ? ESCAPE '!'
        ))",
        4,
        query.q.as_deref(),
    );
    let mut turns = conn.prepare(
        "SELECT id, session_id, turn_index, timestamp, user_prompt, assistant_reply, model
         FROM ai_turns WHERE session_id = ? ORDER BY turn_index ASC",
    )?;
    filters.select(
        conn,
        "SELECT id, tool, external_id, title, workspace_path, started_at, updated_at, source_file, file_mtime, turn_count FROM ai_sessions",
        limit,
        |row| {
            let id: i64 = row.get(0)?;
            let turns = turns.query_map([id], ai_turn)?.collect::<rusqlite::Result<_>>()?;
            Ok(AiSession {
                id,
                tool: row.get(1)?,
                external_id: row.get(2)?,
                title: row.get(3)?,
                workspace_path: row.get(4)?,
                started_at: row.get(5)?,
                updated_at: row.get(6)?,
                source_file: row.get(7)?,
                file_mtime: row.get(8)?,
                turn_count: row.get(9)?,
                turns,
            })
        },
    )
}

fn ai_turn(row: &Row<'_>) -> rusqlite::Result<AiTurn> {
    Ok(AiTurn {
        id: row.get(0)?,
        session_id: row.get(1)?,
        turn_index: row.get(2)?,
        timestamp: row.get(3)?,
        user_prompt: row.get(4)?,
        assistant_reply: row.get(5)?,
        model: row.get(6)?,
    })
}

pub(crate) fn compact_ai_sessions(
    conn: &Connection,
    query: AiQuery,
    limit: i64,
) -> rusqlite::Result<Vec<serde_json::Value>> {
    let terms: Vec<_> = query
        .q
        .as_deref()
        .unwrap_or_default()
        .split_whitespace()
        .map(str::to_lowercase)
        .collect();
    Ok(select_ai(conn, query, limit)?
        .into_iter()
        .map(|mut session| {
            if !terms.is_empty() {
                session.turns.sort_by_cached_key(|turn| {
                    let text =
                        format!("{} {}", turn.user_prompt, turn.assistant_reply).to_lowercase();
                    !terms.iter().any(|term| text.contains(term))
                });
            }
            let turns: Vec<_> = session.turns.into_iter().take(10).map(|turn| json!({
            "id": turn.id,
            "turn_index": turn.turn_index,
            "timestamp": turn.timestamp,
            "user_prompt": turn.user_prompt.chars().take(400).collect::<String>(),
            "assistant_reply": turn.assistant_reply.chars().take(400).collect::<String>(),
            "model": turn.model,
        })).collect();
            json!({
                "id": session.id,
                "tool": session.tool,
                "title": session.title,
                "workspace_path": session.workspace_path,
                "source_file": session.source_file,
                "started_at": session.started_at,
                "updated_at": session.updated_at,
                "turn_count": session.turn_count,
                "turns": turns,
            })
        })
        .collect())
}

pub(crate) fn select_im(
    conn: &Connection,
    query: ImQuery,
    limit: i64,
) -> rusqlite::Result<Vec<ImRecord>> {
    let mut filters = Filters::new(query.dates, "timestamp");
    filters.equal("platform", query.platform);
    filters.equal("category", query.category);
    filters.contains(
        "(peer_or_channel LIKE ? ESCAPE '!' OR summary_text LIKE ? ESCAPE '!')",
        2,
        query.q.as_deref(),
    );
    filters.select(
        conn,
        "SELECT id, timestamp, ended_at, duration_sec, platform, source_mode, category,
         peer_or_channel, summary_text, direction, external_id FROM im_activities",
        limit,
        |row| {
            Ok(ImRecord {
                id: row.get(0)?,
                timestamp: row.get(1)?,
                ended_at: row.get(2)?,
                duration_sec: row.get(3)?,
                platform: row.get(4)?,
                source_mode: row.get(5)?,
                category: row.get(6)?,
                peer_or_channel: row.get(7)?,
                summary_text: row.get(8)?,
                direction: row.get(9)?,
                external_id: row.get(10)?,
            })
        },
    )
}

pub(crate) fn select_git(
    conn: &Connection,
    query: GitQuery,
    limit: i64,
) -> rusqlite::Result<Vec<GitEvent>> {
    let mut filters = Filters::new(query.dates, "timestamp");
    filters.equal("event_type", query.event_type);
    filters.select(
        conn,
        "SELECT id, timestamp, event_type, repo_or_root, branch, commit_hash, author, title_or_path, detail
         FROM git_and_file_events",
        limit,
        |row| Ok(GitEvent {
            id: row.get(0)?,
            timestamp: row.get(1)?,
            event_type: row.get(2)?,
            repo_or_root: row.get(3)?,
            branch: row.get(4)?,
            commit_hash: row.get(5)?,
            author: row.get(6)?,
            title_or_path: row.get(7)?,
            detail: row.get(8)?,
        }),
    )
}

struct Filters {
    timestamp: &'static str,
    clauses: Vec<String>,
    params: Vec<Value>,
}

impl Filters {
    fn new(dates: DateRange, timestamp: &'static str) -> Self {
        let mut filters = Self {
            timestamp,
            clauses: Vec::new(),
            params: Vec::new(),
        };
        for (bound, op, suffix) in [
            (dates.start_date, ">=", "T00:00:00"),
            (dates.end_date, "<=", "T23:59:59.999999"),
        ] {
            if let Some(bound) = bound.as_deref().map(str::trim).filter(|s| !s.is_empty()) {
                let mut value = bound.to_owned();
                if value.chars().count() == 10
                    && value.chars().nth(4) == Some('-')
                    && value.chars().nth(7) == Some('-')
                {
                    value.push_str(suffix);
                }
                filters.clauses.push(format!("{timestamp} {op} ?"));
                filters.params.push(Value::Text(value));
            }
        }
        filters
    }

    fn equal(&mut self, column: &'static str, value: Option<String>) {
        if let Some(value) = value.filter(|s| !s.is_empty()) {
            self.clauses.push(format!("{column} = ?"));
            self.params.push(Value::Text(value));
        }
    }

    fn contains(&mut self, clause: &'static str, values: usize, query: Option<&str>) {
        if let Some(query) = query.filter(|s| !s.is_empty()) {
            let pattern = format!(
                "%{}%",
                query
                    .replace('!', "!!")
                    .replace('%', "!%")
                    .replace('_', "!_")
            );
            self.clauses.push(clause.to_owned());
            self.params
                .extend(std::iter::repeat_n(Value::Text(pattern), values));
        }
    }

    fn select<T>(
        mut self,
        conn: &Connection,
        columns_and_table: &'static str,
        limit: i64,
        map: impl FnMut(&Row<'_>) -> rusqlite::Result<T>,
    ) -> rusqlite::Result<Vec<T>> {
        let mut sql = columns_and_table.to_owned();
        if !self.clauses.is_empty() {
            sql.push_str(" WHERE ");
            sql.push_str(&self.clauses.join(" AND "));
        }
        sql.push_str(&format!(
            " ORDER BY {} DESC, id DESC LIMIT ?",
            self.timestamp
        ));
        self.params.push(Value::Integer(limit));
        conn.prepare(&sql)?
            .query_map(params_from_iter(self.params), map)?
            .collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn database(sql: &str) -> Connection {
        let connection = Connection::open_in_memory().unwrap();
        connection.execute_batch(sql).unwrap();
        connection
    }

    fn march_fifth() -> DateRange {
        DateRange {
            start_date: Some("2025-03-05".into()),
            end_date: Some("2025-03-05".into()),
        }
    }

    #[test]
    fn assistant_text_selects_a_session_with_every_turn_in_index_order() {
        let conn = database(
            "CREATE TABLE ai_sessions (
                 id INTEGER PRIMARY KEY, tool TEXT, external_id TEXT, title TEXT,
                 workspace_path TEXT, started_at TEXT, updated_at TEXT, source_file TEXT,
                 file_mtime REAL, turn_count INTEGER
             );
             CREATE TABLE ai_turns (
                 id INTEGER PRIMARY KEY, session_id INTEGER, turn_index INTEGER, timestamp TEXT,
                 user_prompt TEXT, assistant_reply TEXT, model TEXT
             );
             INSERT INTO ai_sessions VALUES
                (1, 'codex', 's1', 'Planning', '', '2025-03-04T22:00:00', '2025-03-05T09:00:00', '', 1, 2),
                (2, 'claude', 's2', 'Budget', '', '2025-03-05T08:00:00', '2025-03-05T10:00:00', '', 1, 1);
             INSERT INTO ai_turns VALUES
                (1, 1, 2, '2025-03-05T09:00:00', 'Next', 'Budget response', 'mock-model'),
                (2, 1, 1, '2025-03-04T22:00:00', 'First', 'Initial response', 'mock-model'),
                (3, 2, 1, '2025-03-05T10:00:00', 'First', 'Budget response', 'mock-model');",
        );
        let query = AiQuery {
            dates: march_fifth(),
            q: Some("Budget".into()),
            tool: Some("codex".into()),
            ..AiQuery::default()
        };
        let sessions = select_ai(&conn, query, 1).unwrap();
        let [session] = sessions.as_slice() else {
            panic!("expected one Codex session")
        };
        assert_eq!(session.id, 1);
        assert_eq!(session.turn_count, 2);
        let turns: Vec<_> = session
            .turns
            .iter()
            .map(|turn| (turn.turn_index, turn.assistant_reply.as_str()))
            .collect();
        assert_eq!(turns, [(1, "Initial response"), (2, "Budget response")]);
    }

    #[test]
    fn message_search_treats_wildcards_literally_and_uses_stable_order() {
        let conn = database(
            "CREATE TABLE im_activities (
                 id INTEGER PRIMARY KEY, timestamp TEXT, ended_at TEXT DEFAULT '',
                 duration_sec REAL DEFAULT 0, platform TEXT, source_mode TEXT DEFAULT 'local_uia',
                 category TEXT, peer_or_channel TEXT DEFAULT '', summary_text TEXT,
                 direction TEXT DEFAULT 'mixed', external_id TEXT DEFAULT ''
             );
             INSERT INTO im_activities (id, timestamp, platform, category, summary_text) VALUES
                (1, '2025-03-05T08:00:00', 'feishu', 'chat', 'sync_%!'),
                (2, '2025-03-05T08:00:00', 'feishu', 'chat', 'review_%!'),
                (3, '2025-03-05T09:00:00', 'feishu', 'chat', 'not literal_x!'),
                (4, '2025-03-06T08:00:00', 'feishu', 'chat', 'later_%!'),
                (5, '2025-03-05T09:00:00', 'imap', 'chat', 'other_%!');",
        );
        let query = ImQuery {
            dates: march_fifth(),
            platform: Some("feishu".into()),
            category: Some("chat".into()),
            q: Some("_%!".into()),
            ..ImQuery::default()
        };
        let ids: Vec<_> = select_im(&conn, query, 50)
            .unwrap()
            .into_iter()
            .map(|record| record.id)
            .collect();
        assert_eq!(ids, [2, 1]);
    }

    #[test]
    fn file_or_git_limit_applies_after_filtering() {
        let conn = database(
            "CREATE TABLE git_and_file_events (
                 id INTEGER PRIMARY KEY, timestamp TEXT, event_type TEXT, repo_or_root TEXT DEFAULT '',
                 branch TEXT DEFAULT '', commit_hash TEXT DEFAULT '', author TEXT DEFAULT '', title_or_path TEXT,
                 detail TEXT DEFAULT ''
             );
             INSERT INTO git_and_file_events (id, timestamp, event_type, title_or_path) VALUES
                (1, '2025-03-05T08:00:00', 'commit', 'Initial'),
                (2, '2025-03-05T08:00:00', 'commit', 'Review'),
                (3, '2025-03-05T10:00:00', 'file', 'example.rs'),
                (4, '2025-03-06T10:00:00', 'commit', 'Later');",
        );
        let query = GitQuery {
            dates: march_fifth(),
            event_type: Some("commit".into()),
            ..GitQuery::default()
        };
        let events = select_git(&conn, query, 1).unwrap();
        assert_eq!(events.len(), 1);
        assert_eq!(events[0].id, 2);
        assert_eq!(events[0].title_or_path, "Review");
    }
}
