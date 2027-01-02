use std::sync::Arc;
use std::time::Duration;

use chrono::{DateTime, FixedOffset, Local, NaiveDate, NaiveTime};
use rusqlite::{Connection, Result, TransactionBehavior, params};
use tokio::sync::watch;
use tokio::task::JoinHandle;
use tokio::time::{MissedTickBehavior, interval};

use crate::config::AutoDailyReportConfig;
use crate::report_writes::insert_report;

use super::{
    Generation, LegacyConfig, ModelPolicy, Prepared, ReadDb, RemoteModelAccess, ReportDraft,
    ReportKind, WriteLease, redact,
};

mod signal;

const LAST_DATE: &str = "auto_daily_report_last_date";
const LAST_AT: &str = "auto_daily_report_last_at";
const LAST_ID: &str = "auto_daily_report_last_id";

type Clock = Arc<dyn Fn() -> DateTime<FixedOffset> + Send + Sync>;

pub(crate) struct Scheduler {
    stop: watch::Sender<bool>,
    task: JoinHandle<()>,
}

impl Scheduler {
    pub fn start(db: ReadDb, lease: Arc<WriteLease>, remote: RemoteModelAccess) -> Self {
        let (stop, listener) = watch::channel(false);
        let clock = Arc::new(|| Local::now().fixed_offset());
        let task = tokio::spawn(run(
            db,
            lease,
            listener,
            clock,
            Duration::from_secs(30),
            remote,
        ));
        Self { stop, task }
    }

    pub fn stop_signal(&self) -> watch::Sender<bool> {
        self.stop.clone()
    }

    pub async fn shutdown(self) {
        self.stop.send_replace(true);
        let _ = self.task.await;
    }
}

async fn run(
    db: ReadDb,
    lease: Arc<WriteLease>,
    mut stop: watch::Receiver<bool>,
    clock: Clock,
    every: Duration,
    remote: RemoteModelAccess,
) {
    let mut ticks = interval(every);
    ticks.set_missed_tick_behavior(MissedTickBehavior::Delay);
    loop {
        tokio::select! {
            biased;
            _ = stop.changed() => break,
            _ = ticks.tick() => {},
        }
        let attempt = run_once(
            db.clone(),
            lease.clone(),
            stop.clone(),
            clock.clone(),
            remote,
        );
        tokio::select! {
            biased;
            _ = stop.changed() => break,
            _ = attempt => {},
        }
    }
}

fn schedule_time(raw: &str) -> NaiveTime {
    let parsed = raw.split_once(':').and_then(|(hour, minute)| {
        NaiveTime::from_hms_opt(hour.trim().parse().ok()?, minute.trim().parse().ok()?, 0)
    });
    parsed.unwrap_or_else(|| NaiveTime::from_hms_opt(20, 0, 0).expect("valid default time"))
}

fn due(settings: &AutoDailyReportConfig, now: DateTime<FixedOffset>) -> bool {
    settings.enabled && now.time() >= schedule_time(&settings.time)
}

fn cancelled(stop: &watch::Receiver<bool>) -> bool {
    *stop.borrow() || stop.has_changed().is_err()
}

fn completed_today(conn: &Connection, day: NaiveDate) -> Result<bool> {
    conn.query_row(
        "SELECT EXISTS(SELECT 1 FROM app_state WHERE key = ?1 AND trim(value) = ?2)
             OR EXISTS(SELECT 1 FROM saved_reports WHERE report_type = 'daily' AND report_date = ?2)",
        params![LAST_DATE, day.to_string()],
        |row| row.get(0),
    )
}

