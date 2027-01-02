use std::collections::BTreeMap;
use std::sync::Arc;

use axum::extract::{Path, Query, Request, State};
use axum::http::{StatusCode, header};
use axum::middleware::{self, Next};
use axum::response::{IntoResponse, Response};
use axum::routing::{get, post, put};
use axum::{Extension, Json, Router};
use chrono::{Datelike, Days, Local, NaiveDate, SecondsFormat};
use rusqlite::Connection;
use serde::{Deserialize, Serialize};
use serde_json::json;

use crate::model_report::{RemoteModelAccess, ReportAccess};
use crate::report_writes::{self, ReportDraft, ReportKind};
use crate::storage::{ReadDb, WriteLease};
use crate::{config::LegacyConfig, report_context::ReportPeriod};

#[derive(Default, Deserialize)]
pub(crate) struct ReportDates {
    date: Option<String>,
    start_date: Option<String>,
    end_date: Option<String>,
}

impl ReportDates {
    pub(crate) fn has_explicit_range(&self) -> bool {
        nonempty(&self.start_date).is_some() && nonempty(&self.end_date).is_some()
    }
}

#[derive(Deserialize)]
struct ReportPreview {
    report_type: Option<String>,
    style: Option<String>,
    #[serde(flatten)]
    dates: ReportDates,
}

#[derive(Deserialize)]
struct CreateReport {
    #[serde(default)]
    report_type: String,
    #[serde(flatten)]
    dates: ReportDates,
    markdown: String,
    #[serde(default)]
    source: String,
    #[serde(default)]
    style: String,
}

#[derive(Deserialize)]
struct UpdateReport {
    markdown: String,
    source: Option<String>,
}

#[derive(Deserialize)]
struct CalendarQuery {
    month: Option<String>,
}

#[derive(Serialize)]
struct CalendarEntry {
    id: i64,
    report_type: String,
    report_date: String,
    start_date: String,
    end_date: String,
    source: String,
    style: String,
    model: String,
    updated_at: String,
    preview: String,
}

pub fn routes(db: ReadDb, write: Option<Arc<WriteLease>>, remote: RemoteModelAccess) -> Router {
    let availability = Extension(ReportAccess(write.is_some(), remote));
    let gate = middleware::from_fn_with_state(write, require_write);
    Router::new()
        .route("/api/report", get(report_preview).layer(availability))
        .route(
            "/api/llm/test",
            post(crate::model_report::connectivity::test_connection).route_layer(gate.clone()),
        )
        .route(
            "/api/report/generate-llm",
            post(crate::model_report::generate)
                .layer(axum::extract::DefaultBodyLimit::max(16 * 1024))
                .route_layer(gate.clone()),
        )
        .route(
            "/api/report/generate-llm-stream",
            post(crate::model_report::stream::generate)
                .layer(axum::extract::DefaultBodyLimit::max(16 * 1024))
                .route_layer(gate.clone()),
        )
        .route("/api/reports/calendar", get(calendar))
        .layer(Extension(remote))
        .with_state(db)
        .route(
            "/api/reports",
            post(create_report).route_layer(gate.clone()),
        )
        .route(
            "/api/reports/{report_id}",
            put(update_report).delete(delete_report).route_layer(gate),
        )
}

