use std::cell::{Cell, OnceCell};
use std::future::IntoFuture;
use std::io;
use std::io::Write;
use std::net::{Ipv4Addr, SocketAddr};
use std::ptr::{null, null_mut};
use std::thread;
use std::time::Duration;

use axum::Router;
use serde_json::json;
use tokio::{net::TcpListener, sync::oneshot};
use windows_sys::Win32::Foundation::{HINSTANCE, HWND, LPARAM, LRESULT, POINT, WPARAM};
use windows_sys::Win32::System::{LibraryLoader::GetModuleHandleW, Threading::GetCurrentProcessId};
use windows_sys::Win32::UI::{Shell::*, WindowsAndMessaging::*};
use windows_sys::{core::PCWSTR, w};

const CLASS: PCWSTR = w!("WorkTraceRustIsolatedTray");
const TITLE: &str = "WorkTrace Rust (Isolated)";
const TRAY_EVENT: u32 = WM_APP + 1;
const OPEN: u32 = 101;
const EXIT: u32 = 102;

pub async fn serve(listener: TcpListener, app: Router) -> io::Result<()> {
    let addr = listener.local_addr()?;
    let url = console_url(addr)?;
    let (ready, opened) = oneshot::channel();
    let (done, mut stopped) = oneshot::channel();
    let thread = thread::Builder::new()
        .name("worktrace-tray".into())
        .spawn(move || {
            let result = run(&url, ready);
            let _ = done.send(());
            result
        })?;
    let window = match opened.await {
        Ok(window) => window,
        Err(_) => return join_tray(thread),
    };
    let (shutdown, shutdown_requested) = oneshot::channel::<()>();
    let server = axum::serve(listener, app)
        .with_graceful_shutdown(async move {
            let _ = shutdown_requested.await;
        })
        .into_future();
    tokio::pin!(server);
    let _ = writeln!(
        io::stdout(),
        "{}",
        json!({"listening": addr.to_string(), "mode": "tray"})
    );
    let (http_result, tray_exited) = tokio::select! {
        result = &mut server => (Some(result), false),
        _ = &mut stopped => (None, true),
        _ = tokio::signal::ctrl_c() => (None, false),
    };
    if !tray_exited {
        close_window(window);
    }
    let _ = shutdown.send(());
    let http_result = match http_result {
        Some(result) => result,
        // An open event stream must not keep the candidate running after the tray exits.
        None => tokio::time::timeout(Duration::from_secs(3), &mut server)
            .await
            .unwrap_or(Ok(())),
    };
    if !tray_exited {
        let _ = stopped.await;
    }
    join_tray(thread)?;
    http_result
}

fn join_tray(thread: thread::JoinHandle<io::Result<()>>) -> io::Result<()> {
    thread
        .join()
        .map_err(|_| io::Error::other("The isolated tray thread stopped unexpectedly"))?
}

fn console_url(addr: SocketAddr) -> io::Result<String> {
    if addr.ip() != Ipv4Addr::LOCALHOST || addr.port() == 0 {
        return Err(io::Error::other(
            "The tray requires a bound 127.0.0.1 address",
        ));
    }
    Ok(format!("http://{addr}/"))
}

fn close_window(window: usize) {
    // An HWND can be recycled after the tray exits; do not post to another process.
    let hwnd = window as HWND;
    unsafe {
        let mut pid = 0;
        GetWindowThreadProcessId(hwnd, &mut pid);
        if pid == GetCurrentProcessId() {
            PostMessageW(hwnd, WM_CLOSE, 0, 0);
        }
    }
}

fn dispatch(command: u32, url: &str, open: impl FnOnce(&str), exit: impl FnOnce()) {
    match command {
        OPEN => open(url),
        EXIT => exit(),
        _ => (),
    }
}

struct WindowState<'a> {
    url: &'a str,
    notify: OnceCell<NOTIFYICONDATAW>,
    version4: Cell<bool>,
    taskbar_created: u32,
}

