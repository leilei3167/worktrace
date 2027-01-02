use std::sync::Arc;

use axum::extract::{State, rejection::JsonRejection};
use axum::http::StatusCode;
use axum::response::{IntoResponse, Response};
use axum::routing::get;
use axum::{Json, Router};
use rusqlite::{Connection, params};
use serde::Deserialize;
use serde_json::{Value, json};

use crate::storage::{ReadDb, WriteLease};

const COMPLETED: &str = "onboarding_completed";
const SKIPPED: &str = "onboarding_skipped";
const BANNER_DISMISSED: &str = "onboarding_dismissed_banner";

#[derive(Clone)]
struct StateDb {
    db: ReadDb,
    lease: Option<Arc<WriteLease>>,
}

#[derive(Default, Deserialize)]
struct Update {
    completed: Option<bool>,
    skipped: Option<bool>,
    banner_dismissed: Option<bool>,
}

pub fn routes(db: ReadDb, lease: Option<Arc<WriteLease>>) -> Router {
    Router::new()
        .route("/api/onboarding", get(get_onboarding).post(post_onboarding))
        .with_state(StateDb { db, lease })
}

async fn get_onboarding(State(state): State<StateDb>) -> Response {
    let result =
        tokio::task::spawn_blocking(move || payload(&state.db.connect()?, state.lease.is_some()))
            .await;
    match result {
        Ok(Ok(payload)) => Json(payload).into_response(),
        _ => error(
            StatusCode::INTERNAL_SERVER_ERROR,
            "Cannot read onboarding state",
        ),
    }
}

async fn post_onboarding(
    State(state): State<StateDb>,
    body: Result<Option<Json<Option<Update>>>, JsonRejection>,
) -> Response {
    let Some(lease) = state.lease else {
        return error(
            StatusCode::CONFLICT,
            "An inactive isolated write copy is required",
        );
    };
    let Ok(body) = body else {
        return error(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Invalid onboarding update",
        );
    };
    let update = body.and_then(|Json(body)| body).unwrap_or_default();
    let result = tokio::task::spawn_blocking(move || {
        let mut connection = lease.connect()?;
        let transaction = connection.transaction()?;
        let timestamp = chrono::Local::now().to_rfc3339();
        for (key, value) in [
            (COMPLETED, update.completed),
            (SKIPPED, update.skipped),
            (BANNER_DISMISSED, update.banner_dismissed),
        ] {
            if let Some(value) = value {
                let value = if value { "1" } else { "0" };
                transaction.execute(
                    "INSERT INTO app_state (key, value, updated_at) VALUES (?1, ?2, ?3)
                     ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                    params![key, value, timestamp],
                )?;
            }
        }
        let response = payload(&transaction, true)?;
        transaction.commit()?;
        Ok::<_, rusqlite::Error>(response)
    })
    .await;
    match result {
        Ok(Ok(payload)) => Json(payload).into_response(),
        _ => error(
            StatusCode::INTERNAL_SERVER_ERROR,
            "Cannot update onboarding state",
        ),
    }
}

fn payload(connection: &Connection, writable: bool) -> rusqlite::Result<Value> {
    let (completed, skipped, banner_dismissed) = connection.query_row(
        "SELECT
            EXISTS (SELECT 1 FROM app_state WHERE key = ?1 AND value = '1'),
            EXISTS (SELECT 1 FROM app_state WHERE key = ?2 AND value = '1'),
            EXISTS (SELECT 1 FROM app_state WHERE key = ?3 AND value = '1')",
        params![COMPLETED, SKIPPED, BANNER_DISMISSED],
        |row| {
            Ok((
                row.get::<_, bool>(0)?,
                row.get::<_, bool>(1)?,
                row.get::<_, bool>(2)?,
            ))
        },
    )?;

    // A read-only session cannot dismiss the wizard or banner. No model is active yet.
    Ok(json!({
        "completed": completed,
        "skipped": skipped,
        "banner_dismissed": banner_dismissed,
        "llm_configured": false,
        "should_show_wizard": writable && !completed && !skipped,
        "show_llm_banner": writable && !banner_dismissed && (completed || skipped),
    }))
}

fn error(status: StatusCode, message: &'static str) -> Response {
    (status, Json(json!({"detail": message}))).into_response()
}
