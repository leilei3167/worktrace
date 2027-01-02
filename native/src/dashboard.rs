use std::collections::{BTreeMap, HashMap};

use chrono::{DateTime, FixedOffset, NaiveDate, NaiveDateTime, TimeZone};
use rusqlite::{Connection, Error, Result, params};
use serde::Serialize;
use serde_json::Value;

#[derive(Serialize)]
pub struct Dashboard {
    date: String,
    summary: Summary,
    work_cards: Vec<WorkCard>,
}

#[derive(Serialize)]
struct Summary {
    total_active_sec: f64,
    total_afk_sec: f64,
    top_apps: Vec<AppActivity>,
    ai_sessions: Vec<AiSession>,
    git_commits: Vec<GitCommit>,
    im_activities: Messages,
}

#[derive(Serialize)]
struct AppActivity {
    app_name: String,
    process_name: String,
    duration_sec: f64,
    duration_formatted: String,
    pct: f64,
}

#[derive(Serialize)]
struct WorkCard {
    id: i64,
    date: String,
    start_time: String,
    end_time: String,
    title: String,
    category: String,
    project: String,
    summary: String,
    key_outputs_json: String,
    source_refs_json: String,
    key_outputs: Vec<Value>,
    source_refs: Vec<Value>,
    generated_by: String,
    created_at: String,
}

#[derive(Serialize)]
struct AiSession {
    id: i64,
    tool: String,
    title: String,
    workspace_path: String,
    started_at: String,
    updated_at: String,
    turn_count: i64,
    user_prompts_preview: Vec<String>,
    assistant_reply_preview: String,
}

#[derive(Serialize)]
struct GitCommit {
    timestamp: String,
    repo: String,
    branch: String,
    commit_hash: String,
    author: String,
    message: String,
    detail: String,
}

#[derive(Default, Serialize)]
struct Messages {
    total: usize,
    by_platform: BTreeMap<String, MessagePlatform>,
}

#[derive(Default, Serialize)]
struct MessagePlatform {
    total: usize,
    by_category: BTreeMap<String, MessageCategory>,
}

#[derive(Default, Serialize)]
struct MessageCategory {
    count: usize,
    items: Vec<MessagePreview>,
}

#[derive(Serialize)]
struct MessagePreview {
    timestamp: String,
    peer_or_channel: String,
    summary_text: String,
    direction: String,
}

struct DayBounds {
    start: DateTime<FixedOffset>,
    end: DateTime<FixedOffset>,
    db_start: String,
    db_end: String,
}

impl DayBounds {
    fn new(day: NaiveDate, offset: FixedOffset) -> Result<Self> {
        let midnight = |date: NaiveDate| {
            date.and_hms_opt(0, 0, 0)
                .and_then(|time| offset.from_local_datetime(&time).single())
                .ok_or(Error::InvalidQuery)
        };
        Ok(Self {
            start: midnight(day)?,
            end: midnight(day.succ_opt().ok_or(Error::InvalidQuery)?)?,
            db_start: format!("{day}T00:00:00"),
            db_end: format!("{day}T23:59:59.999999"),
        })
    }

    fn clip_duration(&self, start: &str, end: &str, stored: f64) -> f64 {
        let offset = self.start.offset();
        let parse = |time: &str| {
            let time = time.trim();
            DateTime::parse_from_rfc3339(time).ok().or_else(|| {
                let naive: NaiveDateTime = time.parse().ok()?;
                offset.from_local_datetime(&naive).single()
            })
        };
        match (parse(start), parse(end)) {
            (Some(start), Some(end)) => (end.min(self.end) - start.max(self.start))
                .as_seconds_f64()
                .max(0.0),
            _ => stored.max(0.0),
        }
    }
}

fn round_duration(seconds: f64) -> f64 {
    format!("{seconds:.1}").parse().unwrap_or(seconds)
}

