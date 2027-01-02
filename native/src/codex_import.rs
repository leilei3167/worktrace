use std::{
    fs::{File, OpenOptions},
    io::{self, BufRead, BufReader, Read},
    path::Path,
    time::UNIX_EPOCH,
};

use chrono::{DateTime, Local, NaiveDate, NaiveDateTime, SecondsFormat, Utc};
use rusqlite::{Connection, OptionalExtension, TransactionBehavior, params};
use serde::Serialize;
use serde_json::{Value, json};

use crate::{
    config::LegacyConfig,
    local_paths::{check_local_metadata, local_absolute_path, portable_path, regular_metadata},
    privacy::PrivacyGuard,
    storage::WriteLease,
};

const MAX_FILE_BYTES: u64 = 32 * 1024 * 1024;
const MAX_LINE_BYTES: u64 = 4 * 1024 * 1024;
const MAX_TURNS: usize = 4096;
const TITLE_LIMIT: usize = 80;
const TEXT_LIMIT: usize = 4000;

#[derive(Default, Serialize)]
pub struct ImportResult {
    sessions_updated: usize,
    turns_saved: usize,
}

#[derive(Default)]
struct Session {
    external_id: String,
    title: String,
    workspace_path: String,
    started_at: String,
    updated_at: String,
    turns: Vec<Turn>,
}

#[derive(PartialEq, Eq)]
struct Turn {
    timestamp: String,
    prompt: String,
    reply: String,
    model: String,
}

pub fn run(path: &Path, lease: &WriteLease, settings: &LegacyConfig) -> io::Result<ImportResult> {
    let privacy = settings.privacy_guard()?;
    let (file, source_file) = open_source(path)?;
    let metadata = file.metadata()?;
    if metadata.len() > MAX_FILE_BYTES {
        return Err(invalid(
            "Codex rollout exceeds the offline import size limit",
        ));
    }
    let modified = metadata.modified()?;
    let mtime = modified
        .duration_since(UNIX_EPOCH)
        .map_or(0.0, |age| age.as_secs_f64());
    let source_file = privacy.redact(&source_file);
    let session = parse_rollout(
        BufReader::new(file.take(MAX_FILE_BYTES + 1)),
        modified.into(),
        &privacy,
    )?;
    lease
        .connect()
        .and_then(|mut db| persist(&mut db, &session, &source_file, mtime))
        .map_err(|_| {
            io::Error::other("Cannot write Codex history and its search index to the isolated copy")
        })?
        .ok_or_else(|| invalid("The rollout does not safely extend the existing Codex session"))
}

fn invalid(message: &'static str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, message)
}

pub fn local_copy(path: &Path) -> io::Result<std::path::PathBuf> {
    let path = local_absolute_path(path)?;
    for name in [
        "worktrace.db",
        "worktrace.db-wal",
        "worktrace.db-shm",
        "worktrace.db-journal",
        ".worktrace-native-copy",
        "config.json",
    ] {
        match regular_metadata(&path.join(name)) {
            Err(error) if error.kind() == io::ErrorKind::NotFound => (),
            Ok(metadata) if metadata.is_file() => (),
            Ok(_) => return Err(invalid("An isolated copy requires regular WorkTrace files")),
            Err(error) => return Err(error),
        }
    }
    Ok(path)
}

fn open_source(path: &Path) -> io::Result<(File, String)> {
    if !path
        .extension()
        .is_some_and(|ext| ext.eq_ignore_ascii_case("jsonl"))
        || path
            .file_name()
            .is_some_and(|name| name.eq_ignore_ascii_case("history.jsonl"))
    {
        return Err(invalid(
            "Specify one uncompressed Codex rollout JSONL file (not history.jsonl)",
        ));
    }
    let path = local_absolute_path(path)?;
    if !path.is_file() {
        return Err(invalid("The Codex rollout must be a regular local file"));
    }
    let mut options = OpenOptions::new();
    options.read(true);
    #[cfg(windows)]
    {
        use std::os::windows::fs::OpenOptionsExt;
        use windows_sys::Win32::Storage::FileSystem::{
            FILE_FLAG_OPEN_REPARSE_POINT, FILE_SHARE_READ,
        };

        options
            .custom_flags(FILE_FLAG_OPEN_REPARSE_POINT)
            .share_mode(FILE_SHARE_READ);
    }
    let file = options.open(&path)?;
    let metadata = file.metadata()?;
    check_local_metadata(&metadata)?;
    if !metadata.is_file() {
        return Err(invalid("The Codex rollout must be a regular local file"));
    }
    #[cfg(windows)]
    {
        use std::mem::MaybeUninit;
        use std::os::windows::io::AsRawHandle;
        use windows_sys::Win32::Storage::FileSystem::{
            BY_HANDLE_FILE_INFORMATION, GetFileInformationByHandle,
        };

        let mut info = MaybeUninit::<BY_HANDLE_FILE_INFORMATION>::uninit();
        if unsafe { GetFileInformationByHandle(file.as_raw_handle(), info.as_mut_ptr()) } == 0 {
            return Err(io::Error::last_os_error());
        }
        if unsafe { info.assume_init() }.nNumberOfLinks != 1 {
            return Err(invalid("Offline import does not follow hard links"));
        }
    }
    Ok((file, portable_path(&path)?))
}

