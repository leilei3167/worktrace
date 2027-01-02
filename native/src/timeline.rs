use axum::extract::{Query, State};
use axum::http::StatusCode;
use axum::response::{IntoResponse, Response};
use axum::routing::get;
use axum::{Json, Router};
use chrono::{DateTime, FixedOffset, Local, NaiveDateTime, TimeZone};
use rusqlite::{Connection, Row};
use serde::Serialize;
use serde_json::{Value, json};
use std::collections::{HashMap, HashSet};
use std::path::Path;

use crate::library::{
    AiQuery, AiSession, AiTurn, DateRange, GitEvent, GitQuery, ImQuery, ImRecord, parse_limit,
    select_ai, select_git, select_im,
};
use crate::storage::ReadDb;

const GIT_SOURCES: [&str; 5] = [
    "git_file",
    "git_commit",
    "file_modified",
    "file_created",
    "file_deleted",
];

#[derive(Serialize)]
pub struct TimelineItem {
    pub id: i64,
    pub timestamp: String,
    pub source: String,
    pub title: String,
    pub detail: String,
    pub full_detail: String,
    pub project: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub duration_formatted: Option<String>,
    pub meta: Value,
}

pub fn routes(db: ReadDb) -> Router {
    Router::new()
        .route("/api/timeline", get(get_timeline))
        .with_state(db)
}

async fn get_timeline(
    State(db): State<ReadDb>,
    Query(query): Query<HashMap<String, String>>,
) -> Response {
    let limit = match parse_limit(query.get("limit").map(String::as_str), 100, 1000) {
        Ok(limit) => limit as usize,
        Err(error) => return error.into_response(),
    };
    let date = timeline_day(query.get("date").map_or("", String::as_str));
    let granularity = query
        .get("granularity")
        .cloned()
        .unwrap_or_else(|| "session".into());
    let sources = query.get("sources").map(|csv| {
        csv.split(',')
            .map(str::trim)
            .filter(|source| !source.is_empty())
            .map(str::to_owned)
            .collect::<Vec<_>>()
    });
    let result = tokio::task::spawn_blocking(move || {
        let items = timeline(
            &db.connect()?,
            &date,
            &granularity,
            limit,
            sources.as_deref(),
        )?;
        Ok::<_, rusqlite::Error>(json!({
            "date": date, "granularity": granularity, "count": items.len(), "items": items
        }))
    })
    .await;
    match result {
        Ok(Ok(body)) => Json(body).into_response(),
        _ => (
            StatusCode::INTERNAL_SERVER_ERROR,
            Json(json!({"detail": "Cannot read the legacy timeline"})),
        )
            .into_response(),
    }
}

pub fn timeline(
    conn: &Connection,
    date: &str,
    granularity: &str,
    limit: usize,
    sources: Option<&[String]>,
) -> rusqlite::Result<Vec<TimelineItem>> {
    let date = timeline_day(date);
    let (start, end) = day_bounds(&date);
    let raw = granularity == "raw";
    let mut items = Vec::new();
    let sources = source_filter(sources);
    let includes = |name: &str| {
        sources
            .as_ref()
            .is_none_or(|sources| sources.contains(name))
    };
    if includes("window") {
        let offset = *Local::now().offset();
        let mut statement = conn.prepare(
            "SELECT * FROM window_events WHERE is_afk = 0 AND started_at >= ?1 AND started_at <= ?2
             ORDER BY started_at DESC, id DESC LIMIT 500",
        )?;
        let rows = statement.query_map([&start, &end], |row| window_item(row, raw, offset))?;
        for item in rows {
            items.extend(item?);
        }
    }
    if includes("ai_session") || includes("ai_turn") {
        let query = AiQuery {
            dates: library_day(&date),
            ..Default::default()
        };
        for session in select_ai(conn, query, 50)? {
            if raw && !session.turns.is_empty() {
                items.extend(
                    session
                        .turns
                        .iter()
                        .map(|turn| ai_turn_item(&session, turn)),
                );
            } else {
                items.push(ai_session_item(&session));
            }
        }
    }
    if includes("im_activity") {
        let query = ImQuery {
            dates: library_day(&date),
            ..Default::default()
        };
        items.extend(select_im(conn, query, 200)?.into_iter().map(im_item));
    }
    if GIT_SOURCES.into_iter().any(includes) {
        let query = GitQuery {
            dates: library_day(&date),
            ..Default::default()
        };
        items.extend(
            select_git(conn, query, 300)?
                .into_iter()
                .filter(|event| includes("git_file") || includes(&event.event_type))
                .map(git_item),
        );
    }
    if includes("work_card") {
        let mut statement = conn.prepare(
            "SELECT * FROM work_cards WHERE date = ?1 ORDER BY start_time DESC, id DESC LIMIT 50",
        )?;
        for item in statement.query_map([&date], |row| card_item(row, &date))? {
            items.push(item?);
        }
    }
    for (source, sql) in [
        (
            "screen_ocr",
            "SELECT id, captured_at, process_name, window_title, ocr_text, url, capture_method
             FROM screen_ocr_records WHERE captured_at >= ?1 AND captured_at <= ?2
             ORDER BY captured_at DESC, id DESC LIMIT 100",
        ),
        (
            "input_buffer",
            "SELECT id, started_at, process_name, window_title, text_content, flush_reason
             FROM input_buffers WHERE started_at >= ?1 AND started_at <= ?2
             ORDER BY started_at DESC, id DESC LIMIT 100",
        ),
    ] {
        if includes(source) && (raw || sources.is_some()) {
            let mut statement = conn.prepare(sql)?;
            for item in statement.query_map([&start, &end], |row| text_item(row, source))? {
                items.push(item?);
            }
        }
    }
    items.sort_by(|left, right| right.timestamp.cmp(&left.timestamp));
    items.truncate(limit);
    Ok(items)
}

