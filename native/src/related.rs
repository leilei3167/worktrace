use std::collections::{HashMap, HashSet};
use std::path::Path;

use rusqlite::{Connection, Row, params_from_iter, types::Value as SqlValue};
use serde::Serialize;
use serde_json::{Value, json};

use crate::search::{SearchFilter, SearchResult, search_scoped};

const INDEX_SOURCES: [&str; 3] = ["screen_ocr", "input_buffer", "clipboard"];
const AI_CLOCK: &str = "COALESCE(NULLIF(t.timestamp, ''), s.updated_at)";

#[derive(Default, Serialize)]
struct Matches {
    ai_matches: Vec<Value>,
    work_cards: Vec<Value>,
    git_and_files: Vec<Value>,
    windows: Vec<WindowMatch>,
    im_records: Vec<Value>,
    other_hits: Vec<SearchResult>,
}

impl Matches {
    fn is_empty(&self) -> bool {
        self.ai_matches.is_empty()
            && self.work_cards.is_empty()
            && self.git_and_files.is_empty()
            && self.windows.is_empty()
            && self.im_records.is_empty()
            && self.other_hits.is_empty()
    }
}

#[derive(Serialize)]
struct WindowMatch {
    id: i64,
    app_name: String,
    window_title: String,
    url: String,
    project_hint: String,
    latest_timestamp: String,
    total_duration_sec: f64,
    hit_count: usize,
}

#[derive(Serialize)]
struct RelatedWork<'a> {
    query: &'a str,
    start_date: Option<&'a str>,
    end_date: Option<&'a str>,
    discovered_locations: Locations,
    #[serde(flatten)]
    matches: Matches,
}

pub fn find_related(
    conn: &Connection,
    query: &str,
    start_date: Option<&str>,
    end_date: Option<&str>,
    limit: i64,
) -> rusqlite::Result<Value> {
    let query = query.trim();
    let start_date = clean_date(start_date);
    let end_date = clean_date(end_date);
    let terms = query.split_whitespace().collect::<Vec<_>>();
    let mut matches = Matches::default();
    if !terms.is_empty() {
        let lookup = Lookup {
            conn,
            query,
            terms: &terms,
            start_date,
            end_date,
            limit: if limit == 0 { 15 } else { limit.clamp(1, 100) },
            any_term: false,
        };
        matches = lookup.run()?;
        if matches.is_empty() && terms.len() > 1 {
            matches = Lookup {
                any_term: true,
                ..lookup
            }
            .run()?;
        }
    }
    Ok(json!(RelatedWork {
        query,
        start_date,
        end_date,
        discovered_locations: Locations::from(&matches),
        matches,
    }))
}

fn clean_date(date: Option<&str>) -> Option<&str> {
    date.map(str::trim).filter(|date| !date.is_empty())
}

fn date_bound(date: &str, suffix: &str) -> String {
    if date.chars().count() == 10
        && date.chars().nth(4) == Some('-')
        && date.chars().nth(7) == Some('-')
    {
        format!("{date}{suffix}")
    } else {
        date.into()
    }
}

struct Lookup<'a> {
    conn: &'a Connection,
    query: &'a str,
    terms: &'a [&'a str],
    start_date: Option<&'a str>,
    end_date: Option<&'a str>,
    limit: i64,
    any_term: bool,
}

struct Selection {
    from: &'static str,
    fields: &'static str,
    matching: &'static [&'static str],
    clock: &'static str,
    order_by: &'static str,
}

