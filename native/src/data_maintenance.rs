use std::{collections::BTreeMap, sync::Arc};

use axum::{
    Json, Router,
    extract::{State, rejection::JsonRejection},
    http::StatusCode,
    response::{IntoResponse, Response},
    routing::post,
};
use chrono::{DateTime, Duration, NaiveDate, NaiveDateTime, SecondsFormat, Utc};
use rusqlite::{Connection, Transaction, TransactionBehavior, params_from_iter};
use serde::Deserialize;
use serde_json::{Value, json};

use crate::{settings_file, storage::WriteLease};

const RAW: [Source; 5] = [
    Source("window_events", "started_at", "window"),
    Source("screen_ocr_records", "captured_at", "screen_ocr"),
    Source("input_buffers", "started_at", "input_buffer"),
    Source("clipboard_events", "captured_at", "clipboard"),
    Source("git_and_file_events", "timestamp", "git_file"),
];
const SOURCES: [Source; 9] = [
    RAW[0],
    RAW[1],
    RAW[2],
    RAW[3],
    Source("ai_sessions", "updated_at", "ai_session"),
    Source("im_activities", "timestamp", "im_activity"),
    RAW[4],
    Source("work_cards", "date", "work_card"),
    Source("saved_reports", "report_date", "saved_report"),
];

#[derive(Clone, Copy)]
struct Source(&'static str, &'static str, &'static str);

#[derive(Deserialize)]
struct DateRange {
    start_iso: String,
    end_iso: String,
    tables: Option<Vec<String>>,
}

pub fn routes(lease: Option<Arc<WriteLease>>) -> Router {
    Router::new()
        .route("/api/data/delete-range", post(delete_range))
        .route("/api/data/cleanup", post(cleanup))
        .with_state(lease)
}

async fn delete_range(
    State(lease): State<Option<Arc<WriteLease>>>,
    body: Result<Json<DateRange>, JsonRejection>,
) -> Response {
    let Some(lease) = lease else {
        return write_required();
    };
    let Ok(Json(range)) = body else {
        return error(StatusCode::UNPROCESSABLE_ENTITY, "Invalid deletion range");
    };
    if !is_date_or_iso(&range.start_iso) || !is_date_or_iso(&range.end_iso) {
        return error(StatusCode::UNPROCESSABLE_ENTITY, "Expected ISO date bounds");
    }
    run_write(lease, move |conn, _| {
        let transaction = conn.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let mut deleted = BTreeMap::new();
        for source in range.tables.as_ref().map_or_else(
            || SOURCES.to_vec(),
            |names| {
                names
                    .iter()
                    .filter_map(|name| SOURCES.iter().find(|source| source.0 == name).copied())
                    .collect()
            },
        ) {
            let (start, end) = if matches!(source.0, "work_cards" | "saved_reports") {
                (&range.start_iso[..10], &range.end_iso[..10])
            } else {
                (range.start_iso.as_str(), range.end_iso.as_str())
            };
            let predicate = format!(
                "{} >= ?1 AND {} <= ?2{}",
                source.1,
                source.1,
                if source.0 == "work_cards" {
                    " AND generated_by != 'manual'"
                } else {
                    ""
                }
            );
            deleted.insert(
                source.0,
                delete_matching(&transaction, source, &predicate, &[start, end])?,
            );
        }
        transaction.commit()?;
        Ok(json!({"ok": true, "deleted": deleted}))
    })
    .await
}

async fn cleanup(State(lease): State<Option<Arc<WriteLease>>>) -> Response {
    let Some(lease) = lease else {
        return write_required();
    };
    run_write(lease, |conn, lease| {
        let config = settings_file::read_directory(lease.data_directory())?;
        let days = match config.get("privacy") {
            None => 30,
            Some(value) if value.is_object() => match value.get("raw_retention_days") {
                None => 30,
                Some(value) => value.as_i64().ok_or("Invalid retention period")?,
            },
            _ => return Err("Invalid privacy settings".into()),
        };
        let mut deleted = BTreeMap::new();
        if days > 0 {
            let cutoff = Utc::now()
                .checked_sub_signed(
                    Duration::try_days(days).ok_or("Retention period is out of range")?,
                )
                .ok_or("Retention period is out of range")?
                .to_rfc3339_opts(SecondsFormat::Micros, false);
            let transaction = conn.transaction_with_behavior(TransactionBehavior::Immediate)?;
            for source in RAW {
                let predicate = format!("{} < ?1", source.1);
                deleted.insert(
                    source.0,
                    delete_matching(&transaction, source, &predicate, &[&cutoff])?,
                );
            }
            transaction.commit()?;
        }
        Ok(json!({"ok": true, "retention_days": days, "deleted": deleted}))
    })
    .await
}

fn is_date_or_iso(value: &str) -> bool {
    let Some(date) = value.get(..10) else {
        return false;
    };
    if date.as_bytes().get(4) != Some(&b'-')
        || date.as_bytes().get(7) != Some(&b'-')
        || !date
            .bytes()
            .enumerate()
            .all(|(index, byte)| index == 4 || index == 7 || byte.is_ascii_digit())
        || NaiveDate::parse_from_str(date, "%Y-%m-%d").is_err()
    {
        return false;
    }
    value.len() == 10
        || DateTime::parse_from_rfc3339(value).is_ok()
        || value.parse::<NaiveDateTime>().is_ok()
}

fn delete_matching(
    tx: &Transaction<'_>,
    Source(table, _, index_type): Source,
    predicate: &str,
    bounds: &[&str],
) -> rusqlite::Result<usize> {
    // Table, column, and index kind come only from SOURCES; user-supplied bounds are bound values.
    tx.execute(&format!("DELETE FROM search_index WHERE source_type = '{index_type}' AND source_id IN (SELECT id FROM {table} WHERE {predicate})"), params_from_iter(bounds.iter().copied()))?;
    tx.execute(
        &format!("DELETE FROM {table} WHERE {predicate}"),
        params_from_iter(bounds.iter().copied()),
    )
}

type Error = Box<dyn std::error::Error + Send + Sync>;

async fn run_write(
    lease: Arc<WriteLease>,
    write: impl FnOnce(&mut Connection, &WriteLease) -> Result<Value, Error> + Send + 'static,
) -> Response {
    match tokio::task::spawn_blocking(move || write(&mut lease.connect()?, &lease)).await {
        Ok(Ok(result)) => Json(result).into_response(),
        _ => error(
            StatusCode::INTERNAL_SERVER_ERROR,
            "Cannot clean the isolated database",
        ),
    }
}

fn write_required() -> Response {
    error(StatusCode::CONFLICT, "An isolated write copy is required")
}

fn error(code: StatusCode, message: &'static str) -> Response {
    (code, Json(json!({"detail": message}))).into_response()
}
