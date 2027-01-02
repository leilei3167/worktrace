use std::fs::{self, File};
use std::io::{self, Read};
use std::net::{Ipv4Addr, SocketAddrV4};
use std::path::Path;
use std::time::Duration;

use serde::{Deserialize, Serialize};
use windows_sys::Win32::Foundation::ERROR_SHARING_VIOLATION;
use windows_sys::Win32::Storage::FileSystem::{FILE_SHARE_DELETE, FILE_SHARE_READ};

use crate::{
    settings_file,
    update_stage::{self, paths},
};

mod child;

const MAX_DATA_BYTES: u64 = 256 * 1024 * 1024;
const MAX_HEALTH_BYTES: usize = 2 * 1024 * 1024;
const HEALTH_TIMEOUT: Duration = Duration::from_secs(8);

#[derive(Clone, Copy, Deserialize, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
enum Phase {
    Initialized,
    Testing,
    Committed,
    RolledBack,
}

#[derive(Clone, Copy, Deserialize, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
enum Slot {
    Baseline,
    Candidate,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct State {
    schema_version: u32,
    phase: Phase,
    active: Slot,
    baseline_exe_sha256: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    probe_pid: Option<u32>,
}

pub fn init(
    root: &Path,
    baseline: &Path,
    expected_digest: &str,
    stopped_data: &Path,
) -> io::Result<State> {
    let _parent = paths::stage_parent(root)?;
    let _source = paths::lock_temp_directory(stopped_data)?;
    let source = paths::open_regular(&stopped_data.join("worktrace.db"), FILE_SHARE_READ)?;
    reject_sidecars(stopped_data)?;

    fs::create_dir(root)?;
    let _root = paths::lock_directory(root)?;
    let lock = root.join("lab.lock");
    File::create_new(&lock)?.sync_all()?;
    let _operation = paths::open_regular(&lock, 0)?;

    let slots = root.join("slots");
    fs::create_dir(&slots)?;
    let _slots = paths::lock_directory(&slots)?;
    let (_, inventory) =
        update_stage::stage_with_inventory(baseline, &slots.join("baseline"), expected_digest)?;

    let snapshot = root.join("snapshot");
    fs::create_dir(&snapshot)?;
    let _snapshot = paths::lock_directory(&snapshot)?;
    copy_database(source, &snapshot)?;
    reject_sidecars(stopped_data)?;

    let state = State {
        schema_version: 1,
        phase: Phase::Initialized,
        active: Slot::Baseline,
        baseline_exe_sha256: inventory.executable_digest()?.to_owned(),
        probe_pid: None,
    };
    write_state(root, &state, None)?;
    Ok(state)
}

pub async fn switch(
    root: &Path,
    package: &Path,
    expected_digest: &str,
    expected_version: &str,
) -> io::Result<State> {
    if expected_version.is_empty()
        || expected_version.len() > 80
        || !expected_version
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'-' | b'+'))
    {
        return Err(io::Error::other("Expected a candidate version string"));
    }
    let _root = paths::lock_temp_directory(root)?;
    let _operation = paths::open_regular(&root.join("lab.lock"), 0)?;
    let (mut state, previous) = read_state(root)?;
    if state.phase != Phase::Initialized || state.active != Slot::Baseline {
        return Err(io::Error::other(
            "The lab is not ready for its first candidate",
        ));
    }
    let slots = root.join("slots");
    let _slots = paths::lock_directory(&slots)?;
    let _baseline = hold_baseline(&slots, &state.baseline_exe_sha256)?;
    let candidate = slots.join("candidate");
    let (_, inventory) = update_stage::stage_with_inventory(package, &candidate, expected_digest)?;
    let _candidate = paths::lock_directory(&candidate)?;
    let payload = candidate.join("payload");
    let _payload = inventory.verify_and_hold(&payload)?;

    let snapshot = root.join("snapshot");
    let _snapshot = paths::lock_directory(&snapshot)?;
    let probe_data = root.join("probe-data");
    fs::create_dir(&probe_data)?;
    let _probe_data = paths::lock_directory(&probe_data)?;
    copy_database(
        paths::open_regular(&snapshot.join("worktrace.db"), FILE_SHARE_READ)?,
        &probe_data,
    )?;

    let probe_work = root.join("probe-work");
    fs::create_dir(&probe_work)?;
    let _probe_work = paths::lock_directory(&probe_work)?;
    File::create_new(probe_work.join("stdin.empty"))?;
    // Readers must not treat Testing as a committed slot selection.
    state.phase = Phase::Testing;
    state.active = Slot::Candidate;
    write_state(root, &state, Some(previous))?;
    let result = match child::Child::start(&payload.join("WorkTrace.exe"), &probe_data, &probe_work)
    {
        Ok(mut child) => {
            state.probe_pid = Some(child.id());
            let (_, previous) = read_state(root)?;
            write_state(root, &state, Some(previous))?;
            let result = tokio::select! {
                result = tokio::time::timeout(HEALTH_TIMEOUT, health(&mut child, expected_version)) => {
                    result.unwrap_or_else(|_| Err(io::Error::other("Timed out waiting for the isolated candidate")))
                }
                _ = tokio::signal::ctrl_c() => Err(io::Error::other("The isolated candidate check was interrupted")),
            };
            child.stop()?;
            result
        }
        Err(error) => Err(error),
    };
    let (_, previous) = read_state(root)?;
    state.probe_pid = None;
    if result.is_ok() {
        state.phase = Phase::Committed;
    } else {
        restore_baseline(&mut state);
    }
    write_state(root, &state, Some(previous))?;
    result?;
    Ok(state)
}

