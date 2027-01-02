use axum::extract::{Path, Query, State};
use axum::http::StatusCode;
use axum::response::{IntoResponse, Response};
use axum::routing::get;
use axum::{Json, Router};
use chrono::{Local, NaiveDate};
use rusqlite::Connection;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

use crate::dashboard;
use crate::history::{self, ReportFilter};
use crate::search::{self, SearchFilter};
use crate::storage::ReadDb;

type ApiError = (StatusCode, &'static str);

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

pub fn routes(db: ReadDb) -> Router {
    Router::new()
        .route("/api/reports", get(reports))
        .route("/api/reports/{report_id}", get(report_detail))
        .route("/api/search", get(search_records))
        .route("/api/dashboard", get(dashboard_for_day))
        .with_state(db)
}

async fn dashboard_for_day(
    State(db): State<ReadDb>,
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
    match read(db, move |conn| dashboard::dashboard(conn, day, offset)).await {
        Ok(dashboard) => Json(DashboardResponse {
            dashboard,
            status: json!({"collectors": {}, "privacy_paused": null}),
        })
        .into_response(),
        Err(reason) => error(reason),
    }
}

async fn reports(State(db): State<ReadDb>, Query(filter): Query<ReportFilter>) -> Response {
    if let Err(reason) = validate_limit(filter.limit) {
        return error(reason);
    }
    match read(db, move |conn| history::saved_reports(conn, &filter, 100)).await {
        Ok(reports) => Json(json!({"count": reports.len(), "reports": reports})).into_response(),
        Err(reason) => error(reason),
    }
}

async fn report_detail(State(db): State<ReadDb>, Path(id): Path<i64>) -> Response {
    match read(db, move |conn| history::saved_report(conn, id)).await {
        Ok(Some(report)) => Json(json!({"ok": true, "report": report})).into_response(),
        Ok(None) => error((StatusCode::NOT_FOUND, "Saved report not found")),
        Err(reason) => error(reason),
    }
}

async fn search_records(State(db): State<ReadDb>, Query(filter): Query<SearchFilter>) -> Response {
    if let Err(reason) = validate_limit(filter.limit) {
        return error(reason);
    }
    match read(db, move |conn| {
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
