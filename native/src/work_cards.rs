use std::{
    cmp::Reverse,
    collections::{HashMap, HashSet},
    sync::Arc,
};

use axum::{
    Extension, Json, Router,
    extract::{Path, Query, Request, State, rejection::JsonRejection},
    http::StatusCode,
    middleware::{self, Next},
    response::{IntoResponse, Response},
    routing::{delete, get, post},
};
use chrono::{Local, NaiveDate, SecondsFormat};
use rusqlite::{Connection, TransactionBehavior, params};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

use crate::{
    config::LegacyConfig,
    history::hhmm,
    memory::write_daily_memory,
    storage::{ReadDb, WriteLease},
};

#[derive(Serialize)]
struct WorkCard {
    id: i64,
    source: &'static str,
    date: String,
    start_time: String,
    end_time: String,
    time_point: String,
    is_manual: bool,
    time_range: String,
    is_cross_day: bool,
    title: String,
    category: String,
    project: String,
    summary: String,
    key_outputs: Vec<Value>,
    source_refs: Vec<Value>,
    generated_by: String,
    created_at: String,
}

pub fn routes(db: ReadDb, write: Option<Arc<WriteLease>>) -> Router {
    let gate = middleware::from_fn_with_state(write, require_write);
    Router::new()
        .route("/api/work-cards", get(list_cards))
        .route(
            "/api/work-cards",
            post(create_card).route_layer(gate.clone()),
        )
        .route(
            "/api/work-cards/{card_id}",
            delete(delete_card).route_layer(gate),
        )
        .with_state(db)
}

async fn require_write(
    State(write): State<Option<Arc<WriteLease>>>,
    mut request: Request,
    next: Next,
) -> Response {
    let Some(lease) = write else {
        return failure(
            StatusCode::CONFLICT,
            "Work card writes require an isolated copy",
        );
    };
    request.extensions_mut().insert(lease);
    next.run(request).await
}

async fn delete_card(
    Extension(lease): Extension<Arc<WriteLease>>,
    Path(raw): Path<String>,
) -> Response {
    let Ok(id) = raw.trim().parse::<i64>() else {
        return (
            StatusCode::UNPROCESSABLE_ENTITY,
            Json(json!({"detail": [{
                "type": "int_parsing", "loc": ["path", "card_id"], "input": raw,
                "msg": "Input should be a valid integer, unable to parse string as an integer"
            }]})),
        )
            .into_response();
    };
    match tokio::task::spawn_blocking(move || remove_card(&mut lease.connect()?, id)).await {
        Ok(Ok(true)) => Json(json!({"ok": true, "deleted_id": id})).into_response(),
        Ok(Ok(false)) => failure(StatusCode::NOT_FOUND, "Work card not found"),
        _ => failure(
            StatusCode::INTERNAL_SERVER_ERROR,
            "Cannot delete work card from the isolated copy",
        ),
    }
}

fn remove_card(db: &mut Connection, id: i64) -> rusqlite::Result<bool> {
    let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
    tx.execute(
        "DELETE FROM search_index WHERE source_type = 'work_card' AND source_id = ?1",
        [id],
    )?;
    let removed = tx.execute("DELETE FROM work_cards WHERE id = ?1", [id])? > 0;
    tx.commit()?;
    Ok(removed)
}

#[derive(Deserialize)]
struct ManualInput {
    date: Option<String>,
    time: Option<String>,
    title: String,
    #[serde(default)]
    summary: String,
    #[serde(default)]
    project: String,
    #[serde(default)]
    category: String,
    #[serde(default)]
    key_outputs: Vec<String>,
}

async fn create_card(
    State(db): State<ReadDb>,
    Extension(lease): Extension<Arc<WriteLease>>,
    request: Result<Json<Value>, JsonRejection>,
) -> Response {
    let Ok(Json(value)) = request else {
        return failure(StatusCode::UNPROCESSABLE_ENTITY, "Invalid work card JSON");
    };
    let input = match serde_json::from_value::<ManualInput>(value.clone()) {
        Ok(input) => input,
        Err(_) => return body_validation_error(&value),
    };
    if input.title.trim().is_empty() {
        return failure(StatusCode::BAD_REQUEST, "title must not be empty");
    }
    let date = target_day(input.date.as_deref());
    if date.as_bytes().get(4) != Some(&b'-')
        || date.starts_with("0000")
        || !date.as_bytes()[..4].iter().all(u8::is_ascii_digit)
        || NaiveDate::parse_from_str(&date, "%Y-%m-%d").is_err()
    {
        return failure(
            StatusCode::BAD_REQUEST,
            "Invalid date format; expected YYYY-MM-DD",
        );
    }
    let time = match manual_time(input.time.as_deref()) {
        Ok(time) => time,
        Err(message) => return failure(StatusCode::BAD_REQUEST, message),
    };
    match tokio::task::spawn_blocking(move || {
        let day = NaiveDate::parse_from_str(&date, "%Y-%m-%d")?;
        let mut card = manual_card(&lease, input, date, time)?;
        card.id = persist_card(&mut lease.connect()?, &card)?;
        write_daily_memory(&db, &lease, day, Local::now().fixed_offset())?;
        Ok::<_, Box<dyn std::error::Error + Send + Sync>>(card)
    })
    .await
    {
        Ok(Ok(card)) => Json(json!({"ok": true, "id": card.id, "card": card})).into_response(),
        _ => failure(
            StatusCode::INTERNAL_SERVER_ERROR,
            "Cannot save work card to the isolated copy",
        ),
    }
}

