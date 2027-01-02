use std::path::PathBuf;

use axum::extract::State;
use axum::http::{StatusCode, header};
use axum::response::{IntoResponse, Response};
use axum::routing::get;
use axum::{Json, Router};
use serde_json::{Value, json};

use crate::config::LegacyConfig;

pub fn routes(data_dir: PathBuf) -> Router {
    Router::new()
        .route("/api/config", get(get_settings))
        .with_state(data_dir)
}

async fn get_settings(State(data_dir): State<PathBuf>) -> Response {
    let result = tokio::task::spawn_blocking(move || {
        let mut settings = LegacyConfig::from_directory(&data_dir)?.into_json();
        let defaults: Value = serde_json::from_str(include_str!("settings_defaults.json"))?;
        fill_defaults(&mut settings, &defaults["config"]);
        Ok::<_, std::io::Error>(settings)
    })
    .await;

    match result {
        Ok(Ok(settings)) => ([(header::CACHE_CONTROL, "no-store")], Json(settings)).into_response(),
        _ => (
            StatusCode::INTERNAL_SERVER_ERROR,
            Json(json!({"detail": "Cannot read the isolated configuration"})),
        )
            .into_response(),
    }
}

fn fill_defaults(value: &mut Value, defaults: &Value) {
    if let (Some(existing), Some(default_fields)) = (value.as_object_mut(), defaults.as_object()) {
        for (key, default) in default_fields {
            match existing.get_mut(key) {
                Some(saved) => fill_defaults(saved, default),
                None => {
                    existing.insert(key.clone(), default.clone());
                }
            }
        }
    }
}
