use std::{borrow::Cow, time::Duration};

use chrono::{DateTime, FixedOffset, NaiveDateTime, SecondsFormat, TimeDelta, Timelike};
use rusqlite::{Connection, OptionalExtension, Transaction, TransactionBehavior, params};
use serde_json::json;

pub struct WindowSample<'a> {
    pub at: DateTime<FixedOffset>,
    pub process_name: &'a str,
    /// Empty for process-only samples; otherwise privacy-approved and already redacted.
    pub window_title: &'a str,
    pub is_afk: bool,
}

struct PreviousWindow {
    id: i64,
    started_at: String,
    ended_at: String,
    same_window: bool,
}

/// Persist a privacy-approved sample and return the indexed window ID.
/// A zero `max_gap` begins a new interval even if the clock has not advanced.
pub fn record(
    conn: &mut Connection,
    sample: WindowSample<'_>,
    max_gap: Duration,
) -> rusqlite::Result<i64> {
    let tx = conn.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let at = sample
        .at
        .with_nanosecond(sample.at.timestamp_subsec_micros() * 1000)
        .unwrap_or(sample.at);
    let precision = if at.timestamp_subsec_micros() == 0 {
        SecondsFormat::Secs
    } else {
        SecondsFormat::Micros
    };
    let timestamp = at.to_rfc3339_opts(precision, false);
    let category = if sample.is_afk { "afk" } else { "other" };
    let previous = if max_gap.is_zero() {
        None
    } else {
        tx.query_row(
        "SELECT id, started_at, ended_at, process_name = ? AND window_title = ? AND url = '' AND is_afk = ?
         FROM window_events ORDER BY id DESC LIMIT 1",
        params![sample.process_name, sample.window_title, sample.is_afk],
        |row| Ok(PreviousWindow {
            id: row.get(0)?,
            started_at: row.get(1)?,
            ended_at: row.get(2)?,
            same_window: row.get(3)?,
        }),
    ).optional()?
    };
    if let Some(previous) = previous
        && let (Some(start), Some(end)) = (
            parse_legacy(&previous.started_at),
            parse_legacy(&previous.ended_at),
        )
    {
        let gap = seconds(at - end);
        let merge = previous.same_window && (-2.0..=max_gap.as_secs_f64()).contains(&gap);
        let close = !previous.same_window && gap > 0.0 && gap <= max_gap.as_secs_f64();
        if (merge && at >= end) || close {
            tx.execute(
                "UPDATE window_events SET ended_at = ?, duration_sec = ? WHERE id = ?",
                params![timestamp, seconds(at - start).max(0.0), previous.id],
            )?;
        }
        if merge {
            if !sample.window_title.is_empty() {
                tx.execute(
                    "DELETE FROM search_index WHERE source_type = 'window' AND source_id = ?1",
                    [previous.id],
                )?;
                insert_index(&tx, &sample, previous.id, &previous.started_at, category)?;
            }
            tx.commit()?;
            return Ok(previous.id);
        }
    }
    tx.execute(
        "INSERT INTO window_events (started_at, ended_at, process_name, window_title, category, is_afk)
         VALUES (?1, ?1, ?2, ?3, ?4, ?5)",
        params![timestamp, sample.process_name, sample.window_title, category, sample.is_afk],
    )?;
    let id = tx.last_insert_rowid();
    insert_index(&tx, &sample, id, &timestamp, category)?;
    tx.commit()?;
    Ok(id)
}

fn insert_index(
    tx: &Transaction<'_>,
    sample: &WindowSample<'_>,
    id: i64,
    timestamp: &str,
    category: &str,
) -> rusqlite::Result<()> {
    let metadata = json!({
        "process_name": sample.process_name,
        "app_name": "",
        "category": category,
        "url": "",
        "is_afk": sample.is_afk,
        "project_hint": "",
    });
    let (index_title, body) = if sample.window_title.is_empty() {
        (sample.process_name, Cow::Borrowed(sample.process_name))
    } else {
        (
            sample.window_title,
            Cow::Owned(format!("{} {}", sample.process_name, sample.window_title)),
        )
    };
    tx.execute(
        "INSERT INTO search_index (source_type, source_id, timestamp, title, body, metadata_json)
         VALUES ('window', ?1, ?2, ?3, ?4, ?5)",
        params![id, timestamp, index_title, &*body, metadata.to_string()],
    )?;
    Ok(())
}

fn parse_legacy(timestamp: &str) -> Option<DateTime<FixedOffset>> {
    DateTime::parse_from_rfc3339(timestamp).ok().or_else(|| {
        ["%Y-%m-%dT%H:%M:%S%.f", "%Y-%m-%d %H:%M:%S%.f"]
            .into_iter()
            .find_map(|format| NaiveDateTime::parse_from_str(timestamp, format).ok())
            .map(|at| at.and_utc().fixed_offset())
    })
}

fn seconds(delta: TimeDelta) -> f64 {
    delta.num_microseconds().map_or_else(
        || delta.as_seconds_f64(),
        |micros| micros as f64 / 1_000_000.0,
    )
}

#[cfg(test)]
mod tests {
    use std::time::Duration;

    use chrono::DateTime;
    use rusqlite::Connection;

    use super::{WindowSample, record};

