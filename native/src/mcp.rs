use std::io;

use axum::{
    extract::Request,
    http::{Method, StatusCode},
    middleware::{Next, from_fn},
    response::Response,
};
use chrono::{Datelike, Days, Local, NaiveDate};
use rmcp::{
    ErrorData, ServerHandler, ServiceExt,
    handler::server::{
        router::{prompt::PromptRouter, tool::ToolRouter},
        wrapper::Parameters,
    },
    model::{
        CallToolResult, ContentBlock, GetPromptResult, Implementation, PromptMessage, Role,
        ServerCapabilities, ServerConfig,
    },
    prompt, prompt_handler, prompt_router,
    schemars::JsonSchema,
    tool, tool_handler, tool_router,
    transport::streamable_http_server::{
        StreamableHttpServerConfig, StreamableHttpService, session::local::LocalSessionManager,
    },
};
use serde::{Deserialize, Serialize};
use serde_json::json;

const INSTRUCTIONS: &str = concat!(
    "WorkTrace is the user's local Windows work-activity tracker.\n",
    "Intent-to-tool routing rules:\n",
    "1. Daily/Weekly Report (仅当用户明确要求写日报/周报/总结汇报时): call `generate_report_context`. ",
    "Prompt priority MUST be: (a) user's current chat instructions > (b) `user_report_prompt` returned by the tool ",
    "> (c) neutral factual summary (do NOT force a rigid template).\n",
    "2. General Recall (我今天/昨天/前天干了啥、本周进展): call `get_work_cards` first and answer naturally in plain prose ",
    "(NEVER apply a daily/weekly report template to casual recall questions!).\n",
    "3. Topic / Location Lookup (前几天和AI聊了个XX方案、找不到项目地址了、改过哪个文件): call `find_related_work(query=...)` first ",
    "to get cross-source matches and `discovered_locations` (workspace_paths, urls, projects).\n",
    "4. Feishu / IM / Mail queries: call `get_im_and_mail_records`.\n",
    "5. Full untruncated record drill-down: call `get_record_detail(source, id)`.\n",
    "6. Saved historical daily/weekly reports (已保存的日报/周报回溯与周报参考): call `get_saved_reports`.\n",
    "7. All date-accepting tools support relative dates: today/今天, yesterday/昨天, 前天, 大前天, Nd (e.g. 2d/7d), this_week/本周, last_week/上周, YYYY-MM-DD."
);

use crate::{
    capture::WindowCapture,
    config::{LegacyConfig, ReportTemplates},
    detail::item_detail,
    history::{CardFilter, ReportFilter, saved_reports, work_cards},
    library::{AiQuery, DateRange, ImQuery, compact_ai_sessions, select_im},
    related::find_related,
    report_context::{ReportPeriod, dynamic_prompt},
    search::{SearchFilter, search_scoped},
    service::collection_status,
    settings_file,
    storage::ReadDb,
    timeline::{TimelineItem, timeline},
    work_summary,
};

#[derive(Deserialize, JsonSchema)]
#[schemars(crate = "rmcp::schemars")]
struct RecordDetailQuery {
    source: String,
    id: i64,
}

#[derive(Deserialize, JsonSchema)]
#[schemars(crate = "rmcp::schemars")]
struct ActivitySearchQuery {
    query: String,
    start_date: Option<String>,
    end_date: Option<String>,
    sources: Option<Vec<String>>,
    limit: Option<i64>,
}

#[derive(Deserialize, JsonSchema)]
#[schemars(crate = "rmcp::schemars")]
struct AiSessionsQuery {
    start_date: Option<String>,
    end_date: Option<String>,
    tool: Option<String>,
    query: Option<String>,
    limit: Option<i64>,
}

#[derive(Deserialize, JsonSchema)]
#[schemars(crate = "rmcp::schemars")]
struct ImRecordsQuery {
    start_date: Option<String>,
    end_date: Option<String>,
    platform: Option<String>,
    category: Option<String>,
    query: Option<String>,
    limit: Option<i64>,
}

