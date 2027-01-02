use axum::extract::{Path, Query, State, rejection::JsonRejection};
use axum::http::StatusCode;
use axum::response::{IntoResponse, Response};
use std::time::Duration;

use axum::routing::{get, post};
use axum::{Json, Router};
use chrono::{Local, NaiveDate};
use rusqlite::Connection;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::sync::Arc;

use crate::collection::Collection;
use crate::dashboard;
use crate::history::{self, ReportFilter};
use crate::memory::write_daily_memory;
use crate::search::{self, SearchFilter};
use crate::storage::{ReadDb, WriteLease};
use crate::work_summary;

type ApiError = (StatusCode, &'static str);

#[derive(Clone)]
struct ServiceState {
    db: ReadDb,
    collection: Collection,
    write: Option<Arc<WriteLease>>,
}

#[derive(Default, Deserialize)]
struct PauseRequest {
    minutes: Option<f64>,
}

#[derive(Deserialize)]
struct SyncRequest {
    targets: Option<Vec<String>>,
}

#[derive(Serialize)]
struct StatusResponse {
    version: &'static str,
    runtime: &'static str,
    mode: &'static str,
    report_edits: bool,
    #[serde(flatten)]
    collection: Value,
}

#[derive(Deserialize)]
struct DashboardQuery {
    date: Option<String>,
}

#[derive(Default, Deserialize)]
#[serde(default)]
struct SummaryQuery {
    date: Option<String>,
    start_date: Option<String>,
    end_date: Option<String>,
    include_raw_details: bool,
}

#[derive(Serialize)]
struct DashboardResponse {
    #[serde(flatten)]
    dashboard: dashboard::Dashboard,
    status: Value,
}

pub(crate) fn routes(db: ReadDb, collection: Collection, write: Option<Arc<WriteLease>>) -> Router {
    Router::new()
        .route("/api/status", get(status))
        .route("/api/control/pause", post(pause))
        .route("/api/control/resume", post(resume))
        .route("/api/control/sync", post(sync))
        .route("/api/reports", get(reports))
        .route("/api/reports/{report_id}", get(report_detail))
        .route("/api/search", get(search_records))
        .route("/api/dashboard", get(dashboard_for_day))
        .route("/api/summary", get(work_summary_for_range))
        .with_state(ServiceState {
            db,
            collection,
            write,
        })
}

async fn status(State(state): State<ServiceState>) -> Json<StatusResponse> {
    let report_edits = state.write.is_some();
    Json(StatusResponse {
        version: env!("CARGO_PKG_VERSION"),
        runtime: "rust",
        mode: match (
            state.collection.window.is_some(),
            state.collection.git.is_some(),
            report_edits,
        ) {
            (true, _, _) => "window_capture",
            (false, true, _) => "git_capture",
            (false, false, true) => "write_copy",
            (false, false, false) => "read_only",
        },
        report_edits,
        collection: state.collection.status().await,
    })
}

async fn sync(
    State(state): State<ServiceState>,
    body: Result<Option<Json<SyncRequest>>, JsonRejection>,
) -> Response {
    let Some(lease) = state.write else {
        return error((StatusCode::CONFLICT, "An isolated write copy is required"));
    };
    let Ok(body) = body else {
        return error((StatusCode::UNPROCESSABLE_ENTITY, "Invalid sync request"));
    };
    let requested = body.and_then(|Json(request)| request.targets);
    let git_requested = requested.as_ref().is_none_or(|targets| {
        targets
            .iter()
            .any(|target| matches!(target.as_str(), "all" | "git_commits"))
    });
    let mut targets = Vec::new();
    let mut results = serde_json::Map::new();
    if let Some(git) = state.collection.git.filter(|_| git_requested) {
        targets.push("git_commits");
        let entry = match git.sync_now().await {
            Ok(Some(inserted)) => {
                json!({"ok": true, "repos_scanned": 1, "commits_inserted": inserted})
            }
            Ok(None) => {
                json!({"ok": true, "paused": true, "repos_scanned": 0, "commits_inserted": 0})
            }
            Err(_) => json!({"ok": false, "error": "The isolated Git collector could not sync"}),
        };
        results.insert("git_commits".into(), entry);
    }
    let now = Local::now().fixed_offset();
    match tokio::task::spawn_blocking(move || {
        write_daily_memory(&state.db, &lease, now.date_naive(), now)
    })
    .await
    {
        Ok(Ok(memory)) => {
            Json(json!({"ok": true, "targets": targets, "results": results, "memory_path": memory}))
                .into_response()
        }
        _ => error((
            StatusCode::INTERNAL_SERVER_ERROR,
            "Could not refresh daily memory after syncing",
        )),
    }
}

async fn pause(State(state): State<ServiceState>, request: Option<Json<PauseRequest>>) -> Response {
    if !state.collection.running() {
        return error((StatusCode::CONFLICT, "Activity capture is not enabled"));
    }
    let minutes = request
        .and_then(|request| request.0.minutes)
        .unwrap_or(30.0);
    if !(0.1..=1440.0).contains(&minutes) {
        return error((
            StatusCode::UNPROCESSABLE_ENTITY,
            "minutes must be between 0.1 and 1440",
        ));
    }
    change_pause(
        state.collection,
        Some(Duration::from_secs_f64(minutes * 60.0)),
    )
    .await
}

async fn resume(State(state): State<ServiceState>) -> Response {
    change_pause(state.collection, None).await
}

async fn change_pause(collection: Collection, duration: Option<Duration>) -> Response {
    match collection.set_pause(duration).await {
        Some(status) => Json(status).into_response(),
        None => error((StatusCode::CONFLICT, "Activity capture is not enabled")),
    }
}

async fn dashboard_for_day(
    State(state): State<ServiceState>,
    Query(query): Query<DashboardQuery>,
) -> Response {
    let now = Local::now();
    let date = query.date.as_deref().unwrap_or("").trim();
    let day = if date.is_empty() {
        now.date_naive()
    } else {
        let prefix: String = date.chars().take(10).collect();
        match NaiveDate::parse_from_str(&prefix, "%Y-%m-%d") {
            Ok(day) => day,
            Err(_) => {
                return error((
                    StatusCode::UNPROCESSABLE_ENTITY,
                    "Expected a date in YYYY-MM-DD format",
                ));
            }
        }
    };
    let offset = *now.offset();
    match read(state.db.clone(), move |conn| {
        dashboard::dashboard(conn, day, offset)
    })
    .await
    {
        Ok(dashboard) => Json(DashboardResponse {
            dashboard,
            status: state.collection.status().await,
        })
        .into_response(),
        Err(reason) => error(reason),
    }
}

async fn work_summary_for_range(
    State(state): State<ServiceState>,
    Query(query): Query<SummaryQuery>,
) -> Response {
    let now = Local::now().fixed_offset();
    let today = now.date_naive().to_string();
    let requested_start = query
        .start_date
        .as_deref()
        .filter(|value| !value.is_empty())
        .or(query.date.as_deref())
        .unwrap_or(&today);
    let start = requested_start.trim();
    let start = if start.is_empty() { &today } else { start };
    let requested_end = query
        .end_date
        .as_deref()
        .filter(|value| !value.is_empty())
        .unwrap_or(start);
    let end = requested_end.trim();
    let end = if end.is_empty() { start } else { end };
    let parse_day = |value: &str| {
        NaiveDate::parse_from_str(value, "%Y-%m-%d").map_err(|_| {
            (
                StatusCode::UNPROCESSABLE_ENTITY,
                "Expected a date in YYYY-MM-DD format",
            )
        })
    };
    let (first, last) = match (parse_day(start), parse_day(end)) {
        (Ok(first), Ok(last)) => (first, last),
        (Err(reason), _) | (_, Err(reason)) => return error(reason),
    };

    // Unlike the legacy Python route, this snapshot has no live tracker. server_ts is response time;
    // live_duration remains the persisted summary's idle placeholder, including for today's range.
    match read(state.db, move |conn| {
        work_summary::get_work_summary(conn, first, last, query.include_raw_details, now)
    })
    .await
    {
        Ok(summary) => Json(summary).into_response(),
        Err(reason) => error(reason),
    }
}

async fn reports(
    State(state): State<ServiceState>,
    Query(filter): Query<ReportFilter>,
) -> Response {
    if let Err(reason) = validate_limit(filter.limit) {
        return error(reason);
    }
    match read(state.db, move |conn| {
        history::saved_reports(conn, &filter, 100)
    })
    .await
    {
        Ok(reports) => Json(json!({"count": reports.len(), "reports": reports})).into_response(),
        Err(reason) => error(reason),
    }
}

async fn report_detail(State(state): State<ServiceState>, Path(id): Path<i64>) -> Response {
    match read(state.db, move |conn| history::saved_report(conn, id)).await {
        Ok(Some(report)) => Json(json!({"ok": true, "report": report})).into_response(),
        Ok(None) => error((StatusCode::NOT_FOUND, "Saved report not found")),
        Err(reason) => error(reason),
    }
}

async fn search_records(
    State(state): State<ServiceState>,
    Query(filter): Query<SearchFilter>,
) -> Response {
    if let Err(reason) = validate_limit(filter.limit) {
        return error(reason);
    }
    match read(state.db, move |conn| {
        search::search(conn, &filter, 50).map(|results| (filter.q, results))
    })
    .await
    {
        Ok((query, results)) => {
            Json(json!({"query": query, "count": results.len(), "results": results}))
                .into_response()
        }
        Err(reason) => error(reason),
    }
}

fn validate_limit(limit: Option<u32>) -> Result<(), ApiError> {
    if limit.is_some_and(|limit| !(1..=500).contains(&limit)) {
        Err((
            StatusCode::UNPROCESSABLE_ENTITY,
            "limit must be between 1 and 500",
        ))
    } else {
        Ok(())
    }
}

async fn read<T: Send + 'static>(
    db: ReadDb,
    query: impl FnOnce(&Connection) -> rusqlite::Result<T> + Send + 'static,
) -> Result<T, ApiError> {
    tokio::task::spawn_blocking(move || query(&db.connect()?))
        .await
        .ok()
        .and_then(Result::ok)
        .ok_or((
            StatusCode::INTERNAL_SERVER_ERROR,
            "Cannot read the legacy database",
        ))
}

fn error((status, detail): ApiError) -> Response {
    let body: Value = json!({"detail": detail});
    (status, Json(body)).into_response()
}
