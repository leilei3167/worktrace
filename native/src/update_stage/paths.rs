use std::env;
use std::ffi::OsString;
use std::fs::{self, File, OpenOptions};
use std::io;
use std::mem::MaybeUninit;
use std::os::windows::{
    ffi::{OsStrExt, OsStringExt},
    fs::OpenOptionsExt,
    io::AsRawHandle,
};
use std::path::{Component, Path, PathBuf, Prefix};

use super::{portable_name, reject};
use windows_sys::Win32::Storage::FileSystem::{
    BY_HANDLE_FILE_INFORMATION, FILE_ATTRIBUTE_DIRECTORY, FILE_ATTRIBUTE_REPARSE_POINT,
    FILE_FLAG_BACKUP_SEMANTICS, FILE_FLAG_OPEN_REPARSE_POINT, FILE_READ_ATTRIBUTES,
    FILE_SHARE_READ, GetDriveTypeW, GetFileInformationByHandle, GetFinalPathNameByHandleW,
    MOVEFILE_WRITE_THROUGH, MoveFileExW,
};

const DRIVE_FIXED: u32 = 3;

pub(crate) fn stage_parent(stage: &Path) -> io::Result<Vec<File>> {
    local_path(stage)?;
    let leaf = stage
        .file_name()
        .filter(|leaf| leaf.to_str().is_some_and(portable_name))
        .ok_or_else(|| {
            reject(
                "stage_path",
                "Expected a portable name for the new stage directory",
            )
        })?;
    let parent = stage
        .parent()
        .ok_or_else(|| reject("stage_path", "Expected a new directory below Windows TEMP"))?;
    let temp = env::temp_dir();
    local_path(&temp)?;
    if !within(parent, &temp) || within(&temp, stage) || protected(stage) {
        return Err(reject(
            "stage_path",
            "The stage directory must be new and below Windows TEMP",
        ));
    }
    let parents = lock_ancestors(parent)?;
    let parent_location = final_directory(parents.last())?;
    let temp_location = final_directory(lock_ancestors(&temp)?.last())?;
    if !within(&parent_location, &temp_location) || protected(&parent_location.join(leaf)) {
        return Err(reject(
            "stage_path",
            "The resolved stage directory is outside Windows TEMP or under protected storage",
        ));
    }
    for dir in parent.ancestors().take_while(|dir| within(dir, &temp)) {
        if entry_exists(&dir.join("WorkTrace.exe"))? || entry_exists(&dir.join("worktrace.db"))? {
            return Err(reject(
                "stage_path",
                "An existing installation or database is above the stage directory",
            ));
        }
    }
    if entry_exists(stage)? {
        return Err(reject("stage_exists", "The stage directory already exists"));
    }
    Ok(parents)
}

pub(super) fn open_zip(path: &Path) -> io::Result<(Vec<File>, File)> {
    local_path(path)?;
    if protected(path)
        || !path
            .extension()
            .and_then(|s| s.to_str())
            .is_some_and(|s| s.eq_ignore_ascii_case("zip"))
    {
        return Err(reject(
            "archive_path",
            "Expected a local ZIP outside installed WorkTrace directories",
        ));
    }
    let parent = path
        .parent()
        .ok_or_else(|| reject("archive_path", "Expected a local ZIP file"))?;
    let directories = lock_ancestors(parent)?;
    if protected(&final_directory(directories.last())?) {
        return Err(reject(
            "archive_path",
            "The ZIP resolves inside installed WorkTrace directories",
        ));
    }
    let file = open_regular(path, FILE_SHARE_READ).map_err(|error| {
        if error.kind() == io::ErrorKind::InvalidData {
            reject(
                "archive_path",
                "The ZIP must be a regular file without links",
            )
        } else {
            error
        }
    })?;
    Ok((directories, file))
}

pub(crate) fn open_regular(path: &Path, share_mode: u32) -> io::Result<File> {
    let file = OpenOptions::new()
        .read(true)
        .share_mode(share_mode)
        .custom_flags(FILE_FLAG_OPEN_REPARSE_POINT | FILE_FLAG_BACKUP_SEMANTICS)
        .open(path)?;
    let info = information(&file)?;
    if info.nNumberOfLinks != 1
        || info.dwFileAttributes & (FILE_ATTRIBUTE_REPARSE_POINT | FILE_ATTRIBUTE_DIRECTORY) != 0
    {
        return Err(reject(
            "unsafe_file",
            "Expected a regular file without links",
        ));
    }
    Ok(file)
}

pub(crate) fn lock_temp_directory(path: &Path) -> io::Result<Vec<File>> {
    let temp = env::temp_dir();
    local_path(path)?;
    local_path(&temp)?;
    if !within(path, &temp) || within(&temp, path) || protected(path) {
        return Err(reject(
            "lab_path",
            "The lab and test data must be below Windows TEMP",
        ));
    }
    let chain = lock_ancestors(path)?;
    let actual = final_directory(chain.last())?;
    let temp_actual = final_directory(lock_ancestors(&temp)?.last())?;
    if !within(&actual, &temp_actual) || within(&temp_actual, &actual) || protected(&actual) {
        return Err(reject(
            "lab_path",
            "The lab and test data must resolve below Windows TEMP",
        ));
    }
    Ok(chain)
}

