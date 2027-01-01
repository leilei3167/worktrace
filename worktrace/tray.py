"""Windows system tray application embedding FastAPI/Uvicorn and collectors."""

from __future__ import annotations

import logging
import os
import sys
import threading
import time
import webbrowser
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

import pystray
import uvicorn
from PIL import Image, ImageDraw

if TYPE_CHECKING:
    from pystray._base import Icon

from worktrace.collectors.win32_utils import (
    get_auto_start_enabled,
    set_auto_start_enabled,
)
from worktrace.config import CONFIG_FILENAME, save_config
from worktrace.main import ensure_stdio_streams
from worktrace.services.autostart import (
    build_autostart_command,
    reconcile_autostart_on_startup,
)
from worktrace.web.app import create_app

logger = logging.getLogger("worktrace.tray")


def create_tray_icon_image(paused: bool = False) -> Image.Image:
    """Generate a 64x64 RGBA tray icon image without external asset files.

    Active mode uses a blue/green palette; paused mode uses an amber palette.
    """
    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    if paused:
        bg_color = (217, 119, 6, 255)  # amber-600
        ring_color = (251, 191, 36, 255)  # amber-400
        badge_color = (245, 158, 11, 255)  # amber-500
    else:
        bg_color = (37, 99, 235, 255)  # blue-600
        ring_color = (56, 189, 248, 255)  # sky-400
        badge_color = (16, 185, 129, 255)  # emerald-500

    # Outer badge circle
    draw.ellipse((4, 4, 60, 60), fill=bg_color, outline=ring_color, width=3)

    # Stylized "W" trace polyline in white
    trace_points = [
        (16, 23),
        (23, 41),
        (32, 27),
        (41, 41),
        (48, 23),
    ]
    draw.line(trace_points, fill=(255, 255, 255, 255), width=5, joint="curve")

    # Status indicator dot at bottom-right
    draw.ellipse(
        (44, 44, 59, 59),
        fill=badge_color,
        outline=(255, 255, 255, 255),
        width=2,
    )
    return img


def _auto_start_command() -> str:
    """Build the command string registered in HKCU Run for Windows auto-start."""
    return build_autostart_command()