fn source_filter(sources: Option<&[String]>) -> Option<HashSet<String>> {
    let sources = sources.filter(|sources| !sources.is_empty())?;
    let mut result = HashSet::new();
    for source in sources {
        let value = source.trim().to_lowercase();
        match value.as_str() {
            "ai" | "ai_session" => result.extend(["ai_session".into(), "ai_turn".into()]),
            "im" | "feishu" => {
                result.insert("im_activity".into());
            }
            "git" | "file" | "git_file" => result.extend(GIT_SOURCES.map(str::to_owned)),
            "card" => {
                result.insert("work_card".into());
            }
            "ocr" => {
                result.insert("screen_ocr".into());
            }
            "input" => {
                result.insert("input_buffer".into());
            }
            "" => (),
            _ => {
                result.insert(value);
            }
        }
    }
    Some(result)
}

fn timeline_day(date: &str) -> String {
    let date = date.trim();
    if date.is_empty() {
        Local::now().date_naive().to_string()
    } else {
        date.chars().take(10).collect()
    }
}

fn day_bounds(date: &str) -> (String, String) {
    if date.len() == 10 && date.as_bytes()[4] == b'-' && date.as_bytes()[7] == b'-' {
        (
            format!("{date}T00:00:00"),
            format!("{date}T23:59:59.999999"),
        )
    } else {
        (date.to_owned(), date.to_owned())
    }
}

fn library_day(date: &str) -> DateRange {
    DateRange {
        start_date: Some(date.into()),
        end_date: Some(date.into()),
    }
}

fn ai_turn_item(session: &AiSession, turn: &AiTurn) -> TimelineItem {
    let title = if turn.user_prompt.trim().is_empty() {
        session.title.clone()
    } else {
        truncate(&turn.user_prompt, 72)
    };
    let detail = if turn.assistant_reply.trim().is_empty() {
        format!(
            "\u{6240}\u{5c5e}\u{4f1a}\u{8bdd}\u{ff1a}{}",
            truncate(&session.title, 80)
        )
    } else {
        format!(
            "\u{56de}\u{590d}\u{ff1a}{}",
            truncate(&turn.assistant_reply, 160)
        )
    };
    let full = format!(
        "\u{6240}\u{5c5e}\u{4f1a}\u{8bdd}\u{ff1a}{}\n\n\u{3010}\u{7528}\u{6237}\u{63d0}\u{95ee}\u{3011}\n{}\n\n\u{3010}\u{52a9}\u{624b}\u{7b54}\u{590d}\u{3011}\n{}",
        session.title, turn.user_prompt, turn.assistant_reply,
    );
    TimelineItem {
        id: turn.id,
        timestamp: first_nonempty([&turn.timestamp, &session.updated_at, &session.started_at])
            .into(),
        source: "ai_turn".into(),
        title: format!(
            "[{}] #{} {title}",
            session.tool,
            turn.turn_index.saturating_add(1)
        )
        .trim()
        .into(),
        detail,
        full_detail: full.trim().into(),
        project: basename(&session.workspace_path).into(),
        duration_formatted: None,
        meta: json!({
            "tool": session.tool, "workspace_path": session.workspace_path, "session_id": session.id,
            "session_title": session.title, "turn_index": turn.turn_index, "model": turn.model,
        }),
    }
}

