use chrono::NaiveDate;
use rusqlite::{Connection, Error, Result, Transaction, params};
use serde_json::json;

use crate::history::{SavedReport, saved_report};

#[derive(Clone, Copy, PartialEq, Eq)]
pub enum ReportKind {
    Daily,
    Weekly,
    Custom,
}

impl ReportKind {
    pub fn name(self) -> &'static str {
        match self {
            Self::Daily => "daily",
            Self::Weekly => "weekly",
            Self::Custom => "custom",
        }
    }

    pub fn report_date(self, first: NaiveDate, last: NaiveDate) -> NaiveDate {
        if self == Self::Weekly { last } else { first }
    }
}

pub struct ReportDraft<'a> {
    pub kind: ReportKind,
    pub start_date: NaiveDate,
    pub end_date: NaiveDate,
    pub markdown: &'a str,
    pub source: &'a str,
    pub style: &'a str,
}

pub fn create_saved_report(
    conn: &mut Connection,
    draft: ReportDraft<'_>,
    created_at: &str,
) -> Result<SavedReport> {
    create_report(conn, draft, "", "", created_at, || true)
}

pub fn create_generated_report(
    conn: &mut Connection,
    draft: ReportDraft<'_>,
    model: &str,
    prompt_used: &str,
    created_at: &str,
) -> Result<SavedReport> {
    create_report(conn, draft, model, prompt_used, created_at, || true)
}

pub fn create_streamed_report(
    conn: &mut Connection,
    draft: ReportDraft<'_>,
    model: &str,
    prompt_used: &str,
    created_at: &str,
    still_connected: impl FnOnce() -> bool,
) -> Result<SavedReport> {
    create_report(conn, draft, model, prompt_used, created_at, still_connected)
}

fn create_report(
    conn: &mut Connection,
    draft: ReportDraft<'_>,
    model: &str,
    prompt_used: &str,
    created_at: &str,
    still_connected: impl FnOnce() -> bool,
) -> Result<SavedReport> {
    let tx = conn.transaction()?;
    let report = insert_report(&tx, draft, model, prompt_used, created_at)?;
    if !still_connected() {
        return Err(Error::SqliteFailure(
            rusqlite::ffi::Error::new(rusqlite::ffi::SQLITE_INTERRUPT),
            None,
        ));
    }
    tx.commit()?;
    Ok(report)
}

pub(crate) fn insert_report(
    tx: &Transaction<'_>,
    draft: ReportDraft<'_>,
    model: &str,
    prompt_used: &str,
    created_at: &str,
) -> Result<SavedReport> {
    let date = draft.kind.report_date(draft.start_date, draft.end_date);
    tx.execute(
        "INSERT INTO saved_reports (
            report_type, report_date, start_date, end_date, source, style, markdown, created_at, updated_at, model, prompt_used
         ) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?8, ?9, ?10)",
        params![
            draft.kind.name(), date.to_string(), draft.start_date.to_string(), draft.end_date.to_string(),
            nonempty(draft.source).unwrap_or("manual"), nonempty(draft.style).unwrap_or("concise"),
            draft.markdown, created_at, model, prompt_used,
        ],
    )?;
    let report = saved_report(tx, tx.last_insert_rowid())?.ok_or(Error::QueryReturnedNoRows)?;
    index_report(tx, &report)?;
    Ok(report)
}

pub fn update_saved_report(
    conn: &mut Connection,
    id: i64,
    markdown: &str,
    source: Option<&str>,
    updated_at: &str,
) -> Result<Option<SavedReport>> {
    let tx = conn.transaction()?;
    let count = tx.execute(
        "UPDATE saved_reports SET markdown = ?1, source = COALESCE(?2, source), updated_at = ?3 WHERE id = ?4",
        params![markdown, source.and_then(nonempty), updated_at, id],
    )?;
    if count == 0 {
        return Ok(None);
    }
    let report = saved_report(&tx, id)?.ok_or(Error::QueryReturnedNoRows)?;
    index_report(&tx, &report)?;
    tx.commit()?;
    Ok(Some(report))
}

pub fn delete_saved_report(conn: &mut Connection, id: i64) -> Result<bool> {
    let tx = conn.transaction()?;
    remove_index(&tx, id)?;
    let count = tx.execute("DELETE FROM saved_reports WHERE id = ?1", [id])?;
    tx.commit()?;
    Ok(count != 0)
}