fn parse_rollout(
    mut source: impl BufRead,
    fallback: DateTime<Utc>,
    privacy: &PrivacyGuard,
) -> io::Result<Session> {
    let mut session = Session::default();
    let mut line = Vec::new();
    let mut line_number = 0;
    let mut bytes_read = 0_u64;
    loop {
        line.clear();
        let count = (&mut source)
            .take(MAX_LINE_BYTES + 1)
            .read_until(b'\n', &mut line)? as u64;
        if count == 0 {
            break;
        }
        line_number += 1;
        bytes_read += count;
        if count > MAX_LINE_BYTES || bytes_read > MAX_FILE_BYTES {
            return Err(invalid(
                "Codex rollout exceeds the offline import size limit",
            ));
        }
        let line = if line_number == 1 {
            line.strip_prefix(&[0xef, 0xbb, 0xbf]).unwrap_or(&line)
        } else {
            &line
        };
        if line.iter().all(u8::is_ascii_whitespace) {
            continue;
        }
        let event =
            serde_json::from_slice::<serde_json::Map<String, Value>>(line).map_err(|_| {
                io::Error::new(
                    io::ErrorKind::InvalidData,
                    format!("Invalid Codex JSONL record at line {line_number}"),
                )
            })?;
        let event = Value::Object(event);
        let kind = event["type"].as_str().unwrap_or_default();
        let payload = event
            .get("payload")
            .filter(|item| item.is_object())
            .unwrap_or(&Value::Null);
        let timestamp = event
            .get("timestamp")
            .filter(|value| !value.is_null())
            .or_else(|| payload.get("timestamp"));
        if kind == "session_meta" {
            let meta = if payload.as_object().is_some_and(|item| !item.is_empty()) {
                payload
            } else {
                &event
            };
            if let Some(id) = meta["id"]
                .as_str()
                .or_else(|| meta["session_id"].as_str())
                .map(str::trim)
                .filter(|id| !id.is_empty())
            {
                if id.len() > 256 || id.chars().any(char::is_control) || privacy.redact(id) != id {
                    return Err(invalid(
                        "The Codex rollout has an unsafe session identifier",
                    ));
                }
                if !session.external_id.is_empty() && session.external_id != id {
                    return Err(invalid("A Codex rollout must contain exactly one session"));
                }
                id.clone_into(&mut session.external_id);
            }
            if let Some(cwd) = meta["cwd"]
                .as_str()
                .map(str::trim)
                .filter(|cwd| !cwd.is_empty())
            {
                session.workspace_path = privacy.redact(cwd).into_owned();
            }
            if timestamp.is_some() {
                session.started_at = local_iso(timestamp, fallback);
                session.updated_at.clone_from(&session.started_at);
            }
            continue;
        }

        let Some((role, body, model)) = message(kind, &event, payload) else {
            continue;
        };
        let text = extract_text(body);
        if text.is_empty() {
            continue;
        }
        let safe_text = privacy.redact(&text);
        if role == "user" {
            if session.turns.len() >= MAX_TURNS {
                return Err(invalid(
                    "Codex rollout has too many turns for offline import",
                ));
            }
            let timestamp = local_iso(timestamp, fallback);
            if session.turns.is_empty() {
                session.title = clip(
                    &safe_text.split_whitespace().collect::<Vec<_>>().join(" "),
                    TITLE_LIMIT,
                    "...",
                );
            }
            if session.started_at.is_empty() {
                session.started_at.clone_from(&timestamp);
            }
            session.updated_at.clone_from(&timestamp);
            session.turns.push(Turn {
                timestamp,
                prompt: clip(&safe_text, TEXT_LIMIT, "\n...[truncated]"),
                reply: String::new(),
                model: String::new(),
            });
        } else if let Some(turn) = session.turns.last_mut() {
            turn.reply = clip(&safe_text, TEXT_LIMIT, "\n...[truncated]");
            if !model.is_empty() {
                turn.model = privacy.redact(model).into_owned();
            }
            session.updated_at = local_iso(timestamp, fallback);
        }
    }
    if session.external_id.is_empty() || session.turns.is_empty() {
        return Err(invalid(
            "A Codex rollout needs session metadata with an ID and at least one user turn",
        ));
    }
    Ok(session)
}