fn run(url: &str, ready: oneshot::Sender<usize>) -> io::Result<()> {
    // The window, state pointer, icon and message loop are owned by this one thread.
    unsafe {
        let instance = GetModuleHandleW(null());
        if instance.is_null() {
            return Err(io::Error::last_os_error());
        }
        let class = WNDCLASSW {
            lpfnWndProc: Some(window_proc),
            hInstance: instance,
            lpszClassName: CLASS,
            ..Default::default()
        };
        if RegisterClassW(&class) == 0 {
            return Err(io::Error::last_os_error());
        }
        let _class = RegisteredClass(instance);
        let state = WindowState {
            url,
            notify: OnceCell::new(),
            version4: Cell::new(false),
            taskbar_created: RegisterWindowMessageW(w!("TaskbarCreated")),
        };
        let title = utf16(TITLE);
        let hwnd = CreateWindowExW(
            WS_EX_TOOLWINDOW,
            CLASS,
            title.as_ptr(),
            WS_OVERLAPPED,
            0,
            0,
            0,
            0,
            null_mut(),
            null_mut(),
            instance,
            (&raw const state).cast(),
        );
        if hwnd.is_null() {
            return Err(io::Error::last_os_error());
        }
        let icon = LoadIconW(null_mut(), IDI_INFORMATION);
        if icon.is_null() {
            let error = io::Error::last_os_error();
            DestroyWindow(hwnd);
            return Err(error);
        }
        let mut notify = NOTIFYICONDATAW {
            cbSize: size_of::<NOTIFYICONDATAW>() as u32,
            hWnd: hwnd,
            uID: 1,
            uFlags: NIF_MESSAGE | NIF_ICON | NIF_TIP | NIF_SHOWTIP,
            uCallbackMessage: TRAY_EVENT,
            hIcon: icon,
            ..Default::default()
        };
        for (slot, code_unit) in notify.szTip.iter_mut().zip(TITLE.encode_utf16()) {
            *slot = code_unit;
        }
        notify.Anonymous.uVersion = NOTIFYICON_VERSION_4;
        state.notify.get_or_init(|| notify);
        if !state.add_icon() {
            DestroyWindow(hwnd);
            return Err(io::Error::other(
                "Windows did not accept the isolated tray icon",
            ));
        }
        if ready.send(hwnd as usize).is_err() {
            DestroyWindow(hwnd);
            return Ok(());
        }
        let mut msg = MSG::default();
        loop {
            match GetMessageW(&mut msg, null_mut(), 0, 0) {
                -1 => {
                    let error = io::Error::last_os_error();
                    DestroyWindow(hwnd);
                    return Err(error);
                }
                0 => {
                    if IsWindow(hwnd) != 0 {
                        DestroyWindow(hwnd);
                    }
                    return Ok(());
                }
                _ => {
                    TranslateMessage(&msg);
                    DispatchMessageW(&msg);
                }
            }
        }
    }
}

struct RegisteredClass(HINSTANCE);

impl Drop for RegisteredClass {
    fn drop(&mut self) {
        unsafe {
            UnregisterClassW(CLASS, self.0);
        }
    }
}

impl WindowState<'_> {
    fn add_icon(&self) -> bool {
        let Some(notify) = self.notify.get() else {
            return false;
        };
        unsafe {
            if Shell_NotifyIconW(NIM_ADD, notify) == 0 {
                return false;
            }
            self.version4
                .set(Shell_NotifyIconW(NIM_SETVERSION, notify) != 0);
        }
        true
    }

    fn command(&self, hwnd: HWND, command: u32) {
        dispatch(
            command,
            self.url,
            |url| {
                let url = utf16(url);
                let result = unsafe {
                    ShellExecuteW(
                        hwnd,
                        w!("open"),
                        url.as_ptr(),
                        null(),
                        null(),
                        SW_SHOWNORMAL,
                    )
                };
                if result as usize <= 32 {
                    let _ = writeln!(
                        io::stderr(),
                        "Windows could not open the isolated WorkTrace console"
                    );
                }
            },
            || unsafe {
                DestroyWindow(hwnd);
            },
        );
    }
}

