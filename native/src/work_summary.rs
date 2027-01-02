use std::collections::{HashMap, HashSet};
use std::hash::Hash;

use axum::http::uri::Authority;
use chrono::{DateTime, FixedOffset, NaiveDate};
use rusqlite::{Connection, Result, params};
use serde_json::{Value, json};

use crate::dashboard::{
    ActiveWindow, DayBounds, GitCommit, MessageOrder, WorkCard, format_duration, preview, query_ai,
    query_cards, query_git_files, query_messages, query_windows, round_duration,
};

pub struct SummarySnapshot {
    pub summary: Value,
    pub message_order: MessageOrder,
}

pub fn get_work_summary(
    conn: &Connection,
    first: NaiveDate,
    last: NaiveDate,
    include_raw_details: bool,
    now: DateTime<FixedOffset>,
) -> Result<Value> {
    Ok(snapshot(conn, first, last, include_raw_details, now)?.summary)
}

pub fn snapshot(
    conn: &Connection,
    first: NaiveDate,
    last: NaiveDate,
    include_raw_details: bool,
    now: DateTime<FixedOffset>,
) -> Result<SummarySnapshot> {
    let bounds = DayBounds::between(first, last, *now.offset())?;
    let today = first == now.date_naive() && first == last;
    let window = query_windows(conn, &bounds, true)?;
    let active = round_duration(window.active);
    let afk = round_duration(window.afk);
    let (domains, urls, projects) = rank_windows(window.active_windows);
    let mut commits: Vec<GitCommit> = Vec::new();
    let mut files = Ranked::new();
    for row in query_git_files(conn, &bounds, true)? {
        if row.event_type == "git_commit" {
            if commits.len() < 50 {
                commits.push(row.into_commit());
            }
        } else {
            // Rows are already newest first, so the first event supplies the last timestamp and type.
            let (_, _, count) = files.entry((row.repo, row.title_or_path), || {
                (row.timestamp, row.event_type, 0)
            });
            *count += 1;
        }
    }
    let files = files
        .top(25, |(_, _, count)| f64::from(*count))
        .map(|((repo, path), (timestamp, event_type, count))| {
            json!({"repo_or_root": repo, "path": path, "last_timestamp": timestamp,
                   "last_event_type": event_type, "event_count": count})
        })
        .collect::<Vec<_>>();
    let first = first.to_string();
    let last = last.to_string();
    let messages = query_messages(conn, &bounds)?;
    // This snapshot describes persisted work only; it does not start a live timer.
    let mut summary = json!({
        "start_date": first,
        "end_date": last,
        "total_active_sec": active,
        "total_afk_sec": afk,
        "total_active_formatted": format_duration(window.active),
        "total_afk_formatted": format_duration(window.afk),
        "total_active_hms": format_hms(window.active),
        "total_afk_hms": format_hms(window.afk),
        "live_duration": {
            "state": "idle",
            "server_ts": now.timestamp() as f64 + f64::from(now.timestamp_subsec_micros()) / 1e6,
            "total_active_sec": active,
            "total_afk_sec": afk,
            "current_idle_sec": 0.0,
            "is_locked": false,
            "afk_threshold_sec": 180.0,
            "is_today": today,
        },
        "top_apps": window.top_apps,
        "top_domains": domains,
        "top_urls": urls,
        "top_projects": projects,
        "work_cards": summary_cards(query_cards(conn, &first, &last, 100)?),
        "ai_sessions": query_ai(conn, &bounds)?,
        "im_activities": messages,
        "git_commits": commits,
        "top_modified_files": files,
    });
    if include_raw_details {
        summary["raw_details"] = raw_details(conn, &bounds)?;
    }
    Ok(SummarySnapshot {
        summary,
        message_order: messages.order,
    })
}

fn format_hms(seconds: f64) -> String {
    let total = seconds.round_ties_even() as u64;
    format!("{}h {}m {}s", total / 3600, total / 60 % 60, total % 60)
}

struct Ranked<K, V> {
    entries: HashMap<K, (usize, V)>,
}

impl<K: Eq + Hash, V> Ranked<K, V> {
    fn new() -> Self {
        Self {
            entries: HashMap::new(),
        }
    }

    fn entry(&mut self, key: K, initial: impl FnOnce() -> V) -> &mut V {
        let order = self.entries.len();
        &mut self
            .entries
            .entry(key)
            .or_insert_with(|| (order, initial()))
            .1
    }

    fn top(self, limit: usize, score: impl Fn(&V) -> f64) -> impl Iterator<Item = (K, V)> {
        let mut entries: Vec<_> = self.entries.into_iter().collect();
        entries.sort_unstable_by(|(_, (left_order, left)), (_, (right_order, right))| {
            score(right)
                .total_cmp(&score(left))
                .then_with(|| left_order.cmp(right_order))
        });
        entries
            .into_iter()
            .take(limit)
            .map(|(key, (_, value))| (key, value))
    }
}

fn domain(url: &str) -> String {
    let rest = url.split_once("://").map_or(url, |(_, rest)| rest);
    let authority = rest.split(['/', '?', '#']).next().unwrap_or_default();
    let host_port = authority.rsplit('@').next().unwrap_or_default();
    if let Ok(authority) = host_port.parse::<Authority>() {
        return authority
            .host()
            .trim_start_matches('[')
            .trim_end_matches(']')
            .to_lowercase();
    }
    // HTTP authority syntax only accepts ASCII; legacy histories may store an internationalized host.
    let host = host_port.split(':').next().unwrap_or_default();
    if !host.is_ascii()
        && !host
            .chars()
            .any(|ch| ch.is_whitespace() || ch.is_control() || matches!(ch, '[' | ']'))
    {
        return host.to_lowercase();
    }
    String::new()
}

