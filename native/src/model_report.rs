use std::net::{Ipv4Addr, Ipv6Addr};
use std::sync::Arc;
use std::time::Duration;

use axum::extract::{State, rejection::JsonRejection};
use axum::http::StatusCode;
use axum::response::{IntoResponse, Response};
use axum::{Extension, Json};
use chrono::{DateTime, FixedOffset, Local, NaiveDate};
use reqwest::header::{AUTHORIZATION, HeaderValue};
use serde::Deserialize;
use serde_json::{Value, json};
use url::{Host, Url};

use crate::config::{LegacyConfig, ReportModelConfig, ReportTemplates};
use crate::history::best_daily_reports;
use crate::model_report_payload::{ModelPayload, PayloadInput, prepare, redact};
use crate::privacy::PrivacyGuard;
use crate::report_http::{ReportDates, local_timestamp, report_range};
use crate::report_writes::{ReportDraft, ReportKind, create_generated_report};
use crate::storage::{ReadDb, WriteLease};
use crate::work_summary;

pub(crate) mod connectivity;
#[cfg(all(test, windows))]
mod https_test;
#[cfg(windows)]
pub(crate) mod scheduled;
pub(crate) mod stream;

const MAX_REQUEST: usize = 64 * 1024;
const MAX_RESPONSE: usize = 256 * 1024;

#[derive(Clone, Copy)]
pub(crate) struct RemoteModelAccess(pub bool);

impl RemoteModelAccess {
    fn allows_https(self) -> bool {
        cfg!(windows) && self.0
    }

    fn endpoint_hint(self) -> &'static str {
        if self.allows_https() {
            "Enable the model and configure a loopback HTTP or verified HTTPS endpoint in Settings"
        } else {
            "Enable the model and configure a loopback HTTP endpoint in Settings"
        }
    }
}

#[derive(Default, Deserialize)]
pub(crate) struct ModelReportRequest {
    report_type: Option<String>,
    #[serde(flatten)]
    dates: ReportDates,
    style: Option<String>,
    custom_prompt: Option<String>,
    #[serde(default)]
    save_prompt: bool,
}

struct ModelEndpoint {
    url: Url,
    model: String,
    key: String,
    authorization: Option<HeaderValue>,
}