fn ai_session_item(session: &AiSession) -> TimelineItem {
    let detail = format!("{} turns", session.turn_count);
    let full_detail = if session.turns.is_empty() {
        format!("{} ({detail})", session.title)
    } else {
        session
            .turns
            .iter()
            .take(10)
            .map(|turn| format!("[{}] {}", turn.turn_index, turn.user_prompt))
            .collect::<Vec<_>>()
            .join("\n\n")
    };
    TimelineItem {
        id: session.id,
        timestamp: first_nonempty([&session.started_at, &session.updated_at]).into(),
        source: "ai_session".into(),
        title: format!("[{}] {}", session.tool, session.title),
        detail,
        full_detail,
        project: basename(&session.workspace_path).into(),
        duration_formatted: None,
        meta: json!({
            "tool": session.tool, "workspace_path": session.workspace_path, "turn_count": session.turn_count,
            "started_at": session.started_at, "updated_at": session.updated_at,
        }),
    }
}

fn first_nonempty<const N: usize>(choices: [&String; N]) -> &str {
    choices
        .into_iter()
        .map(String::as_str)
        .find(|s| !s.is_empty())
        .unwrap_or_default()
}

fn basename(path: &str) -> &str {
    Path::new(path)
        .file_name()
        .and_then(|name| name.to_str())
        .unwrap_or_default()
}

fn im_item(record: ImRecord) -> TimelineItem {
    TimelineItem {
        id: record.id,
        timestamp: record.timestamp,
        source: "im_activity".into(),
        title: format!(
            "[{}/{}] {}",
            record.platform, record.category, record.peer_or_channel
        )
        .trim()
        .into(),
        detail: truncate(&record.summary_text, 180),
        full_detail: record.summary_text,
        project: String::new(),
        duration_formatted: Some(format_duration(record.duration_sec)),
        meta: json!({
            "platform": record.platform, "category": record.category, "peer_or_channel": record.peer_or_channel,
            "direction": record.direction, "source_mode": record.source_mode,
            "duration_sec": round_duration(record.duration_sec),
        }),
    }
}

fn git_item(event: GitEvent) -> TimelineItem {
    let project = basename(&event.repo_or_root).to_owned();
    let full_detail = if event.detail.is_empty() {
        event.repo_or_root.clone()
    } else {
        event.detail
    };
    TimelineItem {
        id: event.id,
        timestamp: event.timestamp,
        source: event.event_type.clone(),
        title: event.title_or_path,
        detail: truncate(&full_detail, 160),
        full_detail,
        project,
        duration_formatted: None,
        meta: json!({
            "event_type": event.event_type, "repo_or_root": event.repo_or_root, "branch": event.branch,
            "commit_hash": event.commit_hash, "author": event.author,
        }),
    }
}

fn window_item(
    row: &Row<'_>,
    raw: bool,
    offset: FixedOffset,
) -> rusqlite::Result<Option<TimelineItem>> {
    let started_at: String = row.get("started_at")?;
    let ended_at: String = row.get("ended_at")?;
    let stored_duration: f64 = row.get("duration_sec")?;
    let duration = if stored_duration > 0.0 {
        stored_duration
    } else {
        let start = datetime(&started_at, offset);
        let end = datetime(&ended_at, offset);
        start
            .zip(end)
            .map_or(0.0, |(start, end)| (end - start).as_seconds_f64().max(0.0))
    };
    if !raw && duration < 5.0 {
        return Ok(None);
    }
    let process: String = row.get("process_name")?;
    let app: String = row.get("app_name")?;
    let name = if app.is_empty() { &process } else { &app };
    let window: String = row.get("window_title")?;
    let url: String = row.get("url")?;
    let formatted = format_duration(duration);
    let mut detail = format!("duration={formatted}");
    let mut full_detail = format!("App: {name}\nWindow: {window}\nDuration: {formatted}");
    if !url.is_empty() {
        detail.push_str(&format!(", url={url}"));
        full_detail.push_str(&format!("\nURL: {url}"));
    }
    Ok(Some(TimelineItem {
        id: row.get("id")?,
        timestamp: started_at.clone(),
        source: "window".into(),
        title: display_title(name, &window),
        detail,
        full_detail,
        project: row.get("project_hint")?,
        duration_formatted: Some(formatted),
        meta: json!({
            "process_name": process, "app_name": app, "window_title": window,
            "url": url, "category": row.get::<_, String>("category")?,
            "duration_sec": round_duration(duration), "started_at": started_at, "ended_at": ended_at
        }),
    }))
}