fn manual_time(raw: Option<&str>) -> Result<String, &'static str> {
    let raw = raw.unwrap_or_default().trim();
    if raw.is_empty() {
        return Ok(Local::now().format("%H:%M").to_string());
    }
    let mut fields = raw.split(':');
    let digits = |s: &str| (1..=2).contains(&s.len()) && s.bytes().all(|b| b.is_ascii_digit());
    let hour = fields.next().filter(|s| digits(s));
    let minute = fields.next().filter(|s| digits(s));
    let valid_seconds = fields.next().is_none_or(digits) && fields.next().is_none();
    let (Some(hour), Some(minute), true) = (hour, minute, valid_seconds) else {
        return Err("Invalid time format; expected HH:MM");
    };
    let hour: u8 = hour.parse().expect("two ASCII digits fit in u8");
    let minute: u8 = minute.parse().expect("two ASCII digits fit in u8");
    if hour > 23 || minute > 59 {
        return Err("Invalid time value; expected 00:00..23:59");
    }
    Ok(format!("{hour:02}:{minute:02}"))
}

fn body_validation_error(value: &Value) -> Response {
    let error = |kind, location: Value, message, input: &Value| json!({"type": kind, "loc": location, "msg": message, "input": input});
    let mut errors = Vec::new();
    if let Some(object) = value.as_object() {
        for field in ["date", "time", "title", "summary", "project", "category"] {
            match object.get(field) {
                None if field == "title" => errors.push(error(
                    "missing",
                    json!(["body", field]),
                    "Field required",
                    value,
                )),
                Some(item)
                    if !(item.is_string()
                        || item.is_null() && matches!(field, "date" | "time")) =>
                {
                    errors.push(error(
                        "string_type",
                        json!(["body", field]),
                        "Input should be a valid string",
                        item,
                    ));
                }
                _ => (),
            }
        }
        if let Some(items) = object.get("key_outputs") {
            if let Some(items) = items.as_array() {
                for (index, item) in items
                    .iter()
                    .enumerate()
                    .filter(|(_, item)| !item.is_string())
                {
                    errors.push(error(
                        "string_type",
                        json!(["body", "key_outputs", index]),
                        "Input should be a valid string",
                        item,
                    ));
                }
            } else {
                errors.push(error(
                    "list_type",
                    json!(["body", "key_outputs"]),
                    "Input should be a valid list",
                    items,
                ));
            }
        }
    } else if value.is_null() {
        errors.push(error("missing", json!(["body"]), "Field required", value));
    } else {
        errors.push(error(
            "model_attributes_type",
            json!(["body"]),
            "Input should be a valid dictionary or object to extract fields from",
            value,
        ));
    }
    (
        StatusCode::UNPROCESSABLE_ENTITY,
        Json(json!({"detail": errors})),
    )
        .into_response()
}

fn manual_card(
    lease: &WriteLease,
    input: ManualInput,
    date: String,
    time: String,
) -> std::io::Result<WorkCard> {
    let privacy = LegacyConfig::from_directory(lease.data_directory())?.privacy_guard()?;
    let redact = |text: &str| privacy.redact(text.trim()).into_owned();
    let category = match input.category.trim() {
        "" => "other".to_owned(),
        category => redact(category),
    };
    Ok(WorkCard {
        id: 0,
        source: "work_card",
        date,
        start_time: time.clone(),
        end_time: time.clone(),
        time_point: time.clone(),
        time_range: time,
        is_manual: true,
        is_cross_day: false,
        title: redact(&input.title),
        category,
        project: redact(&input.project),
        summary: redact(&input.summary),
        key_outputs: input
            .key_outputs
            .iter()
            .filter(|s| !s.trim().is_empty())
            .map(|s| Value::from(redact(s)))
            .collect(),
        source_refs: Vec::new(),
        generated_by: "manual".to_owned(),
        created_at: Local::now().to_rfc3339_opts(SecondsFormat::Micros, false),
    })
}