#[derive(Deserialize, JsonSchema)]
#[schemars(crate = "rmcp::schemars")]
struct WorkCardsQuery {
    start_date: Option<String>,
    end_date: Option<String>,
    project: Option<String>,
    category: Option<String>,
    query: Option<String>,
    limit: Option<i64>,
}

#[derive(Deserialize, JsonSchema)]
#[schemars(crate = "rmcp::schemars")]
struct RelatedQuery {
    query: String,
    days: Option<i64>,
    start_date: Option<String>,
    end_date: Option<String>,
    limit: Option<i64>,
}

impl RelatedQuery {
    fn date_range(&self, today: NaiveDate) -> Result<(Option<String>, Option<String>), ErrorData> {
        let start = related_date_input(self.start_date.as_deref().unwrap_or_default());
        let end = related_date_input(self.end_date.as_deref().unwrap_or_default());
        if !start.is_empty() || !end.is_empty() {
            return report_date_range(start, end, today);
        }
        let days = self.days.unwrap_or(14);
        if days > 0 {
            return Ok((
                DateInput::Day(days as u64).first_day(today)?,
                Some(today.to_string()),
            ));
        }
        Ok((None, None))
    }
}

fn related_date_input(input: &str) -> &str {
    let input = input.trim();
    match input.as_bytes() {
        [y1, y2, y3, y4, b'-', m1, m2, b'-', d1, d2, ..]
            if [y1, y2, y3, y4, m1, m2, d1, d2]
                .into_iter()
                .all(u8::is_ascii_digit) =>
        {
            &input[..10]
        }
        _ => input,
    }
}

#[derive(Deserialize, JsonSchema)]
#[schemars(crate = "rmcp::schemars")]
struct WorkSummaryQuery {
    start_date: Option<String>,
    end_date: Option<String>,
    #[serde(default)]
    include_raw_details: bool,
}

#[derive(Deserialize, JsonSchema)]
#[schemars(crate = "rmcp::schemars")]
struct ReportContextQuery {
    report_type: Option<String>,
    date: Option<String>,
    start_date: Option<String>,
    end_date: Option<String>,
    style: Option<String>,
}

#[derive(Deserialize, JsonSchema)]
#[schemars(crate = "rmcp::schemars")]
struct DailyPromptQuery {
    date: Option<String>,
}

#[derive(Deserialize, JsonSchema)]
#[schemars(crate = "rmcp::schemars")]
struct WeeklyPromptQuery {
    end_date: Option<String>,
}

#[derive(Deserialize, JsonSchema)]
#[schemars(crate = "rmcp::schemars")]
struct SavedReportQuery {
    report_type: Option<String>,
    start_date: Option<String>,
    end_date: Option<String>,
    source: Option<String>,
    limit: Option<i64>,
}

#[derive(Deserialize, JsonSchema)]
#[schemars(crate = "rmcp::schemars")]
struct TimelineQuery {
    #[serde(default)]
    date: String,
    #[serde(default = "session_granularity")]
    granularity: String,
    sources: Option<Vec<String>>,
    #[serde(default = "timeline_limit")]
    limit: i64,
}

fn session_granularity() -> String {
    "session".into()
}

fn timeline_limit() -> i64 {
    80
}

#[derive(Serialize)]
struct CompactTimelineItem {
    #[serde(flatten)]
    item: TimelineItem,
    #[serde(skip_serializing_if = "Option::is_none")]
    detail_hint: Option<&'static str>,
}

impl From<TimelineItem> for CompactTimelineItem {
    fn from(mut item: TimelineItem) -> Self {
        let detail_hint = item.full_detail.char_indices().nth(300).map(|(cut, _)| {
            item.full_detail.truncate(cut);
            "Use get_record_detail(source, id) for full content"
        });
        Self { item, detail_hint }
    }
}

impl SavedReportQuery {
    fn into_filter(self, today: NaiveDate) -> Result<ReportFilter, ErrorData> {
        let (start_date, end_date) = report_date_range(
            self.start_date.as_deref().unwrap_or_default(),
            self.end_date.as_deref().unwrap_or_default(),
            today,
        )?;
        Ok(ReportFilter {
            report_type: self.report_type,
            start_date,
            end_date,
            source: self.source,
            limit: self.limit.map(|limit| {
                if limit < 0 {
                    1
                } else {
                    u32::try_from(limit).unwrap_or(u32::MAX)
                }
            }),
        })
    }
}

