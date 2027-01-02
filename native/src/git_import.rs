use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::time::Duration;
use std::{env, fs, io};

use chrono::{DateTime, Local, SecondsFormat};
use rusqlite::{Connection, TransactionBehavior, params};
use serde_json::json;
use tokio::{io::AsyncReadExt, process::Command, time::timeout};

use crate::{config::LegacyConfig, privacy::PrivacyGuard, storage::WriteLease};

const OUTPUT_LIMIT: u64 = 2 * 1024 * 1024;
const METADATA_ENTRY_LIMIT: usize = 250_000;
const MAX_COMMITS: usize = 50;
const LOG_FORMAT: &str = "--format=tformat:%H%x00%an%x00%aI%x00%D%x00%s";

pub async fn run(repo: &Path, lease: &WriteLease, settings: &LegacyConfig) -> io::Result<usize> {
    let filters = settings.git_author_filters()?;
    let privacy = settings.privacy_guard()?;
    let git = LocalGit::open(repo).await?;
    let branch = git.output(&["rev-parse", "--abbrev-ref", "HEAD"]).await?;
    let branch = String::from_utf8_lossy(&branch);
    let branch = privacy.redact(branch.trim());
    let args: Vec<_> = filters
        .iter()
        .map(|author| format!("--author={author}"))
        .collect();
    let max_count = format!("--max-count={MAX_COMMITS}");
    let mut log = vec![
        "log",
        &max_count,
        "--no-color",
        "--no-notes",
        "--no-show-signature",
        "--no-ext-diff",
        "--no-textconv",
        "--no-use-mailmap",
        "--decorate=short",
        "--encoding=UTF-8",
        "-z",
        LOG_FORMAT,
    ];
    log.extend(args.iter().map(String::as_str));
    log.extend(["HEAD", "--"]);
    let history = git.output(&log).await?;
    let commits = parse_history(&history, &privacy)?;
    let repo = privacy.redact(&git.work_tree);
    let result = lease
        .connect()
        .and_then(|mut db| write(&mut db, &repo, &branch, &commits));
    result.map_err(|_| {
        io::Error::other("Cannot write Git history and search index to the isolated copy")
    })
}

struct LocalGit {
    exe: PathBuf,
    work_tree: String,
    git_dir: PathBuf,
}

impl LocalGit {
    async fn open(path: &Path) -> io::Result<Self> {
        let work_tree = local_absolute_path(path)?;
        let git_dir = work_tree.join(".git");
        if !regular_metadata(&git_dir).is_ok_and(|info| info.is_dir()) {
            return Err(io::Error::other(
                "Specify the root of a local Git working tree with its own .git directory",
            ));
        }
        for required in ["config", "HEAD", "objects"] {
            regular_metadata(&git_dir.join(required))?;
        }
        validate_metadata_tree(&git_dir)?;
        for name in [
            "commondir",
            "config.worktree",
            "objects/info/alternates",
            "objects/info/http-alternates",
            "info/grafts",
        ] {
            match fs::symlink_metadata(git_dir.join(name)) {
                Err(error) if error.kind() == io::ErrorKind::NotFound => (),
                _ => {
                    return Err(io::Error::other(
                        "External or shared Git metadata is not supported",
                    ));
                }
            }
        }
        let exe = git_executable(&work_tree)?;
        let git = Self {
            exe,
            work_tree: portable_path(&work_tree)?,
            git_dir,
        };
        let config_path = portable_path(&git.git_dir.join("config"))?;
        let config = git
            .output(&[
                "config",
                "--no-includes",
                "--file",
                &config_path,
                "--null",
                "--name-only",
                "--list",
            ])
            .await?;
        if config.split(|byte| *byte == 0).any(|name| {
            name.starts_with(b"include.")
                || name.starts_with(b"includeif.")
                || name.eq_ignore_ascii_case(b"extensions.worktreeconfig")
                || name.eq_ignore_ascii_case(b"extensions.partialclone")
                || (name.starts_with(b"remote.") && name.ends_with(b".promisor"))
        }) {
            return Err(io::Error::other(
                "Git repositories with included configuration or partial history are not supported",
            ));
        }
        Ok(git)
    }

