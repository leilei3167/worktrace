use std::io;
use std::path::{Path, PathBuf};

use rusqlite::{Connection, OpenFlags};

#[derive(Clone)]
pub struct ReadDb(PathBuf);

impl ReadDb {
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
}