async fn report_preview(
    State(db): State<ReadDb>,
    Extension(access): Extension<crate::model_report::ReportAccess>,
    Query(query): Query<ReportPreview>,
) -> Response {
    let now = Local::now().fixed_offset();
    let weekly =
        nonempty(&query.report_type).is_some_and(|kind| kind.eq_ignore_ascii_case("weekly"));
    let kind = if weekly {
        ReportKind::Weekly
    } else {
        ReportKind::Daily
    };
    let Some((first, last)) = report_range(&query.dates, kind, now.date_naive()) else {
        return failure(StatusCode::UNPROCESSABLE_ENTITY, "Invalid report dates");
    };
    if first > last {
        return failure(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Report start must not follow report end",
        );
    }
    let result = tokio::task::spawn_blocking(
        move || -> Result<_, Box<dyn std::error::Error + Send + Sync>> {
            let templates =
                LegacyConfig::from_directory(db.data_directory())?.report_templates()?;
            let daily_prompt = templates.report_prompt.clone();
            let weekly_prompt = templates.weekly_report_prompt.clone();
            let period = ReportPeriod {
                weekly,
                detailed: query.style.as_deref() == Some("detailed"),
                first,
                last,
            };
            let mut preview = period.generate(&db.connect()?, templates, now)?;
            preview["report_prompt"] = json!(daily_prompt);
            preview["weekly_report_prompt"] = json!(weekly_prompt);
            let available = crate::model_report::generation_available(&db, access);
            preview["llm_configured"] = json!(available);
            preview["generation_available"] = json!(available);
            Ok(preview)
        },
    )
    .await;
    match result {
        Ok(Ok(preview)) => ([(header::CACHE_CONTROL, "no-store")], Json(preview)).into_response(),
        _ => failure(
            StatusCode::INTERNAL_SERVER_ERROR,
            "Cannot read the report preview",
        ),
    }
}

async fn require_write(
    State(write): State<Option<Arc<WriteLease>>>,
    mut request: Request,
    next: Next,
) -> Response {
    let Some(lease) = write else {
        return failure(
            StatusCode::CONFLICT,
            "Report writes require an isolated copy",
        );
    };
    request.extensions_mut().insert(lease);
    next.run(request).await
}

async fn calendar(State(db): State<ReadDb>, Query(query): Query<CalendarQuery>) -> Response {
    let prefix: String = nonempty(&query.month)
        .unwrap_or_default()
        .chars()
        .take(7)
        .collect();
    let month = if prefix.len() == 7 && parse_day(&format!("{prefix}-01")).is_some() {
        prefix
    } else {
        Local::now().format("%Y-%m").to_string()
    };
    match tokio::task::spawn_blocking(move || {
        let days = calendar_days(&db.connect()?, &month)?;
        Ok::<_, rusqlite::Error>((month, days))
    })
    .await
    {
        Ok(Ok((month, days))) => Json(json!({"month": month, "days": days})).into_response(),
        _ => failure(
            StatusCode::INTERNAL_SERVER_ERROR,
            "Cannot read the legacy database",
        ),
    }
}

fn calendar_days(
    connection: &Connection,
    month: &str,
) -> rusqlite::Result<BTreeMap<String, Vec<CalendarEntry>>> {
    let mut statement = connection.prepare(
        "SELECT id, report_type, report_date, start_date, end_date, source, style, model, updated_at, markdown
         FROM saved_reports WHERE report_date LIKE ?1 ORDER BY report_date DESC, updated_at DESC, id DESC",
    )?;
    let rows = statement.query_map([format!("{month}-%")], |row| {
        let markdown: String = row.get(9)?;
        Ok(CalendarEntry {
            id: row.get(0)?,
            report_type: row.get(1)?,
            report_date: row.get(2)?,
            start_date: row.get(3)?,
            end_date: row.get(4)?,
            source: row.get(5)?,
            style: row.get(6)?,
            model: row.get(7)?,
            updated_at: row.get(8)?,
            preview: markdown.chars().take(120).collect(),
        })
    })?;
    let mut days = BTreeMap::<_, Vec<_>>::new();
    for row in rows {
        let row = row?;
        days.entry(row.report_date.clone()).or_default().push(row);
    }
    Ok(days)
}