fn format_duration(seconds: f64) -> String {
    let total = seconds.round_ties_even() as u64;
    let (hours, minutes, seconds) = (total / 3600, (total / 60) % 60, total % 60);
    match (hours, minutes, seconds) {
        (0, 0, s) => format!("{s}s"),
        (0, m, 0) => format!("{m}m"),
        (0, m, s) => format!("{m}m {s}s"),
        (h, m, _) => format!("{h}h {m}m"),
    }
}

fn query_cards(conn: &Connection, day: &str) -> Result<Vec<WorkCard>> {
    conn.prepare(
        "SELECT id, date, start_time, end_time, title, category, project, summary,
         key_outputs_json, source_refs_json, generated_by, created_at
         FROM work_cards WHERE date = ?1 ORDER BY start_time DESC, id DESC LIMIT 50",
    )?
    .query_map([day], |row| {
        let key_outputs_json: String = row.get(8)?;
        let source_refs_json: String = row.get(9)?;
        Ok(WorkCard {
            id: row.get(0)?,
            date: row.get(1)?,
            start_time: row.get(2)?,
            end_time: row.get(3)?,
            title: row.get(4)?,
            category: row.get(5)?,
            project: row.get(6)?,
            summary: row.get(7)?,
            key_outputs: serde_json::from_str(&key_outputs_json).unwrap_or_default(),
            source_refs: serde_json::from_str(&source_refs_json).unwrap_or_default(),
            key_outputs_json,
            source_refs_json,
            generated_by: row.get(10)?,
            created_at: row.get(11)?,
        })
    })?
    .collect()
}

fn preview(text: &str, limit: usize) -> String {
    let cleaned = text.split_whitespace().collect::<Vec<_>>().join(" ");
    match cleaned.char_indices().nth(limit) {
        None => cleaned,
        Some(_) => {
            let cut = cleaned.char_indices().nth(limit - 1).unwrap().0;
            format!("{}\u{2026}", cleaned[..cut].trim_end())
        }
    }
}

fn query_ai(conn: &Connection, bounds: &DayBounds) -> Result<Vec<AiSession>> {
    let mut query = conn.prepare(
        "SELECT id, tool, title, workspace_path, started_at, updated_at, turn_count
         FROM ai_sessions WHERE updated_at BETWEEN ?1 AND ?2
         ORDER BY updated_at DESC, id DESC LIMIT 30",
    )?;
    let mut turns = conn.prepare(
        "SELECT user_prompt, assistant_reply FROM ai_turns WHERE session_id = ?1 ORDER BY turn_index ASC",
    )?;
    query
        .query_map(params![bounds.db_start, bounds.db_end], |row| {
            let id = row.get(0)?;
            let mut user_prompts_preview = Vec::new();
            let mut assistant_reply_preview = String::new();
            let mut turns = turns.query([id])?;
            while let Some(turn) = turns.next()? {
                let prompt: String = turn.get(0)?;
                let reply: String = turn.get(1)?;
                if user_prompts_preview.len() < 5 && !prompt.trim().is_empty() {
                    user_prompts_preview.push(preview(&prompt, 200));
                }
                if !reply.trim().is_empty() {
                    assistant_reply_preview = preview(&reply, 280);
                }
            }
            Ok(AiSession {
                id,
                tool: row.get(1)?,
                title: row.get(2)?,
                workspace_path: row.get(3)?,
                started_at: row.get(4)?,
                updated_at: row.get(5)?,
                turn_count: row.get(6)?,
                user_prompts_preview,
                assistant_reply_preview,
            })
        })?
        .collect()
}

