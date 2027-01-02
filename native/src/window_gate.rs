use std::collections::HashSet;
use std::time::Duration;

use chrono::{DateTime, FixedOffset};
use rusqlite::Connection;

use crate::heartbeat::{WindowSample, record};
use crate::platform::ForegroundProcess;
use crate::privacy::{CaptureContext, PrivacyGuard};

pub struct WindowGate {
    allowed: HashSet<String>,
    privacy: PrivacyGuard,
    afk_after: Duration,
    max_gap: Duration,
    contiguous: bool,
}

impl WindowGate {
    pub fn new(
        allowed: Vec<String>,
        privacy: PrivacyGuard,
        afk_after: Duration,
        max_gap: Duration,
    ) -> Self {
        Self {
            allowed: allowed
                .iter()
                .filter_map(|name| process_key(name.trim()))
                .collect(),
            privacy,
            afk_after,
            max_gap,
            contiguous: false,
        }
    }

    pub fn interrupt(&mut self) {
        self.contiguous = false;
    }

    pub fn tick(
        &mut self,
        db: &mut Connection,
        at: DateTime<FixedOffset>,
        paused: bool,
        read: impl FnOnce() -> Option<ForegroundProcess>,
    ) -> rusqlite::Result<Option<i64>> {
        let previous_was_recorded = std::mem::take(&mut self.contiguous);
        if paused || self.allowed.is_empty() {
            return Ok(None);
        }
        let Some(sample) = read() else {
            return Ok(None);
        };
        let Some(key) = process_key(&sample.process_name) else {
            return Ok(None);
        };
        if !self.allowed.contains(&key)
            || self
                .privacy
                .blocked_reason(CaptureContext {
                    process_name: &sample.process_name,
                    ..CaptureContext::default()
                })
                .is_some()
            || self.privacy.redact(&sample.process_name) != sample.process_name
        {
            return Ok(None);
        }
        let id = record(
            db,
            WindowSample {
                at,
                process_name: &sample.process_name,
                is_afk: sample.idle_for >= self.afk_after,
            },
            if previous_was_recorded {
                self.max_gap
            } else {
                Duration::ZERO
            },
        )?;
        self.contiguous = true;
        Ok(Some(id))
    }
}

pub fn parse_allowed_process(name: &str) -> Result<String, String> {
    process_key(name)
        .filter(|key| key.ends_with(".exe"))
        .ok_or_else(|| "Specify a Windows executable name without a path".to_owned())
}

