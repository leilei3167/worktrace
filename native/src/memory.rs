use std::{
    fs, io,
    io::Write,
    path::PathBuf,
    sync::{Arc, Mutex},
};

use axum::{
    Json, Router,
    extract::{State, rejection::JsonRejection},
    http::StatusCode,
    response::{IntoResponse, Response},
    routing::post,
};
use chrono::{DateTime, FixedOffset, Local, NaiveDate, SecondsFormat};
use serde::Deserialize;
use serde_json::{Value, json};

use crate::{
    dashboard::format_duration,
    settings_file,
    storage::{ReadDb, WriteLease},
    work_summary::get_work_summary,
};

#[derive(Clone)]
struct ExportState {
    db: ReadDb,
    lease: Option<Arc<WriteLease>>,
    lock: Arc<Mutex<()>>,
}

#[derive(Deserialize)]
struct ExportRequest {
    date: Option<String>,
}

pub(crate) fn routes(db: ReadDb, lease: Option<Arc<WriteLease>>) -> Router {
    Router::new()
        .route("/api/memory/write", post(export))
        .with_state(ExportState {
            db,
            lease,
            lock: Arc::default(),
        })
}

async fn export(
    State(state): State<ExportState>,
    body: Result<Option<Json<ExportRequest>>, JsonRejection>,
) -> Response {
    let Some(lease) = state.lease else {
        return error(StatusCode::CONFLICT, "An isolated write copy is required");
    };
    let Ok(body) = body else {
        return error(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Invalid daily memory request",
        );
    };
    let now = Local::now().fixed_offset();
    let date = body
        .and_then(|Json(request)| request.date)
        .unwrap_or_default();
    let input: String = date.trim().chars().take(10).collect();
    let day = if input.is_empty() {
        now.date_naive()
    } else {
        match NaiveDate::parse_from_str(&input, "%Y-%m-%d") {
            Ok(day) => day,
            Err(_) => {
                return error(
                    StatusCode::UNPROCESSABLE_ENTITY,
                    "Expected a date in YYYY-MM-DD format",
                );
            }
        }
    };
    let result = tokio::task::spawn_blocking(move || {
        let _guard = state
            .lock
            .lock()
            .map_err(|_| io::Error::other("Memory lock failed"))?;
        write_daily_memory(&state.db, &lease, day, now)
    })
    .await;
    match result {
        Ok(Ok(path)) => Json(json!({"ok": true, "memory_path": path})).into_response(),
        Ok(Err(err)) if err.kind() == io::ErrorKind::PermissionDenied => error(
            StatusCode::CONFLICT,
            "Daily memory requires an unlinked file inside the isolated copy",
        ),
        _ => error(
            StatusCode::INTERNAL_SERVER_ERROR,
            "Could not write daily memory",
        ),
    }
}

pub(crate) fn write_daily_memory(
    db: &ReadDb,
    lease: &WriteLease,
    day: NaiveDate,
    now: DateTime<FixedOffset>,
) -> io::Result<PathBuf> {
    let directory = lease.data_directory().join("memories");
    match fs::create_dir(&directory) {
        Ok(()) => (),
        Err(error) if error.kind() == io::ErrorKind::AlreadyExists => (),
        Err(error) => return Err(error),
    }
    let metadata = fs::symlink_metadata(&directory)?;
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        use windows_sys::Win32::Storage::FileSystem::FILE_ATTRIBUTE_REPARSE_POINT;
        if metadata.file_attributes() & FILE_ATTRIBUTE_REPARSE_POINT != 0 {
            return Err(io::ErrorKind::PermissionDenied.into());
        }
    }
    if !metadata.is_dir() || directory.canonicalize()?.parent() != Some(lease.data_directory()) {
        return Err(io::ErrorKind::PermissionDenied.into());
    }
    let path = directory.join(format!("{day}.md"));
    let previous = settings_file::previous_file(&path)?;
    let conn = db.connect().map_err(io::Error::other)?;
    let summary = get_work_summary(&conn, day, day, true, now).map_err(io::Error::other)?;
    let markdown = daily_markdown(day, now, &summary);
    settings_file::replace_with(&path, previous, |file| file.write_all(markdown.as_bytes()))?;
    Ok(path)
}

fn error(status: StatusCode, message: &'static str) -> Response {
    (status, Json(json!({"detail": message}))).into_response()
}

fn items<'a>(value: &'a Value, key: &str) -> &'a [Value] {
    value[key].as_array().map_or(&[], Vec::as_slice)
}

fn text<'a>(value: &'a Value, key: &str) -> &'a str {
    value[key].as_str().unwrap_or_default()
}

fn duration(value: &Value) -> String {
    format_duration(value["duration_sec"].as_f64().unwrap_or_default())
}