#[derive(Clone, Copy)]
enum DateInput<'a> {
    Empty,
    Literal(&'a str),
    Day(u64),
    Lookback(u64),
    Week(u64),
}

fn invalid_date() -> ErrorData {
    ErrorData::invalid_params("Relative date is out of range", None)
}

impl<'a> DateInput<'a> {
    fn parse(value: &'a str) -> Result<Self, ErrorData> {
        let value = value.trim();
        let lower = value.to_ascii_lowercase();
        Ok(match lower.as_str() {
            "" => Self::Empty,
            "today" | "\u{4ECA}\u{5929}" | "\u{4ECA}\u{65E5}" => Self::Day(0),
            "yesterday" | "\u{6628}\u{5929}" | "\u{6628}\u{65E5}" => Self::Day(1),
            "\u{524D}\u{5929}" => Self::Day(2),
            "\u{5927}\u{524D}\u{5929}" => Self::Day(3),
            "this_week" | "\u{672C}\u{5468}" => Self::Week(0),
            "last_week" | "\u{4E0A}\u{5468}" => Self::Week(7),
            other => {
                let digits = other
                    .strip_suffix('d')
                    .map(|n| n.strip_prefix('-').unwrap_or(n));
                match digits.filter(|digits| {
                    !digits.is_empty() && digits.bytes().all(|b| b.is_ascii_digit())
                }) {
                    Some(digits) => Self::Lookback(digits.parse().map_err(|_| invalid_date())?),
                    None => Self::Literal(value),
                }
            }
        })
    }

    fn first_day(self, today: NaiveDate) -> Result<Option<String>, ErrorData> {
        let days_ago = match self {
            Self::Empty => return Ok(None),
            Self::Literal(value) => return Ok(Some(value.to_owned())),
            Self::Day(days) | Self::Lookback(days) => days,
            Self::Week(days) => days + u64::from(today.weekday().num_days_from_monday()),
        };
        let date = today
            .checked_sub_days(Days::new(days_ago))
            .ok_or_else(invalid_date)?;
        Ok(Some(date.to_string()))
    }
}

fn report_date_range(
    start: &str,
    end: &str,
    today: NaiveDate,
) -> Result<(Option<String>, Option<String>), ErrorData> {
    let start = DateInput::parse(start)?;
    let end = DateInput::parse(end)?;
    let first = start.first_day(today)?;
    let last = match (start, end) {
        (DateInput::Lookback(_), DateInput::Empty) => Some(today.to_string()),
        (DateInput::Week(days), DateInput::Empty) => {
            let offset = i64::from(today.weekday().num_days_from_monday()) + days as i64 - 6;
            let sunday = today
                .checked_sub_signed(chrono::Duration::days(offset))
                .ok_or_else(invalid_date)?;
            Some(sunday.to_string())
        }
        _ => end.first_day(today)?,
    };
    Ok((first.clone().or_else(|| last.clone()), last.or(first)))
}

fn timeline_date(value: &str, today: NaiveDate) -> Result<String, ErrorData> {
    let date = DateInput::parse(value)?
        .first_day(today)?
        .unwrap_or_else(|| today.to_string());
    // The legacy MCP response keeps unknown literals intact, but accepts ISO timestamps as dates.
    let bytes = date.as_bytes();
    if bytes.get(4) == Some(&b'-')
        && bytes.get(7) == Some(&b'-')
        && bytes.get(..10).is_some_and(|prefix| {
            [0, 1, 2, 3, 5, 6, 8, 9]
                .iter()
                .all(|&index| prefix[index].is_ascii_digit())
        })
    {
        return Ok(date[..10].to_owned());
    }
    Ok(date)
}

fn parse_report_date(date: &str) -> Result<NaiveDate, ErrorData> {
    NaiveDate::parse_from_str(date.get(..10).unwrap_or(date), "%Y-%m-%d")
        .map_err(|_| ErrorData::invalid_params("Invalid report date", None))
}

