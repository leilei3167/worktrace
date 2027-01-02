use std::env;
use std::io;
use std::net::{Ipv4Addr, SocketAddrV4};
use std::path::{Path, PathBuf};
use std::sync::Arc;

use axum::Router;
use axum::extract::{Request, State};
use axum::http::{StatusCode, header};
use axum::middleware::{self, Next};
use axum::response::{IntoResponse, Response};
use axum::routing::get;
use clap::{ArgGroup, Parser};
use serde_json::json;
use tokio::net::TcpListener;

mod ai_sources;
mod capture;
mod codex_import;
mod config;
mod console;
mod dashboard;
mod data_maintenance;
mod detail;
mod git_import;
mod heartbeat;
mod history;
mod library;
mod local_paths;
mod mcp;
mod memory;
mod model_report;
mod model_report_payload;
mod onboarding;
mod platform;
mod privacy;
mod related;
mod report_context;
mod report_http;
mod report_markdown;
mod report_writes;
mod schema;
mod search;
mod service;
mod settings_file;
mod settings_http;
mod storage;
mod timeline;
#[cfg(windows)]
mod tray;
#[cfg(windows)]
mod update_stage;
mod window_gate;
mod work_cards;
mod work_summary;

#[derive(Parser)]
#[command(name = "WorkTrace", version, about = "WorkTrace native candidate")]
#[command(group(ArgGroup::new("mode").required(true).args(["headless", "tray", "mcp_stdio", "init_copy", "import_git", "import_codex_jsonl", "clone_copy", "stage_update"])))]
struct Args {
    #[arg(long, requires = "port")]
    headless: bool,
    #[arg(
        long,
        requires = "port",
        conflicts_with_all = ["capture_process", "write_copy"],
        help = "Run the isolated read-only Windows tray"
    )]
    tray: bool,
    #[arg(long)]
    mcp_stdio: bool,
    #[arg(long)]
    init_copy: bool,
    #[arg(long, value_name = "SOURCE_DIRECTORY")]
    clone_copy: Option<PathBuf>,
    #[arg(long, value_name = "REPOSITORY", requires = "write_copy")]
    import_git: Option<PathBuf>,
    #[arg(long, value_name = "ROLLOUT_JSONL", requires = "write_copy")]
    import_codex_jsonl: Option<PathBuf>,
    #[arg(long, required_unless_present = "stage_update")]
    data_dir: Option<PathBuf>,
    #[arg(long, conflicts_with_all = ["mcp_stdio", "init_copy", "import_git", "import_codex_jsonl", "clone_copy"])]
    port: Option<u16>,
    #[arg(long, requires = "headless", value_parser = window_gate::parse_allowed_process)]
    capture_process: Vec<String>,
    #[arg(long, conflicts_with_all = ["mcp_stdio", "init_copy", "clone_copy"])]
    write_copy: bool,
    #[arg(long, value_name = "ZIP", requires_all = ["stage_dir", "expected_sha256"], conflicts_with_all = ["data_dir", "port", "capture_process", "write_copy"], help = "Verify and stage a local Windows update ZIP without installing it")]
    stage_update: Option<PathBuf>,
    #[arg(long, requires = "stage_update", value_name = "NEW_TEMP_DIRECTORY")]
    stage_dir: Option<PathBuf>,
    #[arg(long, requires = "stage_update", value_name = "HEX")]
    expected_sha256: Option<String>,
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
    if let Some(zip) = args.stage_update {
        #[cfg(windows)]
        {
            let dir = args
                .stage_dir
                .as_deref()
                .ok_or_else(|| io::Error::other("--stage-dir is required"))?;
            let sha = args
                .expected_sha256
                .as_deref()
                .ok_or_else(|| io::Error::other("--expected-sha256 is required"))?;
            let receipt = update_stage::stage(&zip, dir, sha)?;
            println!("{}", serde_json::to_string(&receipt)?);
            return Ok(());
        }
        #[cfg(not(windows))]
        {
            let _ = zip;
            return Err(io::Error::new(
                io::ErrorKind::Unsupported,
                "Update staging is available only on Windows",
            ));
        }
    }
    if args.stage_dir.is_some() || args.expected_sha256.is_some() {
        return Err(io::Error::other("Stage options require --stage-update"));
    }
    if args.tray && !cfg!(windows) {
        return Err(io::Error::other(
            "The native tray is available only on Windows",
        ));
    }
    let requested_dir = args
        .data_dir
        .as_deref()
        .ok_or_else(|| io::Error::other("--data-dir is required"))?;
    let data_dir = if args.import_codex_jsonl.is_some() {
        isolated_data_dir(&codex_import::local_copy(requested_dir)?)?
    } else if args.clone_copy.is_some() {
        isolated_data_dir(&local_paths::local_absolute_path(requested_dir)?)?
    } else {
        isolated_data_dir(requested_dir)?
    };
    if args.init_copy {
        storage::initialize_copy(&data_dir)?;
        println!("Initialized an isolated WorkTrace database");
        return Ok(());
    }
    if let Some(source) = args.clone_copy {
        let directory = isolated_data_dir(&local_paths::local_absolute_path(&source)?)?;
        local_paths::regular_metadata(&directory.join("worktrace.db"))?;
        let source = storage::ReadDb::in_directory(&directory)?;
        storage::clone_copy(&source, &data_dir)?;
        println!("Cloned an isolated WorkTrace database without copying configuration");
        return Ok(());
    }
    let db = storage::ReadDb::in_directory(&data_dir)?;
    if let Some(file) = args.import_codex_jsonl {
        let lease = db.acquire_write_lease()?;
        let settings = config::LegacyConfig::from_directory(&data_dir)?;
        let result = codex_import::run(&file, &lease, &settings)?;
        println!("{}", json!(result));
        return Ok(());
    }
    if let Some(repo) = args.import_git {
        let lease = db.acquire_write_lease()?;
        let settings = config::LegacyConfig::from_directory(&data_dir)?;
        let inserted = git_import::run(&repo, &lease, &settings).await?;
        println!("{}", json!({"commits_inserted": inserted}));
        return Ok(());
    }
    if args.mcp_stdio {
        return mcp::serve_stdio(db).await;
    }
    let port = args
        .port
        .ok_or_else(|| io::Error::other("--headless and --tray require --port"))?;
    let listener = TcpListener::bind(SocketAddrV4::new(Ipv4Addr::LOCALHOST, port)).await?;
    let authority = listener.local_addr()?.to_string();
    let write_lease = (args.write_copy || !args.capture_process.is_empty())
        .then(|| db.acquire_write_lease().map(Arc::new))
        .transpose()?;
    let settings_lease = if args.write_copy && args.capture_process.is_empty() {
        write_lease.clone()
    } else {
        None
    };
    let (capture, sampler) = if args.capture_process.is_empty() {
        (None, None)
    } else {
        if !cfg!(windows) {
            return Err(io::Error::other(
                "Foreground sampling is only implemented on Windows",
            ));
        }
        let lease = write_lease
            .clone()
            .expect("capture requires its write lease");
        let policy = config::LegacyConfig::from_directory(&data_dir)?.window_policy()?;
        if !policy.enabled {
            return Err(io::Error::other(
                "Window capture is disabled in the legacy configuration",
            ));
        }
        let writer = lease
            .connect()
            .map_err(|_| io::Error::other("Cannot write the isolated database copy"))?;
        let (capture, task) =
            capture::WindowCapture::start(writer, lease, args.capture_process, policy);
        (Some(capture), Some(task))
    };
    let write_routes = write_lease.filter(|_| args.write_copy);
    let app = Router::new()
        .merge(service::routes(
            db.clone(),
            capture.clone(),
            args.write_copy,
        ))
        .merge(report_http::routes(db.clone(), write_routes.clone()))
        .merge(data_maintenance::routes(write_routes.clone()))
        .merge(library::routes(db.clone()))
        .merge(ai_sources::routes(db.clone()))
        .merge(memory::routes(db.clone(), write_routes.clone()))
        .merge(detail::routes(db.clone()))
        .merge(timeline::routes(db.clone()))
        .merge(work_cards::routes(db.clone(), write_routes))
        .merge(onboarding::routes(db.clone(), settings_lease.clone()))
        .merge(settings_http::routes(data_dir, settings_lease))
        .merge(mcp::router(db, capture))
        .route("/", get(console::index))
        .route("/static/ui/assets/{*name}", get(console::asset))
        .layer(middleware::from_fn_with_state(
            authority.clone(),
            require_local_authority,
        ));

    #[cfg(windows)]
    if args.tray {
        return tray::serve(listener, app).await;
    }
    println!("{}", json!({"listening": authority}));
    let result = axum::serve(listener, app)
        .with_graceful_shutdown(async {
            let _ = tokio::signal::ctrl_c().await;
        })
        .await;
    if let Some(task) = sampler {
        task.abort();
        let _ = task.await;
    }
    result
}
