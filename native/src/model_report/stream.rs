use std::convert::Infallible;
use std::sync::{Arc, LazyLock};
use std::time::Duration;

use axum::Extension;
use axum::extract::State;
use axum::response::sse::{Event, KeepAlive, Sse};
use axum::response::{IntoResponse, Response};
use regex::Regex;
use serde_json::{Value, json};
use tokio::sync::mpsc::{self, Sender};
use tokio_stream::wrappers::ReceiverStream;

use super::{
    Generation, MAX_RESPONSE, ModelPolicy, PreparationError, Prepared, PrivacyGuard, ReadDb,
    RemoteModelAccess, ReportBody, ReportDraft, ReportKind, RequestError, WriteLease, failure,
    local_timestamp, parse_generation, read_json_completion, redact,
};
use crate::report_writes::create_streamed_report;

mod decoder;
use decoder::{Decoder, ModelEvent};

type Events = Sender<Result<Event, Infallible>>;

#[derive(Debug)]
enum StreamError {
    Disconnected,
    Event(&'static str, &'static str),
}

fn provider_error(message: &'static str) -> StreamError {
    StreamError::Event("stream_error", message)
}

async fn emit(events: &Events, data: Value) -> Result<(), StreamError> {
    events
        .send(Ok(Event::default().data(data.to_string())))
        .await
        .map_err(|_| StreamError::Disconnected)
}

pub(crate) async fn generate(
    State(db): State<ReadDb>,
    Extension(lease): Extension<Arc<WriteLease>>,
    Extension(remote): Extension<RemoteModelAccess>,
    body: ReportBody,
) -> Response {
    let generation = match parse_generation(body) {
        Ok(generation) => generation,
        Err(RequestError(code, detail)) => return failure(code, detail),
    };
    let (events, output) = mpsc::channel(4);
    tokio::spawn(async move {
        tokio::select! {
            biased;
            _ = events.closed() => {},
            result = run(generation, db, lease, remote, &events) => {
                if let Err(StreamError::Event(reason, message)) = result {
                    let _ = emit(&events, json!({"type": "error", "reason": reason, "message": message})).await;
                }
            }
        }
    });
    let mut response = Sse::new(ReceiverStream::new(output))
        .keep_alive(KeepAlive::new().interval(Duration::from_secs(10)))
        .into_response();
    response.headers_mut().insert(
        "x-accel-buffering",
        axum::http::HeaderValue::from_static("no"),
    );
    response
}

async fn run(
    generation: Generation,
    db: ReadDb,
    lease: Arc<WriteLease>,
    remote: RemoteModelAccess,
    events: &Events,
) -> Result<(), StreamError> {
    let context_error = |_| {
        StreamError::Event(
            "context_error",
            "Could not read the isolated report context",
        )
    };
    let context_db = db.clone();
    let policy = match tokio::task::spawn_blocking(move || ModelPolicy::load(&context_db, remote))
        .await
        .map_err(context_error)?
    {
        Ok(policy) => policy,
        Err(PreparationError::Unavailable) => {
            return Err(StreamError::Event(
                "llm_not_configured",
                remote.endpoint_hint(),
            ));
        }
        Err(_) => {
            return Err(StreamError::Event(
                "privacy_settings_invalid",
                "无法应用报告隐私设置",
            ));
        }
    };
    emit(
        events,
        json!({"type": "stage", "stage": "aggregating", "message": "正在汇总本地工作轨迹..."}),
    )
    .await?;
    let context = generation.clone();
    let Prepared {
        endpoint,
        privacy,
        payload,
        ..
    } = tokio::task::spawn_blocking(move || context.prepare(&db, policy))
        .await
        .map_err(context_error)?
        .map_err(|_| {
            StreamError::Event(
                "context_error",
                "Could not read the isolated report context",
            )
        })?;
    let referenced = &payload.referenced_dates;
    let label = if generation.kind == ReportKind::Weekly {
        "周报"
    } else {
        "日报"
    };
    let message = if !referenced.is_empty() {
        format!(
            "已参考 {} 份日报，正在调用模型流式生成{label}...",
            referenced.len()
        )
    } else {
        format!("正在调用模型流式生成{label}...")
    };
    emit(
        events,
        json!({"type": "stage", "stage": "generating", "message": message,
        "referenced_daily_count": referenced.len(), "referenced_daily_dates": referenced}),
    )
    .await?;

    let response = endpoint
        .request(&payload, true)
        .await
        .map_err(provider_error)?;
    let markdown = collect(response, &privacy, &endpoint.key, events).await?;
    if events.is_closed() {
        return Err(StreamError::Disconnected);
    }
    let model = endpoint.model;
    let dates = payload.referenced_dates;
    let live = events.clone();
    let saved = tokio::task::spawn_blocking(move || {
        let mut connection = lease.connect()?;
        let draft = ReportDraft {
            kind: generation.kind,
            start_date: generation.first,
            end_date: generation.last,
            markdown: &markdown,
            source: "manual",
            style: generation.style,
        };
        create_streamed_report(
            &mut connection,
            draft,
            &model,
            &payload.prompt_used,
            &local_timestamp(),
            || !live.is_closed(),
        )
    })
    .await;
    let Ok(Ok(report)) = saved else {
        return Err(StreamError::Event(
            "save_error",
            "Could not save the generated report",
        ));
    };
    let mut done = json!({"type": "done", "markdown": report.markdown, "model": report.model,
        "report_type": report.report_type, "report_date": report.report_date, "start_date": report.start_date,
        "end_date": report.end_date, "source": report.source, "char_count": report.markdown.chars().count(),
        "saved_report_id": report.id});
    if generation.kind == ReportKind::Weekly {
        done["referenced_daily_count"] = json!(dates.len());
        done["referenced_daily_dates"] = json!(dates);
    }
    emit(events, done).await
}

