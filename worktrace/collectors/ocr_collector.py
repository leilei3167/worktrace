"""Hybrid screen content collector: bounded UIA semantic text + zero-image RAM OCR fallback."""

from __future__ import annotations

import base64
import hashlib
import io
import time
from typing import Any, Optional

import numpy as np
from PIL import Image

from worktrace.collectors import win32_utils
from worktrace.collectors.base import BaseCollector
from worktrace.config import AppConfig

_MIN_UIA_TEXT_CHARS = 20
_MAX_OCR_WIDTH = 1280
_WINDOW_STABLE_WAIT_SEC = 1.5
_VISUAL_PRIORITY_PROCESSES: frozenset[str] = frozenset(
    {"feishu.exe", "lark.exe", "dingtalk.exe", "wxwork.exe"}
)
_NOISE_OCR_PROCESSES: frozenset[str] = frozenset(
    {
        "snipaste.exe",
        "searchhost.exe",
        "shellexperiencehost.exe",
        "lockapp.exe",
        "startmenuexperiencehost.exe",
        "textinputhost.exe",
        "applicationframehost.exe",
    }
)
_FEISHU_PANE_CROP_RATIO = 0.28
_FEISHU_PANE_CROP_MIN_WIDTH = 700


def _create_mss_instance() -> Any:
    import mss

    mss_cls = getattr(mss, "MSS", None)
    if mss_cls is not None:
        return mss_cls()
    return mss.mss()


def _is_visual_priority_process(process_name: str) -> bool:
    proc_lower = (process_name or "").strip().lower()
    if proc_lower in _VISUAL_PRIORITY_PROCESSES:
        return True
    return any(tok in proc_lower for tok in ("feishu", "lark", "dingtalk", "wxwork"))


def _is_feishu_process(process_name: str) -> bool:
    proc_lower = (process_name or "").strip().lower()
    return proc_lower in ("feishu.exe", "lark.exe") or any(
        tok in proc_lower for tok in ("feishu", "lark")
    )


def _crop_feishu_right_pane(img: Image.Image, process_name: str) -> Image.Image:
    """Crop out the left 28% navigation rail & unread chat list on Feishu/Lark windows."""
    if _is_feishu_process(process_name) and img.width >= _FEISHU_PANE_CROP_MIN_WIDTH:
        crop_left = int(img.width * _FEISHU_PANE_CROP_RATIO)
        if 0 < crop_left < img.width - 100:
            cropped = img.crop((crop_left, 0, img.width, img.height))
            return cropped
    return img


def _clamp_window_region(
    rect: Optional[tuple[int, int, int, int]],
    virtual_bounds: dict[str, int],
    fallback_monitor: dict[str, int],
) -> dict[str, int]:
    if not rect:
        return fallback_monitor
    left, top, width, height = rect
    right = left + width
    bottom = top + height

    v_left = int(virtual_bounds.get("left", 0))
    v_top = int(virtual_bounds.get("top", 0))
    v_right = v_left + int(virtual_bounds.get("width", 0))
    v_bottom = v_top + int(virtual_bounds.get("height", 0))

    c_left = max(left, v_left)
    c_top = max(top, v_top)
    c_right = min(right, v_right)
    c_bottom = min(bottom, v_bottom)
    c_width = c_right - c_left
    c_height = c_bottom - c_top

    if c_width < 80 or c_height < 80:
        return fallback_monitor
    return {"left": c_left, "top": c_top, "width": c_width, "height": c_height}


def compute_dhash(img: Image.Image, hash_size: int = 8) -> str:
    """Compute an 8x8 difference hash (64-bit) as a 16-char lowercase hex string."""
    resampling = getattr(Image, "Resampling", Image).LANCZOS
    gray = img.convert("L").resize((hash_size + 1, hash_size), resampling)
    pixels = np.asarray(gray, dtype=np.int16)
    diff = pixels[:, 1:] > pixels[:, :-1]
    bits = 0
    for val in diff.flat:
        bits = (bits << 1) | int(bool(val))
    width = (hash_size * hash_size) // 4
    return f"{bits:0{width}x}"