fn query_git(conn: &Connection, bounds: &DayBounds) -> Result<Vec<GitCommit>> {
    conn.prepare(
        "SELECT timestamp, repo_or_root, branch, commit_hash, author, title_or_path, detail
         FROM (SELECT * FROM git_and_file_events WHERE timestamp BETWEEN ?1 AND ?2
               ORDER BY timestamp DESC, id DESC LIMIT 500)
         WHERE event_type = 'git_commit' ORDER BY timestamp DESC, id DESC LIMIT 50",
    )?
    .query_map(params![bounds.db_start, bounds.db_end], |row| {
        let detail: String = row.get(6)?;
        Ok(GitCommit {
            timestamp: row.get(0)?,
            repo: row.get(1)?,
            branch: row.get(2)?,
            commit_hash: row.get(3)?,
            author: row.get(4)?,
            message: row.get(5)?,
            detail: preview(&detail, 200),
        })
    })?
    .collect()
}

fn query_messages(conn: &Connection, bounds: &DayBounds) -> Result<Messages> {
    let mut query = conn.prepare(
        "SELECT timestamp, platform, category, peer_or_channel, summary_text, direction
         FROM im_activities WHERE timestamp BETWEEN ?1 AND ?2
         ORDER BY timestamp DESC, id DESC LIMIT 200",
    )?;
    let mut rows = query.query(params![bounds.db_start, bounds.db_end])?;
    let mut messages = Messages::default();
    while let Some(row) = rows.next()? {
        let platform: String = row.get(1)?;
        let category: String = row.get(2)?;
        let platform = if platform.is_empty() {
            "other".into()
        } else {
            platform
        };
        let category = if category.is_empty() {
            "chat".into()
        } else {
            category
        };
        messages.total += 1;
        let platform = messages.by_platform.entry(platform).or_default();
        platform.total += 1;
        let category = platform.by_category.entry(category).or_default();
        category.count += 1;
        if category.items.len() < 15 {
            let text: String = row.get(4)?;
            category.items.push(MessagePreview {
                timestamp: row.get(0)?,
                peer_or_channel: row.get(3)?,
                summary_text: preview(&text, 200),
                direction: row.get(5)?,
            });
        }
    }
    Ok(messages)
}

