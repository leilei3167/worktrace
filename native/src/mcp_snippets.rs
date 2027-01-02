use std::path::Path;

use axum::extract::State;
use axum::http::StatusCode;
use axum::routing::{get, post};
use axum::{Json, Router};
use serde_json::{Map, Value, json};

pub fn routes(authority: &str, exe: &Path, data_dir: &Path) -> Router {
    Router::new()
        .route("/api/mcp-snippets", get(snippets))
        .route("/api/mcp/auto-setup", post(setup_unavailable))
        .with_state(build(authority, exe, data_dir))
}

async fn snippets(State(body): State<Value>) -> Json<Value> {
    Json(body)
}

async fn setup_unavailable() -> (StatusCode, Json<Value>) {
    (
        StatusCode::CONFLICT,
        Json(
            json!({"detail": "The isolated Rust runtime does not scan or configure local MCP clients"}),
        ),
    )
}

fn build(authority: &str, exe: &Path, data_dir: &Path) -> Value {
    let url = format!("http://{authority}/mcp");
    let exe = exe.to_string_lossy();
    let data_dir = data_dir.to_string_lossy();
    let http = json!({"mcpServers": {"worktrace": {"type": "http", "url": url}}});
    let stdio = json!({"mcpServers": {"worktrace": {
        "command": exe, "args": ["--mcp-stdio", "--data-dir", data_dir],
        "env": {"WORKTRACE_DATA_DIR": data_dir},
    }}});
    let clients = [
        ("agy", "Antigravity (agy)"),
        ("codex", "Codex"),
        ("dsh", "DSH"),
        ("claude_desktop", "Claude Desktop"),
    ]
    .into_iter()
    .map(|(key, label)| {
        (
            key.into(),
            json!({"label": label, "streamable_http": http, "stdio": stdio}),
        )
    })
    .collect::<Map<String, Value>>();
    let lark_package = "@larksuiteoapi/lark-mcp";
    json!({
        "auto_setup_available": false,
        "http_url": url,
        "stdio_command": format!("\"{exe}\" --mcp-stdio --data-dir \"{data_dir}\""),
        "clients": clients,
        "lark_mcp": {
            "package": lark_package,
            "description": "飞书官方 MCP 服务，可与 WorkTrace 联合接入同一客户端，用于实时查询云文档、多维表格、日历与发送消息。",
            "config": {"mcpServers": {"lark-mcp": {
                "command": "npx", "args": ["-y", lark_package, "mcp", "-a", "<FEISHU_APP_ID>", "-s", "<FEISHU_APP_SECRET>"],
            }}},
        },
    })
}