async fn create_report(
    Extension(lease): Extension<Arc<WriteLease>>,
    Json(request): Json<CreateReport>,
) -> Response {
    if request.markdown.trim().is_empty() {
        return failure(StatusCode::BAD_REQUEST, "markdown must not be empty");
    }
    let kind = if request.report_type.trim().eq_ignore_ascii_case("weekly") {
        ReportKind::Weekly
    } else {
        ReportKind::Daily
    };
    let Some((start_date, end_date)) =
        report_range(&request.dates, kind, Local::now().date_naive())
    else {
        return failure(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Expected a date in YYYY-MM-DD format",
        );
    };
    match write_db(lease, move |connection| {
        let draft = ReportDraft {
            kind,
            start_date,
            end_date,
            markdown: request.markdown.trim(),
            source: &request.source,
            style: &request.style,
        };
        report_writes::create_saved_report(connection, draft, &local_timestamp())
    })
    .await
    {
        Ok(report) => Json(json!({"ok": true, "id": report.id, "report": report})).into_response(),
        Err(error) => error,
    }
}

async fn update_report(
    Extension(lease): Extension<Arc<WriteLease>>,
    Path(id): Path<i64>,
    Json(request): Json<UpdateReport>,
) -> Response {
    if request.markdown.trim().is_empty() {
        return failure(StatusCode::BAD_REQUEST, "markdown must not be empty");
    }
    match write_db(lease, move |connection| {
        report_writes::update_saved_report(
            connection,
            id,
            request.markdown.trim(),
            request.source.as_deref(),
            &local_timestamp(),
        )
    })
    .await
    {
        Ok(Some(report)) => Json(json!({"ok": true, "report": report})).into_response(),
        Ok(None) => failure(StatusCode::NOT_FOUND, "Saved report not found"),
        Err(error) => error,
    }
}

async fn delete_report(
    Extension(lease): Extension<Arc<WriteLease>>,
    Path(id): Path<i64>,
) -> Response {
    match write_db(lease, move |connection| {
        report_writes::delete_saved_report(connection, id)
    })
    .await
    {
        Ok(true) => Json(json!({"ok": true, "deleted_id": id})).into_response(),
        Ok(false) => failure(StatusCode::NOT_FOUND, "Saved report not found"),
        Err(error) => error,
    }
}

pub(crate) fn report_range(
    request: &ReportDates,
    kind: ReportKind,
    today: NaiveDate,
) -> Option<(NaiveDate, NaiveDate)> {
    let date = nonempty(&request.date);
    let start = nonempty(&request.start_date);
    let end = nonempty(&request.end_date);
    if let (Some(start), Some(end)) = (start, end) {
        return Some((parse_day(start)?, parse_day(end)?));
    }
    match kind {
        ReportKind::Daily | ReportKind::Custom => {
            let day = match date.or(start) {
                Some(raw) => parse_day(raw)?,
                None => today,
            };
            Some((day, day))
        }
        ReportKind::Weekly => {
            let days = Days::new(6);
            match (date, start, end) {
                (None, Some(start), _) => {
                    let start = parse_day(start)?;
                    Some((start, start.checked_add_days(days)?))
                }
                (None, None, Some(end)) => {
                    let end = parse_day(end)?;
                    Some((end.checked_sub_days(days)?, end))
                }
                _ => {
                    let reference = match date {
                        Some(raw) => parse_day(raw)?,
                        None => today,
                    };
                    let monday = reference.checked_sub_days(Days::new(u64::from(
                        reference.weekday().num_days_from_monday(),
                    )))?;
                    Some((monday, monday.checked_add_days(days)?))
                }
            }
        }
    }
}

fn nonempty(value: &Option<String>) -> Option<&str> {
    value
        .as_deref()
        .map(str::trim)
        .filter(|value| !value.is_empty())
}

fn parse_day(raw: &str) -> Option<NaiveDate> {
    NaiveDate::parse_from_str(raw.get(..10)?, "%Y-%m-%d").ok()
}

pub(crate) fn local_timestamp() -> String {
    Local::now().to_rfc3339_opts(SecondsFormat::Micros, false)
}

async fn write_db<T: Send + 'static>(
    lease: Arc<WriteLease>,
    action: impl FnOnce(&mut Connection) -> rusqlite::Result<T> + Send + 'static,
) -> Result<T, Response> {
    tokio::task::spawn_blocking(move || action(&mut lease.connect()?))
        .await
        .ok()
        .and_then(Result::ok)
        .ok_or_else(|| {
            failure(
                StatusCode::INTERNAL_SERVER_ERROR,
                "Cannot write the isolated database",
            )
        })
}

