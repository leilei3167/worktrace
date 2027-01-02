use std::io;
use std::path::PathBuf;
use std::sync::{Arc, Mutex, OnceLock};

use axum::extract::State;
use axum::extract::rejection::JsonRejection;
use axum::http::{StatusCode, header};
use axum::response::{IntoResponse, Response};
use axum::routing::get;
use axum::{Json, Router};
use serde_json::{Value, json};

use crate::settings_file;
use crate::storage::WriteLease;

#[derive(Clone)]
struct Settings {
    data_dir: PathBuf,
    lease: Option<Arc<WriteLease>>,
    updates: Arc<Mutex<()>>,
}

pub fn routes(data_dir: PathBuf, lease: Option<Arc<WriteLease>>) -> Router {
    Router::new()
        .route("/api/config", get(get_settings).put(put_settings))
        .with_state(Settings {
            data_dir,
            lease,
            updates: Arc::default(),
        })
}

fn defaults() -> &'static Value {
    static DEFAULTS: OnceLock<Value> = OnceLock::new();
    DEFAULTS.get_or_init(|| {
        serde_json::from_str(include_str!("settings_defaults.json"))
            .expect("valid bundled settings")
    })
}

pub(crate) fn read_effective_settings(directory: &std::path::Path) -> io::Result<Value> {
    let mut settings = settings_file::read_directory(directory)?;
    if !normalize(&mut settings, &defaults()["config"]) {
        return Err(io::ErrorKind::InvalidData.into());
    }
    Ok(settings)
}

async fn get_settings(State(state): State<Settings>) -> Response {
    let result = tokio::task::spawn_blocking(move || {
        let _update = state
            .updates
            .lock()
            .map_err(|_| io::Error::other("lock failed"))?;
        read_effective_settings(&state.data_dir)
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

async fn put_settings(
    State(state): State<Settings>,
    patch: Result<Json<Value>, JsonRejection>,
) -> Response {
    let Some(lease) = state.lease else {
        return error(
            StatusCode::CONFLICT,
            "An inactive isolated write copy is required",
        );
    };
    let Ok(Json(patch)) = patch else {
        return error(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Invalid configuration JSON",
        );
    };
    if !patch.is_object() {
        return error(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Configuration must be a JSON object",
        );
    }
    let result = tokio::task::spawn_blocking(move || {
        let _update = state
            .updates
            .lock()
            .map_err(|_| io::Error::other("lock failed"))?;
        let path = lease.data_directory().join("config.json");
        let (mut settings, previous) = settings_file::read(&path)?;
        let previous_autostart = settings["server"]["auto_start"].as_bool().unwrap_or(false);
        overlay(&mut settings, patch);
        if !normalize(&mut settings, &defaults()["config"]) {
            return Ok::<_, io::Error>(None);
        }
        settings_file::replace(&path, &settings, previous)?;
        let autostart = settings["server"]["auto_start"].as_bool().unwrap_or(false);
        Ok(Some(json!({
            "ok": true,
            "config": settings,
            "applied": false,
            "autostart": {"applied": false, "changed": autostart != previous_autostart, "enabled": autostart},
        })))
    })
    .await;

    match result {
        Ok(Ok(Some(result))) => {
            ([(header::CACHE_CONTROL, "no-store")], Json(result)).into_response()
        }
        Ok(Ok(None)) => error(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Invalid configuration field type",
        ),
        Ok(Err(error_)) if error_.kind() == io::ErrorKind::PermissionDenied => error(
            StatusCode::CONFLICT,
            "Configuration must be an unlinked regular file",
        ),
        _ => error(
            StatusCode::INTERNAL_SERVER_ERROR,
            "Cannot save the isolated configuration",
        ),
    }
}

fn error(status: StatusCode, message: &'static str) -> Response {
    (status, Json(json!({"detail": message}))).into_response()
}

fn overlay(value: &mut Value, patch: Value) {
    match (value.as_object_mut(), patch) {
        (Some(target), Value::Object(patch)) => {
            for (key, value) in patch {
                overlay(target.entry(key).or_insert(Value::Null), value);
            }
        }
        (_, patch) => *value = patch,
    }
}

fn normalize(value: &mut Value, template: &Value) -> bool {
    match template {
        Value::Object(fields) => value.as_object_mut().is_some_and(|object| {
            fields.iter().all(|(key, field)| {
                let entry = object.entry(key).or_insert_with(|| field.clone());
                match key.as_str() {
                    "custom_sources" => entry.as_array_mut().is_some_and(|items| {
                        items
                            .iter_mut()
                            .all(|item| normalize(item, &defaults()["custom_source"]))
                    }),
                    "redaction_rules" => entry.as_array_mut().is_some_and(|items| {
                        items.iter_mut().all(|item| {
                            item.get("name").is_some_and(Value::is_string)
                                && item.get("pattern").is_some_and(Value::is_string)
                                && normalize(item, &defaults()["redaction_rule"])
                        })
                    }),
                    _ => normalize(entry, field),
                }
            })
        }),
        Value::Array(_) => value
            .as_array()
            .is_some_and(|entries| entries.iter().all(Value::is_string)),
        Value::String(_) => value.is_string(),
        Value::Number(number) if number.is_f64() => value.is_number(),
        Value::Number(_) => {
            if value.is_i64() {
                return true;
            }
            match value.as_f64() {
                Some(number)
                    if number.fract() == 0.0 && number.abs() <= 9_007_199_254_740_991.0 =>
                {
                    *value = Value::from(number as i64);
                    true
                }
                _ => false,
            }
        }
        Value::Bool(_) => value.is_boolean(),
        Value::Null => value.is_null(),
    }
}
