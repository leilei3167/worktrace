use std::collections::HashMap;

use axum::extract::{Query, State};
use axum::http::StatusCode;
use axum::response::{IntoResponse, Response};
use axum::routing::get;
use axum::{Json, Router};
use rusqlite::{Connection, OptionalExtension, Row, types::ValueRef};
use serde_json::{Map, Value, json};

use crate::storage::ReadDb;

pub fn routes(db: ReadDb) -> Router {
    Router::new()
        .route("/api/item-detail", get(get_detail))
        .with_state(db)
}

pub fn item_detail(conn: &Connection, source: &str, id: i64) -> rusqlite::Result<Option<Value>> {
    let (kind, sql) = match source.trim().to_lowercase().as_str() {
        "ai_turn" => ("ai_turn",
            "SELECT t.id, t.session_id, t.turn_index, t.timestamp, t.user_prompt, t.assistant_reply,
                    t.model, s.tool, s.title AS session_title, s.workspace_path, s.external_id
             FROM ai_turns t JOIN ai_sessions s ON s.id = t.session_id WHERE t.id = ?1"),
        "card" | "work_card" => ("work_card", "SELECT * FROM work_cards WHERE id = ?1"),
        "ai" | "ai_session" => ("ai_session", "SELECT * FROM ai_sessions WHERE id = ?1"),
        "window" => ("window", "SELECT * FROM window_events WHERE id = ?1"),
        "ocr" | "screen_ocr" => ("screen_ocr", "SELECT * FROM screen_ocr_records WHERE id = ?1"),
        "input" | "input_buffer" => ("input_buffer", "SELECT * FROM input_buffers WHERE id = ?1"),
        "clipboard" => ("clipboard", "SELECT * FROM clipboard_events WHERE id = ?1"),
        "im" | "feishu" | "im_activity" => ("im_activity", "SELECT * FROM im_activities WHERE id = ?1"),
        "git" | "file" | "git_file" | "git_commit" | "file_modified" | "file_created" | "file_deleted" =>
            ("git_file", "SELECT * FROM git_and_file_events WHERE id = ?1"),
        "report" | "saved_report" => ("saved_report", "SELECT * FROM saved_reports WHERE id = ?1"),
        _ => return Ok(None),
    };
    let Some(mut fields) = conn.query_row(sql, [id], row_object).optional()? else {
        return Ok(None);
    };
    fields.insert("source_type".into(), Value::from(kind));
    match kind {
        "ai_session" => {
            let mut statement = conn.prepare(
                "SELECT * FROM ai_turns WHERE session_id = ?1 ORDER BY turn_index ASC, id ASC",
            )?;
            let turns = statement
                .query_map([id], |row| row_object(row).map(Value::Object))?
                .collect::<rusqlite::Result<Vec<_>>>()?;
            fields.insert("turns".into(), Value::Array(turns));
        }
        "work_card" => {
            for (column, key) in [
                ("key_outputs_json", "key_outputs"),
                ("source_refs_json", "source_refs"),
            ] {
                let value = fields
                    .get(column)
                    .and_then(Value::as_str)
                    .and_then(|raw| serde_json::from_str(raw).ok())
                    .unwrap_or_else(|| json!([]));
                fields.insert(key.into(), value);
            }
        }
        _ => {}
    }
    Ok(Some(Value::Object(fields)))
}

fn row_object(row: &Row<'_>) -> rusqlite::Result<Map<String, Value>> {
    row.as_ref()
        .column_names()
        .into_iter()
        .enumerate()
        .map(|(index, name)| {
            let raw = row.get_ref(index)?;
            let value = match raw {
                ValueRef::Null => Value::Null,
                ValueRef::Integer(value) => Value::from(value),
                ValueRef::Real(value) => Value::from(value),
                ValueRef::Text(bytes) | ValueRef::Blob(bytes) => {
                    let text = std::str::from_utf8(bytes).map_err(|error| {
                        rusqlite::Error::FromSqlConversionFailure(
                            index,
                            raw.data_type(),
                            Box::new(error),
                        )
                    })?;
                    Value::from(text)
                }
            };
            Ok((name.to_owned(), value))
        })
        .collect()
}

async fn get_detail(
    State(db): State<ReadDb>,
    Query(query): Query<HashMap<String, String>>,
) -> Response {
    let (source, id) = match detail_query(query) {
        Ok(values) => values,
        Err(errors) => {
            return (
                StatusCode::UNPROCESSABLE_ENTITY,
                Json(json!({"detail": errors})),
            )
                .into_response();
        }
    };
    match tokio::task::spawn_blocking(move || item_detail(&db.connect()?, &source, id)).await {
        Ok(Ok(Some(item))) => Json(json!({"ok": true, "item": item})).into_response(),
        Ok(Ok(None)) => failure(StatusCode::NOT_FOUND, "Item not found"),
        _ => failure(
            StatusCode::INTERNAL_SERVER_ERROR,
            "Cannot read the legacy database",
        ),
    }
}

fn detail_query(mut query: HashMap<String, String>) -> Result<(String, i64), Vec<Value>> {
    let source = query.remove("source");
    let mut errors = Vec::new();
    let missing = |field| json!({"type": "missing", "loc": ["query", field], "msg": "Field required", "input": null});
    if source.is_none() {
        errors.push(missing("source"));
    }
    let id = match query.remove("id") {
        Some(input) => match input.trim().parse::<i64>() {
            Ok(id) if id >= 1 => Some(id),
            Ok(_) => {
                errors.push(json!({"type": "greater_than_equal", "loc": ["query", "id"],
                    "msg": "Input should be greater than or equal to 1", "input": input, "ctx": {"ge": 1}}));
                None
            }
            Err(_) => {
                errors.push(json!({"type": "int_parsing", "loc": ["query", "id"],
                    "msg": "Input should be a valid integer, unable to parse string as an integer", "input": input}));
                None
            }
        },
        None => {
            errors.push(missing("id"));
            None
        }
    };
    source.zip(id).ok_or(errors)
}

fn failure(status: StatusCode, reason: &'static str) -> Response {
    (status, Json(json!({"detail": reason}))).into_response()
}

#[cfg(test)]
mod tests {
    use std::fs;
    use std::io::{Read, Write};
    use std::net::TcpStream;
    use std::path::PathBuf;
    use std::time::{Duration, SystemTime, UNIX_EPOCH};

    use rusqlite::Connection;
    use serde_json::{Value, json};

    use super::*;

    struct TestDb(PathBuf);

    impl TestDb {
        fn new() -> Self {
            let nanos = SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap()
                .as_nanos();
            let path = std::env::temp_dir().join(format!(
                "worktrace_detail_{}_{}",
                std::process::id(),
                nanos
            ));
            fs::create_dir(&path).unwrap();
            Self(path.canonicalize().unwrap())
        }
    }

    impl Drop for TestDb {
        fn drop(&mut self) {
            let _ = fs::remove_file(self.0.join("worktrace.db"));
            let _ = fs::remove_dir(&self.0);
        }
    }

    fn seed_ai(db: &Connection) {
        db.execute_batch(
            "CREATE TABLE ai_sessions (
            id INTEGER PRIMARY KEY, tool TEXT, title TEXT, workspace_path TEXT, external_id TEXT
        );
        CREATE TABLE ai_turns (
            id INTEGER PRIMARY KEY, session_id INTEGER, turn_index INTEGER, timestamp TEXT,
            user_prompt TEXT, assistant_reply TEXT, model TEXT
        );
        INSERT INTO ai_sessions VALUES (3, 'codex', 'Synthetic session', 'fixture', 's-3');
        INSERT INTO ai_turns VALUES
          (2, 3, 1, '2025-03-05T12:30:00', 'Follow-up', 'Done', ''),
          (4, 3, 0, '2025-03-05T12:00:00', 'Review changes', 'Done', 'local'),
          (5, 3, 0, '2025-03-05T12:01:00', 'Second first turn', '', '');",
        )
        .unwrap();
    }

    #[tokio::test]
    async fn detail_http_joins_the_requested_ai_turn() {
        let fixture = TestDb::new();
        seed_ai(&Connection::open(fixture.0.join("worktrace.db")).unwrap());
        let app = routes(ReadDb::in_directory(&fixture.0).unwrap());
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        let server = tokio::spawn(async { axum::serve(listener, app).await.unwrap() });
        let response = tokio::task::spawn_blocking(move || {
            let mut stream = TcpStream::connect(addr).unwrap();
            stream.set_read_timeout(Some(Duration::from_secs(5))).unwrap();
            write!(stream, "GET /api/item-detail?source=ai_turn&id=4 HTTP/1.1\r\nHost: {addr}\r\nConnection: close\r\n\r\n").unwrap();
            let mut response = String::new();
            stream.read_to_string(&mut response).unwrap();
            response
        }).await.unwrap();
        server.abort();
        let (headers, payload) = response.split_once("\r\n\r\n").unwrap();
        assert!(headers.starts_with("HTTP/1.1 200 "), "{response}");
        assert_eq!(
            serde_json::from_str::<Value>(payload).unwrap(),
            json!({
                "ok": true,
                "item": {
                    "source_type": "ai_turn", "id": 4, "session_id": 3, "turn_index": 0,
                    "timestamp": "2025-03-05T12:00:00", "user_prompt": "Review changes",
                    "assistant_reply": "Done", "model": "local", "tool": "codex",
                    "session_title": "Synthetic session", "workspace_path": "fixture", "external_id": "s-3"
                }
            })
        );
    }

    #[test]
    fn card_alias_preserves_raw_fields_and_decodes_legacy_json() {
        let db = Connection::open_in_memory().unwrap();
        db.execute_batch(r#"
            CREATE TABLE work_cards (id INTEGER PRIMARY KEY, title TEXT, generated_by TEXT,
                                     key_outputs_json TEXT, source_refs_json TEXT);
            INSERT INTO work_cards VALUES (9, 'Manual task', 'manual', '["Decision"]', 'broken json');
        "#).unwrap();
        let item = item_detail(&db, " CARD ", 9).unwrap().unwrap();
        assert_eq!(
            item,
            json!({
                "id": 9, "title": "Manual task", "generated_by": "manual", "source_type": "work_card",
                "key_outputs_json": "[\"Decision\"]", "key_outputs": ["Decision"],
                "source_refs_json": "broken json", "source_refs": []
            })
        );
    }

    #[test]
    fn ai_session_orders_turns_by_index_then_id() {
        let db = Connection::open_in_memory().unwrap();
        seed_ai(&db);
        let item = item_detail(&db, " AI ", 3).unwrap().unwrap();
        assert_eq!(item["source_type"], "ai_session");
        assert_eq!(
            item["turns"]
                .as_array()
                .unwrap()
                .iter()
                .map(|turn| turn["id"].as_i64().unwrap())
                .collect::<Vec<_>>(),
            [4, 5, 2]
        );
        assert_eq!(item["turns"][0]["assistant_reply"], "Done");
    }

    #[test]
    fn legacy_sources_return_the_selected_row_and_canonical_kind() {
        let db = Connection::open_in_memory().unwrap();
        let sources = [
            ("window_events", "window", &["window"][..]),
            (
                "screen_ocr_records",
                "screen_ocr",
                &["ocr", "screen_ocr"][..],
            ),
            (
                "input_buffers",
                "input_buffer",
                &["input", "input_buffer"][..],
            ),
            ("clipboard_events", "clipboard", &["clipboard"][..]),
            (
                "im_activities",
                "im_activity",
                &["im", "feishu", "im_activity"][..],
            ),
            (
                "git_and_file_events",
                "git_file",
                &[
                    "git",
                    "file",
                    "git_file",
                    "git_commit",
                    "file_modified",
                    "file_created",
                    "file_deleted",
                ][..],
            ),
            (
                "saved_reports",
                "saved_report",
                &["report", "saved_report"][..],
            ),
        ];
        for (table, kind, aliases) in sources {
            db.execute_batch(&format!(
                "CREATE TABLE {table} (id INTEGER PRIMARY KEY, legacy_value TEXT);
                 INSERT INTO {table} VALUES (7, '{kind}');"
            ))
            .unwrap();
            for alias in aliases {
                assert_eq!(
                    item_detail(&db, alias, 7).unwrap(),
                    Some(json!({
                        "id": 7, "source_type": kind, "legacy_value": kind
                    })),
                    "{alias}"
                );
                assert!(item_detail(&db, alias, 8).unwrap().is_none(), "{alias}");
            }
        }
        assert!(item_detail(&db, "saved_reports", 7).unwrap().is_none());
    }
}