async fn run_once(
    db: ReadDb,
    lease: Arc<WriteLease>,
    stop: watch::Receiver<bool>,
    clock: Clock,
    remote: RemoteModelAccess,
) {
    let now = clock();
    let day = now.date_naive();
    let context = tokio::task::spawn_blocking(move || prepare(&db, now, remote)).await;
    let Ok(Some(Prepared {
        endpoint,
        privacy,
        payload,
        ..
    })) = context
    else {
        return;
    };
    if cancelled(&stop) || clock().date_naive() != day {
        return;
    }
    let Ok(markdown) = endpoint.complete(&payload).await else {
        return;
    };
    let markdown = redact(&privacy, &endpoint.key, &markdown);
    if markdown.trim().is_empty() || markdown.len() > super::MAX_RESPONSE {
        return;
    }
    let _ = tokio::task::spawn_blocking(move || {
        let config = LegacyConfig::from_directory(lease.data_directory()).ok()?;
        let settings = config.auto_daily_report().ok()?;
        if cancelled(&stop) || !config.report_model().ok()?.enabled {
            return None;
        }
        let mut conn = lease.connect().ok()?;
        let draft = ReportDraft {
            kind: ReportKind::Daily,
            start_date: day,
            end_date: day,
            markdown: markdown.trim(),
            source: "auto_scheduled",
            style: "concise",
        };
        save_daily(
            &mut conn,
            draft,
            &endpoint.model,
            &payload.prompt_used,
            || {
                let now = clock();
                (!cancelled(&stop) && now.date_naive() == day && due(&settings, now)).then_some(now)
            },
        )
        .ok()
    })
    .await;
}

fn prepare(db: &ReadDb, now: DateTime<FixedOffset>, remote: RemoteModelAccess) -> Option<Prepared> {
    let config = LegacyConfig::from_directory(db.data_directory()).ok()?;
    if !due(&config.auto_daily_report().ok()?, now) {
        return None;
    }
    let policy = ModelPolicy::from_config(&config, remote).ok()?;
    let day = now.date_naive();
    let conn = db.connect().ok()?;
    if completed_today(&conn, day).ok()? || !signal::has_effective_work(&conn, now).ok()? {
        return None;
    }
    drop(conn);
    Generation {
        kind: ReportKind::Daily,
        first: day,
        last: day,
        style: "concise",
        prompt: String::new(),
        now,
    }
    .prepare(db, policy)
    .ok()
}