impl ModelEndpoint {
    fn from_config(config: ReportModelConfig, remote: RemoteModelAccess) -> Option<Self> {
        let base = config.base_url.trim();
        if !config.enabled || base.len() > 2048 {
            return None;
        }
        let mut url = Url::parse(base).ok()?;
        let loopback = match url.host()? {
            Host::Ipv4(host) => host == Ipv4Addr::LOCALHOST,
            Host::Ipv6(host) => host == Ipv6Addr::LOCALHOST,
            Host::Domain(_) => false,
        };
        if !(url.scheme() == "http" && loopback || url.scheme() == "https" && remote.allows_https())
            || url.port() == Some(0)
            || !url.username().is_empty()
            || url.password().is_some()
            || url.query().is_some()
            || url.fragment().is_some()
        {
            return None;
        }
        while url.path() != "/" && url.path().ends_with('/') {
            url.path_segments_mut().ok()?.pop_if_empty();
        }
        url.path_segments_mut()
            .ok()?
            .pop_if_empty()
            .extend(["chat", "completions"]);
        let key = config.api_key.trim().to_owned();
        let configured_model = config.model.trim();
        let model = if configured_model.is_empty() {
            "gpt-4o-mini"
        } else {
            configured_model
        };
        if model.len() > 128
            || !model
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"-._:/".contains(&b))
            || (!key.is_empty() && model.contains(&key))
            || key.len() > 4096
        {
            return None;
        }
        let authorization = if key.is_empty() {
            None
        } else {
            let mut header = HeaderValue::from_str(&format!("Bearer {key}")).ok()?;
            header.set_sensitive(true);
            Some(header)
        };
        Some(Self {
            url,
            model: model.to_owned(),
            key,
            authorization,
        })
    }

    async fn complete(&self, payload: &ModelPayload) -> Result<String, &'static str> {
        let response = self.request(payload, false).await?;
        let markdown = read_json_completion(response, false).await?;
        Ok(markdown.trim().to_owned())
    }

    async fn request(
        &self,
        payload: &ModelPayload,
        streaming: bool,
    ) -> Result<reqwest::Response, &'static str> {
        let mut body = json!({
            "model": self.model,
            "temperature": 0.3,
            "messages": [
                {"role": "system", "content": payload.system_prompt},
                {"role": "user", "content": payload.user_content},
            ],
        });
        if streaming {
            body["stream"] = json!(true);
        }
        self.send(
            &body,
            Duration::from_secs(if streaming { 90 } else { 60 }),
            MAX_RESPONSE,
        )
        .await
    }

    async fn send(
        &self,
        body: &Value,
        timeout: Duration,
        response_limit: usize,
    ) -> Result<reqwest::Response, &'static str> {
        let client = Self::client_builder(timeout)
            .build()
            .map_err(|_| "Could not initialize the model client")?;
        self.send_with_client(&client, body, response_limit).await
    }

    fn client_builder(timeout: Duration) -> reqwest::ClientBuilder {
        let builder = reqwest::Client::builder();
        #[cfg(windows)]
        let builder = builder.use_native_tls();
        builder
            .no_proxy()
            .redirect(reqwest::redirect::Policy::none())
            .retry(reqwest::retry::never())
            .connect_timeout(Duration::from_secs(3))
            .timeout(timeout)
    }

    async fn send_with_client(
        &self,
        client: &reqwest::Client,
        body: &Value,
        response_limit: usize,
    ) -> Result<reqwest::Response, &'static str> {
        let mut request = client.post(self.url.clone()).json(body);
        if let Some(value) = self.authorization.clone() {
            request = request.header(AUTHORIZATION, value);
        }
        let request = request
            .build()
            .map_err(|_| "Could not encode the model request")?;
        if request
            .body()
            .and_then(reqwest::Body::as_bytes)
            .is_none_or(|body| body.len() > MAX_REQUEST)
        {
            return Err("Report context exceeds the model request limit");
        }
        let response = client
            .execute(request)
            .await
            .map_err(|_| "Model connection failed")?;
        if !response.status().is_success() {
            return Err("Model rejected the request");
        }
        if response
            .content_length()
            .is_some_and(|length| length > response_limit as u64)
        {
            return Err("Model response exceeds the size limit");
        }
        Ok(response)
    }
}

async fn read_json_completion(
    response: reqwest::Response,
    require_completion: bool,
) -> Result<String, &'static str> {
    let data = read_model_json(response, MAX_RESPONSE).await?;
    let choice = &data["choices"][0];
    if require_completion
        && (data.get("error").is_some_and(|error| !error.is_null())
            || choice["finish_reason"]
                .as_str()
                .is_some_and(|reason| reason != "stop"))
    {
        return Err("Loopback model did not complete the report");
    }
    let markdown = choice["message"]["content"].as_str().unwrap_or_default();
    if markdown.trim().is_empty() {
        return Err("Loopback model returned no report content");
    }
    Ok(markdown.to_owned())
}

async fn read_model_json(
    mut response: reqwest::Response,
    limit: usize,
) -> Result<Value, &'static str> {
    let mut body = Vec::new();
    while let Some(chunk) = response
        .chunk()
        .await
        .map_err(|_| "Could not read model response")?
    {
        if chunk.len() > limit - body.len() {
            return Err("Loopback model response exceeds the size limit");
        }
        body.extend_from_slice(&chunk);
    }
    serde_json::from_slice(&body).map_err(|_| "Loopback model returned invalid JSON")
}

