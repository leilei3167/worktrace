use std::collections::HashMap;
use std::fmt::Write as _;
use std::fs::{self, File, OpenOptions};
use std::io::{self, Read, Seek, SeekFrom};
use std::os::windows::fs::OpenOptionsExt;
use std::path::{Path, PathBuf};

use serde::Serialize;
use sha2::{Digest, Sha256};
use windows_sys::Win32::Storage::FileSystem::{FILE_ATTRIBUTE_REPARSE_POINT, FILE_SHARE_READ};
use zip::read::{ArchiveOffset, Config};
use zip::unstable::read::ZipIterable;
use zip::{CompressionMethod, ZipReadOptions};

pub(crate) mod paths;

const MAX_ARCHIVE_BYTES: u64 = 128 * 1024 * 1024;
const MAX_MEMBER_BYTES: u64 = 256 * 1024 * 1024;
const MAX_EXPANDED_BYTES: u64 = 512 * 1024 * 1024;
const MAX_ENTRIES: usize = 4096;
const MAX_PATHS: usize = MAX_ENTRIES * 2;
const EXECUTABLE: &str = "WorkTrace.exe";

#[derive(Serialize)]
pub struct Receipt {
    schema_version: u32,
    state: &'static str,
    archive_sha256: String,
    entry_point: &'static str,
}

pub fn stage(package: &Path, target: &Path, expected_digest: &str) -> io::Result<Receipt> {
    Ok(stage_with_inventory(package, target, expected_digest)?.0)
}

pub(crate) fn stage_with_inventory(
    package: &Path,
    target: &Path,
    expected_digest: &str,
) -> io::Result<(Receipt, Inventory)> {
    if expected_digest.len() != 64 || !expected_digest.bytes().all(|b| b.is_ascii_hexdigit()) {
        return Err(reject(
            "invalid_sha256",
            "Expected a 64-digit hexadecimal package digest",
        ));
    }
    let _parent_locks = paths::stage_parent(target)?;
    let (_archive_locks, mut file) = paths::open_zip(package)?;
    let digest = package_digest(&mut file)?;
    if !digest.eq_ignore_ascii_case(expected_digest) {
        return Err(reject(
            "digest_mismatch",
            "The package SHA-256 does not match",
        ));
    }
    file.seek(SeekFrom::Start(0))?;
    let mut archive = ZipIterable::try_new(
        file,
        Config {
            archive_offset: ArchiveOffset::Known(0),
        },
    )
    .map_err(zip_error)?
    .enforce_header_consistency(true);
    let members = plan(&mut archive)?;

    fs::create_dir(target)?;
    let _target_lock = paths::lock_directory(target)?;
    let pending = target.join("payload.partial");
    fs::create_dir(&pending)?;
    let inventory = extract(&mut archive, members, &pending)?;
    paths::publish(&pending, &target.join("payload"))?;

    let receipt = Receipt {
        schema_version: 1,
        state: "staged",
        archive_sha256: digest,
        entry_point: "payload/WorkTrace.exe",
    };
    // The manifest is published last. Without it, neither a partial nor a renamed payload is ready.
    crate::settings_file::replace_with(&target.join("staged.json"), None, |file| {
        Ok(serde_json::to_writer(file, &receipt)?)
    })?;
    Ok((receipt, inventory))
}

fn package_digest(file: &mut File) -> io::Result<String> {
    if file.metadata()?.len() > MAX_ARCHIVE_BYTES {
        return Err(reject(
            "size_limit",
            "Archive exceeds the compressed size limit",
        ));
    }
    digest_reader(file, MAX_ARCHIVE_BYTES)
}

fn digest_reader(reader: impl Read, limit: u64) -> io::Result<String> {
    let mut hasher = Sha256::new();
    let mut buffer = [0_u8; 32 * 1024];
    let mut reader = reader.take(limit + 1);
    loop {
        let read = reader.read(&mut buffer)?;
        if read == 0 {
            break;
        }
        hasher.update(&buffer[..read]);
    }
    if reader.limit() == 0 {
        return Err(reject("size_limit", "File exceeds the byte limit"));
    }
    let mut digest = String::with_capacity(64);
    for byte in hasher.finalize() {
        write!(digest, "{byte:02x}").expect("formatting into a String cannot fail");
    }
    Ok(digest)
}

fn reject(code: &str, detail: &str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, format!("{code}: {detail}"))
}

fn zip_error(_error: zip::result::ZipError) -> io::Error {
    reject(
        "invalid_archive",
        "ZIP parsing, header validation, or entry reading failed",
    )
}

struct Member {
    parts: Vec<String>,
    directory: bool,
    bytes: u64,
}

