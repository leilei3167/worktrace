use axum::extract::{Path, Query, State};
use axum::http::StatusCode;
use axum::response::{IntoResponse, Response};
use std::time::Duration;

use axum::routing::{get, post};
use axum::{Json, Router};
use chrono::{Local, NaiveDate};
use rusqlite::Connection;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

use crate::collection::Collection;
use crate::dashboard;
use crate::history::{self, ReportFilter};
use crate::search::{self, SearchFilter};
use crate::storage::ReadDb;

type ApiError = (StatusCode, &'static str);

#[derive(Clone)]
struct ServiceState {
    db: ReadDb,
    collection: Collection,
    report_edits: bool,
}

#[derive(Default, Deserialize)]
struct PauseRequest {
    minutes: Option<f64>,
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

#[derive(Serialize)]
struct DashboardResponse {
    #[serde(flatten)]
    dashboard: dashboard::Dashboard,
    status: Value,
}

pub(crate) fn routes(db: ReadDb, collection: Collection, report_edits: bool) -> Router {
    Router::new()
        .route("/api/status", get(status))
        .route("/api/control/pause", post(pause))
        .route("/api/control/resume", post(resume))
        .route("/api/reports", get(reports))
        .route("/api/reports/{report_id}", get(report_detail))
        .route("/api/search", get(search_records))
        .route("/api/dashboard", get(dashboard_for_day))
        .with_state(ServiceState {
            db,
            collection,
            report_edits,
        })
}

async fn status(State(state): State<ServiceState>) -> Json<StatusResponse> {
    Json(StatusResponse {
        version: env!("CARGO_PKG_VERSION"),
        runtime: "rust",
        mode: match (
            state.collection.window.is_some(),
            state.collection.git.is_some(),
            state.report_edits,
        ) {
            (true, _, _) => "window_capture",
            (false, true, _) => "git_capture",
            (false, false, true) => "write_copy",
            (false, false, false) => "read_only",
        },
        report_edits: state.report_edits,
        collection: state.collection.status().await,
    })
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
