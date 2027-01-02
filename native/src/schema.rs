use std::fs::OpenOptions;
use std::io;
use std::path::Path;

use rusqlite::{Connection, OpenFlags};

const SCHEMA: &str = include_str!("schema.sql");

/// Initialize an absent database file. On failure, do not remove or reuse the reserved file.
pub fn create_new_database(path: &Path) -> io::Result<()> {
    let mut options = OpenOptions::new();
    options.create_new(true).write(true);
    #[cfg(windows)]
    {
        use std::os::windows::fs::OpenOptionsExt;

        const FILE_SHARE_READ: u32 = 0x1;
        const FILE_SHARE_WRITE: u32 = 0x2;
        // Let SQLite open the new file, but prevent replacement while it initializes.
        options.share_mode(FILE_SHARE_READ | FILE_SHARE_WRITE);
    }
    let _reserved_file = options.open(path)?;
    initialize(path)
        .map_err(|_| io::Error::other("Could not initialize the new WorkTrace database"))
}

fn initialize(path: &Path) -> rusqlite::Result<()> {
    let mut connection = Connection::open_with_flags(
        path,
        OpenFlags::SQLITE_OPEN_READ_WRITE | OpenFlags::SQLITE_OPEN_NOFOLLOW,
    )?;
    let journal: String =
        connection.pragma_update_and_check(None, "journal_mode", "WAL", |row| row.get(0))?;
    if journal != "wal" {
        return Err(rusqlite::Error::InvalidQuery);
    }
    connection.pragma_update(None, "foreign_keys", true)?;
    connection.pragma_update(None, "synchronous", "NORMAL")?;
    let tx = connection.transaction()?;
    tx.execute_batch(SCHEMA)?;
    tx.commit()?;
    connection.close().map_err(|(_, error)| error)
}

#[cfg(test)]
mod tests {
    use std::env;
    use std::fs;
    use std::path::PathBuf;
    use std::process;
    use std::time::{SystemTime, UNIX_EPOCH};

    use super::*;

    struct Scratch(PathBuf);

    impl Scratch {
        fn new(label: &str) -> Self {
            let nanos = SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap()
                .as_nanos();
            let dir = env::temp_dir().join(format!(
                "worktrace_schema_{label}_{}_{nanos}",
                process::id()
            ));
            fs::create_dir(&dir).unwrap();
            Self(dir)
        }
    }

    impl Drop for Scratch {
        fn drop(&mut self) {
            for name in ["worktrace.db-wal", "worktrace.db-shm", "worktrace.db"] {
                let _ = fs::remove_file(self.0.join(name));
            }
            let _ = fs::remove_dir(&self.0);
        }
    }

    #[test]
    fn creates_an_empty_worktrace_database_with_search_and_wal() {
        let scratch = Scratch::new("empty");
        let path = scratch.0.join("worktrace.db");
        create_new_database(&path).unwrap();
        let connection =
            Connection::open_with_flags(&path, OpenFlags::SQLITE_OPEN_READ_WRITE).unwrap();

        let journal: String = connection
            .query_row("PRAGMA journal_mode", [], |row| row.get(0))
            .unwrap();
        assert_eq!(journal, "wal");
        let table_names = [
            "window_events",
            "screen_ocr_records",
            "input_buffers",
            "clipboard_events",
            "ai_sessions",
            "ai_turns",
            "im_activities",
            "git_and_file_events",
            "work_cards",
            "saved_reports",
            "app_state",
        ];
        for name in table_names {
            let count: i64 = connection
                .query_row(&format!("SELECT count(*) FROM {name}"), [], |row| {
                    row.get(0)
                })
                .unwrap();
            assert_eq!(count, 0, "{name}");
        }

        connection.execute(
            "INSERT INTO search_index (source_type, source_id, title) VALUES ('work_card', 1, ?1)",
            ["Caf\u{e9} \u{91cd}\u{6784}"],
        ).unwrap();
        let result: i64 = connection
            .query_row(
                "SELECT source_id FROM search_index WHERE search_index MATCH 'cafe'",
                [],
                |row| row.get(0),
            )
            .unwrap();
        assert_eq!(result, 1);
    }

    #[test]
    fn refuses_to_open_an_existing_database_and_preserves_it() {
        let scratch = Scratch::new("existing");
        let path = scratch.0.join("worktrace.db");
        create_new_database(&path).unwrap();
        let connection = Connection::open(&path).unwrap();
        connection
            .execute(
                "INSERT INTO app_state VALUES ('fixture_counter', '7', '2026-01-01')",
                [],
            )
            .unwrap();
        connection.close().unwrap();
        let before = fs::read(&path).unwrap();

        assert_eq!(
            create_new_database(&path).unwrap_err().kind(),
            io::ErrorKind::AlreadyExists
        );
        assert_eq!(fs::read(&path).unwrap(), before);
    }
}
