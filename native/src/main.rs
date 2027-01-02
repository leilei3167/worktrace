use std::env;
use std::io;
use std::net::{Ipv4Addr, SocketAddrV4};
use std::path::{Path, PathBuf};

use axum::extract::{Request, State};
use axum::http::{StatusCode, header};
use axum::middleware::{self, Next};
use axum::response::{IntoResponse, Response};
use axum::routing::get;
use axum::{Json, Router};
use clap::{ArgGroup, Parser};
use serde_json::json;
use tokio::net::TcpListener;

mod console;
mod dashboard;
mod history;
mod mcp;
mod search;
mod service;
mod storage;

#[derive(Parser)]
#[command(name = "WorkTrace", version, about = "WorkTrace native candidate")]
#[command(group(ArgGroup::new("mode").required(true).args(["headless", "mcp_stdio"])))]
struct Args {
    #[arg(long, requires = "port")]
    headless: bool,
    #[arg(long)]
    mcp_stdio: bool,
    #[arg(long)]
    data_dir: PathBuf,
    #[arg(long, conflicts_with = "mcp_stdio")]
    port: Option<u16>,
}

fn isolated_data_dir(path: &Path) -> io::Result<PathBuf> {
    let path = path.canonicalize()?;
    if !path.is_dir() {
        return Err(io::Error::other("--data-dir must be an existing directory"));
    }
    let installed_dirs = [
        env::var_os("LOCALAPPDATA")
            .map(PathBuf::from)
            .map(|p| p.join("WorkTrace")),
        env::home_dir().map(|p| p.join(".local").join("share").join("WorkTrace")),
    ];
    for installed in installed_dirs.into_iter().flatten() {
        if let Ok(installed) = installed.canonicalize()
            && path.ancestors().any(|parent| {
                parent
                    .to_string_lossy()
                    .eq_ignore_ascii_case(&installed.to_string_lossy())
            })
        {
            return Err(io::Error::other(
                "The native candidate cannot open the installed data directory",
            ));
        }
    }
    Ok(path)
}

async fn require_local_authority(
    State(authority): State<String>,
    request: Request,
    next: Next,
) -> Response {
    if request
        .headers()
        .get(header::HOST)
        .and_then(|host| host.to_str().ok())
        != Some(authority.as_str())
    {
        return (StatusCode::FORBIDDEN, "Unexpected Host header").into_response();
    }
    if request.headers().get(header::ORIGIN).is_some_and(|origin| {
        origin
            .to_str()
            .ok()
            .and_then(|origin| origin.strip_prefix("http://"))
            != Some(authority.as_str())
    }) {
        return (StatusCode::FORBIDDEN, "Unexpected Origin header").into_response();
    }
    next.run(request).await
}

#[tokio::main]
async fn main() -> io::Result<()> {
    let args = Args::parse();
    let db = storage::ReadDb::in_directory(&isolated_data_dir(&args.data_dir)?)?;
    if args.mcp_stdio {
        return mcp::serve_stdio(db).await;
    }
    let port = args
        .port
        .ok_or_else(|| io::Error::other("--headless requires --port"))?;
    let listener = TcpListener::bind(SocketAddrV4::new(Ipv4Addr::LOCALHOST, port)).await?;
    let authority = listener.local_addr()?.to_string();
    let app = Router::new()
        .merge(service::routes(db.clone()))
        .merge(mcp::router(db))
        .route("/", get(console::index))
        .route("/static/ui/assets/{*name}", get(console::asset))
        .route("/api/status", get(|| async {
            Json(json!({"version": env!("CARGO_PKG_VERSION"), "runtime": "rust", "mode": "read_only"}))
        }))
        .layer(middleware::from_fn_with_state(authority.clone(), require_local_authority));

    println!("{}", json!({"listening": authority}));
    axum::serve(listener, app)
        .with_graceful_shutdown(async {
            let _ = tokio::signal::ctrl_c().await;
        })
        .await
}