struct PathNode {
    path: String,
    directory: bool,
    explicit: bool,
}

fn plan(archive: &mut ZipIterable<File>) -> io::Result<Vec<Member>> {
    if archive.len() > MAX_ENTRIES {
        return Err(reject("size_limit", "Archive has too many entries"));
    }
    let mut members = Vec::with_capacity(archive.len());
    let mut paths = HashMap::new();
    let mut expanded = 0_u64;
    for entry in archive.files().map_err(zip_error)? {
        let entry = entry.map_err(zip_error)?;
        let directory = entry.is_dir();
        let unix_type = entry.unix_mode().unwrap_or(0) & 0o170000;
        let expected_type = if directory { 0o040000 } else { 0o100000 };
        if entry.is_symlink()
            || (unix_type != 0 && unix_type != expected_type)
            || entry.external_attributes() & FILE_ATTRIBUTE_REPARSE_POINT != 0
            || entry.encrypted()
            || !matches!(
                entry.compression(),
                CompressionMethod::Stored | CompressionMethod::Deflated
            )
        {
            return Err(reject(
                "unsafe_member",
                "ZIP contains a link, special entry, encryption, or unsupported compression",
            ));
        }
        let name = std::str::from_utf8(entry.name_raw())
            .map_err(|_| reject("unsafe_member", "ZIP contains an invalid filename"))?;
        if !name.is_ascii() || entry.name().map_err(zip_error)? != name {
            return Err(reject(
                "unsafe_member",
                "ZIP filenames must be unambiguous portable ASCII",
            ));
        }
        let parts = portable_parts(name, directory)?;
        record_path(&parts, directory, &mut paths)?;
        if paths.len() > MAX_PATHS {
            return Err(reject(
                "size_limit",
                "Archive has too many distinct file and directory paths",
            ));
        }
        let bytes = entry.size();
        if directory && bytes != 0 {
            return Err(reject(
                "unsafe_member",
                "A ZIP directory entry contains data",
            ));
        }
        expanded = expanded.saturating_add(bytes);
        if bytes > MAX_MEMBER_BYTES || expanded > MAX_EXPANDED_BYTES {
            return Err(reject(
                "size_limit",
                "Expanded ZIP data exceeds the staging limits",
            ));
        }
        members.push(Member {
            parts,
            directory,
            bytes,
        });
    }
    flatten(&mut members)?;
    Ok(members)
}

fn portable_parts(name: &str, directory: bool) -> io::Result<Vec<String>> {
    let name = if directory {
        name.strip_suffix('/').unwrap_or(name)
    } else {
        name
    };
    let parts: Vec<_> = name.split('/').collect();
    if name.len() > 240 || parts.len() > 16 || !parts.iter().all(|part| portable_name(part)) {
        return Err(reject(
            "unsafe_member",
            "ZIP contains an unsafe Windows filename or path",
        ));
    }
    Ok(parts.into_iter().map(str::to_owned).collect())
}

fn portable_name(name: &str) -> bool {
    if name.is_empty()
        || name.ends_with([' ', '.'])
        || !name
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-' | b'.' | b' '))
    {
        return false;
    }
    let device = name
        .split('.')
        .next()
        .unwrap_or_default()
        .trim_end()
        .to_ascii_uppercase();
    !matches!(device.as_str(), "CON" | "PRN" | "AUX" | "NUL")
        && !matches!(
            device.as_bytes(),
            [b'C', b'O', b'M', b'0'..=b'9'] | [b'L', b'P', b'T', b'0'..=b'9']
        )
}

fn record_path(
    parts: &[String],
    directory: bool,
    paths: &mut HashMap<String, PathNode>,
) -> io::Result<()> {
    let mut path = String::new();
    for (index, name) in parts.iter().enumerate() {
        if !path.is_empty() {
            path.push('/');
        }
        path.push_str(name);
        let explicit = index + 1 == parts.len();
        let is_dir = !explicit || directory;
        let entry = paths
            .entry(path.to_ascii_lowercase())
            .or_insert_with(|| PathNode {
                path: path.clone(),
                directory: is_dir,
                explicit: false,
            });
        if entry.path != path || entry.directory != is_dir || (explicit && entry.explicit) {
            return Err(reject(
                "unsafe_member",
                "ZIP paths conflict or alias on Windows",
            ));
        }
        entry.explicit |= explicit;
    }
    Ok(())
}