const AI: Selection = Selection {
    from: "ai_turns t JOIN ai_sessions s ON s.id = t.session_id",
    fields:
        "t.id AS turn_id, t.session_id, t.turn_index, t.timestamp, t.user_prompt, t.assistant_reply,
             s.tool, s.title AS session_title, s.workspace_path, s.source_file",
    matching: &[
        "t.user_prompt",
        "t.assistant_reply",
        "s.title",
        "s.workspace_path",
    ],
    clock: AI_CLOCK,
    order_by: "COALESCE(NULLIF(t.timestamp, ''), s.updated_at) DESC, t.id DESC",
};
const CARDS: Selection = Selection {
    from: "work_cards",
    fields: "*",
    matching: &["title", "summary", "project", "key_outputs_json"],
    clock: "date",
    order_by: "date DESC, end_time DESC, start_time DESC, id DESC",
};
const GIT: Selection = Selection {
    from: "git_and_file_events",
    fields: "*",
    matching: &["repo_or_root", "title_or_path", "detail", "branch"],
    clock: "timestamp",
    order_by: "timestamp DESC, id DESC",
};
const WINDOWS: Selection = Selection {
    from: "window_events",
    fields: "id, started_at, ended_at, duration_sec, app_name, process_name, window_title, url, project_hint",
    matching: &["window_title", "url", "project_hint", "app_name"],
    clock: "started_at",
    order_by: "started_at DESC, id DESC",
};
const IM: Selection = Selection {
    from: "im_activities",
    fields: "id, timestamp, platform, category, peer_or_channel, summary_text, direction",
    matching: &["peer_or_channel", "summary_text"],
    clock: "timestamp",
    order_by: "timestamp DESC, id DESC",
};

impl Lookup<'_> {
    fn run(&self) -> rusqlite::Result<Matches> {
        Ok(Matches {
            ai_matches: self.select(AI, self.limit, ai_item)?,
            work_cards: self.select(CARDS, self.limit, card_item)?,
            git_and_files: self.select(GIT, self.limit, git_item)?,
            windows: self.windows()?,
            im_records: self.select(IM, self.limit, im_item)?,
            other_hits: self.index_hits()?,
        })
    }

    fn select<T>(
        &self,
        selection: Selection,
        limit: i64,
        map: impl FnMut(&Row<'_>) -> rusqlite::Result<T>,
    ) -> rusqlite::Result<Vec<T>> {
        let Selection {
            from,
            fields,
            matching,
            clock,
            order_by,
        } = selection;
        let clause = matching
            .iter()
            .map(|col| format!("{col} LIKE ? ESCAPE '!'"))
            .collect::<Vec<_>>()
            .join(" OR ");
        let joiner = if self.any_term { " OR " } else { " AND " };
        let terms = vec![format!("({clause})"); self.terms.len()].join(joiner);
        let mut params = Vec::new();
        for term in self.terms {
            let escaped = term
                .replace('!', "!!")
                .replace('%', "!%")
                .replace('_', "!_");
            params.extend(std::iter::repeat_n(
                SqlValue::Text(format!("%{escaped}%")),
                matching.len(),
            ));
        }
        // SQL identifiers come from Selection; the query and dates are bound values.
        let mut sql = format!("SELECT {fields} FROM {from} WHERE ({terms})");
        for (date, operator, suffix) in [
            (self.start_date, ">=", "T00:00:00"),
            (self.end_date, "<=", "T23:59:59.999999"),
        ] {
            if let Some(date) = date {
                sql.push_str(&format!(" AND {clock} {operator} ?"));
                params.push(SqlValue::Text(if clock == "date" {
                    date.chars().take(10).collect()
                } else {
                    date_bound(date, suffix)
                }));
            }
        }
        sql.push_str(&format!(" ORDER BY {order_by} LIMIT ?"));
        params.push(SqlValue::Integer(limit));
        self.conn
            .prepare(&sql)?
            .query_map(params_from_iter(params), map)?
            .collect()
    }

    fn windows(&self) -> rusqlite::Result<Vec<WindowMatch>> {
        let mut positions: HashMap<(String, String), usize> = HashMap::new();
        let mut groups: Vec<WindowMatch> = Vec::new();
        for row in self.select(WINDOWS, self.limit * 5, window_item)? {
            let key = (
                if row.url.is_empty() {
                    row.window_title.clone()
                } else {
                    row.url.clone()
                },
                row.project_hint.clone(),
            );
            if let Some(&index) = positions.get(&key) {
                let group = &mut groups[index];
                group.total_duration_sec =
                    round_duration(group.total_duration_sec + row.total_duration_sec);
                group.hit_count += 1;
                if row.latest_timestamp > group.latest_timestamp {
                    group.latest_timestamp = row.latest_timestamp;
                }
            } else {
                positions.insert(key, groups.len());
                let mut row = row;
                row.total_duration_sec = round_duration(row.total_duration_sec);
                groups.push(row);
            }
        }
        groups.sort_by(|left, right| right.latest_timestamp.cmp(&left.latest_timestamp));
        groups.truncate(self.limit as usize);
        Ok(groups)
    }

    fn index_hits(&self) -> rusqlite::Result<Vec<SearchResult>> {
        let searches = if self.any_term {
            self.terms
        } else {
            &[self.query]
        };
        let mut seen = HashSet::new();
        let mut results = Vec::new();
        for &query in searches {
            let filters = SearchFilter {
                q: query.into(),
                start_date: self.start_date.map(str::to_owned),
                end_date: self.end_date.map(str::to_owned),
                ..Default::default()
            };
            for hit in search_scoped(self.conn, &filters, INDEX_SOURCES.into_iter(), self.limit)? {
                if seen.insert((hit.source_type.clone(), hit.source_id)) {
                    results.push(hit);
                }
            }
        }
        results.sort_by(|left, right| right.timestamp.cmp(&left.timestamp));
        results.truncate(self.limit as usize);
        Ok(results)
    }
}