fn card_item(row: &Row<'_>, date: &str) -> rusqlite::Result<TimelineItem> {
    let start: String = row.get("start_time")?;
    let end: String = row.get("end_time")?;
    let (start, end) = (start.trim(), end.trim());
    let cross = !start.is_empty() && !end.is_empty() && start > end;
    let time = if cross || start.is_empty() {
        let created: String = row.get("created_at")?;
        valid_hhmm(end)
            .or_else(|| valid_hhmm(start))
            .or_else(|| {
                created
                    .trim()
                    .split_once('T')
                    .and_then(|(_, time)| valid_hhmm(time))
            })
            .unwrap_or("00:00")
            .to_owned()
    } else {
        start.to_owned()
    };
    let full_detail: String = row.get("summary")?;
    let project: String = row.get("project")?;
    let outputs: String = row.get("key_outputs_json")?;
    let outputs = serde_json::from_str::<Vec<Value>>(&outputs).unwrap_or_default();
    Ok(TimelineItem {
        id: row.get("id")?,
        timestamp: format!("{date}T{time}"),
        source: "work_card".into(),
        title: row.get("title")?,
        detail: truncate(&full_detail, 180),
        full_detail,
        project: project.clone(),
        duration_formatted: None,
        meta: json!({
            "category": row.get::<_, String>("category")?, "project": project,
            "start_time": start, "end_time": end, "is_cross_day": cross,
            "generated_by": row.get::<_, String>("generated_by")?, "key_outputs": outputs,
        }),
    })
}

fn text_item(row: &Row<'_>, source: &str) -> rusqlite::Result<TimelineItem> {
    let process: String = row.get(2)?;
    let window: String = row.get(3)?;
    let full_detail: String = row.get(4)?;
    let meta = if source == "screen_ocr" {
        json!({
            "process_name": process, "window_title": window,
            "url": row.get::<_, String>(5)?, "capture_method": row.get::<_, String>(6)?,
        })
    } else {
        json!({
            "process_name": process, "window_title": window, "flush_reason": row.get::<_, String>(5)?,
        })
    };
    Ok(TimelineItem {
        id: row.get(0)?,
        timestamp: row.get(1)?,
        source: source.into(),
        title: display_title(&process, &window),
        detail: truncate(&full_detail, 160),
        full_detail,
        project: String::new(),
        duration_formatted: None,
        meta,
    })
}

fn valid_hhmm(value: &str) -> Option<&str> {
    let point = value.trim().get(..5)?;
    let [h1, h2, b':', m1, m2] = *point.as_bytes() else {
        return None;
    };
    let valid = matches!((h1, h2), (b'0' | b'1', b'0'..=b'9') | (b'2', b'0'..=b'3'))
        && matches!((m1, m2), (b'0'..=b'5', b'0'..=b'9'));
    valid.then_some(point)
}

fn truncate(value: &str, max: usize) -> String {
    let cleaned = value.split_whitespace().collect::<Vec<_>>().join(" ");
    match cleaned.char_indices().nth(max) {
        Some(_) => {
            let prefix = cleaned
                .chars()
                .take(max.saturating_sub(1))
                .collect::<String>();
            format!("{}\u{2026}", prefix.trim_end())
        }
        None => cleaned,
    }
}

fn datetime(value: &str, offset: FixedOffset) -> Option<DateTime<FixedOffset>> {
    DateTime::parse_from_rfc3339(value).ok().or_else(|| {
        let naive = value
            .parse::<NaiveDateTime>()
            .ok()
            .or_else(|| NaiveDateTime::parse_from_str(value, "%Y-%m-%d %H:%M:%S%.f").ok())?;
        offset.from_local_datetime(&naive).single()
    })
}

fn display_title(name: &str, window: &str) -> String {
    format!("{name} - {window}").trim_matches([' ', '-']).into()
}

fn format_duration(seconds: f64) -> String {
    let total = seconds.round_ties_even() as u64;
    let (hours, minutes, seconds) = (total / 3600, total % 3600 / 60, total % 60);
    match (hours, minutes, seconds) {
        (0, 0, s) => format!("{s}s"),
        (0, m, 0) => format!("{m}m"),
        (0, m, s) => format!("{m}m {s}s"),
        (h, m, _) => format!("{h}h {m}m"),
    }
}

fn round_duration(value: f64) -> f64 {
    format!("{value:.1}").parse().unwrap_or(value)
}