    fn database() -> Connection {
        let conn = Connection::open_in_memory().unwrap();
        conn.execute_batch(
            "CREATE TABLE window_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                started_at TEXT NOT NULL,
                ended_at TEXT NOT NULL,
                duration_sec REAL NOT NULL DEFAULT 0.0,
                process_name TEXT NOT NULL DEFAULT '',
                app_name TEXT NOT NULL DEFAULT '',
                window_title TEXT NOT NULL DEFAULT '',
                url TEXT NOT NULL DEFAULT '',
                category TEXT NOT NULL DEFAULT 'other',
                is_afk INTEGER NOT NULL DEFAULT 0,
                project_hint TEXT NOT NULL DEFAULT ''
            );
            CREATE VIRTUAL TABLE search_index USING fts5(
                source_type, source_id UNINDEXED, timestamp UNINDEXED,
                title, body, metadata_json UNINDEXED, tokenize='unicode61'
            );",
        )
        .unwrap();
        conn
    }

    fn observe(conn: &mut Connection, at: &str, process_name: &str, is_afk: bool) -> i64 {
        record(
            conn,
            WindowSample {
                at: DateTime::parse_from_rfc3339(at).unwrap(),
                process_name,
                window_title: "",
                is_afk,
            },
            Duration::from_secs(30),
        )
        .unwrap()
    }

    #[test]
    fn first_sample_has_a_searchable_window_with_no_title_or_url() {
        let mut conn = database();
        let id = observe(&mut conn, "2026-12-18T10:00:00+08:00", "editor.exe", false);
        let row = conn
            .query_row(
                "SELECT started_at, ended_at, duration_sec, process_name, window_title, url
                 FROM window_events WHERE id = ?",
                [id],
                |row| {
                    Ok((
                        row.get(0)?,
                        row.get(1)?,
                        row.get(2)?,
                        row.get(3)?,
                        row.get(4)?,
                        row.get(5)?,
                    ))
                },
            )
            .unwrap();
        assert_eq!(
            row,
            (
                String::from("2026-12-18T10:00:00+08:00"),
                String::from("2026-12-18T10:00:00+08:00"),
                0.0f64,
                String::from("editor.exe"),
                String::new(),
                String::new(),
            )
        );
        let found = conn
            .query_row(
                "SELECT source_type, source_id, title FROM search_index WHERE search_index MATCH 'editor'",
                [],
                |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)),
            )
            .unwrap();
        assert_eq!(
            found,
            (String::from("window"), id, String::from("editor.exe"))
        );
    }

    #[test]
    fn consecutive_samples_extend_the_same_row_without_contributing_negative_time() {
        let mut conn = database();
        let id = observe(&mut conn, "2026-12-18T10:00:00+08:00", "editor.exe", false);
        assert_eq!(
            observe(&mut conn, "2026-12-18T02:00:15+00:00", "editor.exe", false),
            id
        );
        assert_eq!(
            observe(&mut conn, "2026-12-18T10:00:14+08:00", "editor.exe", false),
            id
        );
        let (end, duration) = conn
            .query_row(
                "SELECT ended_at, duration_sec FROM window_events WHERE id = ?",
                [id],
                |row| Ok((row.get::<_, String>(0)?, row.get::<_, f64>(1)?)),
            )
            .unwrap();
        assert_eq!(end, "2026-12-18T02:00:15+00:00");
        assert_eq!(duration, 15.0);
        let matches: i64 = conn
            .query_row(
                "SELECT count(*) FROM search_index WHERE search_index MATCH 'editor'",
                [],
                |row| row.get(0),
            )
            .unwrap();
        assert_eq!(matches, 1);
    }

    #[test]
    fn process_switch_and_afk_transition_close_previous_row_without_bridging_sleep() {
        let mut conn = database();
        let editor = observe(
            &mut conn,
            "2026-12-18T10:00:01.123456+08:00",
            "editor.exe",
            false,
        );
        let terminal = observe(
            &mut conn,
            "2026-12-18T10:00:17+08:00",
            "terminal.exe",
            false,
        );
        let after_sleep = observe(
            &mut conn,
            "2026-12-18T12:00:00+08:00",
            "terminal.exe",
            false,
        );
        let afk = observe(&mut conn, "2026-12-18T12:00:06+08:00", "terminal.exe", true);
        let rows = conn
            .prepare("SELECT id, duration_sec, is_afk FROM window_events ORDER BY id")
            .unwrap()
            .query_map([], |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)))
            .unwrap()
            .collect::<rusqlite::Result<Vec<_>>>()
            .unwrap();
        assert_eq!(
            rows,
            [
                (editor, 15.876544, false),
                (terminal, 0.0, false),
                (after_sleep, 6.0, false),
                (afk, 0.0, true)
            ]
        );
    }

    #[test]
    fn explicit_boundary_separates_samples_even_at_the_same_clock_tick() {
        let mut conn = database();
        let id = observe(&mut conn, "2026-12-18T10:00:00+08:00", "editor.exe", false);
        let resumed = record(
            &mut conn,
            WindowSample {
                at: DateTime::parse_from_rfc3339("2026-12-18T10:00:00+08:00").unwrap(),
                process_name: "editor.exe",
                window_title: "",
                is_afk: false,
            },
            Duration::ZERO,
        )
        .unwrap();
        assert_ne!(id, resumed);
    }

    #[test]
    fn failed_index_write_does_not_create_a_window_row() {
        let mut conn = database();
        conn.execute("DROP TABLE search_index", []).unwrap();
        let failed = record(
            &mut conn,
            WindowSample {
                at: DateTime::parse_from_rfc3339("2026-12-18T10:00:00+08:00").unwrap(),
                process_name: "editor.exe",
                window_title: "",
                is_afk: false,
            },
            Duration::from_secs(30),
        );
        assert!(failed.is_err());
        let rows = conn
            .query_row("SELECT count(*) FROM window_events", [], |row| {
                row.get::<_, i64>(0)
            })
            .unwrap();
        assert_eq!(rows, 0);
    }
}