#[derive(Clone)]
struct Generation {
    kind: ReportKind,
    first: NaiveDate,
    last: NaiveDate,
    style: &'static str,
    prompt: String,
    now: DateTime<FixedOffset>,
}

type ReportBody = Result<Option<Json<ModelReportRequest>>, JsonRejection>;

struct RequestError(StatusCode, &'static str);

struct ModelPolicy {
    endpoint: ModelEndpoint,
    privacy: PrivacyGuard,
    templates: ReportTemplates,
}

struct Prepared {
    endpoint: ModelEndpoint,
    privacy: PrivacyGuard,
    summary: Value,
    payload: ModelPayload,
}

enum PreparationError {
    Unavailable,
    Privacy,
    Database,
}

impl ModelPolicy {
    fn load(db: &ReadDb, remote: RemoteModelAccess) -> Result<Self, PreparationError> {
        let config = LegacyConfig::from_directory(db.data_directory())
            .map_err(|_| PreparationError::Unavailable)?;
        Self::from_config(&config, remote)
    }

    fn from_config(
        config: &LegacyConfig,
        remote: RemoteModelAccess,
    ) -> Result<Self, PreparationError> {
        let endpoint = config
            .report_model()
            .ok()
            .and_then(|config| ModelEndpoint::from_config(config, remote))
            .ok_or(PreparationError::Unavailable)?;
        let templates = config
            .report_templates()
            .map_err(|_| PreparationError::Unavailable)?;
        let privacy = config
            .privacy_guard()
            .map_err(|_| PreparationError::Privacy)?;
        Ok(Self {
            endpoint,
            privacy,
            templates,
        })
    }
}

impl Generation {
    fn prepare(&self, db: &ReadDb, policy: ModelPolicy) -> Result<Prepared, PreparationError> {
        let ModelPolicy {
            endpoint,
            privacy,
            templates,
        } = policy;
        let database = |_| PreparationError::Database;
        let mut connection = db.connect().map_err(database)?;
        let snapshot = connection.transaction().map_err(database)?;
        let summary =
            work_summary::get_work_summary(&snapshot, self.first, self.last, false, self.now)
                .map_err(database)?;
        let references = if self.kind == ReportKind::Weekly {
            best_daily_reports(&snapshot, &self.first.to_string(), &self.last.to_string())
                .map_err(database)?
        } else {
            Vec::new()
        };
        let payload = prepare(
            PayloadInput {
                kind: self.kind,
                style: self.style,
                summary: &summary,
                references,
                custom_prompt: &self.prompt,
                templates,
            },
            &privacy,
            &endpoint.key,
        );
        Ok(Prepared {
            endpoint,
            privacy,
            summary,
            payload,
        })
    }
}

fn parse_generation(body: ReportBody) -> Result<Generation, RequestError> {
    let request = match body {
        Ok(request) => request.map(|Json(request)| request).unwrap_or_default(),
        Err(error) if error.status() == StatusCode::PAYLOAD_TOO_LARGE => {
            return Err(RequestError(
                StatusCode::PAYLOAD_TOO_LARGE,
                "Report request exceeds the size limit",
            ));
        }
        Err(_) => {
            return Err(RequestError(
                StatusCode::UNPROCESSABLE_ENTITY,
                "Invalid report request",
            ));
        }
    };
    if request.save_prompt {
        return Err(RequestError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Save the report template separately in Settings",
        ));
    }
    let now = Local::now().fixed_offset();
    let report_type = request.report_type.as_deref().unwrap_or_default();
    let kind = if report_type.trim().eq_ignore_ascii_case("weekly") {
        ReportKind::Weekly
    } else if request.dates.has_explicit_range() {
        ReportKind::Custom
    } else {
        ReportKind::Daily
    };
    let Some((first, last)) = report_range(&request.dates, kind, now.date_naive()) else {
        return Err(RequestError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Expected a date in YYYY-MM-DD format",
        ));
    };
    if last < first || (last - first).num_days() > 365 {
        return Err(RequestError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Report date range must span 1 to 366 days",
        ));
    }
    let prompt = request.custom_prompt.unwrap_or_default();
    if prompt.len() > 8192 {
        return Err(RequestError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Custom report prompt exceeds the size limit",
        ));
    }
    let style = if request.style.as_deref() == Some("detailed") {
        "detailed"
    } else {
        "concise"
    };
    Ok(Generation {
        kind,
        first,
        last,
        style,
        prompt,
        now,
    })
}

