use std::time::Duration;

/// Foreground process metadata from an active, unlocked interactive session.
pub struct ForegroundProcess {
    pub process_name: String,
    pub idle_for: Duration,
}

#[cfg(windows)]
pub use windows::foreground_process;

#[cfg(not(windows))]
pub fn foreground_process() -> Option<ForegroundProcess> {
    None
}

#[cfg(windows)]
mod windows {
    use std::mem::{size_of, size_of_val};
    use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle};
    use std::ptr::null_mut;

    use windows_sys::Win32::Foundation::{ERROR_INSUFFICIENT_BUFFER, GetLastError, HWND};
    use windows_sys::Win32::System::RemoteDesktop::{
        WTS_CONNECTSTATE_CLASS, WTS_CURRENT_SERVER_HANDLE, WTS_CURRENT_SESSION, WTSActive,
        WTSConnectState, WTSFreeMemory, WTSQuerySessionInformationW,
    };
    use windows_sys::Win32::System::StationsAndDesktops::{
        CloseDesktop, DESKTOP_READOBJECTS, GetUserObjectInformationW, OpenInputDesktop, UOI_NAME,
    };
    use windows_sys::Win32::System::SystemInformation::GetTickCount;
    use windows_sys::Win32::System::Threading::{
        OpenProcess, PROCESS_QUERY_LIMITED_INFORMATION, QueryFullProcessImageNameW,
    };
    use windows_sys::Win32::UI::Input::KeyboardAndMouse::{GetLastInputInfo, LASTINPUTINFO};
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        GetForegroundWindow, GetWindowThreadProcessId,
    };

    use super::{ForegroundProcess, idle_since_input, process_basename};

    #[derive(PartialEq)]
    struct WindowOwner {
        hwnd: HWND,
        thread_id: u32,
        process_id: u32,
    }

    /// Return no observation if the desktop, process, or idle counter cannot be sampled.
    pub fn foreground_process() -> Option<ForegroundProcess> {
        // OpenInputDesktop can return the reconnect desktop for a disconnected session.
        if !session_is_active()? || !input_desktop_is_default() {
            return None;
        }
        let owner = window_owner()?;
        let handle = unsafe { OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, owner.process_id) };
        if handle.is_null() {
            return None;
        }
        let process = unsafe { OwnedHandle::from_raw_handle(handle) };
        let process_name = process_name(&process)?;
        let mut input = LASTINPUTINFO {
            cbSize: size_of::<LASTINPUTINFO>() as u32,
            dwTime: 0,
        };
        if unsafe { GetLastInputInfo(&mut input) } == 0 {
            return None;
        }
        let idle_for = idle_since_input(unsafe { GetTickCount() }, input.dwTime);
        if !session_is_active()? || !input_desktop_is_default() || window_owner()? != owner {
            return None;
        }
        Some(ForegroundProcess {
            process_name,
            idle_for,
        })
    }

    fn session_is_active() -> Option<bool> {
        let mut state = null_mut();
        let mut bytes = 0;
        let ok = unsafe {
            WTSQuerySessionInformationW(
                WTS_CURRENT_SERVER_HANDLE,
                WTS_CURRENT_SESSION,
                WTSConnectState,
                &mut state,
                &mut bytes,
            )
        };
        if ok == 0 || state.is_null() {
            return None;
        }
        let active = (bytes as usize == size_of::<WTS_CONNECTSTATE_CLASS>()).then(|| unsafe {
            state.cast::<WTS_CONNECTSTATE_CLASS>().read_unaligned() == WTSActive
        });
        unsafe { WTSFreeMemory(state.cast()) };
        active
    }

    fn input_desktop_is_default() -> bool {
        let desktop = unsafe { OpenInputDesktop(0, 0, DESKTOP_READOBJECTS) };
        if desktop.is_null() {
            return false;
        }
        let mut name = [0u16; 8];
        let mut bytes = 0;
        let ok = unsafe {
            GetUserObjectInformationW(
                desktop,
                UOI_NAME,
                name.as_mut_ptr().cast(),
                size_of_val(&name) as u32,
                &mut bytes,
            )
        };
        unsafe { CloseDesktop(desktop) };
        ok != 0
            && name[7] == 0
            && name[..7].iter().zip(b"default").all(|(&unit, ascii)| {
                u8::try_from(unit).is_ok_and(|actual| actual.eq_ignore_ascii_case(ascii))
            })
    }

    fn window_owner() -> Option<WindowOwner> {
        let hwnd = unsafe { GetForegroundWindow() };
        if hwnd.is_null() {
            return None;
        }
        let mut process_id = 0;
        let thread_id = unsafe { GetWindowThreadProcessId(hwnd, &mut process_id) };
        (thread_id != 0 && process_id != 0).then_some(WindowOwner {
            hwnd,
            thread_id,
            process_id,
        })
    }

    fn process_name(process: &OwnedHandle) -> Option<String> {
        let mut path = vec![0; 260];
        loop {
            let mut len = path.len() as u32;
            let ok = unsafe {
                QueryFullProcessImageNameW(process.as_raw_handle(), 0, path.as_mut_ptr(), &mut len)
            };
            if ok != 0 {
                return process_basename(path.get(..len as usize)?);
            }
            if path.len() != 260 || unsafe { GetLastError() } != ERROR_INSUFFICIENT_BUFFER {
                return None;
            }
            path.resize(32_768, 0);
        }
    }
}

#[cfg(any(windows, test))]
fn idle_since_input(now_tick: u32, input_tick: u32) -> Duration {
    Duration::from_millis(u64::from(now_tick.wrapping_sub(input_tick)))
}

#[cfg(any(windows, test))]
fn process_basename(path: &[u16]) -> Option<String> {
    let basename = path.rsplit(|&unit| unit == u16::from(b'\\')).next()?;
    let name = String::from_utf16(basename).ok()?;
    (!name.is_empty()
        && !name.eq_ignore_ascii_case("lockapp.exe")
        && !name.eq_ignore_ascii_case("logonui.exe"))
    .then_some(name)
}

#[cfg(test)]
mod tests {
    use std::time::Duration;

    use super::{idle_since_input, process_basename};

    #[test]
    fn idle_duration_survives_tick_wrap() {
        assert_eq!(
            idle_since_input(19, u32::MAX - 20),
            Duration::from_millis(40)
        );
    }

    #[test]
    fn process_name_excludes_install_path_and_lock_screen_processes() {
        let path = |text: &str| text.encode_utf16().collect::<Vec<_>>();
        assert_eq!(
            process_basename(&path(r"C:\Synthetic\Editor.exe")).as_deref(),
            Some("Editor.exe")
        );
        assert_eq!(process_basename(&path(r"C:\Synthetic\LoGoNuI.exe")), None);
    }
}