fn persist_card(db: &mut Connection, card: &WorkCard) -> rusqlite::Result<i64> {
    let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
    // Keep the Python list representation for detail consumers that still read the raw column.
    let key_outputs = format!(
        "[{}]",
        card.key_outputs
            .iter()
            .map(Value::to_string)
            .collect::<Vec<_>>()
            .join(", ")
    );
    tx.execute(
        "INSERT INTO work_cards (date, start_time, end_time, title, category, project, summary,
            key_outputs_json, source_refs_json, generated_by, created_at)
         VALUES (?1, ?2, ?2, ?3, ?4, ?5, ?6, ?7, '[]', 'manual', ?8)",
        params![
            card.date,
            card.start_time,
            card.title,
            card.category,
            card.project,
            card.summary,
            key_outputs,
            card.created_at
        ],
    )?;
    let id = tx.last_insert_rowid();
    tx.execute(
        "DELETE FROM search_index WHERE source_type = 'work_card' AND source_id = ?1",
        [id],
    )?;
    let timestamp = format!("{}T{}", card.date, card.start_time);
    let body = format!("{} {}", card.project, card.summary);
    let metadata =
        json!({"category": card.category, "project": card.project, "generated_by": "manual"});
    tx.execute(
        "INSERT INTO search_index (source_type, source_id, timestamp, title, body, metadata_json)
         VALUES ('work_card', ?1, ?2, ?3, ?4, ?5)",
        params![id, timestamp, card.title, body.trim(), metadata.to_string()],
    )?;
    tx.commit()?;
    Ok(id)
}

async fn list_cards(
    State(db): State<ReadDb>,
    Query(query): Query<HashMap<String, String>>,
) -> Response {
    let date = target_day(query.get("date").map(String::as_str));
    let project = query
        .get("project")
        .map_or(String::new(), |s| s.trim().to_lowercase());
    let category = query
        .get("category")
        .map_or(String::new(), |s| s.trim().to_lowercase());
    match tokio::task::spawn_blocking(move || {
        let cards = select_cards(&db.connect()?, &date, &project, &category)?;
        Ok::<_, rusqlite::Error>(json!({
            "date": date, "count": cards.len(), "llm_configured": false, "cards": cards
        }))
    })
    .await
    {
        Ok(Ok(body)) => Json(body).into_response(),
        _ => failure(
            StatusCode::INTERNAL_SERVER_ERROR,
            "Cannot read legacy work cards",
        ),
    }
}

fn target_day(date: Option<&str>) -> String {
    let prefix: String = date.unwrap_or_default().trim().chars().take(10).collect();
    if prefix.is_empty() {
        Local::now().format("%Y-%m-%d").to_string()
    } else {
        prefix
    }
}

fn failure(status: StatusCode, message: &str) -> Response {
    (status, Json(json!({"detail": message}))).into_response()
}

fn select_cards(
    db: &Connection,
    date: &str,
    project: &str,
    category: &str,
) -> rusqlite::Result<Vec<WorkCard>> {
    let mut statement = db.prepare(
        "SELECT id, start_time, end_time, title, category, project, summary,
            key_outputs_json, source_refs_json, generated_by, created_at
         FROM work_cards WHERE date = ?1 ORDER BY start_time DESC, id DESC LIMIT 200",
    )?;
    let mut rows = statement.query([date])?;
    let mut auto_keys = HashSet::new();
    let mut cards = Vec::new();
    while let Some(row) = rows.next()? {
        let id = row.get(0)?;
        let start: String = row.get(1)?;
        let end: String = row.get(2)?;
        let title: String = row.get(3)?;
        let generated_by: String = row.get(9)?;
        let is_manual = generated_by == "manual";
        // Identical automated keys share their start time; the higher ID is read first.
        if !is_manual && !auto_keys.insert((start.clone(), end.clone(), title.clone())) {
            continue;
        }
        let normalized = |column| {
            row.get::<_, String>(column)
                .map(|value| value.trim().to_owned())
        };
        let card_category = normalized(4)?;
        let card_project = normalized(5)?;
        if (!project.is_empty() && !card_project.to_lowercase().contains(project))
            || (!category.is_empty() && card_category.to_lowercase() != category)
        {
            continue;
        }
        let start_time = start.trim().to_owned();
        let end_time = end.trim().to_owned();
        let created_at: String = row.get(10)?;
        let time_point = hhmm(&end_time)
            .or_else(|| hhmm(&start_time))
            .or_else(|| {
                created_at
                    .trim()
                    .split_once('T')
                    .and_then(|(_, time)| hhmm(time.get(..5)?))
            })
            .unwrap_or("--:--")
            .to_owned();
        let time_range = match (start_time.is_empty(), end_time.is_empty()) {
            (false, false) => format!("{start_time} - {end_time}"),
            (false, true) => start_time.clone(),
            _ => end_time.clone(),
        };
        cards.push(WorkCard {
            id,
            source: "work_card",
            date: date.to_owned(),
            is_cross_day: !start_time.is_empty() && !end_time.is_empty() && start_time > end_time,
            start_time,
            end_time,
            time_point,
            is_manual,
            time_range,
            title,
            category: card_category,
            project: card_project,
            summary: row.get(6)?,
            key_outputs: serde_json::from_str(&row.get::<_, String>(7)?).unwrap_or_default(),
            source_refs: serde_json::from_str(&row.get::<_, String>(8)?).unwrap_or_default(),
            generated_by,
            created_at,
        });
    }
    cards.sort_unstable_by_key(|card| {
        Reverse((
            hhmm(&card.time_point).unwrap_or("00:00").to_owned(),
            card.id,
        ))
    });
    Ok(cards)
}