#[derive(Clone)]
pub(crate) struct ReportAccess(pub bool, pub RemoteModelAccess);

pub(crate) fn generation_available(db: &ReadDb, access: ReportAccess) -> bool {
    access.0 && ModelPolicy::load(db, access.1).is_ok()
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
    let (kind, first, last, style) = (
        generation.kind,
        generation.first,
        generation.last,
        generation.style,
    );
    let result = tokio::task::spawn_blocking(move || {
        generation.prepare(&db, ModelPolicy::load(&db, remote)?)
    })
    .await;
    let Prepared {
        endpoint,
        privacy,
        summary,
        payload,
    } = match result {
        Ok(Ok(prepared)) => prepared,
        Ok(Err(PreparationError::Unavailable)) => {
            return Json(json!({
                "ok": false, "llm_configured": false, "reason": "llm_not_configured",
                "message": remote.endpoint_hint(),
            }))
            .into_response();
        }
        Ok(Err(PreparationError::Privacy)) => {
            return failure(
                StatusCode::UNPROCESSABLE_ENTITY,
                "Could not apply report privacy settings",
            );
        }
        _ => {
            return failure(
                StatusCode::INTERNAL_SERVER_ERROR,
                "Could not read the isolated report context",
            );
        }
    };
    let generated = match endpoint.complete(&payload).await {
        Ok(markdown) => redact(&privacy, &endpoint.key, &markdown),
        Err(error) => return model_error(kind, first, last, &endpoint.model, error),
    };
    if generated.trim().is_empty() {
        return model_error(
            kind,
            first,
            last,
            &endpoint.model,
            "Loopback model returned no usable report content",
        );
    }
    let model = endpoint.model;
    let dates = payload.referenced_dates;
    let saved = tokio::task::spawn_blocking(move || {
        let mut connection = lease.connect()?;
        let draft = ReportDraft {
            kind,
            start_date: first,
            end_date: last,
            markdown: generated.trim(),
            source: "manual",
            style,
        };
        create_generated_report(
            &mut connection,
            draft,
            &model,
            &payload.prompt_used,
            &local_timestamp(),
        )
    })
    .await;
    let Ok(Ok(report)) = saved else {
        return failure(
            StatusCode::INTERNAL_SERVER_ERROR,
            "Could not save the generated report",
        );
    };
    let mut result = json!({
        "ok": true, "llm_configured": true, "report_type": report.report_type,
        "report_date": report.report_date, "start_date": report.start_date, "end_date": report.end_date,
        "model": report.model, "source": report.source, "markdown": report.markdown,
        "summary": summary, "saved_report_id": report.id,
    });
    if kind == ReportKind::Weekly {
        result["referenced_daily_count"] = json!(dates.len());
        result["referenced_daily_dates"] = json!(dates);
    }
    Json(result).into_response()
}

fn failure(status: StatusCode, detail: &'static str) -> Response {
    (status, Json(json!({"detail": detail}))).into_response()
}

fn model_error(
    kind: ReportKind,
    first: NaiveDate,
    last: NaiveDate,
    model: &str,
    error: &'static str,
) -> Response {
    Json(json!({"ok": false, "llm_configured": true, "report_type": kind.name(),
        "start_date": first.to_string(), "end_date": last.to_string(), "model": model, "error": error,
    })).into_response()
}