fn save_daily(
    conn: &mut Connection,
    draft: ReportDraft<'_>,
    model: &str,
    prompt: &str,
    eligible: impl Fn() -> Option<DateTime<FixedOffset>>,
) -> Result<()> {
    let tx = conn.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let day = draft.start_date;
    let Some(now) = eligible().filter(|time| time.date_naive() == day) else {
        return Ok(());
    };
    if completed_today(&tx, draft.start_date)? {
        return Ok(());
    }
    let timestamp = now.to_rfc3339();
    let date = draft.start_date.to_string();
    let report = insert_report(&tx, draft, model, prompt, &timestamp)?;
    for (key, value) in [
        (LAST_DATE, date),
        (LAST_AT, timestamp.clone()),
        (LAST_ID, report.id.to_string()),
    ] {
        tx.execute(
            "INSERT INTO app_state (key, value, updated_at) VALUES (?1, ?2, ?3)
             ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            params![key, value, timestamp],
        )?;
    }
    if eligible().is_none_or(|time| time.date_naive() != day) {
        return Ok(());
    }
    tx.commit()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::Cell;

    fn at(value: &str) -> DateTime<FixedOffset> {
        DateTime::parse_from_rfc3339(value).unwrap()
    }

    fn fixture() -> Connection {
        let conn = Connection::open_in_memory().unwrap();
        conn.execute_batch(include_str!("../schema.sql")).unwrap();
        conn
    }

    #[test]
    fn local_schedule_includes_exact_minute_and_uses_legacy_invalid_time_fallback() {
        let cfg = AutoDailyReportConfig {
            enabled: true,
            time: "25:99".to_owned(),
        };
        assert!(!due(&cfg, at("2026-12-18T19:59:59+08:00")));
        assert!(due(&cfg, at("2026-12-18T20:00:00+08:00")));
        assert!(!due(&cfg, at("2026-12-19T00:00:00+08:00")));
        assert_eq!(
            schedule_time(" 9 : 5 "),
            NaiveTime::from_hms_opt(9, 5, 0).unwrap()
        );
        let disabled = AutoDailyReportConfig {
            enabled: false,
            ..cfg
        };
        assert!(!due(&disabled, at("2026-12-18T20:01:00+08:00")));
    }

    #[test]
    fn recent_work_gate_does_not_count_other_days_or_a_crossing_window_twice() {
        let now = at("2026-12-18T20:01:00+08:00");
        let conn = fixture();
        conn.execute_batch(
            "INSERT INTO git_and_file_events (timestamp, event_type) VALUES ('2026-12-19T02:00:00', 'git_commit');
             INSERT INTO window_events (started_at, ended_at, duration_sec, process_name)
                VALUES ('2026-12-17T21:00:00', '2026-12-18T00:00:10', 10810, 'synthetic.exe'),
                       ('2026-12-18T19:00:00', '2026-12-18T19:10:00', 600, 'explorer.exe');",
        ).unwrap();
        assert!(!signal::has_effective_work(&conn, now).unwrap());
        conn.execute("INSERT INTO git_and_file_events (timestamp, event_type) VALUES ('2026-12-18T19:30:00', 'git_commit')", []).unwrap();
        assert!(signal::has_effective_work(&conn, now).unwrap());
    }

    fn count(conn: &Connection, sql: &str) -> i64 {
        conn.query_row(sql, [], |row| row.get(0)).unwrap()
    }

    #[test]
    fn late_cancellation_and_failed_state_write_roll_back_report_and_index() {
        let now = at("2026-12-18T20:01:00+08:00");
        let date = now.date_naive();
        let draft = || ReportDraft {
            kind: ReportKind::Daily,
            start_date: date,
            end_date: date,
            markdown: "synthetic work",
            source: "auto_scheduled",
            style: "concise",
        };
        let mut db = fixture();
        let checked = Cell::new(false);
        save_daily(&mut db, draft(), "test-model", "", || {
            (!checked.replace(true)).then_some(now)
        })
        .unwrap();
        assert_eq!(count(&db, "SELECT count(*) FROM saved_reports"), 0);
        assert_eq!(count(&db, "SELECT count(*) FROM search_index"), 0);
        assert_eq!(count(&db, "SELECT count(*) FROM app_state"), 0);
        let checked = Cell::new(false);
        save_daily(&mut db, draft(), "test-model", "", || {
            Some(if checked.replace(true) {
                at("2026-12-19T00:00:00+08:00")
            } else {
                now
            })
        })
        .unwrap();
        assert_eq!(count(&db, "SELECT count(*) FROM saved_reports"), 0);
        assert_eq!(count(&db, "SELECT count(*) FROM app_state"), 0);
        db.execute_batch("CREATE TRIGGER reject_state BEFORE INSERT ON app_state BEGIN SELECT RAISE(ABORT, 'fixture failure'); END;").unwrap();
        assert!(save_daily(&mut db, draft(), "test-model", "", || Some(now)).is_err());
        assert_eq!(count(&db, "SELECT count(*) FROM saved_reports"), 0);
        assert_eq!(count(&db, "SELECT count(*) FROM search_index"), 0);
        assert_eq!(count(&db, "SELECT count(*) FROM app_state"), 0);
        db.execute_batch("DROP TRIGGER reject_state;").unwrap();
        save_daily(&mut db, draft(), "test-model", "", || Some(now)).unwrap();
        save_daily(&mut db, draft(), "test-model", "", || Some(now)).unwrap();
        assert_eq!(count(&db, "SELECT count(*) FROM saved_reports"), 1);
        assert_eq!(count(&db, "SELECT count(*) FROM search_index"), 1);
        assert_eq!(count(&db, "SELECT count(*) FROM app_state"), 3);
    }
}

#[cfg(test)]
mod retry_test;
