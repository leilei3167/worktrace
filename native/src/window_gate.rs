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

#[cfg(test)]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) struct WindowOwner {
    pub hwnd: usize,
    pub process_identity: u64,
}

#[cfg(test)]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum PasswordState {
    VerifiedSafe,
    Password,
    Unknown,
}

#[cfg(test)]
const VT_BOOL_TAG: u16 = 11;

#[cfg(test)]
impl PasswordState {
    // The synthetic snapshot carries only scalar data from an explicitly supported property.
    const fn from_explicit_property(property: Option<(u16, i16)>) -> Self {
        match property {
            Some((VT_BOOL_TAG, -1)) => Self::Password,
            Some((VT_BOOL_TAG, 0)) => Self::VerifiedSafe,
            _ => Self::Unknown,
        }
    }
}

#[cfg(test)]
#[derive(Clone, Copy)]
pub(crate) struct FocusState {
    pub owner: WindowOwner,
    pub focus: Option<u64>,
    pub password: PasswordState,
    pub unlocked: bool,
    pub paused: bool,
    pub pause_epoch: u64,
}

#[cfg(test)]
impl FocusState {
    fn approval(self, owner: WindowOwner) -> Option<(u64, u64)> {
        if self.owner != owner
            || self.paused
            || !self.unlocked
            || self.password != PasswordState::VerifiedSafe
        {
            return None;
        }
        Some((self.focus?, self.pause_epoch))
    }
}