fn prompt_date(date: Option<&str>, today: NaiveDate) -> Result<NaiveDate, ErrorData> {
    DateInput::parse(date.unwrap_or_default())?
        .first_day(today)?
        .as_deref()
        .map_or(Ok(today), parse_report_date)
}

impl ReportContextQuery {
    fn period(self, today: NaiveDate) -> Result<ReportPeriod, ErrorData> {
        let weekly = self
            .report_type
            .as_deref()
            .unwrap_or_default()
            .trim()
            .eq_ignore_ascii_case("weekly");
        let detailed = self.style.as_deref() == Some("detailed");
        let (first, last) = report_date_range(
            self.start_date.as_deref().unwrap_or_default(),
            self.end_date.as_deref().unwrap_or_default(),
            today,
        )?;
        let (first, last) = if let (Some(first), Some(last)) = (first, last) {
            (parse_report_date(&first)?, parse_report_date(&last)?)
        } else {
            let day = prompt_date(self.date.as_deref(), today)?;
            if weekly {
                let monday = day
                    .checked_sub_days(Days::new(u64::from(day.weekday().num_days_from_monday())))
                    .ok_or_else(invalid_date)?;
                (
                    monday,
                    monday
                        .checked_add_days(Days::new(6))
                        .ok_or_else(invalid_date)?,
                )
            } else {
                (day, day)
            }
        };
        Ok(ReportPeriod {
            weekly,
            detailed,
            first,
            last,
        })
    }
}

fn load_report_templates(db: &ReadDb) -> Result<ReportTemplates, ErrorData> {
    LegacyConfig::from_directory(db.data_directory())
        .and_then(|config| config.report_templates())
        .map_err(|_| ErrorData::internal_error("Could not read report templates", None))
}

#[derive(Clone)]
struct WorkTraceMcp {
    db: ReadDb,
    status: StatusSource,
    tool_router: ToolRouter<Self>,
    prompt_router: PromptRouter<Self>,
}

#[derive(Clone)]
enum StatusSource {
    Standalone,
    Headless(Option<WindowCapture>),
}