fn rank_windows(windows: Vec<ActiveWindow>) -> (Vec<Value>, Vec<Value>, Vec<Value>) {
    let mut domains = Ranked::new();
    let mut urls = Ranked::new();
    let mut projects = Ranked::new();
    for window in windows {
        if !window.project.trim().is_empty() {
            *projects.entry(window.project.trim().to_owned(), || 0.0) += window.duration;
        }
        let url = window.url.trim();
        if url.is_empty() {
            continue;
        }
        let domain = domain(url);
        if !domain.is_empty() {
            let (duration, visits) = domains.entry(domain.clone(), || (0.0, 0));
            *duration += window.duration;
            *visits += 1;
        }
        let url = url.chars().take(200).collect::<String>();
        let (duration, visits, _, _) =
            urls.entry(url, || (0.0, 0, domain, preview(&window.title, 80)));
        *duration += window.duration;
        *visits += 1;
    }
    (
        domains.top(15, |(duration, _)| *duration).map(|(domain, (duration, visits))| {
            json!({"domain": domain, "duration_sec": round_duration(duration), "visit_count": visits})
        }).collect(),
        urls.top(15, |(duration, _, _, _)| *duration).map(|(url, (duration, visits, domain, title))| {
            json!({"url": url, "domain": domain, "title": title, "duration_sec": round_duration(duration), "visit_count": visits})
        }).collect(),
        projects.top(15, |duration| *duration).map(|(project, duration)| {
            json!({"project": project, "duration_sec": round_duration(duration)})
        }).collect(),
    )
}

fn summary_cards(cards: Vec<WorkCard>) -> Vec<Value> {
    let mut seen = HashSet::new();
    cards.iter().filter_map(|card| {
        let manual = card.generated_by == "manual";
        if !manual && !seen.insert((&card.date, &card.start_time, &card.end_time, &card.title)) {
            return None;
        }
        let created = card.created_at.trim().split_once('T').map_or("", |(_, time)| time);
        let time = [card.end_time.trim(), card.start_time.trim(), created]
            .into_iter().filter_map(|time| time.get(..5)).find(|time| {
                let bytes = time.as_bytes();
                bytes[2] == b':' && bytes[..2].iter().all(u8::is_ascii_digit)
                    && bytes[3..].iter().all(u8::is_ascii_digit)
                    && &time[..2] <= "23" && &time[3..] <= "59"
            }).unwrap_or("--:--");
        Some(json!({
            "id": card.id, "date": card.date, "start_time": card.start_time, "end_time": card.end_time,
            "time_point": time, "is_manual": manual, "title": card.title, "category": card.category,
            "project": card.project, "summary": card.summary, "key_outputs": card.key_outputs,
            "source_refs": card.source_refs, "generated_by": card.generated_by,
        }))
    }).collect()
}

#[derive(Clone, Copy)]
enum RawDetails {
    Screen,
    Input,
    Clipboard,
}

fn raw_details(conn: &Connection, bounds: &DayBounds) -> Result<Value> {
    Ok(json!({
        "ocr_snippets": raw_rows(conn, bounds, RawDetails::Screen)?,
        "input_buffers": raw_rows(conn, bounds, RawDetails::Input)?,
        "clipboard_items": raw_rows(conn, bounds, RawDetails::Clipboard)?,
    }))
}

fn raw_rows(conn: &Connection, bounds: &DayBounds, kind: RawDetails) -> Result<Vec<Value>> {
    let (sql, width) = match kind {
        RawDetails::Screen => (
            "SELECT captured_at, process_name, window_title, ocr_text, capture_method FROM screen_ocr_records
             WHERE captured_at BETWEEN ?1 AND ?2 ORDER BY captured_at DESC, id DESC LIMIT 120",
            240,
        ),
        RawDetails::Input => (
            "SELECT started_at, process_name, window_title, text_content FROM input_buffers
             WHERE started_at BETWEEN ?1 AND ?2 ORDER BY started_at DESC, id DESC LIMIT 20",
            200,
        ),
        RawDetails::Clipboard => (
            "SELECT captured_at, process_name, window_title, content FROM clipboard_events
             WHERE captured_at BETWEEN ?1 AND ?2 ORDER BY captured_at DESC, id DESC LIMIT 60",
            200,
        ),
    };
    let mut statement = conn.prepare(sql)?;
    let mut rows = statement.query(params![bounds.db_start, bounds.db_end])?;
    let mut seen = HashSet::new();
    let mut details = Vec::new();
    while let Some(row) = rows.next()? {
        let text: String = row.get(3)?;
        let snippet = preview(&text, width);
        if snippet.is_empty()
            || (!matches!(kind, RawDetails::Input) && !seen.insert(snippet.clone()))
        {
            continue;
        }
        let time: String = row.get(0)?;
        let process: String = row.get(1)?;
        let title: String = row.get(2)?;
        let item = match kind {
            RawDetails::Screen => {
                let method: String = row.get(4)?;
                json!({"captured_at": time, "process_name": process, "window_title": title, "capture_method": method, "text": snippet})
            }
            RawDetails::Input => {
                json!({"started_at": time, "process_name": process, "window_title": title, "text": snippet})
            }
            RawDetails::Clipboard => {
                json!({"captured_at": time, "process_name": process, "window_title": title, "content": snippet})
            }
        };
        details.push(item);
        if details.len() == 20 {
            break;
        }
    }
    Ok(details)
}