pub fn dashboard(conn: &Connection, day: NaiveDate, offset: FixedOffset) -> Result<Dashboard> {
    let bounds = DayBounds::new(day, offset)?;
    let mut query = conn.prepare(
        "SELECT started_at, ended_at, duration_sec, is_afk, process_name, app_name FROM window_events
         WHERE ended_at >= ?1 AND started_at <= ?2
         ORDER BY started_at DESC, id DESC LIMIT 5000",
    )?;
    let mut rows = query.query(params![bounds.db_start, bounds.db_end])?;
    let mut active = 0.0;
    let mut afk = 0.0;
    let mut apps = HashMap::new();
    while let Some(row) = rows.next()? {
        let start: String = row.get(0)?;
        let end: String = row.get(1)?;
        let duration = bounds.clip_duration(&start, &end, row.get(2)?);
        if duration <= 0.0 {
            continue;
        }
        if row.get(3)? {
            afk += duration;
        } else {
            active += duration;
            let process: String = row.get(4)?;
            let process = process.trim();
            let app: String = row.get(5)?;
            let app = match (app.is_empty(), process.is_empty()) {
                (false, _) => app.trim(),
                (true, false) => process,
                (true, true) => "unknown",
            };
            let first_seen = apps.len();
            apps.entry((app.to_owned(), process.to_owned()))
                .or_insert((0.0, first_seen))
                .0 += duration;
        }
    }
    let mut apps: Vec<_> = apps.into_iter().collect();
    apps.sort_unstable_by(|(_, (left, li)), (_, (right, ri))| {
        right.total_cmp(left).then_with(|| li.cmp(ri))
    });
    let top_apps = apps
        .into_iter()
        .take(15)
        .map(|((app_name, process_name), (duration, _))| AppActivity {
            app_name,
            process_name,
            duration_sec: round_duration(duration),
            duration_formatted: format_duration(duration),
            pct: round_duration(duration / active * 100.0),
        })
        .collect();
    let date = day.to_string();

    Ok(Dashboard {
        work_cards: query_cards(conn, &date)?,
        date,
        summary: Summary {
            total_active_sec: round_duration(active),
            total_afk_sec: round_duration(afk),
            top_apps,
            ai_sessions: query_ai(conn, &bounds)?,
            git_commits: query_git(conn, &bounds)?,
            im_activities: query_messages(conn, &bounds)?,
        },
    })
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    fn day() -> NaiveDate {
        NaiveDate::from_ymd_opt(2025, 3, 5).unwrap()
    }

    fn offset() -> FixedOffset {
        FixedOffset::east_opt(8 * 3600).unwrap()
    }

    fn database() -> Connection {
        let conn = Connection::open_in_memory().unwrap();
        conn.execute_batch(
            "CREATE TABLE window_events (
                id INTEGER PRIMARY KEY, started_at TEXT, ended_at TEXT, duration_sec REAL,
                process_name TEXT, app_name TEXT, is_afk INTEGER
            );
            CREATE TABLE work_cards (
                id INTEGER PRIMARY KEY, date TEXT, start_time TEXT, end_time TEXT,
                title TEXT, category TEXT, project TEXT, summary TEXT, key_outputs_json TEXT,
                source_refs_json TEXT, generated_by TEXT, created_at TEXT
            );
            CREATE TABLE ai_sessions (
                id INTEGER PRIMARY KEY, tool TEXT, title TEXT, workspace_path TEXT,
                started_at TEXT, updated_at TEXT, turn_count INTEGER
            );
            CREATE TABLE ai_turns (
                id INTEGER PRIMARY KEY, session_id INTEGER, turn_index INTEGER, user_prompt TEXT, assistant_reply TEXT
            );
            CREATE TABLE git_and_file_events (
                id INTEGER PRIMARY KEY, timestamp TEXT, event_type TEXT, repo_or_root TEXT, branch TEXT,
                commit_hash TEXT, author TEXT, title_or_path TEXT, detail TEXT
            );
            CREATE TABLE im_activities (
                id INTEGER PRIMARY KEY, timestamp TEXT, platform TEXT, category TEXT, peer_or_channel TEXT,
                summary_text TEXT, direction TEXT
            );",
        )
        .unwrap();
        conn
    }

    #[test]
    fn dashboard_clips_midnight_and_separates_away_time() {
        let conn = database();
        conn.execute_batch(
            "INSERT INTO window_events VALUES
             (1, '2025-03-04T23:58:00+08:00', '2025-03-05T00:01:00+08:00', 180, 'editor.exe', 'Editor', 0),
             (2, '2025-03-05T23:59:30+08:00', '2025-03-06T00:00:30+08:00', 60, 'lock.exe', 'Locked', 1),
             (3, '2025-03-06T00:00:00+08:00', '2025-03-06T00:01:00+08:00', 60, 'editor.exe', 'Editor', 0);",
        )
        .unwrap();

        let result = serde_json::to_value(dashboard(&conn, day(), offset()).unwrap()).unwrap();
        assert_eq!(result["summary"]["total_active_sec"], json!(60.0));
        assert_eq!(result["summary"]["total_afk_sec"], json!(30.0));
    }

    #[test]
    fn dashboard_preserves_legacy_fractional_rounding() {
        let conn = database();
        conn.execute_batch(
            "INSERT INTO window_events VALUES
             (1, '2025-03-05T00:00:00+08:00', '2025-03-05T00:00:00.15+08:00', 0.15, 'editor.exe', 'Editor', 0);",
        )
        .unwrap();

        let result = serde_json::to_value(dashboard(&conn, day(), offset()).unwrap()).unwrap();
        assert_eq!(result["summary"]["total_active_sec"], json!(0.1));
        assert_eq!(result["summary"]["top_apps"][0]["duration_sec"], json!(0.1));
    }
}
