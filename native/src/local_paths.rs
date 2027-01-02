use std::{
    fs, io,
    path::{Path, PathBuf},
};

pub fn local_absolute_path(path: &Path) -> io::Result<PathBuf> {
    let path = std::path::absolute(path)?;
    #[cfg(windows)]
    {
        use std::path::{Component, Prefix};
        use windows_sys::Win32::Storage::FileSystem::GetDriveTypeW;

        let invalid = || io::Error::other("Offline import requires a local drive path");
        let Some(Component::Prefix(prefix)) = path.components().next() else {
            return Err(invalid());
        };
        let drive = match prefix.kind() {
            Prefix::Disk(drive) | Prefix::VerbatimDisk(drive) => drive,
            _ => return Err(invalid()),
        };
        if path.components().any(|component| {
            matches!(component, Component::Normal(name) if name.to_string_lossy().contains(':'))
        }) {
            return Err(invalid());
        }
        const DRIVE_REMOTE: u32 = 4;
        let root = [u16::from(drive), u16::from(b':'), 0x5c, 0];
        if unsafe { GetDriveTypeW(root.as_ptr()) } == DRIVE_REMOTE {
            return Err(invalid());
        }
    }
    let parents: Vec<_> = path.ancestors().collect();
    for parent in parents.into_iter().rev() {
        regular_metadata(parent)?;
    }
    path.canonicalize()
}

pub fn regular_metadata(path: &Path) -> io::Result<fs::Metadata> {
    let metadata = fs::symlink_metadata(path)?;
    check_local_metadata(&metadata)?;
    Ok(metadata)
}

pub fn check_local_metadata(metadata: &fs::Metadata) -> io::Result<()> {
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        use windows_sys::Win32::Storage::FileSystem::FILE_ATTRIBUTE_REPARSE_POINT;

        if metadata.file_attributes() & FILE_ATTRIBUTE_REPARSE_POINT != 0 {
            return Err(io::Error::other("Offline import does not follow links"));
        }
    }
    if !metadata.is_dir() && !metadata.is_file() {
        return Err(io::Error::other(
            "Offline import requires regular files or directories",
        ));
    }
    Ok(())
}

pub fn portable_path(path: &Path) -> io::Result<String> {
    let name = path
        .to_str()
        .ok_or_else(|| io::Error::other("Offline import path must be Unicode"))?;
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