    async fn output(&self, args: &[&str]) -> io::Result<Vec<u8>> {
        let mut command = Command::new(&self.exe);
        // Inherited Git options could redirect reads, enable helpers or override offline restrictions.
        for (key, _) in env::vars_os() {
            if key
                .to_string_lossy()
                .to_ascii_uppercase()
                .starts_with("GIT_")
            {
                command.env_remove(key);
            }
        }
        #[cfg(windows)]
        command.creation_flags(windows_sys::Win32::System::Threading::CREATE_NO_WINDOW);
        let executable_directory = self
            .exe
            .parent()
            .expect("Git executable has an absolute path");
        let mut child = command
            .current_dir(executable_directory)
            .env("PATH", executable_directory)
            .env("GIT_CONFIG_NOSYSTEM", "1")
            .env(
                "GIT_CONFIG_GLOBAL",
                if cfg!(windows) { "NUL" } else { "/dev/null" },
            )
            .env("GIT_ALLOW_PROTOCOL", "")
            .env("GIT_NO_LAZY_FETCH", "1")
            .env("GIT_TERMINAL_PROMPT", "0")
            .args([
                "--no-pager",
                "--no-optional-locks",
                "--no-replace-objects",
                "-c",
                "core.fsmonitor=false",
                "--git-dir",
            ])
            .arg(portable_path(&self.git_dir)?)
            .args(["--work-tree", &self.work_tree])
            .args(args)
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .kill_on_drop(true)
            .spawn()
            .map_err(|_| io::Error::other("Cannot start the installed Git executable"))?;
        let stdout = child.stdout.take().expect("Git stdout is piped");
        timeout(Duration::from_secs(10), async {
            let mut output = Vec::new();
            stdout
                .take(OUTPUT_LIMIT + 1)
                .read_to_end(&mut output)
                .await?;
            if output.len() as u64 > OUTPUT_LIMIT {
                return Err(io::Error::other(
                    "Git history exceeded the import output limit",
                ));
            }
            if !child.wait().await?.success() {
                return Err(io::Error::other(
                    "Git could not read history or configuration in the selected repository",
                ));
            }
            Ok(output)
        })
        .await
        .map_err(|_| {
            io::Error::new(
                io::ErrorKind::TimedOut,
                "Git import exceeded the command time limit",
            )
        })?
    }
}

fn local_absolute_path(path: &Path) -> io::Result<PathBuf> {
    let path = std::path::absolute(path)?;
    #[cfg(windows)]
    {
        use std::path::{Component, Prefix};
        use windows_sys::Win32::Storage::FileSystem::GetDriveTypeW;

        let Some(Component::Prefix(prefix)) = path.components().next() else {
            return Err(io::Error::other("Git import requires a local drive path"));
        };
        let drive = match prefix.kind() {
            Prefix::Disk(drive) | Prefix::VerbatimDisk(drive) => drive,
            _ => return Err(io::Error::other("Git import requires a local drive path")),
        };
        const DRIVE_REMOTE: u32 = 4;
        let root = [u16::from(drive), u16::from(b':'), 0x5c, 0];
        if unsafe { GetDriveTypeW(root.as_ptr()) } == DRIVE_REMOTE {
            return Err(io::Error::other("Git import requires a local drive path"));
        }
    }
    let parents: Vec<_> = path.ancestors().collect();
    for parent in parents.into_iter().rev() {
        regular_metadata(parent)?;
    }
    path.canonicalize()
}

fn regular_metadata(path: &Path) -> io::Result<fs::Metadata> {
    let metadata = fs::symlink_metadata(path)?;
    check_local_metadata(&metadata)?;
    Ok(metadata)
}

fn check_local_metadata(metadata: &fs::Metadata) -> io::Result<()> {
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        use windows_sys::Win32::Storage::FileSystem::FILE_ATTRIBUTE_REPARSE_POINT;

        if metadata.file_attributes() & FILE_ATTRIBUTE_REPARSE_POINT != 0 {
            return Err(io::Error::other(
                "Git import does not follow repository links",
            ));
        }
    }
    if !metadata.is_dir() && !metadata.is_file() {
        return Err(io::Error::other(
            "Git import requires regular repository files and directories",
        ));
    }
    Ok(())
}

fn validate_metadata_tree(git_dir: &Path) -> io::Result<()> {
    // Verify the selected repository's version data without walking working files.
    let mut pending = vec![git_dir.to_path_buf()];
    let pack = git_dir.join("objects").join("pack");
    let mut checked = 0;
    while let Some(directory) = pending.pop() {
        for entry in directory.read_dir()? {
            let entry = entry?;
            checked += 1;
            if checked > METADATA_ENTRY_LIMIT {
                return Err(io::Error::other(
                    "Git repository has too many metadata entries for offline import",
                ));
            }
            let metadata = entry.metadata()?;
            check_local_metadata(&metadata)?;
            let path = entry.path();
            if directory == pack
                && path
                    .extension()
                    .is_some_and(|ext| ext.eq_ignore_ascii_case("promisor"))
            {
                return Err(io::Error::other(
                    "Git repositories with partial history are not supported",
                ));
            }
            if metadata.is_dir()
                && (directory != git_dir
                    || ["objects", "refs", "reftable", "info"]
                        .iter()
                        .any(|name| entry.file_name().eq_ignore_ascii_case(name)))
            {
                pending.push(path);
            }
        }
    }
    Ok(())
}

