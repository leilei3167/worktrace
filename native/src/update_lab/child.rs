use std::env;
use std::ffi::OsStr;
use std::fs::File;
use std::io::{self, Read};
use std::os::windows::{
    ffi::OsStrExt,
    io::{AsRawHandle, FromRawHandle, OwnedHandle},
};
use std::path::Path;
use std::ptr::{null, null_mut};

use windows_sys::Win32::Foundation::{
    DUPLICATE_SAME_ACCESS, DuplicateHandle, HANDLE, WAIT_OBJECT_0, WAIT_TIMEOUT,
};
use windows_sys::Win32::System::{JobObjects::*, Pipes::*, Threading::*};

pub(super) struct Child {
    job: Option<OwnedHandle>,
    process: OwnedHandle,
    id: u32,
    stdout: File,
    received: Vec<u8>,
}

impl Child {
    pub fn start(exe: &Path, data: &Path, cwd: &Path) -> io::Result<Self> {
        let args = format!(
            "\"{}\" --headless --data-dir \"{}\" --port 0",
            exe.display(),
            data.display()
        );
        let mut command = wide(args);
        let executable = wide(exe);
        let working_directory = wide(cwd);
        let environment = environment(cwd)?;
        let job = own(unsafe { CreateJobObjectW(null(), null()) })?;
        let mut limits = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
        limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        if unsafe {
            SetInformationJobObject(
                job.as_raw_handle(),
                JobObjectExtendedLimitInformation,
                (&raw const limits).cast(),
                size_of_val(&limits) as u32,
            )
        } == 0
        {
            return Err(io::Error::last_os_error());
        }

        let mut read = null_mut();
        let mut write = null_mut();
        if unsafe { CreatePipe(&mut read, &mut write, null(), 0) } == 0 {
            return Err(io::Error::last_os_error());
        }
        let stdout = File::from(own(read)?);
        let write = own(write)?;
        let std_out = inherit(write.as_raw_handle())?;
        let eof = File::open(cwd.join("stdin.empty"))?;
        let std_in = inherit(eof.as_raw_handle())?;
        let handles = [std_in.as_raw_handle(), std_out.as_raw_handle()];
        let jobs = [job.as_raw_handle()];
        let attributes = Attributes::new()?;
        attributes.add(PROC_THREAD_ATTRIBUTE_HANDLE_LIST, &handles)?;
        // Job membership is assigned at creation; there is no unowned running interval.
        attributes.add(PROC_THREAD_ATTRIBUTE_JOB_LIST, &jobs)?;
        let mut startup = STARTUPINFOEXW::default();
        startup.StartupInfo.cb = size_of_val(&startup) as u32;
        startup.StartupInfo.dwFlags = STARTF_USESTDHANDLES;
        startup.StartupInfo.hStdInput = std_in.as_raw_handle();
        startup.StartupInfo.hStdOutput = std_out.as_raw_handle();
        startup.StartupInfo.hStdError = std_out.as_raw_handle();
        startup.lpAttributeList = attributes.pointer;
        let mut process = PROCESS_INFORMATION::default();
        if unsafe {
            CreateProcessW(
                executable.as_ptr(),
                command.as_mut_ptr(),
                null(),
                null(),
                1,
                EXTENDED_STARTUPINFO_PRESENT | CREATE_NO_WINDOW | CREATE_UNICODE_ENVIRONMENT,
                environment.as_ptr().cast(),
                working_directory.as_ptr(),
                &startup.StartupInfo,
                &mut process,
            )
        } == 0
        {
            return Err(io::Error::last_os_error());
        }
        let _thread = own(process.hThread)?;
        Ok(Self {
            job: Some(job),
            process: own(process.hProcess)?,
            id: process.dwProcessId,
            stdout,
            received: Vec::new(),
        })
    }

    pub fn id(&self) -> u32 {
        self.id
    }

    pub fn running(&self) -> bool {
        unsafe { WaitForSingleObject(self.process.as_raw_handle(), 0) == WAIT_TIMEOUT }
    }