pub fn recover(root: &Path) -> io::Result<State> {
    let _root = paths::lock_temp_directory(root)?;
    let _operation = paths::open_regular(&root.join("lab.lock"), 0)?;
    let (mut state, previous) = read_state(root)?;
    if state.phase == Phase::Testing {
        let slots = root.join("slots");
        let _slots = paths::lock_directory(&slots)?;
        let _baseline = hold_baseline(&slots, &state.baseline_exe_sha256)?;
        restore_baseline(&mut state);
        write_state(root, &state, Some(previous))?;
    }
    Ok(state)
}

fn restore_baseline(state: &mut State) {
    state.phase = Phase::RolledBack;
    state.active = Slot::Baseline;
    state.probe_pid = None;
}

fn hold_baseline(slots: &Path, expected: &str) -> io::Result<[File; 3]> {
    let baseline = slots.join("baseline");
    let payload = baseline.join("payload");
    Ok([
        paths::lock_directory(&baseline)?,
        paths::lock_directory(&payload)?,
        update_stage::verify_executable(&payload.join("WorkTrace.exe"), expected)?,
    ])
}

fn reject_sidecars(directory: &Path) -> io::Result<()> {
    for name in [
        "worktrace.db-wal",
        "worktrace.db-shm",
        "worktrace.db-journal",
    ] {
        match fs::symlink_metadata(directory.join(name)) {
            Ok(_) => {
                return Err(io::Error::other(
                    "A stopped, checkpointed database copy without sidecars is required",
                ));
            }
            Err(error) if error.kind() == io::ErrorKind::NotFound => (),
            Err(error) => return Err(error),
        }
    }
    Ok(())
}

fn copy_database(source: File, destination: &Path) -> io::Result<()> {
    if source.metadata()?.len() > MAX_DATA_BYTES {
        return Err(io::Error::other(
            "The isolated database exceeds the lab size limit",
        ));
    }
    let mut output = File::create_new(destination.join("worktrace.db"))?;
    if io::copy(&mut source.take(MAX_DATA_BYTES + 1), &mut output)? > MAX_DATA_BYTES {
        return Err(io::Error::other(
            "The isolated database exceeds the lab size limit",
        ));
    }
    output.sync_all()
}