fn daily_markdown(day: NaiveDate, now: DateTime<FixedOffset>, summary: &Value) -> String {
    let mut lines = vec![
        format!("# WorkTrace Memory: {day}"),
        String::new(),
        format!(
            "- Generated: `{}`",
            now.to_rfc3339_opts(SecondsFormat::Secs, false)
        ),
        format!(
            "- Active Time: `{}` | AFK Time: `{}`",
            text(summary, "total_active_formatted"),
            text(summary, "total_afk_formatted")
        ),
    ];
    let projects = items(summary, "top_projects");
    if !projects.is_empty() {
        lines.push(format!(
            "- Projects: {}",
            projects
                .iter()
                .take(6)
                .map(|p| format!("`{}` ({})", text(p, "project"), duration(p)))
                .collect::<Vec<_>>()
                .join(", ")
        ));
    }
    lines.extend([String::new(), "## Work Cards".into()]);
    for card in items(summary, "work_cards") {
        let time = text(card, "time_point");
        let time = if time.is_empty() || time == "--:--" {
            String::new()
        } else {
            format!("[{time}] ")
        };
        let manual = if card["is_manual"].as_bool() == Some(true)
            || text(card, "generated_by") == "manual"
        {
            "[\u{624b}\u{52a8}\u{8bb0}\u{5f55}] "
        } else {
            ""
        };
        let category = card["category"]
            .as_str()
            .filter(|s| !s.is_empty())
            .unwrap_or("general");
        let project = card["project"]
            .as_str()
            .filter(|s| !s.is_empty())
            .unwrap_or("n/a");
        lines.push(format!(
            "- {time}{manual}**{}** ({category} / {project}): {}",
            text(card, "title"),
            text(card, "summary")
        ));
        lines.extend(items(card, "key_outputs").iter().map(|item| {
            item.as_str()
                .map_or_else(|| format!("  - {item}"), |s| format!("  - {s}"))
        }));
    }
    if items(summary, "work_cards").is_empty() {
        lines.push("- (none)".into());
    }
    lines.extend([String::new(), "## Code & Git".into()]);
    let commits = items(summary, "git_commits");
    let files = items(summary, "top_modified_files");
    for commit in commits.iter().take(20) {
        let hash = text(commit, "commit_hash")
            .chars()
            .take(7)
            .collect::<String>();
        lines.push(format!(
            "- `{hash}` [{}] {}",
            text(commit, "branch"),
            text(commit, "message")
        ));
    }
    if !files.is_empty() {
        lines.push(format!(
            "- Modified files: {}",
            files
                .iter()
                .take(12)
                .map(|f| format!("`{}` ({})", text(f, "path"), f["event_count"]))
                .collect::<Vec<_>>()
                .join(", ")
        ));
    }
    if commits.is_empty() && files.is_empty() {
        lines.push("- (none)".into());
    }
    lines.extend([String::new(), "## AI Sessions".into()]);
    for session in items(summary, "ai_sessions").iter().take(15) {
        lines.push(format!(
            "- **[{}]** {} ({} turns, `{}`)",
            text(session, "tool"),
            text(session, "title"),
            session["turn_count"],
            text(session, "workspace_path")
        ));
        lines.extend(
            items(session, "user_prompts_preview")
                .iter()
                .take(2)
                .filter_map(Value::as_str)
                .map(|prompt| format!("  - Prompt: {prompt}")),
        );
    }
    if items(summary, "ai_sessions").is_empty() {
        lines.push("- (none)".into());
    }
    lines.extend([String::new(), "## IM & Mail".into()]);
    let platforms = summary["im_activities"]["by_platform"].as_object();
    for (platform, stats) in platforms.into_iter().flatten() {
        for (category, stats) in stats["by_category"].as_object().into_iter().flatten() {
            for item in items(stats, "items").iter().take(5) {
                lines.push(format!(
                    "- [{platform}/{category}] {}: {}",
                    text(item, "peer_or_channel"),
                    text(item, "summary_text")
                ));
            }
        }
    }
    if platforms.is_none_or(|p| p.is_empty()) {
        lines.push("- (none)".into());
    }
    lines.extend([String::new(), "## Top Apps & Domains".into()]);
    for app in items(summary, "top_apps").iter().take(10) {
        lines.push(format!(
            "- {}: {} ({}%)",
            text(app, "app_name"),
            duration(app),
            app["pct"]
        ));
    }
    let domains = items(summary, "top_domains");
    if !domains.is_empty() {
        lines.push(format!(
            "- Domains: {}",
            domains
                .iter()
                .take(10)
                .map(|d| format!("{} ({})", text(d, "domain"), duration(d)))
                .collect::<Vec<_>>()
                .join(", ")
        ));
    }
    let ocr = items(&summary["raw_details"], "ocr_snippets");
    if !ocr.is_empty() {
        lines.extend([String::new(), "## Screen Highlights".into()]);
        lines.extend(
            ocr.iter()
                .take(8)
                .map(|o| format!("- [{}] {}", text(o, "process_name"), text(o, "text"))),
        );
    }
    format!("{}\n", lines.join("\n").trim())
}
