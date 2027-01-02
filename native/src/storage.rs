use std::fs::{File, OpenOptions};
use std::io::{self, Read, Write};
use std::path::{Path, PathBuf};
use std::sync::{Mutex, MutexGuard};

use rusqlite::{Connection, OpenFlags};

const COPY_MARKER: &str = ".worktrace-native-copy";
const MARKER_CONTENT: &[u8] = b"worktrace-native-isolated-copy-v1\n";

pub fn initialize_copy(directory: &Path) -> io::Result<()> {
    if directory.read_dir()?.next().transpose()?.is_some() {
        return Err(io::Error::new(
            io::ErrorKind::AlreadyExists,
            "--init-copy requires an empty directory",
        ));
    }
    crate::schema::create_new_database(&directory.join("worktrace.db"))?;
    File::create_new(directory.join(COPY_MARKER))?.write_all(MARKER_CONTENT)
}

#[cfg(windows)]
pub fn clone_copy(source: &ReadDb, target: &Path) -> io::Result<()> {
    use rusqlite::backup::{Backup, StepResult};
    use std::{
        fs, thread,
        time::{Duration, Instant},
    };

    struct Staging(PathBuf);
    impl Drop for Staging {
        fn drop(&mut self) {
            for file in [
                "worktrace.db",
                "worktrace.db-journal",
                "worktrace.db-shm",
                "worktrace.db-wal",
                COPY_MARKER,
            ] {
                let _ = fs::remove_file(self.0.join(file));
            }
            let _ = fs::remove_dir(&self.0);
        }
    }

    if target.read_dir()?.next().transpose()?.is_some() {
        return Err(io::Error::new(
            io::ErrorKind::AlreadyExists,
            "--clone-copy requires an empty directory",
        ));
    }
    let _source_handle = hold_unlinked_database(source.path())?;
    let original = source.connect().map_err(io::Error::other)?;
    let schema: u32 = original.query_row(
        "SELECT count(*) FROM sqlite_schema WHERE type = 'table' AND name IN ('work_cards','saved_reports','app_state','search_index')",
        [], |row| row.get(0)
    ).map_err(|_| io::Error::other("Cannot read the WorkTrace database schema"))?;
    if schema != 4 {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "Source is not a supported WorkTrace database",
        ));
    }
    let staging = target.join(".worktrace-native-clone");
    fs::create_dir(&staging)?;
    let staging = Staging(staging);
    let snapshot = staging.0.join("worktrace.db");
    {
        let mut copy = Connection::open_with_flags(
            &snapshot,
            OpenFlags::SQLITE_OPEN_READ_WRITE
                | OpenFlags::SQLITE_OPEN_CREATE
                | OpenFlags::SQLITE_OPEN_NOFOLLOW,
        )
        .map_err(io::Error::other)?;
        let backup = Backup::new(&original, &mut copy).map_err(io::Error::other)?;
        let start = Instant::now();
        loop {
            match backup
                .step(128)
                .map_err(|_| io::Error::other("Could not snapshot the legacy database"))?
            {
                StepResult::Done => break,
                StepResult::Busy | StepResult::Locked => thread::sleep(Duration::from_millis(25)),
                _ => (),
            }
            if start.elapsed() >= Duration::from_secs(120) {
                return Err(io::Error::new(
                    io::ErrorKind::TimedOut,
                    "Snapshot timed out; use a stopped legacy copy",
                ));
            }
        }
    }
    File::create_new(staging.0.join(COPY_MARKER))?.write_all(MARKER_CONTENT)?;
    publish_new_file(&snapshot, &target.join("worktrace.db"))?;
    publish_new_file(&staging.0.join(COPY_MARKER), &target.join(COPY_MARKER))?;
    Ok(())
}

#[cfg(not(windows))]
pub fn clone_copy(_source: &ReadDb, _target: &Path) -> io::Result<()> {
    Err(io::ErrorKind::Unsupported.into())
}

#[cfg(windows)]
fn publish_new_file(source: &Path, target: &Path) -> io::Result<()> {
    use std::os::windows::ffi::OsStrExt;
    use windows_sys::Win32::Storage::FileSystem::{MOVEFILE_WRITE_THROUGH, MoveFileExW};

    let wide = |path: &Path| {
        path.as_os_str()
            .encode_wide()
            .chain([0])
            .collect::<Vec<_>>()
    };
    let source = wide(source);
    let target = wide(target);
    if unsafe { MoveFileExW(source.as_ptr(), target.as_ptr(), MOVEFILE_WRITE_THROUGH) } == 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}