fn status_snapshot(db: &ReadDb) -> io::Result<serde_json::Value> {
    let path = db.path();
    let data_dir = path.parent().expect("ReadDb always has a parent directory");
    let settings = settings_file::read_directory(data_dir)?;
    let size = path.metadata()?.len();
    let display = path.to_string_lossy();
    let display = if let Some(network_share) = display.strip_prefix(r"\?\UNC\") {
        format!(r"\{network_share}")
    } else {
        display.strip_prefix(r"\?\").unwrap_or(&display).to_owned()
    };
    let conn = db.connect().map_err(io::Error::other)?;
    let mut tables = serde_json::Map::new();
    for table in [
        "window_events",
        "screen_ocr_records",
        "input_buffers",
        "clipboard_events",
        "ai_sessions",
        "ai_turns",
        "im_activities",
        "git_and_file_events",
        "work_cards",
        "saved_reports",
    ] {
        let count = conn
            .query_row(&format!("SELECT COUNT(*) FROM {table}"), [], |row| {
                row.get::<_, i64>(0)
            })
            .map_err(io::Error::other)?;
        tables.insert(table.to_owned(), json!(count));
    }
    Ok(json!({
        "db_stats": {"tables": tables, "db_size_bytes": size, "db_path": display},
        "llm_enabled": settings["llm"]["enabled"].as_bool().unwrap_or(false),
        "watched_dirs": settings["watched_dirs"].as_array().cloned().unwrap_or_default(),
    }))
}

#[tool_router]
impl WorkTraceMcp {
    fn new(db: ReadDb, status: StatusSource) -> Self {
        Self {
            db,
            status,
            tool_router: Self::tool_router(),
            prompt_router: Self::prompt_router(),
        }
    }

    #[tool(description = "Get the isolated database statistics and current collector state.")]
    async fn get_collector_status(&self) -> Result<CallToolResult, ErrorData> {
        let db = self.db.clone();
        let mut result = tokio::task::spawn_blocking(move || status_snapshot(&db))
            .await
            .ok()
            .and_then(Result::ok)
            .ok_or_else(|| ErrorData::internal_error("Could not read collector status", None))?;
        result["collectors"] = match &self.status {
            StatusSource::Standalone => json!("standalone_mcp_mode"),
            StatusSource::Headless(capture) => collection_status(capture.as_ref()).await,
        };
        Ok(CallToolResult::success(vec![ContentBlock::text(
            result.to_string(),
        )]))
    }

    #[tool(description = "Get deduplicated generated and manual work cards, newest first.")]
    async fn get_work_cards(
        &self,
        Parameters(query): Parameters<WorkCardsQuery>,
    ) -> Result<CallToolResult, ErrorData> {
        let today = Local::now().date_naive();
        let (start_date, end_date) = report_date_range(
            query.start_date.as_deref().unwrap_or_default(),
            query.end_date.as_deref().unwrap_or_default(),
            today,
        )?;
        let start_date = start_date.unwrap_or_else(|| today.to_string());
        let end_date = end_date.unwrap_or_else(|| today.to_string());
        self.read_activity("Could not read work cards", move |conn| {
            let cards = work_cards(conn, &CardFilter {
                start_date: &start_date,
                end_date: &end_date,
                project: query.project.as_deref().unwrap_or_default(),
                category: query.category.as_deref().unwrap_or_default(),
                query: query.query.as_deref().unwrap_or_default(),
                limit: query.limit.unwrap_or(50),
            })?;
            Ok(json!({"start_date": start_date, "end_date": end_date, "count": cards.len(), "cards": cards}))
        }).await
    }

    #[tool(
        description = "Query captured AI sessions, with matching turns first when query is supplied."
    )]
    async fn get_ai_sessions(
        &self,
        Parameters(query): Parameters<AiSessionsQuery>,
    ) -> Result<CallToolResult, ErrorData> {
        let today = Local::now().date_naive();
        let (mut start_date, mut end_date) = report_date_range(
            query.start_date.as_deref().unwrap_or_default(),
            query.end_date.as_deref().unwrap_or_default(),
            today,
        )?;
        if start_date.is_none()
            && end_date.is_none()
            && query.query.as_deref().unwrap_or_default().is_empty()
        {
            start_date = Some(today.to_string());
            end_date = start_date.clone();
        }
        let filters = AiQuery {
            dates: DateRange {
                start_date,
                end_date,
            },
            tool: query.tool,
            q: query.query,
            limit: None,
        };
        self.read_activity("Could not read AI sessions", move |conn| {
            let sessions = compact_ai_sessions(conn, filters, query.limit.unwrap_or(20))?;
            Ok(json!({"count": sessions.len(), "sessions": sessions}))
        })
        .await
    }

    #[tool(
        description = "Query captured instant messages and mail by date, platform, and category."
    )]
    async fn get_im_and_mail_records(
        &self,
        Parameters(query): Parameters<ImRecordsQuery>,
    ) -> Result<CallToolResult, ErrorData> {
        let (start_date, end_date) = report_date_range(
            query.start_date.as_deref().unwrap_or_default(),
            query.end_date.as_deref().unwrap_or_default(),
            Local::now().date_naive(),
        )?;
        let filters = ImQuery {
            dates: DateRange {
                start_date,
                end_date,
            },
            platform: query.platform,
            category: query.category,
            q: query.query,
            limit: None,
        };
        self.read_activity("Could not read messages", move |conn| {
            let records = select_im(conn, filters, query.limit.unwrap_or(30))?;
            Ok(json!({"count": records.len(), "records": records}))
        })
        .await
    }

    #[tool(
        description = "Full-text search of local activities, with optional dates and source filters."
    )]
    async fn search_activities(
        &self,
        Parameters(query): Parameters<ActivitySearchQuery>,
    ) -> Result<CallToolResult, ErrorData> {
        let (start_date, end_date) = report_date_range(
            query.start_date.as_deref().unwrap_or_default(),
            query.end_date.as_deref().unwrap_or_default(),
            Local::now().date_naive(),
        )?;
        let db = self.db.clone();
        let result = tokio::task::spawn_blocking(move || {
            let filters = SearchFilter {
                q: query.query,
                start_date,
                end_date,
                ..SearchFilter::default()
            };
            let results = search_scoped(
                &db.connect()?,
                &filters,
                query.sources.iter().flatten().map(String::as_str),
                query.limit.unwrap_or(30),
            )?;
            Ok::<_, rusqlite::Error>(
                json!({"query": filters.q, "count": results.len(), "results": results}),
            )
        })
        .await
        .ok()
        .and_then(Result::ok)
        .ok_or_else(|| ErrorData::internal_error("Could not search activity records", None))?;
        Ok(CallToolResult::success(vec![ContentBlock::text(
            result.to_string(),
        )]))
    }

    #[tool(description = "Fetch a complete local activity record by source type and row ID.")]
    async fn get_record_detail(
        &self,
        Parameters(query): Parameters<RecordDetailQuery>,
    ) -> Result<CallToolResult, ErrorData> {
        let db = self.db.clone();
        let result = tokio::task::spawn_blocking(move || {
            Ok::<_, rusqlite::Error>(match item_detail(&db.connect()?, &query.source, query.id)? {
                Some(record) => json!({"found": true, "record": record}),
                None => json!({
                    "found": false, "source": query.source, "id": query.id, "error": "Record not found",
                }),
            })
        })
        .await
        .ok()
        .and_then(Result::ok)
        .ok_or_else(|| ErrorData::internal_error("Could not read record detail", None))?;
        Ok(CallToolResult::success(vec![ContentBlock::text(
            result.to_string(),
        )]))
    }

    #[tool(
        description = "Find a topic across local activity records and return mentioned workspace paths, URLs, and projects."
    )]
    async fn find_related_work(
        &self,
        Parameters(query): Parameters<RelatedQuery>,
    ) -> Result<CallToolResult, ErrorData> {
        let (start, end) = query.date_range(Local::now().date_naive())?;
        let db = self.db.clone();
        let result = tokio::task::spawn_blocking(move || {
            find_related(
                &db.connect()?,
                &query.query,
                start.as_deref(),
                end.as_deref(),
                query.limit.unwrap_or(15),
            )
        })
        .await
        .ok()
        .and_then(Result::ok)
        .ok_or_else(|| ErrorData::internal_error("Could not find related work", None))?;
        Ok(CallToolResult::success(vec![ContentBlock::text(
            result.to_string(),
        )]))
    }

    #[tool(
        description = "Build an explicit daily or weekly report context from recorded work and the live saved template. Does not call a model."
    )]
    async fn generate_report_context(
        &self,
        Parameters(query): Parameters<ReportContextQuery>,
    ) -> Result<CallToolResult, ErrorData> {
        let now = Local::now().fixed_offset();
        let period = query.period(now.date_naive())?;
        let db = self.db.clone();
        let internal = |_| ErrorData::internal_error("Could not build report context", None);
        let result = tokio::task::spawn_blocking(move || {
            let templates = load_report_templates(&db)?;
            let mut connection = db.connect().map_err(internal)?;
            let snapshot = connection.transaction().map_err(internal)?;
            period.generate(&snapshot, templates, now).map_err(internal)
        })
        .await
        .map_err(|_| ErrorData::internal_error("Could not build report context", None))??;
        Ok(CallToolResult::success(vec![ContentBlock::text(
            result.to_string(),
        )]))
    }

    #[tool(
        description = "Summarize persisted work over a date range (including relative dates). Raw details are optional."
    )]
    async fn get_work_summary(
        &self,
        Parameters(query): Parameters<WorkSummaryQuery>,
    ) -> Result<CallToolResult, ErrorData> {
        let now = Local::now().fixed_offset();
        let today = now.date_naive();
        let (first, last) = report_date_range(
            query.start_date.as_deref().unwrap_or_default(),
            query.end_date.as_deref().unwrap_or_default(),
            today,
        )?;
        let parse = |date: Option<String>| {
            date.map_or(Ok(today), |date| {
                NaiveDate::parse_from_str(date.get(..10).unwrap_or(&date), "%Y-%m-%d")
                    .map_err(|_| ErrorData::invalid_params("Invalid summary date", None))
            })
        };
        let (first, last) = (parse(first)?, parse(last)?);
        let db = self.db.clone();
        let result = tokio::task::spawn_blocking(move || {
            let mut connection = db.connect()?;
            let snapshot = connection.transaction()?;
            work_summary::get_work_summary(&snapshot, first, last, query.include_raw_details, now)
        })
        .await
        .ok()
        .and_then(Result::ok)
        .ok_or_else(|| ErrorData::internal_error("Could not read work summary", None))?;
        Ok(CallToolResult::success(vec![ContentBlock::text(
            result.to_string(),
        )]))
    }

    #[tool(
        description = "Query persisted daily and weekly reports by type, date range, and source."
    )]
    async fn get_saved_reports(
        &self,
        Parameters(query): Parameters<SavedReportQuery>,
    ) -> Result<CallToolResult, ErrorData> {
        let filter = query.into_filter(Local::now().date_naive())?;
        let db = self.db.clone();
        let result = tokio::task::spawn_blocking(move || {
            let reports = saved_reports(&db.connect()?, &filter, 20)?;
            let reports = reports.into_iter().map(|report| json!({
                "id": report.id,
                "report_type": report.report_type,
                "report_date": report.report_date,
                "start_date": report.start_date,
                "end_date": report.end_date,
                "source": report.source,
                "source_label": if report.source == "manual" { "\u{624b}\u{52A8}\u{751F}\u{6210}" }
                                else { "AI \u{81EA}\u{52A8}\u{751F}\u{6210}" },
                "style": report.style,
                "model": report.model,
                "markdown": report.markdown,
                "created_at": report.created_at,
                "updated_at": report.updated_at,
            })).collect::<Vec<_>>();
            Ok::<_, rusqlite::Error>(json!({"count": reports.len(), "reports": reports}))
        })
        .await
        .ok()
        .and_then(Result::ok)
        .ok_or_else(|| ErrorData::internal_error("Could not read saved reports", None))?;
        Ok(CallToolResult::success(vec![ContentBlock::text(
            result.to_string(),
        )]))
    }

    #[tool(
        description = "Get the merged work timeline. Supports relative dates, source filtering, and caps long details at 300 characters."
    )]
    async fn get_timeline(
        &self,
        Parameters(query): Parameters<TimelineQuery>,
    ) -> Result<CallToolResult, ErrorData> {
        let date = timeline_date(&query.date, Local::now().date_naive())?;
        let db = self.db.clone();
        let result = tokio::task::spawn_blocking(move || {
            let limit = usize::try_from(query.limit.unsigned_abs()).unwrap_or(usize::MAX);
            let mut items = timeline(
                &db.connect()?,
                &date,
                &query.granularity,
                if query.limit < 0 { usize::MAX } else { limit },
                query.sources.as_deref(),
            )?;
            // Python's items[:limit] removes the last |limit| items for a negative limit.
            if query.limit < 0 {
                items.truncate(items.len().saturating_sub(limit));
            }
            let items = items
                .into_iter()
                .map(CompactTimelineItem::from)
                .collect::<Vec<_>>();
            Ok::<_, rusqlite::Error>(json!({
                "date": date, "granularity": query.granularity, "count": items.len(), "items": items
            }))
        })
        .await
        .ok()
        .and_then(Result::ok)
        .ok_or_else(|| ErrorData::internal_error("Could not read the timeline", None))?;
        Ok(CallToolResult::success(vec![ContentBlock::text(
            result.to_string(),
        )]))
    }
}