fn message<'a>(
    kind: &str,
    event: &'a Value,
    payload: &'a Value,
) -> Option<(&'a str, &'a Value, &'a str)> {
    let tag = payload["type"].as_str().unwrap_or_default();
    let final_reply = |item: &Value| {
        matches!(item.get("phase"), None | Some(Value::Null))
            || item["phase"].as_str() == Some("final_answer")
    };
    let allows_assistant = final_reply(event) && final_reply(payload);
    let item = match kind {
        "response_item" if matches!(tag, "" | "message") => payload,
        "event_msg" => {
            let role = match tag {
                "user_message" => "user",
                "agent_message" | "assistant_message" if allows_assistant => "assistant",
                _ => return None,
            };
            let body = ["message", "text", "content"]
                .iter()
                .filter_map(|key| payload.get(*key))
                .find(|value| !(value.is_null() || value.as_str() == Some("")))?;
            return Some((role, body, ""));
        }
        "" | "message" => event,
        _ => return None,
    };
    let role = item["role"].as_str()?;
    if !matches!(role, "user" | "assistant") || (role == "assistant" && !allows_assistant) {
        return None;
    }
    Some((
        role,
        item.get("content")?,
        item["model"].as_str().unwrap_or_default(),
    ))
}

fn extract_text(value: &Value) -> String {
    match value {
        Value::String(text) => text.trim().to_owned(),
        Value::Array(items) => items
            .iter()
            .map(extract_text)
            .filter(|text| !text.is_empty())
            .collect::<Vec<_>>()
            .join("\n"),
        Value::Object(_) => {
            if !matches!(
                value["type"].as_str().unwrap_or_default(),
                "" | "input_text" | "output_text" | "text" | "message"
            ) {
                return String::new();
            }
            if let Some(text) = value["text"]
                .as_str()
                .map(str::trim)
                .filter(|text| !text.is_empty())
            {
                return text.to_owned();
            }
            value.get("content").map_or_else(String::new, extract_text)
        }
        _ => String::new(),
    }
}

fn clip(value: &str, limit: usize, suffix: &str) -> String {
    if value.chars().count() <= limit {
        return value.to_owned();
    }
    let keep: String = value.chars().take(limit - suffix.chars().count()).collect();
    format!("{}{suffix}", keep.trim_end())
}

fn local_iso(raw: Option<&Value>, fallback: DateTime<Utc>) -> String {
    let parse_epoch = |mut seconds: f64| {
        if seconds >= 1_000_000_000_000.0 {
            seconds /= 1000.0;
        }
        (seconds.is_finite() && seconds > 0.0)
            .then(|| DateTime::from_timestamp_micros((seconds * 1_000_000.0).round() as i64))
            .flatten()
    };
    let date = raw
        .and_then(|value| {
            if let Some(seconds) = value.as_f64() {
                return parse_epoch(seconds);
            }
            let text = value.as_str()?.trim();
            if !text.is_empty() && text.bytes().all(|byte| byte.is_ascii_digit()) {
                return parse_epoch(text.parse().ok()?);
            }
            DateTime::parse_from_rfc3339(text)
                .ok()
                .map(|dt| dt.with_timezone(&Utc))
                .or_else(|| {
                    ["%Y-%m-%dT%H:%M:%S%.f", "%Y-%m-%d %H:%M:%S%.f"]
                        .iter()
                        .find_map(|format| NaiveDateTime::parse_from_str(text, format).ok())
                        .map(|dt| dt.and_utc())
                })
                .or_else(|| {
                    NaiveDate::parse_from_str(text, "%Y-%m-%d")
                        .ok()?
                        .and_hms_opt(0, 0, 0)
                        .map(|dt| dt.and_utc())
                })
        })
        .unwrap_or(fallback);
    let precision = if date.timestamp_subsec_micros() == 0 {
        SecondsFormat::Secs
    } else {
        SecondsFormat::Micros
    };
    date.with_timezone(&Local).to_rfc3339_opts(precision, false)
}

struct StoredSession {
    id: i64,
    title: String,
    workspace: String,
    started: String,
    updated: String,
}