#[cfg(test)]
pub(crate) trait TitleSource {
    fn state(&mut self) -> Option<FocusState>;
    fn read_title(&mut self, owner: WindowOwner) -> Option<String>;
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
        self.tick_checked(
            db,
            at,
            paused,
            || read().map(|sample| (sample, ())),
            |_, _, ()| Some(String::new()),
        )
    }

    #[cfg(test)]
    /// Only injected observations can opt in; the production adapter never supplies a probe.
    pub(crate) fn tick_with_title_probe(
        &mut self,
        db: &mut Connection,
        at: DateTime<FixedOffset>,
        paused: bool,
        read: impl FnOnce() -> Option<(ForegroundProcess, Option<WindowOwner>)>,
        probe: &mut impl TitleSource,
    ) -> rusqlite::Result<Option<i64>> {
        self.tick_checked(db, at, paused, read, |privacy, sample, owner| {
            let Some(owner) = owner else {
                return Some(String::new());
            };
            let before = probe.state()?.approval(owner)?;
            let title = probe.read_title(owner)?;
            if probe.state()?.approval(owner)? != before {
                return None;
            }
            if privacy
                .blocked_reason(CaptureContext {
                    process_name: &sample.process_name,
                    window_title: &title,
                    ..CaptureContext::default()
                })
                .is_some()
            {
                return None;
            }
            Some(privacy.redact(&title).into_owned())
        })
    }

    fn tick_checked<C>(
        &mut self,
        db: &mut Connection,
        at: DateTime<FixedOffset>,
        paused: bool,
        read: impl FnOnce() -> Option<(ForegroundProcess, C)>,
        select_title: impl FnOnce(&PrivacyGuard, &ForegroundProcess, C) -> Option<String>,
    ) -> rusqlite::Result<Option<i64>> {
        let previous_was_recorded = std::mem::take(&mut self.contiguous);
        if paused || self.allowed.is_empty() {
            return Ok(None);
        }
        let Some((sample, context)) = read() else {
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
        let Some(title) = select_title(&self.privacy, &sample, context) else {
            return Ok(None);
        };
        let id = record(
            db,
            WindowSample {
                at,
                process_name: &sample.process_name,
                window_title: &title,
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
    use std::collections::VecDeque;
    use std::time::Duration;

    use chrono::{DateTime, FixedOffset};
    use rusqlite::Connection;

    use super::{FocusState, PasswordState, TitleSource, VT_BOOL_TAG, WindowGate, WindowOwner};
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
    fn without_title_opt_in_the_probe_is_never_called() {
        struct UnavailableProbe;
        impl TitleSource for UnavailableProbe {
            fn state(&mut self) -> Option<FocusState> {
                panic!("focus requested without title opt-in")
            }
            fn read_title(&mut self, _owner: WindowOwner) -> Option<String> {
                panic!("title requested without opt-in")
            }
        }
        let mut db = database();
        let mut gate = WindowGate::new(
            vec!["editor.exe".into()],
            PrivacyGuard::default(),
            Duration::from_secs(60),
            Duration::from_secs(30),
        );
        let id = gate
            .tick_with_title_probe(
                &mut db,
                at(0),
                false,
                || process("editor.exe", 0).map(|sample| (sample, None)),
                &mut UnavailableProbe,
            )
            .unwrap()
            .unwrap();
        let stored: (String, String) = db.query_row(
            "SELECT w.window_title, s.title FROM window_events w JOIN search_index s ON s.source_id = w.id WHERE w.id = ?1", [id],
            |row| Ok((row.get(0)?, row.get(1)?)),
        ).unwrap();
        assert_eq!(stored, (String::new(), "editor.exe".into()));
    }

    const OWNER: WindowOwner = WindowOwner {
        hwnd: 1,
        process_identity: 11,
    };
    const VERIFIED: FocusState = FocusState {
        owner: OWNER,
        focus: Some(22),
        password: PasswordState::from_explicit_property(Some((VT_BOOL_TAG, 0))),
        unlocked: true,
        paused: false,
        pause_epoch: 0,
    };

    struct SyntheticTitle<'a> {
        states: VecDeque<FocusState>,
        text: &'a str,
        reads: usize,
    }

    impl TitleSource for SyntheticTitle<'_> {
        fn state(&mut self) -> Option<FocusState> {
            self.states.pop_front()
        }
        fn read_title(&mut self, owner: WindowOwner) -> Option<String> {
            assert_eq!(owner, OWNER);
            self.reads += 1;
            Some(self.text.into())
        }
    }

    fn probe(states: impl IntoIterator<Item = FocusState>, text: &str) -> SyntheticTitle<'_> {
        SyntheticTitle {
            states: states.into_iter().collect(),
            text,
            reads: 0,
        }
    }

    fn title_gate(privacy: PrivacyGuard) -> WindowGate {
        WindowGate::new(
            vec!["editor.exe".into()],
            privacy,
            Duration::from_secs(60),
            Duration::from_secs(30),
        )
    }

    fn inject_title(
        gate: &mut WindowGate,
        db: &mut Connection,
        at_sec: u32,
        probe: &mut SyntheticTitle<'_>,
    ) -> rusqlite::Result<Option<i64>> {
        gate.tick_with_title_probe(
            db,
            at(at_sec),
            false,
            || process("editor.exe", 0).map(|sample| (sample, Some(OWNER))),
            probe,
        )
    }

    fn stored_counts(db: &Connection) -> (i64, i64) {
        db.query_row(
            "SELECT (SELECT count(*) FROM window_events), (SELECT count(*) FROM search_index)",
            [],
            |row| Ok((row.get(0)?, row.get(1)?)),
        )
        .unwrap()
    }

    #[test]
    fn approved_title_is_redacted_in_the_row_and_the_search_index() {
        let mut db = database();
        let mut gate = title_gate(PrivacyGuard::default());
        let mut probe = probe(
            [VERIFIED, VERIFIED],
            "Synthetic document secret=fixturevalue",
        );
        let id = inject_title(&mut gate, &mut db, 0, &mut probe)
            .unwrap()
            .unwrap();
        let stored: (String, String, String, String) = db.query_row(
            "SELECT w.window_title, w.url, s.title, s.body FROM window_events w JOIN search_index s ON s.source_id = w.id WHERE w.id = ?1", [id],
            |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?)),
        ).unwrap();
        assert_eq!(
            stored,
            (
                "Synthetic document secret=[REDACTED]".into(),
                String::new(),
                "Synthetic document secret=[REDACTED]".into(),
                "editor.exe Synthetic document secret=[REDACTED]".into(),
            )
        );
    }

    #[test]
    fn unknown_or_password_focus_is_rejected_before_reading_title() {
        let privacy = PrivacyConfig {
            enable_password_guard: false,
            ..PrivacyConfig::default()
        }
        .compile()
        .unwrap();
        let mut gate = title_gate(privacy);
        let mut db = database();
        for (property, expected) in [
            (None, PasswordState::Unknown),
            (Some((13, 0)), PasswordState::Unknown), // Reserved unsupported value is not a BOOL.
            (Some((3, 0)), PasswordState::Unknown),
            (Some((VT_BOOL_TAG, 1)), PasswordState::Unknown),
            (Some((VT_BOOL_TAG, -1)), PasswordState::Password),
        ] {
            let password = PasswordState::from_explicit_property(property);
            assert_eq!(password, expected);
            let mut source = probe(
                [FocusState {
                    password,
                    ..VERIFIED
                }],
                "Must not be requested",
            );
            assert_eq!(
                inject_title(&mut gate, &mut db, 0, &mut source).unwrap(),
                None
            );
            assert_eq!(source.reads, 0);
        }
        assert_eq!(stored_counts(&db), (0, 0));
    }

    #[test]
    fn a_changed_focus_or_window_owner_cannot_persist_the_title() {
        let mut gate = title_gate(PrivacyGuard::default());
        let mut db = database();
        let new_focus = FocusState {
            focus: Some(77),
            ..VERIFIED
        };
        let new_owner = FocusState {
            owner: WindowOwner {
                process_identity: 44,
                ..OWNER
            },
            ..VERIFIED
        };
        for after in [new_focus, new_owner] {
            let mut source = probe([VERIFIED, after], "Synthetic title during a switch");
            assert_eq!(
                inject_title(&mut gate, &mut db, 0, &mut source).unwrap(),
                None
            );
            assert_eq!(source.reads, 1);
        }
        let mut different_first_owner = probe([new_owner, new_owner], "Wrong foreground owner");
        assert_eq!(
            inject_title(&mut gate, &mut db, 0, &mut different_first_owner).unwrap(),
            None
        );
        assert_eq!(different_first_owner.reads, 0);
        assert_eq!(stored_counts(&db), (0, 0));
    }

    #[test]
    fn a_locked_desktop_cannot_request_or_keep_a_title() {
        let mut gate = title_gate(PrivacyGuard::default());
        let mut db = database();
        let locked = FocusState {
            unlocked: false,
            ..VERIFIED
        };
        let mut before = probe(
            [locked, locked],
            "Must not be requested on a locked desktop",
        );
        assert_eq!(
            inject_title(&mut gate, &mut db, 0, &mut before).unwrap(),
            None
        );
        assert_eq!(before.reads, 0);
        let mut during = probe([VERIFIED, locked], "Must not survive a lock transition");
        assert_eq!(
            inject_title(&mut gate, &mut db, 0, &mut during).unwrap(),
            None
        );
        assert_eq!(during.reads, 1);
        assert_eq!(stored_counts(&db), (0, 0));
    }

    #[test]
    fn pause_or_resume_during_capture_invalidates_the_title() {
        let mut gate = title_gate(PrivacyGuard::default());
        let mut db = database();
        let paused = FocusState {
            paused: true,
            ..VERIFIED
        };
        let resumed = FocusState {
            pause_epoch: 2,
            ..VERIFIED
        };
        let mut before = probe([paused, paused], "Must not be requested while paused");
        assert_eq!(
            inject_title(&mut gate, &mut db, 0, &mut before).unwrap(),
            None
        );
        assert_eq!(before.reads, 0);
        for after in [paused, resumed] {
            let mut during = probe([VERIFIED, after], "Title from an interrupted observation");
            assert_eq!(
                inject_title(&mut gate, &mut db, 0, &mut during).unwrap(),
                None
            );
            assert_eq!(during.reads, 1);
        }
        assert_eq!(stored_counts(&db), (0, 0));
    }

    #[test]
    fn a_denylisted_title_is_rejected_even_if_redaction_would_hide_the_match() {
        use crate::privacy::RedactionRule;

        let privacy = PrivacyConfig {
            blacklisted_title_keywords: vec!["internal demo".into()],
            redaction_rules: vec![RedactionRule {
                pattern: "(?i)internal demo".into(),
                replacement: "masked".into(),
                enabled: true,
            }],
            ..PrivacyConfig::default()
        }
        .compile()
        .unwrap();
        let mut gate = title_gate(privacy);
        let mut db = database();
        let mut denied = probe([VERIFIED, VERIFIED], "Internal Demo title marker");
        assert_eq!(
            inject_title(&mut gate, &mut db, 0, &mut denied).unwrap(),
            None
        );
        assert_eq!(denied.reads, 1);
        assert_eq!(stored_counts(&db), (0, 0));
    }

    #[test]
    fn a_failed_title_index_write_rolls_back_the_row_and_duration() {
        for next in ["Synthetic first title", "Another synthetic title"] {
            let mut gate = title_gate(PrivacyGuard::default());
            let mut db = database();
            let mut initial = probe([VERIFIED, VERIFIED], "Synthetic first title");
            let first = inject_title(&mut gate, &mut db, 0, &mut initial)
                .unwrap()
                .unwrap();
            db.execute_batch("ALTER TABLE search_index RENAME TO hidden_search_index")
                .unwrap();
            let mut failed = probe([VERIFIED, VERIFIED], next);
            assert!(inject_title(&mut gate, &mut db, 1, &mut failed).is_err());
            db.execute_batch("ALTER TABLE hidden_search_index RENAME TO search_index")
                .unwrap();
            assert_eq!(stored_counts(&db), (1, 1));
            let duration: f64 = db
                .query_row(
                    "SELECT duration_sec FROM window_events WHERE id = ?1",
                    [first],
                    |row| row.get(0),
                )
                .unwrap();
            assert_eq!(duration, 0.0);
            let mut resumed = probe([VERIFIED, VERIFIED], "Synthetic first title");
            assert_ne!(
                inject_title(&mut gate, &mut db, 2, &mut resumed).unwrap(),
                Some(first)
            );
        }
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