fn process_key(name: &str) -> Option<String> {
    (!name.is_empty()
        && name == name.trim()
        && !name.ends_with('.')
        && !name
            .chars()
            .any(|c| c.is_control() || r#"<>:"/\|?*"#.contains(c)))
    .then(|| name.to_lowercase())
}

#[cfg(test)]
mod tests {
    use std::time::Duration;

    use chrono::{DateTime, FixedOffset};
    use rusqlite::Connection;

    use super::WindowGate;
    use crate::platform::ForegroundProcess;
    use crate::privacy::{PrivacyConfig, PrivacyGuard};

    fn at(seconds: u32) -> DateTime<FixedOffset> {
        DateTime::parse_from_rfc3339(&format!("2025-03-05T08:00:{seconds:02}+08:00")).unwrap()
    }

    fn process(name: &str, idle_seconds: u64) -> Option<ForegroundProcess> {
        Some(ForegroundProcess {
            process_name: name.to_owned(),
            idle_for: Duration::from_secs(idle_seconds),
        })
    }

    fn database() -> Connection {
        let db = Connection::open_in_memory().unwrap();
        db.execute_batch(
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
        db
    }

    #[test]
    fn does_not_read_the_desktop_when_paused_or_no_processes_are_allowed() {
        let mut db = Connection::open_in_memory().unwrap();
        for (allowed, paused) in [(vec!["editor.exe".into()], true), (vec![], false)] {
            let mut gate = WindowGate::new(
                allowed,
                PrivacyGuard::default(),
                Duration::from_secs(60),
                Duration::from_secs(30),
            );
            assert_eq!(
                gate.tick(&mut db, at(0), paused, || panic!(
                    "desktop read while disabled"
                ))
                .unwrap(),
                None
            );
        }
    }

    #[test]
    fn only_plain_allowed_names_outside_the_denylist_reach_sqlite_and_the_index() {
        let mut db = database();
        let mut gate = WindowGate::new(
            vec![
                "Editor.EXE".into(),
                "denied-demo.exe".into(),
                r"C:\Demo\private.exe".into(),
            ],
            PrivacyConfig {
                blacklisted_processes: vec![r"C:\Demo\DENIED-DEMO.exe".into()],
                ..PrivacyConfig::default()
            }
            .compile()
            .unwrap(),
            Duration::from_secs(60),
            Duration::from_secs(30),
        );
        for name in [
            "denied-demo.exe",
            "unlisted.exe",
            r"C:\Demo\private.exe",
            r"C:\Demo\editor.exe",
        ] {
            assert_eq!(
                gate.tick(&mut db, at(0), false, || process(name, 0))
                    .unwrap(),
                None
            );
        }
        let id = gate
            .tick(&mut db, at(1), false, || process("editor.exe", 60))
            .unwrap()
            .unwrap();
        let rows = db
            .prepare("SELECT id, process_name, is_afk FROM window_events ORDER BY id")
            .unwrap()
            .query_map([], |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)))
            .unwrap()
            .collect::<rusqlite::Result<Vec<_>>>()
            .unwrap();
        let indexed = db
            .prepare("SELECT source_id, title FROM search_index")
            .unwrap()
            .query_map([], |row| Ok((row.get(0)?, row.get(1)?)))
            .unwrap()
            .collect::<rusqlite::Result<Vec<_>>>()
            .unwrap();
        assert_eq!(rows, [(id, String::from("editor.exe"), true)]);
        assert_eq!(indexed, [(id, String::from("editor.exe"))]);
    }

    #[test]
    fn an_allowed_process_name_that_requires_redaction_is_not_persisted() {
        let mut db = database();
        let mut gate = WindowGate::new(
            vec!["password=synthetic.exe".into()],
            PrivacyGuard::default(),
            Duration::from_secs(60),
            Duration::from_secs(30),
        );
        assert_eq!(
            gate.tick(&mut db, at(0), false, || process(
                "password=synthetic.exe",
                0
            ))
            .unwrap(),
            None
        );
        for table in ["window_events", "search_index"] {
            let count: u32 = db
                .query_row(&format!("SELECT count(*) FROM {table}"), [], |row| {
                    row.get(0)
                })
                .unwrap();
            assert_eq!(count, 0);
        }
    }

    #[test]
    fn pause_missing_session_and_rejection_do_not_extend_the_previous_interval() {
        let mut db = database();
        let mut gate = WindowGate::new(
            vec!["editor.exe".into()],
            PrivacyGuard::default(),
            Duration::from_secs(60),
            Duration::from_secs(30),
        );
        let editor = || process("editor.exe", 0);
        let first = gate.tick(&mut db, at(0), false, editor).unwrap().unwrap();
        assert_eq!(
            gate.tick(&mut db, at(1), false, editor).unwrap(),
            Some(first)
        );
        assert_eq!(gate.tick(&mut db, at(2), true, editor).unwrap(), None);
        let resumed = gate.tick(&mut db, at(3), false, editor).unwrap().unwrap();
        assert_ne!(resumed, first);
        assert_eq!(gate.tick(&mut db, at(4), false, || None).unwrap(), None);
        let available = gate.tick(&mut db, at(5), false, editor).unwrap().unwrap();
        assert_ne!(available, resumed);
        assert_eq!(
            gate.tick(&mut db, at(6), false, || process("unlisted.exe", 0))
                .unwrap(),
            None
        );
        let allowed = gate.tick(&mut db, at(7), false, editor).unwrap().unwrap();
        assert_ne!(allowed, available);
        let elapsed = db
            .prepare("SELECT id, duration_sec FROM window_events ORDER BY id")
            .unwrap()
            .query_map([], |row| Ok((row.get(0)?, row.get(1)?)))
            .unwrap()
            .collect::<rusqlite::Result<Vec<_>>>()
            .unwrap();
        assert_eq!(
            elapsed,
            [
                (first, 1.0),
                (resumed, 0.0),
                (available, 0.0),
                (allowed, 0.0)
            ]
        );
    }

    #[test]
    fn a_pause_between_polls_and_a_new_gate_both_start_new_intervals() {
        let mut db = database();
        let new_gate = || {
            WindowGate::new(
                vec!["editor.exe".into()],
                PrivacyGuard::default(),
                Duration::from_secs(60),
                Duration::from_secs(30),
            )
        };
        let mut gate = new_gate();
        let editor = || process("editor.exe", 0);
        let first = gate.tick(&mut db, at(0), false, editor).unwrap().unwrap();
        gate.interrupt();
        let resumed = gate.tick(&mut db, at(1), false, editor).unwrap().unwrap();
        let restarted = new_gate()
            .tick(&mut db, at(2), false, editor)
            .unwrap()
            .unwrap();
        assert_ne!(first, resumed);
        assert_ne!(resumed, restarted);
    }

    #[test]
    fn a_failed_write_does_not_bridge_to_the_next_successful_sample() {
        let mut db = database();
        let mut gate = WindowGate::new(
            vec!["editor.exe".into()],
            PrivacyGuard::default(),
            Duration::from_secs(60),
            Duration::from_secs(30),
        );
        let editor = || process("editor.exe", 0);
        let first = gate.tick(&mut db, at(0), false, editor).unwrap().unwrap();
        db.execute_batch(
            "CREATE TRIGGER reject_test_update BEFORE UPDATE ON window_events
             BEGIN SELECT RAISE(ABORT, 'test write failure'); END;",
        )
        .unwrap();
        assert!(gate.tick(&mut db, at(1), false, editor).is_err());
        db.execute_batch("DROP TRIGGER reject_test_update;")
            .unwrap();
        let recovered = gate.tick(&mut db, at(2), false, editor).unwrap().unwrap();
        assert_ne!(first, recovered);
        let seconds: f64 = db
            .query_row(
                "SELECT duration_sec FROM window_events WHERE id = ?",
                [first],
                |row| row.get(0),
            )
            .unwrap();
        assert_eq!(seconds, 0.0);
    }
}
