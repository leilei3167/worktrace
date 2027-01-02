use std::{
    collections::{HashMap, hash_map::Entry},
    sync::OnceLock,
};

use axum::{
    Json, Router,
    extract::State,
    http::{StatusCode, header},
    response::{IntoResponse, Response},
    routing::get,
};
use regex::Regex;
use serde::Serialize;
use serde_json::{Value, json};

use crate::{settings_http::read_effective_settings, storage::ReadDb};

#[derive(Serialize)]
struct Tool {
    id: String,
    name: String,
    builtin: bool,
    enabled: bool,
    parser: String,
}

pub(crate) fn routes(db: ReadDb) -> Router {
    Router::new()
        .route("/api/ai-sources/tools", get(list))
        .with_state(db)
}

async fn list(State(db): State<ReadDb>) -> Response {
    match tokio::task::spawn_blocking(move || catalog(&db)).await {
        Ok(Ok(data)) => ([(header::CACHE_CONTROL, "no-store")], Json(data)).into_response(),
        _ => (
            StatusCode::INTERNAL_SERVER_ERROR,
            Json(json!({"detail":"Cannot read isolated AI sources"})),
        )
            .into_response(),
    }
}

fn catalog(db: &ReadDb) -> Result<Value, Box<dyn std::error::Error + Send + Sync>> {
    let settings = read_effective_settings(db.data_directory())?;
    let cfg = &settings["collectors"]["ai_agents"];
    let mut tools = Vec::new();
    let mut positions = HashMap::new();

    for (id, name) in [
        ("agy", "Antigravity (agy)"),
        ("dsh", "DSH (dsh)"),
        ("codex", "Codex"),
        ("claude", "Claude Code"),
        ("pi", "Pi Agent (pi)"),
    ] {
        positions.insert(id.to_owned(), tools.len());
        tools.push(Tool {
            id: id.into(),
            name: name.into(),
            builtin: true,
            enabled: cfg[id].as_bool().unwrap_or(false),
            parser: id.into(),
        });
    }
    for source in cfg["custom_sources"].as_array().into_iter().flatten() {
        let value = |key| source[key].as_str().filter(|s| !s.is_empty());
        let id = tool_slug(value("id").or_else(|| value("name")).unwrap_or_default());
        let item = Tool {
            name: value("name").unwrap_or(&id).to_owned(),
            id: id.clone(),
            builtin: false,
            enabled: source["enabled"].as_bool().unwrap_or(true),
            parser: value("parser").unwrap_or("auto").to_owned(),
        };
        match positions.entry(id) {
            Entry::Occupied(entry) => tools[*entry.get()] = item,
            Entry::Vacant(entry) => {
                entry.insert(tools.len());
                tools.push(item);
            }
        }
    }

    let conn = db.connect()?;
    let mut statement =
        conn.prepare("SELECT DISTINCT tool FROM ai_sessions WHERE tool != '' ORDER BY tool ASC")?;
    let known = statement.query_map([], |row| row.get::<_, String>(0))?;
    for id in known {
        let id = id?;
        if !positions.contains_key(&id) {
            tools.push(Tool {
                name: id.clone(),
                id,
                builtin: false,
                enabled: true,
                parser: "historical".into(),
            });
        }
    }
    Ok(
        json!({"tools": tools, "discovered": [], "auto_discover": cfg["auto_discover"],
        "auto_discover_exclude": cfg["auto_discover_exclude"]}),
    )
}

fn tool_slug(value: &str) -> String {
    static CLEAN: OnceLock<Regex> = OnceLock::new();
    static DASHES: OnceLock<Regex> = OnceLock::new();
    let text = value.trim().to_lowercase();
    let cleaned = CLEAN
        .get_or_init(|| Regex::new("[^a-z0-9_-]+").unwrap())
        .replace_all(&text, "-");
    let slug = DASHES
        .get_or_init(|| Regex::new("-{2,}").unwrap())
        .replace_all(&cleaned, "-");
    let result = slug
        .trim_matches(['-', '_'])
        .chars()
        .take(40)
        .collect::<String>();
    let result = result.trim_end_matches(['-', '_']);
    if result.is_empty() {
        "custom".into()
    } else {
        result.into()
    }
}