    pub fn readiness(&mut self) -> io::Result<Option<&[u8]>> {
        let mut available = 0;
        if unsafe {
            PeekNamedPipe(
                self.stdout.as_raw_handle(),
                null_mut(),
                0,
                null_mut(),
                &mut available,
                null_mut(),
            )
        } == 0
        {
            return Err(io::Error::last_os_error());
        }
        let mut bytes = [0; 4096];
        if available != 0 {
            let count = self
                .stdout
                .read(&mut bytes[..(available as usize).min(4096)])?;
            self.received.extend_from_slice(&bytes[..count]);
        }
        if let Some(end) = self
            .received
            .iter()
            .position(|byte| *byte == b'\n')
            .filter(|&end| end < 4096)
        {
            return Ok(Some(&self.received[..end]));
        }
        if self.received.len() >= 4096 {
            return Err(io::Error::other("Candidate readiness is too large"));
        }
        Ok(None)
    }

    pub fn stop(mut self) -> io::Result<()> {
        drop(self.job.take());
        if unsafe { WaitForSingleObject(self.process.as_raw_handle(), 4000) } != WAIT_OBJECT_0 {
            return Err(io::Error::other(
                "Could not confirm the isolated child stopped",
            ));
        }
        Ok(())
    }
}

fn environment(cwd: &Path) -> io::Result<Vec<u16>> {
    let windows = env::var_os("SystemRoot")
        .ok_or_else(|| io::Error::other("Windows system directory is unavailable"))?;
    let system32 = Path::new(&windows).join("System32");
    let entries = [
        ("APPDATA", cwd.as_os_str()),
        ("HOME", cwd.as_os_str()),
        ("LOCALAPPDATA", cwd.as_os_str()),
        ("PATH", system32.as_os_str()),
        ("SystemRoot", windows.as_os_str()),
        ("TEMP", cwd.as_os_str()),
        ("TMP", cwd.as_os_str()),
        ("USERPROFILE", cwd.as_os_str()),
        ("WINDIR", windows.as_os_str()),
        ("WORKTRACE_DISABLE_HOST_AI_AUTODISCOVER", OsStr::new("1")),
    ];
    let mut block = Vec::new();
    for (key, value) in entries {
        block.extend(key.encode_utf16());
        block.push(u16::from(b'='));
        block.extend(value.encode_wide());
        block.push(0);
    }
    block.push(0);
    Ok(block)
}

fn wide(value: impl AsRef<OsStr>) -> Vec<u16> {
    value.as_ref().encode_wide().chain([0]).collect()
}

fn own(handle: HANDLE) -> io::Result<OwnedHandle> {
    if handle.is_null() {
        return Err(io::Error::last_os_error());
    }
    Ok(unsafe { OwnedHandle::from_raw_handle(handle) })
}

fn inherit(handle: HANDLE) -> io::Result<OwnedHandle> {
    let process = unsafe { GetCurrentProcess() };
    let mut duplicate = null_mut();
    if unsafe {
        DuplicateHandle(
            process,
            handle,
            process,
            &mut duplicate,
            0,
            1,
            DUPLICATE_SAME_ACCESS,
        )
    } == 0
    {
        return Err(io::Error::last_os_error());
    }
    own(duplicate)
}

struct Attributes {
    _storage: Vec<usize>,
    pointer: LPPROC_THREAD_ATTRIBUTE_LIST,
}

impl Attributes {
    fn new() -> io::Result<Self> {
        let mut bytes = 0;
        unsafe {
            InitializeProcThreadAttributeList(null_mut(), 2, 0, &mut bytes);
        }
        if bytes == 0 {
            return Err(io::Error::last_os_error());
        }
        let mut storage = vec![0; bytes.div_ceil(size_of::<usize>())];
        let pointer = storage.as_mut_ptr().cast();
        if unsafe { InitializeProcThreadAttributeList(pointer, 2, 0, &mut bytes) } == 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(Self {
            _storage: storage,
            pointer,
        })
    }

    fn add<T>(&self, property: u32, value: &T) -> io::Result<()> {
        if unsafe {
            UpdateProcThreadAttribute(
                self.pointer,
                0,
                property as usize,
                (value as *const T).cast(),
                size_of_val(value),
                null_mut(),
                null(),
            )
        } == 0
        {
            return Err(io::Error::last_os_error());
        }
        Ok(())
    }
}

impl Drop for Attributes {
    fn drop(&mut self) {
        unsafe {
            DeleteProcThreadAttributeList(self.pointer);
        }
    }
}