fn failure(status: StatusCode, detail: &'static str) -> Response {
    (status, Json(json!({"detail": detail}))).into_response()
}

#[cfg(all(test, windows))]
mod tests {
    use std::fs;
    use std::io::{Read, Write};
    use std::net::TcpStream;
    use std::path::PathBuf;
    use std::sync::atomic::{AtomicU64, Ordering};
    use std::time::{Duration, SystemTime, UNIX_EPOCH};

    use rusqlite::Connection;
    use serde_json::{Value, json};

    use super::*;

    fn routes(db: ReadDb, write: Option<Arc<WriteLease>>) -> Router {
        super::routes(db, write, RemoteModelAccess(false))
    }

    struct HistoryCopy(PathBuf);

    impl HistoryCopy {
        fn new() -> Self {
            static NEXT_FIXTURE: AtomicU64 = AtomicU64::new(0);
            let nonce = SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap()
                .as_nanos();
            let path = std::env::temp_dir().join(format!(
                "worktrace-report-http-{}-{nonce}-{}",
                std::process::id(),
                NEXT_FIXTURE.fetch_add(1, Ordering::Relaxed),
            ));
            fs::create_dir(&path).unwrap();
            let fixture = Self(path.canonicalize().unwrap());
            fs::write(
                fixture.0.join(".worktrace-native-copy"),
                b"worktrace-native-isolated-copy-v1\n",
            )
            .unwrap();
            let db = Connection::open(fixture.0.join("worktrace.db")).unwrap();
            db.execute_batch(
                "CREATE TABLE saved_reports (
                    id INTEGER PRIMARY KEY, report_type TEXT NOT NULL, report_date TEXT NOT NULL,
                    start_date TEXT NOT NULL, end_date TEXT NOT NULL, source TEXT NOT NULL,
                    style TEXT NOT NULL, model TEXT NOT NULL DEFAULT '', prompt_used TEXT NOT NULL DEFAULT '',
                    markdown TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                );
                CREATE VIRTUAL TABLE search_index USING fts5(
                    source_type, source_id UNINDEXED, timestamp UNINDEXED, title, body,
                    metadata_json UNINDEXED, tokenize='unicode61'
                );",
            ).unwrap();
            fixture
        }