fn persist(
    db: &mut Connection,
    session: &Session,
    source: &str,
    mtime: f64,
) -> rusqlite::Result<Option<ImportResult>> {
    let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let stored = tx
        .query_row(
            "SELECT id, title, workspace_path, started_at, updated_at FROM ai_sessions
         WHERE tool = 'codex' AND external_id = ?1",
            [&session.external_id],
            |row| {
                Ok(StoredSession {
                    id: row.get(0)?,
                    title: row.get(1)?,
                    workspace: row.get(2)?,
                    started: row.get(3)?,
                    updated: row.get(4)?,
                })
            },
        )
        .optional()?;

    let (id, first_new_turn, mut turns_saved) = if let Some(stored) = stored {
        let mut statement = tx.prepare(
            "SELECT id, turn_index, timestamp, user_prompt, assistant_reply, model FROM ai_turns
             WHERE session_id = ?1 ORDER BY turn_index ASC, id ASC LIMIT ?2",
        )?;
        let old = statement
            .query_map([stored.id, session.turns.len() as i64 + 1], |row| {
                Ok((
                    row.get::<_, i64>(0)?,
                    row.get::<_, i64>(1)?,
                    Turn {
                        timestamp: row.get(2)?,
                        prompt: row.get(3)?,
                        reply: row.get(4)?,
                        model: row.get(5)?,
                    },
                ))
            })?
            .collect::<rusqlite::Result<Vec<_>>>()?;
        if stored.title != session.title
            || stored.workspace != session.workspace_path
            || stored.started != session.started_at
            || old.len() > session.turns.len()
        {
            return Ok(None);
        }
        let mut completed = None;
        for (index, (turn_id, stored_index, previous)) in old.iter().enumerate() {
            if *stored_index != index as i64 {
                return Ok(None);
            }
            let next = &session.turns[index];
            if previous == next {
                continue;
            }
            // An explicit newer snapshot may complete the last pending reply, not rewrite past turns.
            if index + 1 == old.len()
                && previous.timestamp == next.timestamp
                && previous.prompt == next.prompt
                && previous.reply.is_empty()
                && !next.reply.is_empty()
                && (previous.model.is_empty() || previous.model == next.model)
            {
                completed = Some((turn_id, next));
            } else {
                return Ok(None);
            }
        }
        if stored.updated == session.updated_at
            && old.len() == session.turns.len()
            && completed.is_none()
        {
            return Ok(Some(ImportResult::default()));
        }
        let times = DateTime::parse_from_rfc3339(&stored.updated)
            .ok()
            .zip(DateTime::parse_from_rfc3339(&session.updated_at).ok());
        if times.is_none_or(|(old_time, new_time)| new_time < old_time) {
            return Ok(None);
        }
        let mut filled = 0;
        if let Some((turn_id, next)) = completed {
            filled = tx.execute(
                "UPDATE ai_turns SET assistant_reply = ?1, model = ?2 WHERE id = ?3",
                params![next.reply, next.model, turn_id],
            )?;
        }
        tx.execute(
            "UPDATE ai_sessions SET updated_at = ?1, source_file = ?2, file_mtime = ?3, turn_count = ?4 WHERE id = ?5",
            params![session.updated_at, source, mtime, session.turns.len() as i64, stored.id],
        )?;
        (stored.id, old.len(), filled)
    } else {
        tx.execute(
            "INSERT INTO ai_sessions (tool, external_id, title, workspace_path, started_at, updated_at, source_file, file_mtime, turn_count)
             VALUES ('codex', ?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8)",
            params![session.external_id, session.title, session.workspace_path, session.started_at, session.updated_at,
                source, mtime, session.turns.len() as i64],
        )?;
        (tx.last_insert_rowid(), 0, 0)
    };
    for (index, turn) in session.turns.iter().enumerate().skip(first_new_turn) {
        turns_saved += tx.execute(
            "INSERT INTO ai_turns (session_id, turn_index, timestamp, user_prompt, assistant_reply, model) VALUES (?1, ?2, ?3, ?4, ?5, ?6)",
            params![id, index as i64, turn.timestamp, turn.prompt, turn.reply, turn.model],
        )?;
    }
    tx.execute(
        "DELETE FROM search_index WHERE source_type = 'ai_session' AND source_id = ?1",
        [id],
    )?;
    let title = format!("[codex] {}", session.title);
    let mut body = Vec::new();
    for turn in &session.turns {
        if !turn.prompt.is_empty() {
            body.push(format!("User: {}", turn.prompt));
        }
        if !turn.reply.is_empty() {
            body.push(format!("Assistant: {}", turn.reply));
        }
    }
    let metadata = json!({"tool": "codex", "workspace_path": session.workspace_path, "external_id": session.external_id});
    tx.execute(
        "INSERT INTO search_index (source_type, source_id, timestamp, title, body, metadata_json) VALUES ('ai_session', ?1, ?2, ?3, ?4, ?5)",
        params![id, session.updated_at, title.trim(), body.join("\n"), metadata.to_string()],
    )?;
    tx.commit()?;
    Ok(Some(ImportResult {
        sessions_updated: 1,
        turns_saved,
    }))
}