def hamming_distance(h1: str, h2: str) -> int:
    """Return Hamming distance between two hex dHash strings."""
    if not h1 or not h2:
        return 64
    try:
        return (int(h1, 16) ^ int(h2, 16)).bit_count()
    except ValueError:
        return 64


def capture_redacted_screenshot_jpeg_b64(
    max_width: int = 1280,
    quality: int = 65,
) -> Optional[str]:
    """Capture the primary monitor in-memory, downscale, and return base64 JPEG (zero disk files)."""
    try:
        with _create_mss_instance() as sct:
            monitors = sct.monitors
            monitor = monitors[1] if len(monitors) > 1 else monitors[0]
            shot = sct.grab(monitor)
            img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
    except Exception:
        return None

    buf = io.BytesIO()
    try:
        if max_width > 0 and img.width > max_width:
            ratio = max_width / float(img.width)
            new_height = max(1, int(round(img.height * ratio)))
            resampling = getattr(Image, "Resampling", Image).LANCZOS
            img = img.resize((max_width, new_height), resampling)
        img.save(buf, format="JPEG", quality=max(10, min(95, int(quality))))
        return base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        return None
    finally:
        try:
            img.close()
        except Exception:
            pass
        buf.close()


class ScreenContentCollector(BaseCollector):
    """Captures screen text via bounded UIA first, falling back to in-memory RAM OCR."""

    name = "screen_content"

    def __init__(self, config: AppConfig, db: Any, privacy: Any) -> None:
        super().__init__(config, db, privacy)
        self._last_uia_hashes: dict[int, str] = {}
        self._last_dhash: str = ""
        self._last_dhash_by_hwnd: dict[int, str] = {}
        self._last_hwnd: int = 0
        self._hwnd_stable_since: float = 0.0
        self._captured_for_current_hwnd: bool = False
        self._hwnd_stable_wait_sec: float = _WINDOW_STABLE_WAIT_SEC
        self._uia_consecutive_errors: int = 0
        self._uia_backoff_until: float = 0.0
        self._ocr_engine: Optional[Any] = None
        self._last_trigger_reason: Optional[str] = None
        self._last_skip_reason: Optional[str] = None
        self._last_capture_method: Optional[str] = None
        self._last_capture_ms: Optional[float] = None
        self._captures_count: int = 0

    def status(self) -> dict[str, Any]:
        base = super().status()
        with self._lock:
            base.update(
                {
                    "last_trigger_reason": self._last_trigger_reason,
                    "last_skip_reason": self._last_skip_reason,
                    "last_capture_method": self._last_capture_method,
                    "last_capture_ms": self._last_capture_ms,
                    "captures_count": self._captures_count,
                }
            )
        return base

    def is_enabled(self, config: AppConfig) -> bool:
        return bool(
            config.collectors.uia_semantic.enabled
            or config.collectors.ram_ocr.enabled
        )

    def _poll_interval_sec(self) -> float:
        uia = self._config.collectors.uia_semantic
        ram = self._config.collectors.ram_ocr
        if uia.enabled and ram.enabled:
            return min(float(uia.poll_interval_sec), float(ram.poll_interval_sec))
        if uia.enabled:
            return float(uia.poll_interval_sec)
        return float(ram.poll_interval_sec)

    def _get_ocr_engine(self) -> Any:
        if self._ocr_engine is None:
            from rapidocr_onnxruntime import RapidOCR

            try:
                self._ocr_engine = RapidOCR(intra_op_num_threads=2)
            except TypeError:
                self._ocr_engine = RapidOCR()
        return self._ocr_engine

    def _capture_screen_pil(self, hwnd: int = 0) -> Optional[Image.Image]:
        """Capture the foreground window (or primary monitor) purely in memory; never write to disk."""
        try:
            with _create_mss_instance() as sct:
                monitors = sct.monitors
                virtual = monitors[0]
                primary = monitors[1] if len(monitors) > 1 else monitors[0]
                rect = win32_utils.get_window_rect(hwnd) if hwnd else None
                region = _clamp_window_region(rect, virtual, primary)
                shot = sct.grab(region)
                img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
        except Exception:
            return None

        if img.width > _MAX_OCR_WIDTH:
            ratio = _MAX_OCR_WIDTH / float(img.width)
            new_height = max(1, int(round(img.height * ratio)))
            resampling = getattr(Image, "Resampling", Image).LANCZOS
            resized = img.resize((_MAX_OCR_WIDTH, new_height), resampling)
            img.close()
            return resized
        return img

    def _run_ram_ocr(self, img: Image.Image) -> str:
        """Run RapidOCR directly on an in-memory numpy array."""
        engine = self._get_ocr_engine()
        arr = np.asarray(img)
        result, _ = engine(arr)
        if not result:
            return ""
        lines = [
            str(item[1]).strip()
            for item in result
            if isinstance(item, (list, tuple)) and len(item) >= 2 and str(item[1]).strip()
        ]
        return "\n".join(lines)

    def _record_skip(self, reason: str, **extra: Any) -> dict[str, Any]:
        with self._lock:
            self._last_skip_reason = reason
        return {"skipped": reason, **extra}

    def _record_capture(
        self,
        *,
        row_id: Optional[int],
        capture_method: str,
        trigger_reason: str,
        elapsed_ms: float,
        chars: Optional[int] = None,
    ) -> dict[str, Any]:
        with self._lock:
            self._last_trigger_reason = trigger_reason
            self._last_skip_reason = None
            self._last_capture_method = capture_method
            self._last_capture_ms = round(max(0.0, elapsed_ms), 1)
            self._captures_count += 1
        out: dict[str, Any] = {
            "row_id": row_id,
            "capture_method": capture_method,
            "trigger_reason": trigger_reason,
            "capture_ms": round(max(0.0, elapsed_ms), 1),
        }
        if chars is not None:
            out["chars"] = chars
        return out

    def _collect_once(self) -> dict[str, Any]:
        t0 = time.monotonic()
        info = win32_utils.get_foreground_window_info()
        if not info.hwnd and not info.process_name:
            return self._record_skip("no_window")

        now = time.monotonic()
        if info.hwnd != self._last_hwnd:
            self._last_hwnd = info.hwnd
            self._hwnd_stable_since = now
            self._captured_for_current_hwnd = False

        is_pwd = win32_utils.is_focused_control_password()
        url = win32_utils.extract_browser_url(info.hwnd, info.process_name)
        blocked, reason = self._privacy.is_blocked(
            process_name=info.process_name,
            window_title=info.window_title,
            url=url or None,
            is_password=is_pwd,
        )
        if blocked:
            return self._record_skip(reason)

        if (info.process_name or "").strip().lower() in _NOISE_OCR_PROCESSES:
            return self._record_skip("noise_process")

        safe_title = self._privacy.redact(info.window_title)
        safe_url = self._privacy.redact(url)
        uia_cfg = self._config.collectors.uia_semantic
        ram_cfg = self._config.collectors.ram_ocr

        is_visual_priority = _is_visual_priority_process(info.process_name)
        uia_text = ""
        if (
            not is_visual_priority
            and uia_cfg.enabled
            and time.monotonic() >= self._uia_backoff_until
        ):
            try:
                uia_text = win32_utils.extract_uia_semantic_text(
                    info.hwnd,
                    max_depth=uia_cfg.max_depth,
                    max_nodes=uia_cfg.max_nodes,
                )
                self._uia_consecutive_errors = 0
            except Exception:
                self._uia_consecutive_errors += 1
                backoff = min(60.0, 2.0 ** min(self._uia_consecutive_errors, 6))
                self._uia_backoff_until = time.monotonic() + backoff
                uia_text = ""

        uia_ok = len(uia_text.strip()) >= _MIN_UIA_TEXT_CHARS
        uia_row_id: Optional[int] = None

        if uia_ok:
            text_hash = hashlib.sha256(uia_text.encode("utf-8")).hexdigest()
            if self._last_uia_hashes.get(info.hwnd) != text_hash:
                self._last_uia_hashes[info.hwnd] = text_hash
                redacted_uia = self._privacy.redact(uia_text)
                uia_row_id = self._db.insert_ocr_record(
                    captured_at=win32_utils.now_iso(),
                    process_name=info.process_name,
                    window_title=safe_title,
                    ocr_text=redacted_uia,
                    capture_method="uia_semantic",
                    url=safe_url,
                    frame_hash=text_hash,
                )
                self._captured_for_current_hwnd = True
                if not is_visual_priority and (ram_cfg.fallback_only or not ram_cfg.enabled):
                    return self._record_capture(
                        row_id=uia_row_id,
                        capture_method="uia_semantic",
                        trigger_reason="uia_update",
                        elapsed_ms=(time.monotonic() - t0) * 1000.0,
                        chars=len(redacted_uia),
                    )
            elif not is_visual_priority and (ram_cfg.fallback_only or not ram_cfg.enabled):
                return self._record_skip("uia_unchanged")

        if ram_cfg.enabled and (is_visual_priority or not ram_cfg.fallback_only or not uia_ok):
            img = self._capture_screen_pil(info.hwnd)
            if img is None:
                return self._record_skip("capture_failed")
            cropped = _crop_feishu_right_pane(img, info.process_name)
            if cropped is not img:
                img.close()
                img = cropped
            try:
                dhash = compute_dhash(img)
                prev_dhash = self._last_dhash_by_hwnd.get(info.hwnd, "")
                dhash_dist = hamming_distance(prev_dhash, dhash)
                stable_sec = time.monotonic() - self._hwnd_stable_since

                trigger_reason: Optional[str] = None
                if not self._captured_for_current_hwnd:
                    if stable_sec >= self._hwnd_stable_wait_sec:
                        trigger_reason = "window_switch"
                    elif dhash_dist >= ram_cfg.min_dhash_distance:
                        trigger_reason = "visual_change"
                    else:
                        return self._record_skip("window_settling", dhash=dhash)
                elif dhash_dist >= ram_cfg.min_dhash_distance:
                    trigger_reason = "visual_change"
                else:
                    return self._record_skip("dhash_unchanged", dhash=dhash)

                try:
                    ocr_text = self._run_ram_ocr(img)
                except Exception as exc:
                    return self._record_skip(
                        f"ocr_error:{type(exc).__name__}",
                        error=str(exc),
                        dhash=dhash,
                    )

                self._last_dhash = dhash
                self._last_dhash_by_hwnd[info.hwnd] = dhash
                self._captured_for_current_hwnd = True
            finally:
                img.close()
                del img

            if not ocr_text.strip():
                return self._record_skip("empty_ocr")

            redacted_ocr = self._privacy.redact(ocr_text)
            row_id = self._db.insert_ocr_record(
                captured_at=win32_utils.now_iso(),
                process_name=info.process_name,
                window_title=safe_title,
                ocr_text=redacted_ocr,
                capture_method="ram_ocr",
                url=safe_url,
                frame_hash=dhash,
            )
            return self._record_capture(
                row_id=row_id,
                capture_method="ram_ocr",
                trigger_reason=trigger_reason,
                elapsed_ms=(time.monotonic() - t0) * 1000.0,
                chars=len(redacted_ocr),
            )

        if uia_row_id is not None:
            return self._record_capture(
                row_id=uia_row_id,
                capture_method="uia_semantic",
                trigger_reason="uia_update",
                elapsed_ms=(time.monotonic() - t0) * 1000.0,
            )
        return self._record_skip("no_content")