class WorkTraceTrayApp:
    """System tray host for WorkTrace Web Console, MCP endpoint, and collectors."""

    def __init__(
        self,
        data_dir: str | Path | None = None,
        host: Optional[str] = None,
        port: Optional[int] = None,
        open_browser_on_start: bool = False,
        restart_args: Optional[list[str]] = None,
    ) -> None:
        self.app = create_app(data_dir=data_dir, start_collectors=True)
        self.data_dir: Path = self.app.state.data_dir
        ensure_stdio_streams(self.data_dir)
        self._is_first_run = not (self.data_dir / CONFIG_FILENAME).exists()
        self.manager = self.app.state.manager
        self.updater = getattr(self.app.state, "updater", None)
        cfg = self.app.state.config

        self.host = host or cfg.server.host or "127.0.0.1"
        self.port = int(port or cfg.server.port or 18765)
        self.open_browser_on_start = open_browser_on_start
        self._restart_args = list(restart_args) if restart_args is not None else ["--tray"]

        self._server: Optional[uvicorn.Server] = None
        self._server_thread: Optional[threading.Thread] = None
        self._icon: Optional[Icon] = None
        self._stop_lock = threading.Lock()
        self._stopped = False

        if self.updater is not None:
            self.updater.set_shutdown_callback(self._on_exit)
            self.updater.set_runtime_context(
                restart_args=self._restart_args,
                health_url=f"{self.console_url}api/status",
                on_update_found=self._on_update_found,
            )

    @property
    def console_url(self) -> str:
        """Return the local browser URL for the Web Console."""
        browser_host = "127.0.0.1" if self.host in {"0.0.0.0", "::"} else self.host
        return f"http://{browser_host}:{self.port}/"

    def _start_server(self) -> None:
        ensure_stdio_streams(self.app.state.data_dir)
        uv_config = uvicorn.Config(
            self.app,
            host=self.host,
            port=self.port,
            log_level="warning",
            log_config=None,
            access_log=False,
        )
        server = uvicorn.Server(uv_config)
        server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
        self._server = server

        thread = threading.Thread(
            target=server.run,
            name="WorkTraceUvicorn",
            daemon=True,
        )
        thread.start()
        self._server_thread = thread

        deadline = time.monotonic() + 5.0
        while not server.started and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.05)

    def _stop_server(self) -> None:
        with self._stop_lock:
            if self._stopped:
                return
            self._stopped = True

        if self._server is not None:
            self._server.should_exit = True
        if self._server_thread is not None and self._server_thread.is_alive():
            self._server_thread.join(timeout=5.0)

    def _refresh_icon(self) -> None:
        if self._icon is None:
            return
        try:
            self._icon.icon = create_tray_icon_image(
                paused=self.manager.privacy.is_paused()
            )
            self._icon.update_menu()
        except Exception as exc:
            logger.debug("Failed to refresh tray icon: %s", exc)

    def _on_open_console(self, icon: Any = None, item: Any = None) -> None:
        webbrowser.open(self.console_url)

    def _on_toggle_pause(self, icon: Any = None, item: Any = None) -> None:
        if self.manager.privacy.is_paused():
            self.manager.resume()
        else:
            self.manager.pause_for(minutes=30.0)
        self._refresh_icon()

    def _on_privacy_mode_30m(self, icon: Any = None, item: Any = None) -> None:
        self.manager.pause_for(minutes=30.0)
        self._refresh_icon()

    def _on_sync_now(self, icon: Any = None, item: Any = None) -> None:
        def _worker() -> None:
            try:
                self.manager.sync_now()
            except Exception as exc:
                logger.warning("Tray sync_now failed: %s", exc)

        threading.Thread(target=_worker, name="TraySyncNow", daemon=True).start()

    def _on_generate_cards(self, icon: Any = None, item: Any = None) -> None:
        def _worker() -> None:
            try:
                self.manager.llm_summarizer.generate_work_cards()
            except Exception as exc:
                logger.warning("Tray generate_work_cards failed: %s", exc)

        threading.Thread(target=_worker, name="TrayGenCards", daemon=True).start()

    def _is_auto_start_checked(self, item: Any = None) -> bool:
        return bool(get_auto_start_enabled("WorkTrace"))

    def _on_toggle_auto_start(self, icon: Any = None, item: Any = None) -> None:
        new_state = not self._is_auto_start_checked()
        set_auto_start_enabled(
            enabled=new_state,
            command=_auto_start_command(),
            app_name="WorkTrace",
        )
        cfg = self.manager.config.model_copy(deep=True)
        cfg.server.auto_start = new_state
        self.manager.update_config(cfg)
        self._refresh_icon()

    def _on_exit(self, icon: Any = None, item: Any = None) -> None:
        self._stop_server()
        if icon is not None:
            try:
                icon.stop()
            except Exception:
                pass
        elif self._icon is not None:
            try:
                self._icon.stop()
            except Exception:
                pass

    def _on_update_found(self, info: dict[str, Any]) -> None:
        self._refresh_icon()
        ver = str(info.get("latest_version") or info.get("target_version") or "").strip()
        if self._icon is not None and ver:
            try:
                self._icon.notify(
                    f"发现新版本 {ver}，打开控制台即可一键更新。",
                    "WorkTrace 更新提醒",
                )
            except Exception as exc:
                logger.debug("Tray update notification failed: %s", exc)

    def _update_menu_label(self, item: Any = None) -> str:
        if self.updater is not None:
            st = self.updater.brief_status()
            if st.get("has_update") and st.get("latest_version"):
                ver = str(st["latest_version"])
                if not ver.startswith(("v", "V")):
                    ver = f"v{ver}"
                return f"⬆️ 发现新版本 {ver}（点击更新）"
        return "检查更新"

    def _on_update_menu_click(self, icon: Any = None, item: Any = None) -> None:
        if self.updater is not None and self.updater.brief_status().get("has_update"):
            webbrowser.open(self.console_url)
            return

        def _worker() -> None:
            if self.updater is None:
                return
            try:
                res = self.updater.check_for_updates(force=True)
                self._refresh_icon()
                if res.get("has_update"):
                    webbrowser.open(self.console_url)
            except Exception as exc:
                logger.warning("Tray update check failed: %s", exc)

        threading.Thread(target=_worker, name="TrayCheckUpdate", daemon=True).start()

    def build_menu(self) -> pystray.Menu:
        """Build and return the pystray Menu for inspection or tray attachment."""
        return pystray.Menu(
            pystray.MenuItem(
                "打开配置与查询控制台",
                self._on_open_console,
                default=True,
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                lambda _item: (
                    "恢复采集" if self.manager.privacy.is_paused() else "暂停采集"
                ),
                self._on_toggle_pause,
            ),
            pystray.MenuItem(
                "隐私模式（暂停 30 分钟）",
                self._on_privacy_mode_30m,
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                "立即同步（AI / Git / 每日记忆）",
                self._on_sync_now,
            ),
            pystray.MenuItem(
                "生成今日工作卡片（LLM）",
                self._on_generate_cards,
            ),
            pystray.MenuItem(
                self._update_menu_label,
                self._on_update_menu_click,
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                "开机自动启动",
                self._on_toggle_auto_start,
                checked=self._is_auto_start_checked,
            ),
            pystray.MenuItem(
                "退出 WorkTrace",
                self._on_exit,
            ),
        )

    def run(self) -> None:
        """Start the embedded Web/MCP server and block on the system tray icon loop."""
        if getattr(sys, "frozen", False):
            try:
                reconcile_autostart_on_startup(bool(self.manager.config.server.auto_start))
            except Exception as exc:
                logger.warning("Auto-start startup reconcile failed: %s", exc)
        self._start_server()
        if self._is_first_run:
            try:
                save_config(self.manager.config, self.data_dir)
            except Exception as exc:
                logger.warning("Failed to persist initial config.json: %s", exc)
        no_browser = os.environ.get("WORKTRACE_NO_BROWSER", "").strip().lower() in {
            "1",
            "true",
            "yes",
        }
        if not no_browser and (self.open_browser_on_start or self._is_first_run):
            webbrowser.open(self.console_url)

        icon = pystray.Icon(
            "WorkTrace",
            icon=create_tray_icon_image(paused=self.manager.privacy.is_paused()),
            title=f"WorkTrace ({self.console_url})",
            menu=self.build_menu(),
        )
        self._icon = icon
        try:
            icon.run()
        finally:
            self._stop_server()
