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
mod collection;
mod config;
mod console;
mod dashboard;
mod data_maintenance;
mod detail;
mod git_import;
mod git_watch;
mod heartbeat;
mod history;
mod library;
mod local_paths;
mod mcp;
mod mcp_snippets;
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
mod update_lab;
#[cfg(windows)]
mod update_stage;
mod window_gate;
mod work_cards;
mod work_summary;

#[derive(Parser)]
#[command(name = "WorkTrace", version, about = "WorkTrace native candidate")]
#[command(group(ArgGroup::new("mode").required(true).args(["headless", "tray", "mcp_stdio", "init_copy", "import_git", "import_codex_jsonl", "clone_copy", "stage_update", "init_update_lab", "switch_update_lab", "recover_update_lab"])))]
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
    #[arg(long, value_name = "REPOSITORY", requires_all = ["headless", "write_copy"], conflicts_with_all = ["tray", "mcp_stdio", "init_copy", "clone_copy", "import_git", "import_codex_jsonl", "stage_update", "init_update_lab", "switch_update_lab", "recover_update_lab"], help = "Periodically collect commits from one explicit local repository into the isolated copy")]
    watch_git: Option<PathBuf>,
    #[arg(long, value_name = "ROLLOUT_JSONL", requires = "write_copy")]
    import_codex_jsonl: Option<PathBuf>,
    #[arg(long, required_unless_present_any = ["stage_update", "init_update_lab", "switch_update_lab", "recover_update_lab"])]
    data_dir: Option<PathBuf>,
    #[arg(long, conflicts_with_all = ["mcp_stdio", "init_copy", "import_git", "import_codex_jsonl", "clone_copy"])]
    port: Option<u16>,
    #[arg(long, requires = "headless", value_parser = window_gate::parse_allowed_process)]
    capture_process: Vec<String>,
    #[arg(long, conflicts_with_all = ["mcp_stdio", "init_copy", "clone_copy"])]
    write_copy: bool,
    #[arg(long, requires_all = ["headless", "write_copy"], help = "Allow isolated reports to use an explicitly configured HTTPS model")]
    allow_remote_model: bool,
    #[cfg(windows)]
    #[arg(long, requires_all = ["headless", "write_copy"], conflicts_with_all = ["capture_process", "watch_git"], help = "Enable scheduled reports on the isolated copy")]
    auto_daily_report: bool,
    #[arg(long, value_name = "ZIP", requires_all = ["stage_dir", "expected_sha256"], conflicts_with_all = ["data_dir", "port", "capture_process", "write_copy"], help = "Verify and stage a local Windows update ZIP without installing it")]
    stage_update: Option<PathBuf>,
    #[arg(long, requires = "stage_update", value_name = "NEW_TEMP_DIRECTORY")]
    stage_dir: Option<PathBuf>,
    #[arg(long, value_name = "HEX")]
    expected_sha256: Option<String>,
    #[arg(long, value_name = "NEW_TEMP_DIRECTORY", requires_all = ["baseline_zip", "expected_sha256", "data_copy"], conflicts_with_all = ["data_dir", "port", "capture_process", "write_copy", "stage_dir", "candidate_zip", "expected_version"], help = "Create a disposable Windows update lab")]
    init_update_lab: Option<PathBuf>,
    #[arg(long, value_name = "LAB_DIRECTORY", requires_all = ["candidate_zip", "expected_sha256", "expected_version"], conflicts_with_all = ["data_dir", "port", "capture_process", "write_copy", "stage_dir", "baseline_zip", "data_copy"], help = "Rehearse an offline candidate switch in a disposable update lab")]
    switch_update_lab: Option<PathBuf>,
    #[arg(long, value_name = "LAB_DIRECTORY", conflicts_with_all = ["data_dir", "port", "capture_process", "write_copy", "stage_dir", "expected_sha256", "baseline_zip", "data_copy", "candidate_zip", "expected_version"], help = "Restore the baseline after an interrupted isolated switch")]
    recover_update_lab: Option<PathBuf>,
    #[arg(long, requires = "init_update_lab", value_name = "ZIP")]
    baseline_zip: Option<PathBuf>,
    #[arg(
        long,
        requires = "init_update_lab",
        value_name = "STOPPED_TEMP_DATA_COPY"
    )]
    data_copy: Option<PathBuf>,
    #[arg(long, requires = "switch_update_lab", value_name = "ZIP")]
    candidate_zip: Option<PathBuf>,
    #[arg(long, requires = "switch_update_lab", value_name = "VERSION")]
    expected_version: Option<String>,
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
    #[cfg(windows)]
    if args.auto_daily_report
        && (!args.headless
            || !args.write_copy
            || !args.capture_process.is_empty()
            || args.watch_git.is_some())
    {
        return Err(io::Error::other(
            "--auto-daily-report requires --headless and --write-copy without capture options",
        ));
    }
    if args.watch_git.is_some() && (!args.headless || !args.write_copy) {
        return Err(io::Error::other(
            "--watch-git requires --headless and --write-copy",
        ));
    }
    if let Some(root) = &args.recover_update_lab {
        #[cfg(windows)]
        {
            let state = update_lab::recover(root)?;
            println!("{}", serde_json::to_string(&state)?);
            return Ok(());
        }
        #[cfg(not(windows))]
        {
            let _ = root;
            return Err(io::Error::new(
                io::ErrorKind::Unsupported,
                "The update lab is available only on Windows",
            ));
        }
    }
    if args.init_update_lab.is_some() || args.switch_update_lab.is_some() {
        #[cfg(windows)]
        {
            let sha = required(args.expected_sha256.as_deref(), "--expected-sha256")?;
            let state = if let Some(root) = &args.init_update_lab {
                update_lab::init(
                    root,
                    required(args.baseline_zip.as_deref(), "--baseline-zip")?,
                    sha,
                    required(args.data_copy.as_deref(), "--data-copy")?,
                )?
            } else {
                update_lab::switch(
                    required(args.switch_update_lab.as_deref(), "--switch-update-lab")?,
                    required(args.candidate_zip.as_deref(), "--candidate-zip")?,
                    sha,
                    required(args.expected_version.as_deref(), "--expected-version")?,
                )
                .await?
            };
            println!("{}", serde_json::to_string(&state)?);
            return Ok(());
        }
        #[cfg(not(windows))]
        return Err(io::Error::new(
            io::ErrorKind::Unsupported,
            "The update lab is available only on Windows",
        ));
    }
    if args.baseline_zip.is_some()
        || args.data_copy.is_some()
        || args.candidate_zip.is_some()
        || args.expected_version.is_some()
    {
        return Err(io::Error::other(
            "Lab options require an explicit update lab command",
        ));
    }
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
    let settings_lease =
        if args.write_copy && args.capture_process.is_empty() && args.watch_git.is_none() {
            write_lease.clone()
        } else {
            None
        };
    let git_options = args
        .watch_git
        .as_deref()
        .map(|repo| {
            let settings = config::LegacyConfig::from_directory(&data_dir)?;
            let policy = settings.git_policy()?;
            let repo = git_import::validate_work_tree(repo)?;
            Ok::<_, io::Error>((repo, policy))
        })
        .transpose()?;
    let pause = capture::SharedPause::default();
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
        let (capture, task) = capture::WindowCapture::start(
            writer,
            lease,
            args.capture_process,
            policy,
            pause.clone(),
        );
        (Some(capture), Some(task))
    };
    let (git, git_task) = if let Some((repo, policy)) = git_options {
        let lease = write_lease
            .clone()
            .expect("Git watch requires its write lease");
        let (git, task) = git_watch::GitWatch::start(repo, lease, policy, pause.clone());
        (Some(git), Some(task))
    } else {
        (None, None)
    };
    let collection = collection::Collection {
        pause,
        window: capture,
        git,
    };
    let write_routes = write_lease.filter(|_| args.write_copy);
    #[cfg(windows)]
    let mut auto_report_break = if args.auto_daily_report {
        Some(tokio::signal::windows::ctrl_break()?)
    } else {
        None
    };
    let remote_model = model_report::RemoteModelAccess(args.allow_remote_model);
    #[cfg(windows)]
    let scheduler = if args.auto_daily_report {
        let lease = write_routes
            .clone()
            .ok_or_else(|| io::Error::other("Scheduled reports require an isolated write copy"))?;
        Some(model_report::scheduled::Scheduler::start(
            db.clone(),
            lease,
            remote_model,
        ))
    } else {
        None
    };
    #[cfg(windows)]
    let auto_report_stop = scheduler
        .as_ref()
        .map(model_report::scheduled::Scheduler::stop_signal);
    let app = Router::new()
        .merge(service::routes(
            db.clone(),
            collection.clone(),
            write_routes.clone(),
        ))
        .merge(report_http::routes(
            db.clone(),
            write_routes.clone(),
            remote_model,
        ))
        .merge(data_maintenance::routes(write_routes.clone()))
        .merge(library::routes(db.clone()))
        .merge(ai_sources::routes(db.clone()))
        .merge(memory::routes(db.clone(), write_routes.clone()))
        .merge(detail::routes(db.clone()))
        .merge(timeline::routes(db.clone()))
        .merge(work_cards::routes(db.clone(), write_routes))
        .merge(onboarding::routes(db.clone(), settings_lease.clone()))
        .merge(mcp_snippets::routes(
            &authority,
            &env::current_exe()?,
            &data_dir,
        ))
        .merge(settings_http::routes(data_dir, settings_lease))
        .merge(mcp::router(db, collection))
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
        .with_graceful_shutdown(async move {
            #[cfg(windows)]
            if let Some(signal) = auto_report_break.as_mut() {
                tokio::select! {
                    _ = tokio::signal::ctrl_c() => {},
                    _ = signal.recv() => {},
                }
                if let Some(stop) = auto_report_stop {
                    stop.send_replace(true);
                }
                return;
            }
            let _ = tokio::signal::ctrl_c().await;
        })
        .await;
    #[cfg(windows)]
    if let Some(scheduler) = scheduler {
        scheduler.shutdown().await;
    }
    let tasks = [sampler, git_task];
    for task in tasks.iter().flatten() {
        task.abort();
    }
    for task in tasks.into_iter().flatten() {
        let _ = task.await;
    }
    result
}

#[cfg(windows)]
fn required<'a, T>(value: Option<&'a T>, name: &str) -> io::Result<&'a T>
where
    T: ?Sized,
{
    value.ok_or_else(|| io::Error::other(format!("{name} is required")))
}
