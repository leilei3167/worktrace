use std::sync::Arc;
use std::time::Duration;

use axum::{Extension, Json};
use serde_json::{Value, json};

use super::{LegacyConfig, ModelPolicy, RemoteModelAccess, WriteLease, read_model_json};

const RESPONSE_LIMIT: usize = 16 * 1024;

enum Unavailable {
    Disabled,
    Config,
}

fn check_policy(lease: &WriteLease, remote: RemoteModelAccess) -> Result<ModelPolicy, Unavailable> {
    let config =
        LegacyConfig::from_directory(lease.data_directory()).map_err(|_| Unavailable::Config)?;
    if !config
        .report_model()
        .map_err(|_| Unavailable::Config)?
        .enabled
    {
        return Err(Unavailable::Disabled);
    }
    ModelPolicy::from_config(&config, remote).map_err(|_| Unavailable::Config)
}

pub(crate) async fn test_connection(
    Extension(lease): Extension<Arc<WriteLease>>,
    Extension(remote): Extension<RemoteModelAccess>,
) -> Json<Value> {
    let endpoint = match tokio::task::spawn_blocking(move || check_policy(&lease, remote)).await {
        Ok(Ok(policy)) => policy.endpoint,
        Ok(Err(Unavailable::Disabled)) => {
            return Json(json!({
                "ok": false, "status": "disabled", "base_url": "", "model": "", "message": "模型未启用",
            }));
        }
        _ => {
            return Json(json!({
                "ok": false, "status": "not_configured", "base_url": "", "model": "",
                "message": remote.endpoint_hint(),
            }));
        }
    };
    let body = json!({
        "model": endpoint.model,
        "messages": [{"role": "user", "content": "Reply with OK."}],
        "max_tokens": 5,
        "temperature": 0,
    });
    let base_url = endpoint.url.origin().ascii_serialization();
    let base_url = if !endpoint.key.is_empty() && base_url.contains(&endpoint.key) {
        String::new()
    } else {
        base_url
    };
    let response = match endpoint
        .send(&body, Duration::from_secs(15), RESPONSE_LIMIT)
        .await
    {
        Ok(response) => read_model_json(response, RESPONSE_LIMIT).await.ok(),
        Err(_) => None,
    };
    if let Some(response) = response.filter(|value| value["error"].is_null())
        && let Some(reply) = response["choices"][0]["message"]["content"]
            .as_str()
            .map(str::trim)
        && !reply.is_empty()
    {
        // Only acknowledge the fixed ping; arbitrary upstream text never crosses this endpoint.
        let ack = if reply.eq_ignore_ascii_case("OK") {
            "OK"
        } else {
            ""
        };
        return Json(
            json!({"ok": true, "status": "connected", "model": endpoint.model,
            "base_url": base_url, "reply": ack}),
        );
    }
    Json(
        json!({"ok": false, "status": "error", "model": endpoint.model,
        "base_url": base_url, "error": "模型连接失败或服务返回了无效响应"}),
    )
}