fn portable_path(path: &Path) -> io::Result<String> {
    let name = path
        .to_str()
        .ok_or_else(|| io::Error::other("Git path must be Unicode"))?;
    #[cfg(windows)]
    let name = if matches!(path.components().next(), Some(std::path::Component::Prefix(prefix))
            if matches!(prefix.kind(), std::path::Prefix::VerbatimDisk(_)))
    {
        &name[4..]
    } else {
        name
    };
    Ok(name.to_owned())
}

fn git_executable(repo: &Path) -> io::Result<PathBuf> {
    let git = if cfg!(windows) { "git.exe" } else { "git" };
    let path = env::var_os("PATH").unwrap_or_default();
    env::split_paths(&path)
        .filter(|entry| entry.is_absolute())
        .filter_map(|entry| local_absolute_path(&entry.join(git)).ok())
        .find(|path| {
            path.is_file()
                && !path.ancestors().any(|ancestor| {
                    ancestor
                        .to_string_lossy()
                        .eq_ignore_ascii_case(&repo.to_string_lossy())
                })
        })
        .ok_or_else(|| {
            io::Error::new(
                io::ErrorKind::NotFound,
                "An installed Git executable is required on PATH",
            )
        })
}

struct Commit {
    hash: String,
    timestamp: String,
    author: String,
    title: String,
    refs: String,
}

fn parse_history(output: &[u8], privacy: &PrivacyGuard) -> io::Result<Vec<Commit>> {
    if output.is_empty() {
        return Ok(Vec::new());
    }
    let invalid = || io::Error::new(io::ErrorKind::InvalidData, "Invalid Git history output");
    let output = output.strip_suffix(&[0]).ok_or_else(invalid)?;
    let output = String::from_utf8_lossy(output);
    let fields: Vec<_> = output.split('\0').collect();
    let (commits, remainder) = fields.as_chunks::<5>();
    if !remainder.is_empty() || commits.len() > MAX_COMMITS {
        return Err(invalid());
    }
    commits
        .iter()
        .map(|[hash, author, date, refs, subject]| {
            if !matches!(hash.len(), 40 | 64) || !hash.bytes().all(|byte| byte.is_ascii_hexdigit())
            {
                return Err(invalid());
            }
            let date = DateTime::parse_from_rfc3339(date).map_err(|_| invalid())?;
            Ok(Commit {
                hash: (*hash).to_owned(),
                timestamp: date
                    .with_timezone(&Local)
                    .to_rfc3339_opts(SecondsFormat::Secs, false),
                author: privacy.redact(author.trim()).into_owned(),
                title: privacy.redact(subject.trim()).into_owned(),
                refs: privacy.redact(refs.trim()).into_owned(),
            })
        })
        .collect()
}

fn write(
    db: &mut Connection,
    repo: &str,
    branch: &str,
    commits: &[Commit],
) -> rusqlite::Result<usize> {
    let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let mut inserted = 0;
    for commit in commits {
        let rows = tx.execute(
            "INSERT INTO git_and_file_events
                 (timestamp, event_type, repo_or_root, branch, commit_hash, author, title_or_path, detail)
             SELECT ?1, 'git_commit', ?2, ?3, ?4, ?5, ?6, ?7
             WHERE NOT EXISTS (
                 SELECT 1 FROM git_and_file_events WHERE event_type = 'git_commit' AND commit_hash = ?4
             )",
            params![commit.timestamp, repo, branch, commit.hash, commit.author, commit.title, commit.refs],
        )?;
        if rows == 0 {
            continue;
        }
        let id = tx.last_insert_rowid();
        tx.execute(
            "DELETE FROM search_index WHERE source_type = 'git_file' AND source_id = ?",
            [id],
        )?;
        let title = format!("[git_commit] {}", commit.title);
        let body = format!("{repo} {branch} {}", commit.refs);
        let metadata = json!({"event_type": "git_commit", "repo_or_root": repo, "branch": branch, "commit_hash": commit.hash});
        tx.execute(
            "INSERT INTO search_index (source_type, source_id, timestamp, title, body, metadata_json)
             VALUES ('git_file', ?, ?, ?, ?, ?)",
            params![id, commit.timestamp, title.trim(), body.trim(), metadata.to_string()],
        )?;
        inserted += 1;
    }
    tx.commit()?;
    Ok(inserted)
}
