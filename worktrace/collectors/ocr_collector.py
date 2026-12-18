"""Hybrid screen content collector: bounded UIA semantic text + zero-image RAM OCR fallback."""

from __future__ import annotations

import hashlib
import time
from typing import Any, Optional

import numpy as np
from PIL import Image

from worktrace.collectors import win32_utils
from worktrace.collectors.base import BaseCollector
from worktrace.config import AppConfig

_MIN_UIA_TEXT_CHARS = 20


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


class ScreenContentCollector(BaseCollector):
    """Captures screen text via bounded UIA first, falling back to in-memory RAM OCR."""

    name = "screen_content"

    def __init__(self, config: AppConfig, db: Any, privacy: Any) -> None:
        super().__init__(config, db, privacy)
        self._last_uia_hashes: dict[int, str] = {}
        self._last_dhash: str = ""
        self._uia_consecutive_errors: int = 0
        self._uia_backoff_until: float = 0.0
        self._ocr_engine: Optional[Any] = None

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

            self._ocr_engine = RapidOCR()
        return self._ocr_engine

    def _capture_screen_pil(self) -> Optional[Image.Image]:
        """Capture the primary monitor purely in memory; never write to disk."""
        import mss

        with mss.mss() as sct:
            monitors = sct.monitors
            monitor = monitors[1] if len(monitors) > 1 else monitors[0]
            shot = sct.grab(monitor)
            return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")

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

    def _collect_once(self) -> dict[str, Any]:
        info = win32_utils.get_foreground_window_info()
        if not info.hwnd and not info.process_name:
            return {"skipped": "no_window"}

        is_pwd = win32_utils.is_focused_control_password()
        url = win32_utils.extract_browser_url(info.hwnd, info.process_name)
        blocked, reason = self._privacy.is_blocked(
            process_name=info.process_name,
            window_title=info.window_title,
            url=url or None,
            is_password=is_pwd,
        )
        if blocked:
            return {"skipped": reason}

        safe_title = self._privacy.redact(info.window_title)
        safe_url = self._privacy.redact(url)
        uia_cfg = self._config.collectors.uia_semantic
        ram_cfg = self._config.collectors.ram_ocr

        uia_text = ""
        if uia_cfg.enabled and time.monotonic() >= self._uia_backoff_until:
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
                if ram_cfg.fallback_only or not ram_cfg.enabled:
                    return {
                        "row_id": uia_row_id,
                        "capture_method": "uia_semantic",
                        "chars": len(redacted_uia),
                    }
            elif ram_cfg.fallback_only or not ram_cfg.enabled:
                return {"skipped": "uia_unchanged"}

        if ram_cfg.enabled and (not ram_cfg.fallback_only or not uia_ok):
            img = self._capture_screen_pil()
            if img is None:
                return {"skipped": "capture_failed"}
            try:
                dhash = compute_dhash(img)
                if (
                    self._last_dhash
                    and hamming_distance(self._last_dhash, dhash)
                    < ram_cfg.min_dhash_distance
                ):
                    return {"skipped": "dhash_unchanged", "dhash": dhash}
                self._last_dhash = dhash
                ocr_text = self._run_ram_ocr(img)
            finally:
                img.close()
                del img

            if not ocr_text.strip():
                return {"skipped": "empty_ocr"}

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
            return {
                "row_id": row_id,
                "capture_method": "ram_ocr",
                "chars": len(redacted_ocr),
            }

        if uia_row_id is not None:
            return {"row_id": uia_row_id, "capture_method": "uia_semantic"}
        return {"skipped": "no_content"}
