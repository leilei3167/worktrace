use chrono::{DateTime, FixedOffset};
use rusqlite::{Connection, Result, params};

use crate::dashboard::DayBounds;

pub(super) fn has_effective_work(conn: &Connection, now: DateTime<FixedOffset>) -> Result<bool> {
    let day = now.date_naive();
    if conn.query_row(
        "SELECT EXISTS(SELECT 1 FROM work_cards WHERE date = ?1)",
        [day.to_string()],
        |row| row.get::<_, bool>(0),
    )? {
        return Ok(true);
    }

    let bounds = DayBounds::between(day, day, *now.offset())?;
    let (commits, turns, messages, files, inputs, ocr) = conn.query_row(
        "SELECT
            (SELECT count(*) FROM git_and_file_events WHERE event_type = 'git_commit'
                AND timestamp > ?1 AND timestamp <= ?2),
            (SELECT count(*) FROM ai_turns WHERE timestamp > ?1 AND timestamp <= ?2
                AND length(trim(user_prompt)) > 0),
            (SELECT count(*) FROM im_activities WHERE timestamp > ?1 AND timestamp <= ?2
                AND length(trim(summary_text)) >= 6 AND
                (direction IN ('sent', 'mixed') OR (category IN ('doc', 'meeting') AND duration_sec >= 60))),
            (SELECT count(DISTINCT title_or_path) FROM git_and_file_events WHERE event_type != 'git_commit'
                AND timestamp > ?1 AND timestamp <= ?2),
            (SELECT count(*) FROM input_buffers WHERE started_at > ?1 AND started_at <= ?2
                AND length(trim(text_content)) >= 4),
            (SELECT count(DISTINCT COALESCE(NULLIF(frame_hash, ''), CAST(id AS TEXT)))
                FROM screen_ocr_records WHERE captured_at > ?1 AND captured_at <= ?2 AND char_count >= 20)",
        params![bounds.db_start, bounds.db_end],
        |row| Ok((row.get::<_, i64>(0)?, row.get::<_, i64>(1)?, row.get::<_, i64>(2)?,
                  row.get::<_, i64>(3)?, row.get::<_, i64>(4)?, row.get::<_, i64>(5)?)),
    )?;
    let score = commits as f64 * 35.0
        + (turns * 20).min(80) as f64
        + (messages * 18).min(54) as f64
        + (files * 10).min(40) as f64
        + (inputs * 4).min(24) as f64
        + (ocr * 2).min(20) as f64;
    if score >= 30.0 {
        return Ok(true);
    }

    // Retain the legacy noise exclusions without letting a neighboring date supply today's activity.
    let mut statement = conn.prepare(
        "SELECT started_at, ended_at, duration_sec FROM window_events
         WHERE is_afk = 0 AND duration_sec >= 30 AND ended_at > ?1 AND started_at <= ?2
           AND lower(process_name) NOT IN ('snipaste.exe', 'explorer.exe', 'searchhost.exe',
             'worktrace.exe', 'shellexperiencehost.exe', 'lockapp.exe', 'startmenuexperiencehost.exe',
             'textinputhost.exe', 'applicationframehost.exe')",
    )?;
    let mut rows = statement.query(params![bounds.db_start, bounds.db_end])?;
    let mut focused = 0.0;
    while let Some(row) = rows.next()? {
        let start: String = row.get(0)?;
        let end: String = row.get(1)?;
        focused += bounds.clip_duration(&start, &end, row.get(2)?);
        if (score + (focused * (5.0 / 60.0)).min(60.0)).round_ties_even() >= 30.0 {
            return Ok(true);
        }
    }
    Ok(false)
}