impl WorkTraceMcp {
    async fn read_activity(
        &self,
        failure: &'static str,
        read: impl FnOnce(&rusqlite::Connection) -> rusqlite::Result<serde_json::Value> + Send + 'static,
    ) -> Result<CallToolResult, ErrorData> {
        let db = self.db.clone();
        let result = tokio::task::spawn_blocking(move || read(&db.connect()?))
            .await
            .ok()
            .and_then(Result::ok)
            .ok_or_else(|| ErrorData::internal_error(failure, None))?;
        Ok(CallToolResult::success(vec![ContentBlock::text(
            result.to_string(),
        )]))
    }
}

#[prompt_router]
impl WorkTraceMcp {
    #[prompt(
        description = "生成工作日报的动态 Prompt 模板 / Dynamic daily work report prompt template."
    )]
    async fn daily_report(
        &self,
        Parameters(query): Parameters<DailyPromptQuery>,
    ) -> Result<GetPromptResult, ErrorData> {
        self.report_prompt(false, query.date.as_deref()).await
    }

    #[prompt(
        description = "生成工作周报的动态 Prompt 模板 / Dynamic weekly work report prompt template."
    )]
    async fn weekly_report(
        &self,
        Parameters(query): Parameters<WeeklyPromptQuery>,
    ) -> Result<GetPromptResult, ErrorData> {
        self.report_prompt(true, query.end_date.as_deref()).await
    }

    async fn report_prompt(
        &self,
        weekly: bool,
        date: Option<&str>,
    ) -> Result<GetPromptResult, ErrorData> {
        let date = prompt_date(date, Local::now().date_naive())?;
        let db = self.db.clone();
        let templates = tokio::task::spawn_blocking(move || load_report_templates(&db))
            .await
            .map_err(|_| ErrorData::internal_error("Could not read report templates", None))??;
        Ok(GetPromptResult::new(vec![PromptMessage::new_text(
            Role::User,
            dynamic_prompt(weekly, date, templates),
        )]))
    }
}