fn text(row: &Row<'_>, column: &str) -> rusqlite::Result<String> {
    Ok(row.get::<_, Option<String>>(column)?.unwrap_or_default())
}

fn preview(row: &Row<'_>, column: &str) -> rusqlite::Result<String> {
    Ok(text(row, column)?.chars().take(300).collect())
}

fn ai_item(row: &Row<'_>) -> rusqlite::Result<Value> {
    Ok(json!({
        "turn_id": row.get::<_, i64>("turn_id")?, "session_id": row.get::<_, i64>("session_id")?,
        "tool": text(row, "tool")?, "session_title": text(row, "session_title")?,
        "workspace_path": text(row, "workspace_path")?, "source_file": text(row, "source_file")?,
        "timestamp": text(row, "timestamp")?, "turn_index": row.get::<_, Option<i64>>("turn_index")?.unwrap_or_default(),
        "user_prompt": preview(row, "user_prompt")?, "assistant_reply": preview(row, "assistant_reply")?,
    }))
}

fn card_item(row: &Row<'_>) -> rusqlite::Result<Value> {
    let outputs =
        serde_json::from_str::<Vec<Value>>(&text(row, "key_outputs_json")?).unwrap_or_default();
    let generated_by = text(row, "generated_by")?;
    Ok(json!({
        "id": row.get::<_, i64>("id")?, "date": text(row, "date")?,
        "start_time": text(row, "start_time")?, "end_time": text(row, "end_time")?,
        "title": text(row, "title")?, "category": text(row, "category")?, "project": text(row, "project")?,
        "summary": preview(row, "summary")?, "key_outputs": outputs.iter().take(6).map(output_text).collect::<Vec<_>>(),
        "generated_by": generated_by, "is_manual": generated_by == "manual",
    }))
}

fn output_text(output: &Value) -> String {
    match output {
        Value::String(value) => value.clone(),
        Value::Bool(true) => "True".into(),
        Value::Bool(false) => "False".into(),
        Value::Null => "None".into(),
        _ => output.to_string(),
    }
}

fn git_item(row: &Row<'_>) -> rusqlite::Result<Value> {
    Ok(json!({
        "id": row.get::<_, i64>("id")?, "timestamp": text(row, "timestamp")?,
        "event_type": text(row, "event_type")?, "repo_or_root": text(row, "repo_or_root")?,
        "branch": text(row, "branch")?, "commit_hash": text(row, "commit_hash")?,
        "title_or_path": text(row, "title_or_path")?, "detail": preview(row, "detail")?,
    }))
}

fn im_item(row: &Row<'_>) -> rusqlite::Result<Value> {
    Ok(json!({
        "id": row.get::<_, i64>("id")?, "timestamp": text(row, "timestamp")?, "platform": text(row, "platform")?,
        "category": text(row, "category")?, "peer_or_channel": text(row, "peer_or_channel")?,
        "summary_text": preview(row, "summary_text")?, "direction": text(row, "direction")?,
    }))
}