fn flatten(members: &mut [Member]) -> io::Result<()> {
    let is_executable = |member: &Member| {
        !member.directory
            && member.bytes != 0
            && member.parts.last().is_some_and(|s| s == EXECUTABLE)
    };
    let expected = members
        .iter()
        .filter(|m| is_executable(m) && m.parts.len() <= 2)
        .collect::<Vec<_>>();
    let [executable] = expected.as_slice() else {
        return Err(reject(
            "missing_entry_point",
            "Expected exactly one WorkTrace.exe at the package root or inside one wrapper directory",
        ));
    };
    if executable.parts.len() == 2 {
        let wrapper = executable.parts[0].clone();
        if !members.iter().all(|m| m.parts.first() == Some(&wrapper)) {
            return Err(reject(
                "invalid_archive",
                "A wrapped ZIP must have exactly one top-level directory",
            ));
        }
        for member in members {
            member.parts.remove(0);
        }
    }
    Ok(())
}

#[derive(Default)]
pub(crate) struct Inventory {
    directories: Vec<PathBuf>,
    files: Vec<(PathBuf, String)>,
}

impl Inventory {
    pub(crate) fn executable_digest(&self) -> io::Result<&str> {
        self.files
            .iter()
            .find(|(path, _)| path == Path::new(EXECUTABLE))
            .map(|(_, digest)| digest.as_str())
            .ok_or_else(|| {
                reject(
                    "missing_entry_point",
                    "The payload inventory has no WorkTrace.exe",
                )
            })
    }

    pub(crate) fn verify_and_hold(self, root: &Path) -> io::Result<Vec<File>> {
        let mut handles = vec![paths::lock_directory(root)?];
        let expected = self.files.len() + self.directories.len();
        for relative in &self.directories {
            handles.push(paths::lock_directory(&root.join(relative))?);
        }
        for (relative, digest) in self.files {
            let mut file = paths::open_regular(&root.join(relative), FILE_SHARE_READ)?;
            if digest_reader(&mut file, MAX_MEMBER_BYTES)? != digest {
                return Err(reject(
                    "payload_changed",
                    "The verified payload bytes changed",
                ));
            }
            handles.push(file);
        }
        let mut observed = 0;
        for relative in [Path::new("")]
            .into_iter()
            .chain(self.directories.iter().map(PathBuf::as_path))
        {
            for item in fs::read_dir(root.join(relative))? {
                item?;
                observed += 1;
                if observed > expected {
                    return Err(reject(
                        "payload_changed",
                        "The payload contains unexpected entries",
                    ));
                }
            }
        }
        if observed != expected {
            return Err(reject("payload_changed", "The payload entry count changed"));
        }
        Ok(handles)
    }
}

pub(crate) fn verify_executable(exe: &Path, expected: &str) -> io::Result<File> {
    let mut file = paths::open_regular(exe, FILE_SHARE_READ)?;
    if digest_reader(&mut file, MAX_MEMBER_BYTES)? != expected {
        return Err(reject(
            "payload_changed",
            "The saved baseline executable bytes changed",
        ));
    }
    Ok(file)
}

fn extract(
    archive: &mut ZipIterable<File>,
    members: Vec<Member>,
    root: &Path,
) -> io::Result<Inventory> {
    let mut locks = HashMap::<PathBuf, File>::new();
    let mut inventory = Inventory::default();
    locks.insert(root.to_owned(), paths::lock_directory(root)?);
    let entries = archive.files().map_err(zip_error)?;
    for member in members {
        let mut relative = PathBuf::new();
        let directory_count = member.parts.len() - usize::from(!member.directory);
        for part in &member.parts[..directory_count] {
            relative.push(part);
            if let std::collections::hash_map::Entry::Vacant(lock) = locks.entry(relative.clone()) {
                let path = root.join(&relative);
                fs::create_dir(&path)?;
                lock.insert(paths::lock_directory(&path)?);
                inventory.directories.push(relative.clone());
            }
        }
        let entry = entries
            .next()
            .transpose()
            .map_err(zip_error)?
            .ok_or_else(|| reject("invalid_archive", "ZIP entry list changed"))?;
        let reader = entry
            .with_reader(entries.reader_mut(), ZipReadOptions::new())
            .map_err(zip_error)?;
        let mut reader = reader.take(member.bytes + 1);
        let data = if member.directory {
            io::copy(&mut reader, &mut io::sink())?
        } else {
            relative.push(&member.parts[directory_count]);
            let mut output = OpenOptions::new()
                .create_new(true)
                .read(true)
                .write(true)
                .share_mode(FILE_SHARE_READ)
                .open(root.join(&relative))?;
            let copied = io::copy(&mut reader, &mut output)?;
            output.sync_all()?;
            output.rewind()?;
            inventory
                .files
                .push((relative, digest_reader(output, member.bytes)?));
            copied
        };
        if data != member.bytes {
            return Err(reject(
                "invalid_archive",
                "ZIP entry length does not match its header",
            ));
        }
    }
    Ok(inventory)
}