#[prompt_handler(router = self.prompt_router)]
#[tool_handler(router = self.tool_router)]
impl ServerHandler for WorkTraceMcp {
    fn get_info(&self) -> ServerConfig {
        ServerConfig::new(
            ServerCapabilities::builder()
                .enable_tools()
                .enable_prompts()
                .build(),
        )
        .with_server_info(Implementation::new("WorkTrace", env!("CARGO_PKG_VERSION")))
        .with_instructions(INSTRUCTIONS)
    }
}

pub fn router(db: ReadDb, capture: Option<WindowCapture>) -> axum::Router {
    let mut sessions = LocalSessionManager::default();
    sessions.session_config.sse_retry = None;
    let service = StreamableHttpService::<_, LocalSessionManager>::new(
        move || {
            Ok(WorkTraceMcp::new(
                db.clone(),
                StatusSource::Headless(capture.clone()),
            ))
        },
        sessions.into(),
        StreamableHttpServerConfig::default()
            .enforce_origin_validation()
            .with_sse_retry(None),
    );
    axum::Router::new()
        .route_service("/mcp", service.clone())
        .route_service("/mcp/", service)
        .layer(from_fn(legacy_delete_status))
}

async fn legacy_delete_status(request: Request, next: Next) -> Response {
    let delete = request.method() == Method::DELETE;
    let mut response = next.run(request).await;
    // rmcp has already closed the session; older clients require 200 or 204.
    if delete && response.status() == StatusCode::ACCEPTED {
        *response.status_mut() = StatusCode::OK;
    }
    response
}