fn read_state(root: &Path) -> io::Result<(State, File)> {
    let mut file = paths::open_regular(
        &root.join("state.json"),
        FILE_SHARE_READ | FILE_SHARE_DELETE,
    )?;
    let state: State = serde_json::from_reader((&mut file).take(4096))?;
    if state.schema_version != 1
        || !matches!(
            (state.phase, state.active),
            (Phase::Initialized | Phase::RolledBack, Slot::Baseline)
                | (Phase::Testing | Phase::Committed, Slot::Candidate)
        )
        || (state.phase != Phase::Testing && state.probe_pid.is_some())
    {
        return Err(io::Error::other(
            "The lab state is not supported or is inconsistent",
        ));
    }
    Ok((state, file))
}

fn write_state(root: &Path, state: &State, previous: Option<File>) -> io::Result<()> {
    for attempt in 0..=20 {
        let old = previous.as_ref().map(File::try_clone).transpose()?;
        let result = settings_file::replace_with(&root.join("state.json"), old, |file| {
            Ok(serde_json::to_writer(file, state)?)
        });
        if attempt == 20
            || result.as_ref().err().and_then(io::Error::raw_os_error)
                != Some(ERROR_SHARING_VIOLATION as i32)
        {
            return result;
        }
        std::thread::sleep(Duration::from_millis(10));
    }
    unreachable!("the final attempt returns its outcome")
}

#[derive(Deserialize)]
struct Readiness {
    listening: SocketAddrV4,
}

async fn health(child: &mut child::Child, expected_version: &str) -> io::Result<()> {
    let port = loop {
        if !child.running() {
            return Err(io::Error::other(
                "The isolated candidate exited before readiness",
            ));
        }
        if let Some(line) = child.readiness()? {
            let ready: Readiness = serde_json::from_slice(line)?;
            if *ready.listening.ip() != Ipv4Addr::LOCALHOST || ready.listening.port() == 0 {
                return Err(io::Error::other(
                    "Candidate health must use a bound IPv4 loopback address",
                ));
            }
            break ready.listening.port();
        }
        tokio::time::sleep(Duration::from_millis(20)).await;
    };
    let client = reqwest::Client::builder()
        .no_proxy()
        .redirect(reqwest::redirect::Policy::none())
        .retry(reqwest::retry::never())
        .timeout(Duration::from_secs(2))
        .build()
        .map_err(http_error)?;
    let url = format!("http://127.0.0.1:{port}");
    let status = health_json(&client, &format!("{url}/api/status")).await?;
    if status["runtime"] != "rust"
        || status["version"] != expected_version
        || status["mode"] != "read_only"
        || status["report_edits"] != false
    {
        return Err(io::Error::other(
            "The isolated candidate has an unexpected runtime, version or mode",
        ));
    }
    let reports = health_json(&client, &format!("{url}/api/reports?limit=1")).await?;
    if !reports["reports"].is_array() || !child.running() {
        return Err(io::Error::other(
            "The isolated candidate did not read the probe database",
        ));
    }
    Ok(())
}

async fn health_json(client: &reqwest::Client, url: &str) -> io::Result<serde_json::Value> {
    let mut response = client.get(url).send().await.map_err(http_error)?;
    if response.status() != reqwest::StatusCode::OK {
        return Err(io::Error::other(
            "The isolated health route did not return HTTP 200",
        ));
    }
    let mut bytes = Vec::new();
    while let Some(chunk) = response.chunk().await.map_err(http_error)? {
        if chunk.len() > MAX_HEALTH_BYTES.saturating_sub(bytes.len()) {
            return Err(io::Error::other(
                "The isolated health response exceeded the size limit",
            ));
        }
        bytes.extend_from_slice(&chunk);
    }
    Ok(serde_json::from_slice(&bytes)?)
}

fn http_error(_: reqwest::Error) -> io::Error {
    io::Error::other("The isolated loopback health request failed")
}