fn nonempty(value: &str) -> Option<&str> {
    let value = value.trim();
    (!value.is_empty()).then_some(value)
}

fn remove_index(conn: &Connection, id: i64) -> Result<()> {
    conn.execute(
        "DELETE FROM search_index WHERE source_type = 'saved_report' AND source_id = ?1",
        [id],
    )?;
    Ok(())
}

fn index_report(conn: &Connection, report: &SavedReport) -> Result<()> {
    let label = if report.report_type == "weekly" {
        "\u{5468}\u{62a5}"
    } else {
        "\u{65e5}\u{62a5}"
    };
    let metadata = json!({
        "report_type": report.report_type,
        "report_date": report.report_date,
        "start_date": report.start_date,
        "end_date": report.end_date,
        "source": report.source,
        "style": report.style,
        "model": report.model,
    });
    remove_index(conn, report.id)?;
    conn.execute(
        "INSERT INTO search_index (source_type, source_id, timestamp, title, body, metadata_json)
         VALUES ('saved_report', ?1, ?2, ?3, ?4, ?5)",
        params![
            report.id,
            report.report_date,
            format!("[{label}] {}", report.report_date),
            report.markdown,
            metadata.to_string(),
        ],
    )?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    const FIRST: &str = "2025-03-10T08:00:00+08:00";
    const ORIGINAL: &str = "# \u{5468}\u{62a5} reportoriginal";

    fn legacy_schema() -> Connection {
        let conn = Connection::open_in_memory().unwrap();
        conn.execute_batch(
            "CREATE TABLE saved_reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                report_type TEXT NOT NULL DEFAULT 'daily',
                report_date TEXT NOT NULL,
                start_date TEXT NOT NULL,
                end_date TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'manual',
                style TEXT NOT NULL DEFAULT 'concise',
                model TEXT NOT NULL DEFAULT '',
                prompt_used TEXT NOT NULL DEFAULT '',
                markdown TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE VIRTUAL TABLE search_index USING fts5(
                source_type, source_id UNINDEXED, timestamp UNINDEXED, title, body,
                metadata_json UNINDEXED, tokenize='unicode61'
            );",
        )
        .unwrap();
        conn
    }

    fn weekly_draft() -> ReportDraft<'static> {
        ReportDraft {
            kind: ReportKind::Weekly,
            start_date: NaiveDate::from_ymd_opt(2025, 3, 3).unwrap(),
            end_date: NaiveDate::from_ymd_opt(2025, 3, 9).unwrap(),
            markdown: ORIGINAL,
            source: "manual",
            style: "detailed",
        }
    }

    #[test]
    fn create_keeps_weekly_body_and_index_in_sync() {
        let mut conn = legacy_schema();
        let created = create_saved_report(&mut conn, weekly_draft(), FIRST).unwrap();
        let stored = crate::history::saved_report(&conn, created.id)
            .unwrap()
            .unwrap();
        assert_eq!(stored.report_type, "weekly");
        assert_eq!(stored.report_date, "2025-03-09");
        assert_eq!(stored.markdown, ORIGINAL);
        assert_eq!(stored.created_at, FIRST);
        assert_eq!(stored.updated_at, FIRST);

        let (id, title, body, metadata): (i64, String, String, String) = conn
            .query_row(
                "SELECT source_id, title, body, metadata_json FROM search_index
                 WHERE search_index MATCH 'reportoriginal' AND source_type = 'saved_report'",
                [],
                |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?)),
            )
            .unwrap();
        assert_eq!(id, created.id);
        assert_eq!(title, "[\u{5468}\u{62a5}] 2025-03-09");
        assert_eq!(body, ORIGINAL);
        assert_eq!(
            serde_json::from_str::<serde_json::Value>(&metadata).unwrap(),
            serde_json::json!({
                "report_type": "weekly", "report_date": "2025-03-09", "start_date": "2025-03-03",
                "end_date": "2025-03-09", "source": "manual", "style": "detailed", "model": "",
            })
        );
    }

    #[test]
    fn disconnected_report_stream_rolls_back_the_saved_report_and_index() {
        let mut conn = legacy_schema();
        let saved =
            create_streamed_report(&mut conn, weekly_draft(), "synthetic", "", FIRST, || false);
        assert!(saved.is_err());
        let rows: i64 = conn
            .query_row("SELECT COUNT(*) FROM saved_reports", [], |row| row.get(0))
            .unwrap();
        let indexed: i64 = conn
            .query_row("SELECT COUNT(*) FROM search_index", [], |row| row.get(0))
            .unwrap();
        assert_eq!((rows, indexed), (0, 0));
    }

    #[test]
    fn update_replaces_index_and_preserves_unchanged_fields() {
        let mut conn = legacy_schema();
        let created = create_saved_report(&mut conn, weekly_draft(), FIRST).unwrap();
        let edited_markdown = "# \u{4fee}\u{8ba2} reportedited";
        let edited_at = "2025-03-10T09:00:00+08:00";
        let edited = update_saved_report(
            &mut conn,
            created.id,
            edited_markdown,
            Some(" auto "),
            edited_at,
        )
        .unwrap()
        .unwrap();
        assert_eq!(edited.id, created.id);
        assert_eq!(edited.created_at, FIRST);
        assert_eq!(edited.updated_at, edited_at);
        assert_eq!(edited.report_date, "2025-03-09");
        assert_eq!(edited.style, "detailed");
        assert_eq!(edited.source, "auto");
        assert_eq!(edited.markdown, edited_markdown);

        let indexed: (String, String) = conn.query_row(
            "SELECT body, json_extract(metadata_json, '$.source') FROM search_index
             WHERE search_index MATCH 'reportedited' AND source_type = 'saved_report' AND source_id = ?1",
            [created.id], |row| Ok((row.get(0)?, row.get(1)?)),
        ).unwrap();
        assert_eq!(indexed, (edited_markdown.into(), "auto".into()));
        assert_eq!(search_count(&conn, "reportoriginal"), 0);

        let kept_source = update_saved_report(
            &mut conn,
            created.id,
            edited_markdown,
            Some("  "),
            edited_at,
        )
        .unwrap()
        .unwrap();
        assert_eq!(kept_source.source, "auto");
        assert!(
            update_saved_report(&mut conn, created.id + 1, edited_markdown, None, edited_at)
                .unwrap()
                .is_none()
        );
    }

    #[test]
    fn delete_removes_the_report_and_only_its_index() {
        let mut conn = legacy_schema();
        let target = create_saved_report(&mut conn, weekly_draft(), FIRST).unwrap();
        let kept = create_saved_report(&mut conn, weekly_draft(), FIRST).unwrap();
        conn.execute(
            "INSERT INTO search_index VALUES ('work_card', ?1, '2025-03-09', 'Other', 'reportoriginal', '{}')",
            [target.id],
        ).unwrap();

        assert!(delete_saved_report(&mut conn, target.id).unwrap());
        assert!(!delete_saved_report(&mut conn, target.id).unwrap());
        assert!(saved_report(&conn, target.id).unwrap().is_none());
        assert!(saved_report(&conn, kept.id).unwrap().is_some());
        assert_eq!(search_count(&conn, "reportoriginal"), 1);
        let others: i64 = conn.query_row(
            "SELECT count(*) FROM search_index WHERE source_type = 'work_card' AND source_id = ?1",
            [target.id], |row| row.get(0),
        ).unwrap();
        assert_eq!(others, 1);
    }

    #[test]
    fn index_failure_leaves_the_previous_report_unchanged() {
        let mut conn = legacy_schema();
        let report = create_saved_report(&mut conn, weekly_draft(), FIRST).unwrap();
        conn.execute("DROP TABLE search_index", []).unwrap();

        assert!(create_saved_report(&mut conn, weekly_draft(), FIRST).is_err());
        assert!(update_saved_report(&mut conn, report.id, "changed", None, "later").is_err());
        assert!(delete_saved_report(&mut conn, report.id).is_err());
        let retained = saved_report(&conn, report.id).unwrap().unwrap();
        assert_eq!(retained.markdown, ORIGINAL);
        assert_eq!(retained.updated_at, FIRST);
        assert!(saved_report(&conn, report.id + 1).unwrap().is_none());
    }

    fn search_count(conn: &Connection, query: &str) -> i64 {
        conn.query_row(
            "SELECT count(*) FROM search_index WHERE search_index MATCH ?1 AND source_type = 'saved_report'",
            [query], |row| row.get(0),
        ).unwrap()
    }
}
