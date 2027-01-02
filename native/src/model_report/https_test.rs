use std::process::Stdio;

use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
use tokio::time::timeout;

use super::{MAX_RESPONSE, ModelEndpoint, RemoteModelAccess, ReportModelConfig, read_model_json};
use serde_json::{Value, json};
use std::{path::Path, time::Duration};

#[tokio::test]
async fn verified_https_sends_the_configured_request_only_when_the_fixture_is_trusted() {
    let repo = Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap();
    let mut process = tokio::process::Command::new("python")
        .arg("-X")
        .arg("utf8")
        .args(["-m", "scripts.smoke_native_model_https", "--fixture"])
        .current_dir(repo)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .kill_on_drop(true)
        .spawn()
        .unwrap();
    let mut messages = BufReader::new(process.stdout.take().unwrap()).lines();
    let ready = timeout(Duration::from_secs(25), messages.next_line())
        .await
        .unwrap()
        .unwrap()
        .unwrap();
    let fixture: Value = serde_json::from_str(&ready).unwrap();
    let base = fixture["base_url"].as_str().unwrap();
    let key = "synthetic-fixture-authorization";
    let config = |url: &str| ReportModelConfig {
        enabled: true,
        base_url: url.to_owned(),
        model: "synthetic-fixture-model".to_owned(),
        api_key: key.to_owned(),
    };
    assert!(ModelEndpoint::from_config(config(base), RemoteModelAccess(false)).is_none());
    assert!(
        ModelEndpoint::from_config(config("http://localhost/v1"), RemoteModelAccess(true))
            .is_none()
    );
    assert!(
        ModelEndpoint::from_config(
            config("https://localhost/v1?token=ignored"),
            RemoteModelAccess(true)
        )
        .is_none()
    );
    let endpoint = ModelEndpoint::from_config(config(base), RemoteModelAccess(true)).unwrap();
    let ping = json!({"model": "synthetic-fixture-model", "messages": [{"role": "user", "content": "Reply with OK."}]});
    assert!(
        endpoint
            .send(&ping, Duration::from_secs(6), MAX_RESPONSE)
            .await
            .is_err()
    );

    let ca_pem = std::fs::read(fixture["certificate"].as_str().unwrap()).unwrap();
    let ca = reqwest::Certificate::from_pem(&ca_pem).unwrap();
    let client = ModelEndpoint::client_builder(Duration::from_secs(6))
        .add_root_certificate(ca)
        .build()
        .unwrap();
    let response = endpoint
        .send_with_client(&client, &ping, MAX_RESPONSE)
        .await
        .unwrap();
    assert!(
        read_model_json(response, MAX_RESPONSE).await.unwrap()["choices"][0]["message"]["content"]
            .is_string()
    );

    process
        .stdin
        .take()
        .unwrap()
        .write_all(b"\n")
        .await
        .unwrap();
    let result = timeout(Duration::from_secs(5), messages.next_line())
        .await
        .unwrap()
        .unwrap()
        .unwrap();
    assert_eq!(
        serde_json::from_str::<Value>(&result).unwrap(),
        json!([["/v1/chat/completions", ping, format!("Bearer {key}")]])
    );
    assert!(
        timeout(Duration::from_secs(5), process.wait())
            .await
            .unwrap()
            .unwrap()
            .success()
    );
}