#[derive(Clone)]
pub struct ReadDb(PathBuf);

pub struct WriteLease {
    database_path: PathBuf,
    memory: Mutex<()>,
    _database: File,
    _marker: File,
}

impl ReadDb {
    pub fn data_directory(&self) -> &Path {
        self.0.parent().expect("database has a parent directory")
    }

    pub fn in_directory(data_dir: &Path) -> io::Result<Self> {
        let db = data_dir.join("worktrace.db").canonicalize()?;
        if !db.is_file() || db.parent() != Some(data_dir) {
            return Err(io::Error::other(
                "worktrace.db must be a file inside --data-dir",
            ));
        }
        Ok(Self(db))
    }

    pub fn connect(&self) -> rusqlite::Result<Connection> {
        Connection::open_with_flags(
            &self.0,
            OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NOFOLLOW,
        )
    }

    pub(crate) fn path(&self) -> &Path {
        &self.0
    }

    pub fn acquire_write_lease(&self) -> io::Result<WriteLease> {
        let directory = self
            .0
            .parent()
            .expect("ReadDb always has a parent directory");
        let marker = directory.join(COPY_MARKER);
        let mut options = OpenOptions::new();
        options.read(true);
        #[cfg(windows)]
        {
            use std::os::windows::fs::OpenOptionsExt;
            options.share_mode(0);
        }
        let mut file = options.open(&marker).map_err(|error| {
            if error.kind() == io::ErrorKind::NotFound {
                io::Error::new(error.kind(), "Writing requires an isolated write marker")
            } else {
                io::Error::new(error.kind(), "Cannot acquire the isolated write marker")
            }
        })?;
        if marker.canonicalize()?.parent() != Some(directory) {
            return Err(io::Error::other(
                "The isolated write marker must be inside --data-dir",
            ));
        }
        let mut content = Vec::new();
        (&mut file)
            .take(MARKER_CONTENT.len() as u64 + 1)
            .read_to_end(&mut content)?;
        if content != MARKER_CONTENT {
            return Err(io::Error::other("Invalid isolated write marker"));
        }
        Ok(WriteLease {
            database_path: self.0.clone(),
            memory: Mutex::default(),
            _database: hold_unlinked_database(&self.0)?,
            _marker: file,
        })
    }
}

#[cfg(windows)]
fn hold_unlinked_database(path: &Path) -> io::Result<File> {
    use std::mem::MaybeUninit;
    use std::os::windows::fs::OpenOptionsExt;
    use std::os::windows::io::AsRawHandle;
    use windows_sys::Win32::Storage::FileSystem::{
        BY_HANDLE_FILE_INFORMATION, FILE_SHARE_READ, FILE_SHARE_WRITE, GetFileInformationByHandle,
    };

    let file = OpenOptions::new()
        .read(true)
        .share_mode(FILE_SHARE_READ | FILE_SHARE_WRITE)
        .open(path)?;
    let mut info = MaybeUninit::<BY_HANDLE_FILE_INFORMATION>::uninit();
    if unsafe { GetFileInformationByHandle(file.as_raw_handle(), info.as_mut_ptr()) } == 0 {
        return Err(io::Error::last_os_error());
    }
    if unsafe { info.assume_init() }.nNumberOfLinks != 1 {
        return Err(io::Error::other("Cannot write a hard-linked database"));
    }
    Ok(file)
}

#[cfg(not(windows))]
fn hold_unlinked_database(_path: &Path) -> io::Result<File> {
    Err(io::Error::from(io::ErrorKind::Unsupported))
}

impl WriteLease {
    pub(crate) fn lock_memory(&self) -> io::Result<MutexGuard<'_, ()>> {
        self.memory
            .lock()
            .map_err(|_| io::Error::other("Memory lock failed"))
    }

    pub fn data_directory(&self) -> &Path {
        self.database_path
            .parent()
            .expect("write lease has a parent")
    }

    pub fn connect(&self) -> rusqlite::Result<Connection> {
        let connection = Connection::open_with_flags(
            &self.database_path,
            OpenFlags::SQLITE_OPEN_READ_WRITE | OpenFlags::SQLITE_OPEN_NOFOLLOW,
        )?;
        connection.busy_timeout(std::time::Duration::from_millis(500))?;
        connection.pragma_update(None, "foreign_keys", true)?;
        Ok(connection)
    }
}