        fn db(&self) -> ReadDb {
            ReadDb::in_directory(&self.0).unwrap()
        }
    }

    impl Drop for HistoryCopy {
        fn drop(&mut self) {
            for name in [
                ".worktrace-native-copy",
                "worktrace.db",
                "worktrace.db-shm",
                "worktrace.db-wal",
                "worktrace.db-journal",
            ] {
                let _ = fs::remove_file(self.0.join(name));
            }
            let _ = fs::remove_dir(&self.0);
        }
    }

    async fn request(app: Router, method: &str, path: &str, payload: Value) -> (u16, Value) {
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = listener.local_addr().unwrap();
        let server = tokio::spawn(async move { axum::serve(listener, app).await.unwrap() });
        let method = method.to_owned();
        let path = path.to_owned();
        let result = tokio::task::spawn_blocking(move || {
            let mut stream = TcpStream::connect(address).unwrap();
            stream.set_read_timeout(Some(Duration::from_secs(5))).unwrap();
            let payload = if payload.is_null() { String::new() } else { payload.to_string() };
            write!(stream,
                "{method} {path} HTTP/1.0\r\nHost: {address}\r\nContent-Type: application/json\r\nContent-Length: {}\r\n\r\n{payload}",
                payload.len(),
            ).unwrap();
            let mut response = String::new();
            stream.read_to_string(&mut response).unwrap();
            let (headers, body) = response.split_once("\r\n\r\n").unwrap();
            (headers.split_whitespace().nth(1).unwrap().parse().unwrap(), serde_json::from_str(body).unwrap_or(Value::Null))
        }).await;
        server.abort();
        let _ = server.await;
        result.unwrap()
    }

    #[tokio::test(flavor = "multi_thread")]
    async fn posting_without_a_write_lease_is_rejected_before_opening_the_database() {
        let fixture = HistoryCopy::new();
        let db = fixture.db();
        fs::remove_file(fixture.0.join("worktrace.db")).unwrap();

        let (status, _) = request(
            routes(db, None),
            "POST",
            "/api/reports",
            json!({"markdown": "test"}),
        )
        .await;
        assert_eq!(status, 409);
    }

    #[tokio::test(flavor = "multi_thread")]
    async fn the_write_gate_does_not_change_existing_read_routes_on_the_same_paths() {
        let fixture = HistoryCopy::new();
        let app = Router::new()
            .route("/api/reports", get(|| async { StatusCode::NO_CONTENT }))
            .route(
                "/api/reports/{report_id}",
                get(|| async { StatusCode::NO_CONTENT }),
            )
            .merge(routes(fixture.db(), None));

        for (method, path, expected) in [
            ("GET", "/api/reports", 204),
            ("GET", "/api/reports/55", 204),
            ("PUT", "/api/reports/55", 409),
            ("DELETE", "/api/reports/55", 409),
        ] {
            let (status, _) = request(app.clone(), method, path, Value::Null).await;
            assert_eq!(status, expected);
        }
    }

    #[tokio::test(flavor = "multi_thread")]
    async fn creating_a_weekly_report_preserves_the_legacy_dates_and_markdown() {
        let fixture = HistoryCopy::new();
        let db = fixture.db();
        let markdown = "# \u{5468}\u{62a5}\n\n**worktraceweekly**";
        let app = Router::new()
            .route(
                "/api/reports",
                axum::routing::get(|| async { StatusCode::NO_CONTENT }),
            )
            .merge(routes(
                db.clone(),
                Some(Arc::new(db.acquire_write_lease().unwrap())),
            ));

        let (status, body) = request(app, "POST", "/api/reports", json!({
            "report_type": " Weekly ", "date": " 2025-03-05T17:00:00 ", "start_date": "2025-04-01",
            "markdown": format!("\n{markdown}\n"), "source": " ", "style": " detailed ",
        })).await;

        assert_eq!(status, 200);
        assert_eq!(body["ok"], true);
        let id = body["id"].as_i64().unwrap();
        assert_eq!(body["report"]["id"], id);
        assert_eq!(body["report"]["start_date"], "2025-03-03");
        assert_eq!(body["report"]["end_date"], "2025-03-09");
        assert_eq!(body["report"]["report_date"], "2025-03-09");
        assert_eq!(body["report"]["source"], "manual");
        assert_eq!(body["report"]["style"], "detailed");
        assert_eq!(body["report"]["markdown"], markdown);
        let stored = crate::history::saved_report(&db.connect().unwrap(), id)
            .unwrap()
            .unwrap();
        assert_eq!(stored.markdown, markdown);
    }

    #[tokio::test(flavor = "multi_thread")]
    async fn editing_changes_the_body_and_source_without_replacing_the_original_report() {
        let fixture = HistoryCopy::new();
        let db = fixture.db();
        let app = Router::new()
            .route(
                "/api/reports/{report_id}",
                axum::routing::get(|| async { StatusCode::NO_CONTENT }),
            )
            .merge(routes(
                db.clone(),
                Some(Arc::new(db.acquire_write_lease().unwrap())),
            ));
        let (status, created) = request(
            app.clone(),
            "POST",
            "/api/reports",
            json!({
                "date": "2025-03-05", "markdown": "originalfixture", "source": "auto",
            }),
        )
        .await;
        assert_eq!(status, 200);
        let id = created["id"].as_i64().unwrap();
        let path = format!("/api/reports/{id}");

        let (status, body) = request(
            app.clone(),
            "PUT",
            &path,
            json!({
                "markdown": "  revisedfixture\n", "source": "manual",
            }),
        )
        .await;
        assert_eq!(status, 200);
        assert_eq!(body["report"]["id"], id);
        assert_eq!(
            body["report"]["created_at"],
            created["report"]["created_at"]
        );
        assert_eq!(body["report"]["report_date"], "2025-03-05");
        assert_eq!(body["report"]["markdown"], "revisedfixture");
        assert_eq!(body["report"]["source"], "manual");
        let (status, _) = request(
            app,
            "PUT",
            "/api/reports/9999",
            json!({"markdown": "unused"}),
        )
        .await;
        assert_eq!(status, 404);
    }

    #[tokio::test(flavor = "multi_thread")]
    async fn deleting_one_report_keeps_other_reports_and_their_search_entries() {
        let fixture = HistoryCopy::new();
        let db = fixture.db();
        let app = routes(
            db.clone(),
            Some(Arc::new(db.acquire_write_lease().unwrap())),
        );
        let mut ids = Vec::new();
        for markdown in ["removefixture", "keepfixture"] {
            let (status, body) = request(
                app.clone(),
                "POST",
                "/api/reports",
                json!({
                    "date": "2025-03-05", "markdown": markdown,
                }),
            )
            .await;
            assert_eq!(status, 200);
            ids.push(body["id"].as_i64().unwrap());
        }
        let [removed, kept] = ids.try_into().unwrap();
        let path = format!("/api/reports/{removed}");

        let (status, body) = request(app.clone(), "DELETE", &path, Value::Null).await;
        assert_eq!(status, 200);
        assert_eq!(body, json!({"ok": true, "deleted_id": removed}));
        let (status, _) = request(app, "DELETE", &path, Value::Null).await;
        assert_eq!(status, 404);
        let connection = db.connect().unwrap();
        assert!(
            crate::history::saved_report(&connection, removed)
                .unwrap()
                .is_none()
        );
        assert!(
            crate::history::saved_report(&connection, kept)
                .unwrap()
                .is_some()
        );
        let indexed_ids = connection
            .prepare("SELECT source_id FROM search_index")
            .unwrap()
            .query_map([], |row| row.get::<_, i64>(0))
            .unwrap()
            .collect::<rusqlite::Result<Vec<_>>>()
            .unwrap();
        assert_eq!(indexed_ids, [kept]);
    }

    #[tokio::test(flavor = "multi_thread")]
    async fn month_calendar_is_read_only_and_returns_ordered_character_limited_previews() {
        let fixture = HistoryCopy::new();
        let db = fixture.db();
        let long = "\u{65e5}".repeat(130);
        let connection = Connection::open(fixture.0.join("worktrace.db")).unwrap();
        for (id, date, updated_at, markdown) in [
            (1, "2025-03-05", "2025-03-07", "older"),
            (2, "2025-03-05", "2025-03-08", long.as_str()),
            (3, "2025-04-05", "2025-04-05", "other month"),
        ] {
            connection.execute(
                "INSERT INTO saved_reports (id, report_type, report_date, start_date, end_date, source, style, markdown, created_at, updated_at)
                 VALUES (?1, 'daily', ?2, ?2, ?2, 'manual', 'concise', ?3, ?2, ?4)",
                rusqlite::params![id, date, markdown, updated_at],
            ).unwrap();
        }
        drop(connection);

        let (status, body) = request(
            routes(db, None),
            "GET",
            "/api/reports/calendar?month=2025-03-28",
            Value::Null,
        )
        .await;
        assert_eq!(status, 200);
        assert_eq!(body["month"], "2025-03");
        assert_eq!(body["days"].as_object().unwrap().len(), 1);
        let day = body["days"]["2025-03-05"].as_array().unwrap();
        assert_eq!(
            day[0],
            json!({
                "id": 2, "report_type": "daily", "report_date": "2025-03-05", "start_date": "2025-03-05",
                "end_date": "2025-03-05", "source": "manual", "style": "concise", "model": "",
                "updated_at": "2025-03-08", "preview": "\u{65e5}".repeat(120),
            })
        );
        assert_eq!(day[1]["id"], 1);
    }
}