fn window_item(row: &Row<'_>) -> rusqlite::Result<WindowMatch> {
    let mut app_name = text(row, "app_name")?;
    if app_name.is_empty() {
        app_name = text(row, "process_name")?;
    }
    let mut latest_timestamp = text(row, "ended_at")?;
    if latest_timestamp.is_empty() {
        latest_timestamp = text(row, "started_at")?;
    }
    Ok(WindowMatch {
        id: row.get("id")?,
        app_name,
        latest_timestamp,
        window_title: text(row, "window_title")?.trim().into(),
        url: text(row, "url")?.trim().into(),
        project_hint: text(row, "project_hint")?.trim().into(),
        total_duration_sec: row
            .get::<_, Option<f64>>("duration_sec")?
            .unwrap_or_default(),
        hit_count: 1,
    })
}

fn round_duration(duration: f64) -> f64 {
    format!("{duration:.1}").parse().unwrap_or(duration)
}

#[derive(Default, Serialize)]
struct Locations {
    workspace_paths: Vec<String>,
    urls: Vec<String>,
    projects: Vec<String>,
}

impl From<&Matches> for Locations {
    fn from(matches: &Matches) -> Self {
        let (mut paths, mut urls, mut projects) =
            (Scores::default(), Scores::default(), Scores::default());
        for item in &matches.ai_matches {
            paths.bump(field(item, "workspace_path"), field(item, "timestamp"));
        }
        for item in &matches.git_and_files {
            let repo = field(item, "repo_or_root");
            let timestamp = field(item, "timestamp");
            paths.bump(repo, timestamp);
            if let Some(project) = Path::new(repo).file_name().and_then(|name| name.to_str()) {
                projects.bump(project, timestamp);
            }
        }
        for item in &matches.work_cards {
            projects.bump(field(item, "project"), field(item, "date"));
        }
        for item in &matches.windows {
            urls.bump(&item.url, &item.latest_timestamp);
            projects.bump(&item.project_hint, &item.latest_timestamp);
        }
        for item in &matches.other_hits {
            for url in [item.title.as_str(), item.body.as_str()]
                .into_iter()
                .flat_map(find_urls)
            {
                urls.bump(url, &item.timestamp);
            }
        }
        Self {
            workspace_paths: paths.ordered(),
            urls: urls.ordered(),
            projects: projects.ordered(),
        }
    }
}

fn field<'a>(obj: &'a Value, key: &str) -> &'a str {
    obj[key].as_str().unwrap_or_default()
}

fn find_urls(text: &str) -> impl Iterator<Item = &str> {
    let ascii_lower = text.to_ascii_lowercase();
    let mut next_start = 0;
    ascii_lower
        .match_indices("http")
        .filter_map(move |(start, _)| {
            if start < next_start {
                return None;
            }
            let tail = &text[start..];
            let after_http = &tail[4..];
            let prefix = match after_http.as_bytes() {
                [b's' | b'S', b':', b'/', b'/', ..] => 8,
                [b':', b'/', b'/', ..] => 7,
                _ => return None,
            };
            let end = tail[prefix..]
                .find(|ch: char| {
                    ch.is_whitespace()
                        || matches!(
                            ch,
                            '<' | '>' | '"' | '\'' | ')' | ']' | '\u{ff09}' | '\u{3011}'
                        )
                })
                .map_or(tail.len(), |offset| prefix + offset);
            if end == prefix {
                return None;
            }
            next_start = start + end;
            Some(tail[..end].trim_end_matches(['.', ',', ';', ':']))
        })
        .collect::<Vec<_>>()
        .into_iter()
}

#[derive(Default)]
struct Scores {
    positions: HashMap<String, usize>,
    entries: Vec<(String, String, usize)>,
}

impl Scores {
    fn bump(&mut self, value: &str, timestamp: &str) {
        let value = value.trim();
        if value.is_empty() {
            return;
        }
        if let Some(&index) = self.positions.get(value) {
            let (_, latest, count) = &mut self.entries[index];
            if timestamp > latest.as_str() {
                *latest = timestamp.into();
            }
            *count += 1;
        } else {
            self.positions.insert(value.into(), self.entries.len());
            self.entries.push((value.into(), timestamp.into(), 1));
        }
    }

    fn ordered(mut self) -> Vec<String> {
        self.entries
            .sort_by(|(_, left_time, left_count), (_, right_time, right_count)| {
                (right_time, right_count).cmp(&(left_time, left_count))
            });
        self.entries
            .into_iter()
            .map(|(value, _, _)| value)
            .collect()
    }
}