async fn collect(
    mut response: reqwest::Response,
    privacy: &PrivacyGuard,
    key: &str,
    events: &Events,
) -> Result<String, StreamError> {
    let mime = response
        .headers()
        .get(reqwest::header::CONTENT_TYPE)
        .and_then(|header| header.to_str().ok())
        .unwrap_or_default()
        .split(';')
        .next()
        .unwrap_or_default()
        .trim();
    let mut output = SanitizedOutput::new(privacy, key);
    if mime.eq_ignore_ascii_case("application/json") {
        output.raw = read_json_completion(response, true)
            .await
            .map_err(provider_error)?;
    } else if mime.eq_ignore_ascii_case("text/event-stream") {
        let mut decoder = Decoder::default();
        let mut received = 0;
        while let Some(chunk) = response
            .chunk()
            .await
            .map_err(|_| provider_error("Could not read model stream"))?
        {
            if chunk.len() > MAX_RESPONSE - received {
                return Err(provider_error(
                    "Loopback model stream exceeds the size limit",
                ));
            }
            received += chunk.len();
            for event in decoder.feed(&chunk).map_err(provider_error)? {
                if let ModelEvent::Text(text) = event {
                    output.raw.push_str(&text);
                    if let Some(prefix) = output.publish_lines() {
                        emit(events, json!({"type": "delta", "content": prefix})).await?;
                    }
                }
            }
            if decoder.complete() {
                break;
            }
        }
        if !decoder.complete() {
            return Err(provider_error(
                "Loopback model stream ended before completion",
            ));
        }
    } else {
        return Err(provider_error(
            "Loopback model returned an unsupported response type",
        ));
    }
    let (full, published) = output.finish()?;
    if let Some(tail) = full.get(published..).filter(|tail| !tail.is_empty()) {
        emit(events, json!({"type": "delta", "content": tail})).await?;
    }
    Ok(full)
}

static MULTILINE_SECRET: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?i)\b(?:bearer|password|passwd|pwd|secret|api_key|access_token)\b")
        .expect("valid report credential label pattern")
});

struct SanitizedOutput<'a> {
    privacy: &'a PrivacyGuard,
    key: &'a str,
    raw: String,
    published: String,
    next_line: usize,
    deferred: bool,
}

impl<'a> SanitizedOutput<'a> {
    fn new(privacy: &'a PrivacyGuard, key: &'a str) -> Self {
        Self {
            privacy,
            key,
            raw: String::new(),
            published: String::new(),
            next_line: 0,
            deferred: privacy.has_custom_redactions(),
        }
    }

    fn publish_lines(&mut self) -> Option<String> {
        if self.deferred {
            return None;
        }
        let pending = &self.raw[self.next_line..];
        let end = pending.rfind('\n')? + 1;
        let mut safe_end = 0;
        for line in pending[..end].split_inclusive('\n') {
            if MULTILINE_SECRET.is_match(line) {
                // Built-in credential rules can span lines, and custom rules can span the full response.
                self.deferred = true;
                break;
            }
            safe_end += line.len();
        }
        let sanitized = redact(self.privacy, self.key, &pending[..safe_end]);
        self.next_line += safe_end;
        self.published.push_str(&sanitized);
        (!sanitized.is_empty()).then_some(sanitized)
    }

    fn finish(self) -> Result<(String, usize), StreamError> {
        let full = redact(self.privacy, self.key, &self.raw);
        if full.trim().is_empty() || full.len() > MAX_RESPONSE {
            return Err(provider_error(
                "Loopback model returned no usable report content or exceeded the size limit",
            ));
        }
        if !full.starts_with(&self.published) {
            return Err(provider_error(
                "Could not safely complete report stream redaction",
            ));
        }
        Ok((full, self.published.len()))
    }
}