pub async fn serve_stdio(db: ReadDb) -> io::Result<()> {
    WorkTraceMcp::new(db, StatusSource::Standalone)
        .serve(rmcp::transport::stdio())
        .await
        .map_err(io::Error::other)?
        .waiting()
        .await
        .map_err(io::Error::other)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn relative_query_normalizes_to_the_legacy_calendar_window() {
        let today = NaiveDate::from_ymd_opt(2025, 3, 5).unwrap();
        let filter = |params| {
            serde_json::from_value::<SavedReportQuery>(params)
                .unwrap()
                .into_filter(today)
                .map(|f| (f.start_date, f.end_date))
        };
        for (params, start, end) in [
            (
                json!({"start_date": "last_week"}),
                "2025-02-24",
                "2025-03-02",
            ),
            (
                json!({"start_date": "\u{672C}\u{5468}"}),
                "2025-03-03",
                "2025-03-09",
            ),
            (json!({"start_date": "-2D"}), "2025-03-03", "2025-03-05"),
            (
                json!({"end_date": "\u{6628}\u{5929}"}),
                "2025-03-04",
                "2025-03-04",
            ),
        ] {
            assert_eq!(
                filter(params).unwrap(),
                (Some(start.into()), Some(end.into()))
            );
        }
        assert_eq!(filter(json!({})).unwrap(), (None, None));
        assert!(filter(json!({"start_date": "999999999999999999999d"})).is_err());
    }
}
