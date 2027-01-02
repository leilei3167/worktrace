use std::collections::{HashMap, hash_map::Entry};

use rusqlite::{Connection, ErrorCode, params_from_iter, types::Value as SqlValue};
use serde::{Deserialize, Serialize};
use serde_json::Value;

#[derive(Default, Deserialize)]
pub struct SearchFilter {
    #[serde(default)]
    pub q: String,
    pub start_date: Option<String>,
    pub end_date: Option<String>,
    pub sources: Option<String>,
    pub limit: Option<u32>,
}

#[derive(Serialize)]
pub struct SearchResult {
    pub source_type: String,
    pub source_id: i64,
    pub timestamp: String,
    pub title: String,
    pub body: String,
    pub metadata: Value,
}

pub fn search(
    conn: &Connection,
    filters: &SearchFilter,
    default_limit: u32,
) -> rusqlite::Result<Vec<SearchResult>> {
    search_scoped(
        conn,
        filters,
        filters
            .sources
            .iter()
            .flat_map(|sources| sources.split(',')),
        i64::from(filters.limit.unwrap_or(default_limit)),
    )
}

pub fn search_scoped<'a>(
    conn: &Connection,
    filters: &SearchFilter,
    sources: impl Iterator<Item = &'a str>,
    limit: i64,
) -> rusqlite::Result<Vec<SearchResult>> {
    let terms: Vec<_> = filters.q.split_whitespace().collect();
    if terms.is_empty() || limit == 0 {
        return Ok(Vec::new());
    }

    let (scope, scope_params) = search_scope(filters, sources);
    let fts_query = terms
        .iter()
        .map(|term| format!(r#""{}""#, term.replace('"', r#""""#)))
        .collect::<Vec<_>>()
        .join(" AND ");
    let fts = query_matches(
        conn,
        "search_index MATCH ?",
        vec![SqlValue::Text(fts_query)],
        &scope,
        &scope_params,
        limit,
    );
    let fts = match fts {
        Err(error) if error.sqlite_error_code() == Some(ErrorCode::Unknown) => Vec::new(),
        rows => rows?,
    };

    let mut results = Vec::new();
    let mut positions = HashMap::new();
    for row in fts {
        let key = (row.source_type.clone(), row.source_id);
        match positions.entry(key) {
            Entry::Occupied(position) => results[*position.get()] = row,
            Entry::Vacant(position) => {
                position.insert(results.len());
                results.push(row);
            }
        }
    }

    let has_cjk = filters.q.chars().any(|c| matches!(c, '\u{3400}'..='\u{4dbf}' | '\u{4e00}'..='\u{9fff}' | '\u{f900}'..='\u{faff}'));
    if has_cjk || (limit > 0 && (results.len() as u64) < limit as u64) {
        let like =
            vec!["(title LIKE ? ESCAPE '!' OR body LIKE ? ESCAPE '!')"; terms.len()].join(" AND ");
        let params = terms
            .into_iter()
            .flat_map(|term| {
                let pattern = format!(
                    "%{}%",
                    term.replace('!', "!!")
                        .replace('%', "!%")
                        .replace('_', "!_")
                );
                [SqlValue::Text(pattern.clone()), SqlValue::Text(pattern)]
            })
            .collect();
        for row in query_matches(conn, &like, params, &scope, &scope_params, limit)? {
            let key = (row.source_type.clone(), row.source_id);
            if let Entry::Vacant(position) = positions.entry(key) {
                position.insert(results.len());
                results.push(row);
            }
        }
    }

    results.sort_by(|left, right| right.timestamp.cmp(&left.timestamp));
    let count = usize::try_from(limit.unsigned_abs()).unwrap_or(usize::MAX);
    results.truncate(if limit < 0 {
        results.len().saturating_sub(count)
    } else {
        count
    });
    Ok(results)
}

fn search_scope<'a>(
    filters: &SearchFilter,
    sources: impl Iterator<Item = &'a str>,
) -> (String, Vec<SqlValue>) {
    let mut scope = String::new();
    let mut params = Vec::new();
    for (date, predicate, suffix) in [
        (&filters.start_date, " AND timestamp >= ?", "T00:00:00"),
        (&filters.end_date, " AND timestamp <= ?", "T23:59:59.999999"),
    ] {
        if let Some(date) = date
            .as_deref()
            .map(str::trim)
            .filter(|date| !date.is_empty())
        {
            let bound = if date.chars().count() == 10
                && date.chars().nth(4) == Some('-')
                && date.chars().nth(7) == Some('-')
            {
                format!("{date}{suffix}")
            } else {
                date.to_owned()
            };
            scope.push_str(predicate);
            params.push(SqlValue::Text(bound));
        }
    }
    let mut normalized_sources = Vec::new();
    for source in sources.map(str::trim).filter(|s| !s.is_empty()) {
        let source = source.to_lowercase();
        let normalized = match source.as_str() {
            "ocr" => "screen_ocr",
            "input" => "input_buffer",
            "ai" => "ai_session",
            "im" | "feishu" => "im_activity",
            "git" | "file" => "git_file",
            "card" => "work_card",
            "report" => "saved_report",
            _ => &source,
        };
        if !normalized_sources.iter().any(|s| s == normalized) {
            normalized_sources.push(normalized.to_owned());
        }
    }
    if !normalized_sources.is_empty() {
        let placeholders: Vec<_> = std::iter::repeat_n("?", normalized_sources.len()).collect();
        scope.push_str(" AND source_type IN (");
        scope.push_str(&placeholders.join(","));
        scope.push(')');
        params.extend(normalized_sources.into_iter().map(SqlValue::Text));
    }
    (scope, params)
}

fn query_matches(
    conn: &Connection,
    predicate: &str,
    mut params: Vec<SqlValue>,
    scope: &str,
    scope_params: &[SqlValue],
    limit: i64,
) -> rusqlite::Result<Vec<SearchResult>> {
    let sql = format!(
        "SELECT source_type, source_id, timestamp, title, body, metadata_json
         FROM search_index WHERE {predicate}{scope} ORDER BY timestamp DESC LIMIT ?",
    );
    params.extend_from_slice(scope_params);
    params.push(SqlValue::Integer(limit));
    conn.prepare(&sql)?
        .query_map(params_from_iter(params), |row| {
            let metadata: Option<String> = row.get(5)?;
            let metadata = serde_json::from_str(metadata.as_deref().unwrap_or(""))
                .unwrap_or_else(|_| Value::Object(Default::default()));
            Ok(SearchResult {
                source_type: row.get(0)?,
                source_id: row.get(1)?,
                timestamp: row.get(2)?,
                title: row.get(3)?,
                body: row.get(4)?,
                metadata,
            })
        })?
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn legacy_index() -> Connection {
        let conn = Connection::open_in_memory().unwrap();
        conn.execute_batch(
            "CREATE VIRTUAL TABLE search_index USING fts5(
                source_type, source_id UNINDEXED, timestamp UNINDEXED,
                title, body, metadata_json UNINDEXED, tokenize='unicode61'
            );",
        )
        .unwrap();
        conn
    }

    fn insert_row(conn: &Connection, source: &str, id: i64, timestamp: &str, body: &str) {
        conn.execute(
            "INSERT INTO search_index VALUES (?, ?, ?, 'Synthetic', ?, '{\"sample\":true}')",
            rusqlite::params![source, id, timestamp, body],
        )
        .unwrap();
    }

    #[test]
    fn cjk_substring_filters_date_bounds_and_source_aliases() {
        let conn = legacy_index();
        let body = "\u{91cd}\u{6784}\u{641c}\u{7d22}\u{65e5}\u{5fd7}";
        insert_row(&conn, "screen_ocr", 1, "2025-03-05T23:01:00+08:00", body);
        insert_row(&conn, "screen_ocr", 2, "2025-03-06T00:01:00+08:00", body);
        insert_row(&conn, "screen_ocr", 3, "2025-03-07T00:00:00+08:00", body);
        insert_row(&conn, "work_card", 4, "2025-03-06T11:00:00+08:00", body);
        let rows = search(
            &conn,
            &SearchFilter {
                q: "\u{641c}\u{7d22}".into(),
                start_date: Some("2025-03-05".into()),
                end_date: Some("2025-03-06".into()),
                sources: Some(" OCR, screen_ocr ".into()),
                ..Default::default()
            },
            50,
        )
        .unwrap();

        assert_eq!(
            rows.iter().map(|row| row.source_id).collect::<Vec<_>>(),
            [2, 1]
        );
        assert_eq!(rows[0].body, body);
        assert_eq!(rows[0].metadata, serde_json::json!({"sample": true}));
    }

    #[test]
    fn fts_and_substring_results_merge_without_duplicates() {
        let conn = legacy_index();
        insert_row(
            &conn,
            "input_buffer",
            1,
            "2025-03-06T10:00:00+08:00",
            "caf\u{e9}",
        );
        insert_row(
            &conn,
            "input_buffer",
            2,
            "2025-03-06T11:00:00+08:00",
            "cafe",
        );
        insert_row(
            &conn,
            "input_buffer",
            3,
            "2025-03-06T12:00:00+08:00",
            "decafeinated",
        );
        let rows = search(
            &conn,
            &SearchFilter {
                q: "cafe".into(),
                ..Default::default()
            },
            3,
        )
        .unwrap();

        assert_eq!(
            rows.iter().map(|row| row.source_id).collect::<Vec<_>>(),
            [3, 2, 1]
        );
    }

    #[test]
    fn fallback_treats_sql_wildcards_and_escape_as_literal_text() {
        let conn = legacy_index();
        insert_row(&conn, "screen_ocr", 1, "2025-03-06T10:00:00+08:00", "!%_");
        insert_row(&conn, "screen_ocr", 2, "2025-03-06T11:00:00+08:00", "!xy");
        insert_row(&conn, "screen_ocr", 3, "2025-03-06T12:00:00+08:00", "%_");
        let rows = search(
            &conn,
            &SearchFilter {
                q: "!%_".into(),
                ..Default::default()
            },
            3,
        )
        .unwrap();

        assert_eq!(
            rows.iter().map(|row| row.source_id).collect::<Vec<_>>(),
            [1]
        );
    }
}