fn menu_command(hwnd: HWND, point: Option<POINT>) -> u32 {
    unsafe {
        let menu = CreatePopupMenu();
        if menu.is_null() {
            return 0;
        }
        let title = utf16(TITLE);
        let mut point = point.unwrap_or(POINT { x: -1, y: -1 });
        let command = if ((point.x, point.y) != (-1, -1) || GetCursorPos(&mut point) != 0)
            && AppendMenuW(menu, MF_STRING | MF_GRAYED, 0, title.as_ptr()) != 0
            && AppendMenuW(menu, MF_SEPARATOR, 0, null()) != 0
            && AppendMenuW(
                menu,
                MF_STRING,
                OPEN as usize,
                w!("\u{6253}\u{5f00}\u{672c}\u{5730}\u{63a7}\u{5236}\u{53f0}"),
            ) != 0
            && AppendMenuW(menu, MF_STRING, EXIT as usize, w!("\u{9000}\u{51fa}")) != 0
        {
            SetMenuDefaultItem(menu, OPEN, 0);
            SetForegroundWindow(hwnd);
            let result = TrackPopupMenu(
                menu,
                TPM_RETURNCMD | TPM_NONOTIFY | TPM_RIGHTBUTTON,
                point.x,
                point.y,
                0,
                hwnd,
                null(),
            );
            PostMessageW(hwnd, WM_NULL, 0, 0);
            result as u32
        } else {
            0
        };
        DestroyMenu(menu);
        command
    }
}

unsafe extern "system" fn window_proc(hwnd: HWND, msg: u32, wp: WPARAM, lp: LPARAM) -> LRESULT {
    unsafe {
        if msg == WM_NCCREATE {
            let create = &*(lp as *const CREATESTRUCTW);
            SetWindowLongPtrW(hwnd, GWLP_USERDATA, create.lpCreateParams as isize);
            return DefWindowProcW(hwnd, msg, wp, lp);
        }
        // Share an immutable reference: showing a menu can reenter the window procedure.
        let state_ptr = GetWindowLongPtrW(hwnd, GWLP_USERDATA) as *const WindowState<'_>;
        let Some(state) = state_ptr.as_ref() else {
            return DefWindowProcW(hwnd, msg, wp, lp);
        };
        match msg {
            TRAY_EVENT => {
                let v4 = state.version4.get();
                let event = lp as u32 & 0xffff;
                if (v4 && event == WM_CONTEXTMENU) || (!v4 && event == WM_RBUTTONUP) {
                    let point = v4.then_some(POINT {
                        x: wp as i16 as i32,
                        y: (wp >> 16) as i16 as i32,
                    });
                    state.command(hwnd, menu_command(hwnd, point));
                } else if (v4 && (event == NIN_SELECT || event == (NIN_SELECT | NINF_KEY)))
                    || (!v4 && event == WM_LBUTTONDBLCLK)
                {
                    state.command(hwnd, OPEN);
                }
                0
            }
            WM_COMMAND => {
                state.command(hwnd, wp as u32 & 0xffff);
                0
            }
            WM_CLOSE => {
                EndMenu();
                DestroyWindow(hwnd);
                0
            }
            WM_DESTROY => {
                if let Some(notify) = state.notify.get() {
                    Shell_NotifyIconW(NIM_DELETE, notify);
                }
                PostQuitMessage(0);
                0
            }
            identity if identity == state.taskbar_created && identity != 0 => {
                state.add_icon();
                0
            }
            _ => DefWindowProcW(hwnd, msg, wp, lp),
        }
    }
}

fn utf16(text: &str) -> Vec<u16> {
    text.encode_utf16().chain(std::iter::once(0)).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_the_bound_loopback_address_can_be_opened() {
        let url = console_url("127.0.0.1:18799".parse().unwrap()).unwrap();
        for address in [
            "0.0.0.0:18799",
            "127.0.0.1:0",
            "127.0.0.2:18799",
            "[::1]:18799",
        ] {
            assert!(console_url(address.parse().unwrap()).is_err());
        }
        let opened = Cell::new(false);
        dispatch(
            OPEN,
            &url,
            |link| {
                assert_eq!(link, "http://127.0.0.1:18799/");
                opened.set(true);
            },
            || panic!("Open should not exit"),
        );
        assert!(opened.get());
    }

    #[test]
    fn unknown_or_disabled_commands_do_not_open_or_exit() {
        let exited = Cell::new(false);
        for command in [0, 3, u32::MAX] {
            dispatch(
                command,
                "",
                |_| panic!("Unknown command should not open a browser"),
                || panic!("Unknown command should not exit"),
            );
        }
        dispatch(
            EXIT,
            "",
            |_| panic!("Exit should not open a browser"),
            || exited.set(true),
        );
        assert!(exited.get());
    }
}