fn local_path(path: &Path) -> io::Result<()> {
    let mut components = path.components();
    let Some(Component::Prefix(prefix)) = components.next() else {
        return Err(reject(
            "local_path",
            "An absolute path on a local Windows drive is required",
        ));
    };
    let Prefix::Disk(drive) = prefix.kind() else {
        return Err(reject(
            "local_path",
            "Network and device paths are not accepted",
        ));
    };
    if components.next() != Some(Component::RootDir)
        || !components.all(|c| match c {
            Component::Normal(value) => value.to_str().is_some_and(|v| {
                !v.ends_with(['.', ' '])
                    && !v.chars().any(|ch| {
                        ch.is_control() || matches!(ch, ':' | '*' | '?' | '<' | '>' | '|' | '"')
                    })
            }),
            _ => false,
        })
    {
        return Err(reject(
            "local_path",
            "An absolute, unambiguous Windows path is required",
        ));
    }
    let volume = [u16::from(drive), 58, 92, 0];
    if unsafe { GetDriveTypeW(volume.as_ptr()) } != DRIVE_FIXED {
        return Err(reject(
            "local_path",
            "The archive and stage directory must be on fixed local drives",
        ));
    }
    Ok(())
}

fn within(path: &Path, root: &Path) -> bool {
    let mut parts = path.components();
    root.components().all(|base| {
        parts.next().is_some_and(|part| {
            part.as_os_str()
                .to_string_lossy()
                .eq_ignore_ascii_case(&base.as_os_str().to_string_lossy())
        })
    })
}

fn protected(path: &Path) -> bool {
    [
        ("LOCALAPPDATA", "WorkTrace"),
        ("LOCALAPPDATA", "Programs/WorkTrace"),
        ("ProgramFiles", "WorkTrace"),
        ("ProgramFiles(x86)", "WorkTrace"),
        ("ProgramData", "WorkTrace"),
        ("USERPROFILE", ".local/share/WorkTrace"),
    ]
    .iter()
    .any(|(variable, suffix)| {
        env::var_os(variable).is_some_and(|root| within(path, &PathBuf::from(root).join(suffix)))
    })
}

fn entry_exists(path: &Path) -> io::Result<bool> {
    match fs::symlink_metadata(path) {
        Ok(_) => Ok(true),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(false),
        Err(error) => Err(error),
    }
}

fn lock_ancestors(path: &Path) -> io::Result<Vec<File>> {
    // Lock from the drive root down before resolving each descendant.
    let mut directories: Vec<_> = path.ancestors().collect();
    directories.reverse();
    directories.into_iter().map(lock_directory).collect()
}

pub(crate) fn lock_directory(path: &Path) -> io::Result<File> {
    let file = OpenOptions::new()
        .access_mode(FILE_READ_ATTRIBUTES)
        .share_mode(FILE_SHARE_READ)
        .custom_flags(FILE_FLAG_OPEN_REPARSE_POINT | FILE_FLAG_BACKUP_SEMANTICS)
        .open(path)?;
    let info = information(&file)?;
    if info.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT != 0
        || info.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY == 0
    {
        return Err(reject(
            "reparse_path",
            "Every parent directory must be a real directory without reparse points",
        ));
    }
    Ok(file)
}

fn information(file: &File) -> io::Result<BY_HANDLE_FILE_INFORMATION> {
    let mut info = MaybeUninit::uninit();
    if unsafe { GetFileInformationByHandle(file.as_raw_handle(), info.as_mut_ptr()) } == 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(unsafe { info.assume_init() })
}

fn final_directory(handle: Option<&File>) -> io::Result<PathBuf> {
    let handle = handle.ok_or_else(|| reject("local_path", "Expected a directory handle"))?;
    let mut wide = [0_u16; 32768];
    let len = unsafe {
        GetFinalPathNameByHandleW(
            handle.as_raw_handle(),
            wide.as_mut_ptr(),
            wide.len() as u32,
            0,
        )
    } as usize;
    if len == 0 || len >= wide.len() {
        return Err(reject(
            "local_path",
            "The real Windows directory path could not be resolved",
        ));
    }
    let path = wide[..len].strip_prefix(&[92, 92, 63, 92]).ok_or_else(|| {
        reject(
            "local_path",
            "The directory does not resolve to a local Windows drive",
        )
    })?;
    let directory = PathBuf::from(OsString::from_wide(path));
    local_path(&directory)?;
    Ok(directory)
}

pub(super) fn publish(from: &Path, to: &Path) -> io::Result<()> {
    let from: Vec<u16> = from.as_os_str().encode_wide().chain([0]).collect();
    let to: Vec<u16> = to.as_os_str().encode_wide().chain([0]).collect();
    // With no REPLACE_EXISTING or COPY_ALLOWED, this stays a same-volume non-overwriting rename.
    if unsafe { MoveFileExW(from.as_ptr(), to.as_ptr(), MOVEFILE_WRITE_THROUGH) } == 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}
