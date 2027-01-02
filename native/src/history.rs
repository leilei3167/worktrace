use rusqlite::{Connection, OptionalExtension, Row, params_from_iter, types::Value};
use serde::{Deserialize, Serialize};

const SELECT_REPORT: &str = "SELECT id, report_type, report_date, start_date, end_date, source,
    style, model, prompt_used, markdown, created_at, updated_at FROM saved_reports";

#[derive(Default, Deserialize)]
pub struct ReportFilter {
    pub report_type: Option<String>,
    pub start_date: Option<String>,
    pub end_date: Option<String>,
    pub source: Option<String>,
    pub limit: Option<u32>,
}

#[derive(Serialize)]
pub struct SavedReport {
    pub id: i64,
    pub report_type: String,
    pub report_date: String,
    pub start_date: String,
    pub end_date: String,
    pub source: String,
    pub style: String,
    pub model: String,
    pub prompt_used: String,
    pub markdown: String,
    pub created_at: String,
    pub updated_at: String,
}

pub fn saved_reports(
    conn: &Connection,
    filter: &ReportFilter,
    default_limit: u32,
) -> rusqlite::Result<Vec<SavedReport>> {
    let mut clauses = Vec::new();
    let mut parameters = Vec::new();
    let mut add_filter = |clause, value: Option<String>| {
        if let Some(value) = value {
            clauses.push(clause);
            parameters.push(Value::Text(value));
        }
    };
    add_filter(
        "report_type = ?",
        nonempty(filter.report_type.as_deref()).map(str::to_lowercase),
    );
    add_filter(
        "source = ?",
        nonempty(filter.source.as_deref()).map(str::to_owned),
    );
    add_filter("end_date >= ?", date_prefix(filter.start_date.as_deref()));
    add_filter("start_date <= ?", date_prefix(filter.end_date.as_deref()));

    let mut sql = SELECT_REPORT.to_owned();
    if !clauses.is_empty() {
        sql.push_str(" WHERE ");
        sql.push_str(&clauses.join(" AND "));
    }
    sql.push_str(" ORDER BY report_date DESC, updated_at DESC, id DESC LIMIT ?");
    let limit = match filter.limit {
        None => default_limit.max(1),
        Some(0) => 100,
        Some(limit) => limit,
    };
    parameters.push(Value::Integer(i64::from(limit)));
    conn.prepare(&sql)?
        .query_map(params_from_iter(parameters), report_from_row)?
        .collect()
}

fn nonempty(value: Option<&str>) -> Option<&str> {
    value.map(str::trim).filter(|value| !value.is_empty())
}

fn date_prefix(value: Option<&str>) -> Option<String> {
    nonempty(value).map(|date| date.chars().take(10).collect())
}

pub fn saved_report(conn: &Connection, id: i64) -> rusqlite::Result<Option<SavedReport>> {
    let sql = format!("{SELECT_REPORT} WHERE id = ?");
    conn.query_row(&sql, [id], report_from_row).optional()
}

fn report_from_row(row: &Row<'_>) -> rusqlite::Result<SavedReport> {
    Ok(SavedReport {
        id: row.get(0)?,
        report_type: row.get(1)?,
        report_date: row.get(2)?,
        start_date: row.get(3)?,
        end_date: row.get(4)?,
        source: row.get(5)?,
        style: row.get(6)?,
        model: row.get(7)?,
        prompt_used: row.get(8)?,
        markdown: row.get(9)?,
        created_at: row.get(10)?,
        updated_at: row.get(11)?,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn legacy_reports() -> Connection {
        let conn = Connection::open_in_memory().unwrap();
        conn.execute_batch(
            "CREATE TABLE saved_reports (
                id INTEGER PRIMARY KEY,
                report_type TEXT NOT NULL,
                report_date TEXT NOT NULL,
                start_date TEXT NOT NULL,
                end_date TEXT NOT NULL,
                source TEXT NOT NULL,
                style TEXT NOT NULL DEFAULT 'concise',
                model TEXT NOT NULL DEFAULT '',
                prompt_used TEXT NOT NULL DEFAULT '',
                markdown TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT '2025-03-06T00:00:00+08:00',
                updated_at TEXT NOT NULL DEFAULT '2025-03-06T00:00:00+08:00'
            );
            INSERT INTO saved_reports
                (id, report_type, report_date, start_date, end_date, source, markdown, updated_at)
            VALUES
                (13, 'weekly', '2025-03-07', '2025-03-03', '2025-03-07', 'manual', 'r13', '2025-03-08'),
                (20, 'weekly', '2025-03-07', '2025-03-03', '2025-03-07', 'manual', 'r20', '2025-03-07'),
                (21, 'weekly', '2025-03-07', '2025-03-03', '2025-03-07', 'manual', 'r21', '2025-03-08'),
                (30, 'daily', '2025-03-05', '2025-03-05', '2025-03-05', 'manual', 'r30', '2025-03-05'),
                (40, 'weekly', '2025-03-14', '2025-03-10', '2025-03-14', 'manual', 'r40', '2025-03-14'),
                (50, 'weekly', '2025-03-07', '2025-03-03', '2025-03-07', 'auto', 'r50', '2025-03-07');",
        )
        .unwrap();
        conn
    }

    #[test]
    fn weekly_filter_keeps_overlapping_reports_in_legacy_order() {
        let result = saved_reports(
            &legacy_reports(),
            &ReportFilter {
                report_type: Some(" WEEKLY ".into()),
                source: Some(" manual ".into()),
                start_date: Some(" 2025-03-05T00:00:00+08:00 ".into()),
                end_date: Some("2025-03-05".into()),
                limit: Some(2),
            },
            100,
        )
        .unwrap();
        assert_eq!(
            result.iter().map(|row| row.id).collect::<Vec<_>>(),
            [21, 13]
        );
    }

    #[test]
    fn report_detail_preserves_markdown_and_missing_ids() {
        let conn = legacy_reports();
        let markdown = "# \u{5468}\u{62a5}\n\n- \u{5b8c}\u{6210}\n";
        conn.execute(
            "UPDATE saved_reports SET markdown = ? WHERE id = 21",
            [markdown],
        )
        .unwrap();

        let result = saved_report(&conn, 21).unwrap().unwrap();
        assert_eq!(result.id, 21);
        assert_eq!(result.markdown, markdown);
        assert_eq!(result.updated_at, "2025-03-08");
        assert!(saved_report(&conn, 22).unwrap().is_none());
    }
}
