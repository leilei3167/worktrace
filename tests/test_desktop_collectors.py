"""Unit and mocked integration tests for Windows desktop hybrid collectors."""

from __future__ import annotations

import os
import time
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pytest
from PIL import Image, ImageDraw

from worktrace.collectors import win32_utils
from worktrace.collectors.clipboard_collector import ClipboardCollector
from worktrace.collectors.input_collector import KeyboardBufferCollector
from worktrace.collectors.ocr_collector import (
    ScreenContentCollector,
    compute_dhash,
    hamming_distance,
)
from worktrace.collectors.win32_utils import WindowInfo
from worktrace.collectors.window_collector import (
    WindowCollector,
    classify_window,
    extract_project_hint,
)
from worktrace.config import AppConfig
from worktrace.privacy import PrivacyGuard
from worktrace.storage.db import WorkTraceDB


@pytest.fixture()
def env(tmp_path: Path):
    cfg = AppConfig()
    db = WorkTraceDB(tmp_path / "worktrace.db")
    privacy = PrivacyGuard(cfg)
    yield cfg, db, privacy, tmp_path
    db.close()


# ----------------------------------------------------------------------
# WindowCollector tests
# ----------------------------------------------------------------------
def test_window_classification_and_project_hint() -> None:
    assert classify_window("Code.exe", "main.py - worktrace - Visual Studio Code") == "coding"
    assert classify_window("chrome.exe", "GitHub") == "browser"
    assert classify_window("Feishu.exe", "Engineering") == "im"
    assert classify_window("WINWORD.EXE", "Spec.docx") == "docs"
    assert classify_window("WindowsTerminal.exe", "C:\\dev\\worktrace") == "terminal"
    assert classify_window("Figma.exe", "Design") == "design"
    assert classify_window("unknown.exe", "Misc") == "other"

    assert (
        extract_project_hint("Code.exe", "ocr_collector.py - worktrace - Visual Studio Code")
        == "worktrace"
    )
    assert extract_project_hint("pycharm64.exe", "my-repo – app.py") == "my-repo"
    assert (
        extract_project_hint("WindowsTerminal.exe", "pwsh - C:\\Users\\dev\\alpha-proj")
        == "alpha-proj"
    )


def test_window_collector_heartbeat_afk_and_privacy(env, monkeypatch) -> None:
    cfg, db, privacy, _ = env
    cfg.collectors.window.afk_threshold_sec = 60
    collector = WindowCollector(cfg, db, privacy)

    monkeypatch.setattr(
        win32_utils,
        "get_foreground_window_info",
        lambda: WindowInfo(
            hwnd=101,
            pid=42,
            process_name="Code.exe",
            app_name="VS Code",
            window_title="app.py - myproj - Visual Studio Code",
        ),
    )
    monkeypatch.setattr(win32_utils, "get_idle_seconds", lambda: 5.0)
    monkeypatch.setattr(win32_utils, "extract_browser_url", lambda hwnd, proc: "")

    res1 = collector.sync_now()
    res2 = collector.sync_now()
    assert res1["ok"] and res2["ok"]
    assert res1["row_id"] == res2["row_id"]
    assert res1["category"] == "coding"
    assert res1["is_afk"] is False

    # AFK state flips -> new row
    monkeypatch.setattr(win32_utils, "get_idle_seconds", lambda: 120.0)
    res3 = collector.sync_now()
    assert res3["is_afk"] is True
    assert res3["row_id"] != res1["row_id"]

    # Blacklisted browser domain -> skipped
    monkeypatch.setattr(
        win32_utils,
        "get_foreground_window_info",
        lambda: WindowInfo(
            hwnd=202,
            pid=99,
            process_name="chrome.exe",
            app_name="Google Chrome",
            window_title="Sign in - Google",
        ),
    )
    monkeypatch.setattr(
        win32_utils,
        "extract_browser_url",
        lambda hwnd, proc: "https://accounts.google.com/v3/signin",
    )
    res4 = collector.sync_now()
    assert "skipped" in res4

    rows = db._get_conn().execute("SELECT * FROM window_events ORDER BY id").fetchall()
    assert len(rows) == 2
    assert rows[0]["project_hint"] == "myproj"


# ----------------------------------------------------------------------
# ScreenContentCollector (dHash, zero-file RAM OCR, UIA-first hybrid)
# ----------------------------------------------------------------------
def _make_pattern_image(seed: int) -> Image.Image:
    img = Image.new("RGB", (128, 128), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    if seed == 1:
        draw.rectangle([10, 10, 60, 110], fill=(0, 0, 0))
        draw.line([70, 20, 120, 100], fill=(30, 30, 30), width=4)
    else:
        draw.ellipse([20, 20, 110, 110], fill=(10, 10, 10))
        draw.rectangle([0, 0, 40, 40], fill=(200, 50, 50))
    return img


def test_dhash_and_hamming_distance() -> None:
    img1 = _make_pattern_image(1)
    img1_copy = _make_pattern_image(1)
    img2 = _make_pattern_image(2)

    h1 = compute_dhash(img1)
    h1_copy = compute_dhash(img1_copy)
    h2 = compute_dhash(img2)

    assert len(h1) == 16
    assert hamming_distance(h1, h1_copy) == 0
    assert hamming_distance(h1, h2) >= 6


def test_screen_content_uia_first_and_dedup(env, monkeypatch) -> None:
    cfg, db, privacy, _ = env
    cfg.collectors.ram_ocr.fallback_only = True
    collector = ScreenContentCollector(cfg, db, privacy)

    monkeypatch.setattr(
        win32_utils,
        "get_foreground_window_info",
        lambda: WindowInfo(hwnd=300, pid=10, process_name="Code.exe", window_title="editor"),
    )
    monkeypatch.setattr(win32_utils, "is_focused_control_password", lambda: False)
    monkeypatch.setattr(win32_utils, "extract_browser_url", lambda hwnd, proc: "")
    monkeypatch.setattr(
        win32_utils,
        "extract_uia_semantic_text",
        lambda hwnd, max_depth=4, max_nodes=80: "def hello_world():\n    return 'token sk-abcdefghijklmnopqrstuvwxyz1234'",
    )

    ram_spy = MagicMock(side_effect=AssertionError("RAM OCR should not run when UIA succeeds"))
    monkeypatch.setattr(collector, "_capture_screen_pil", ram_spy)

    res1 = collector.sync_now()
    assert res1["capture_method"] == "uia_semantic"

    # Second call with identical UIA text is deduplicated
    res2 = collector.sync_now()
    assert res2["skipped"] == "uia_unchanged"

    rows = db._get_conn().execute("SELECT * FROM screen_ocr_records").fetchall()
    assert len(rows) == 1
    assert "[REDACTED_API_KEY]" in rows[0]["ocr_text"]
    assert "sk-abcdefghijklmnopqrstuvwxyz1234" not in rows[0]["ocr_text"]


def test_screen_content_ram_ocr_zero_files_on_disk(env, monkeypatch) -> None:
    cfg, db, privacy, tmp_path = env
    cfg.collectors.ram_ocr.fallback_only = True
    cfg.collectors.ram_ocr.min_dhash_distance = 6
    collector = ScreenContentCollector(cfg, db, privacy)

    monkeypatch.setattr(
        win32_utils,
        "get_foreground_window_info",
        lambda: WindowInfo(hwnd=400, pid=20, process_name="notepad.exe", window_title="Notes"),
    )
    monkeypatch.setattr(win32_utils, "is_focused_control_password", lambda: False)
    monkeypatch.setattr(win32_utils, "extract_browser_url", lambda hwnd, proc: "")
    # UIA returns too little text -> triggers RAM OCR fallback
    monkeypatch.setattr(
        win32_utils,
        "extract_uia_semantic_text",
        lambda hwnd, max_depth=4, max_nodes=80: "short",
    )

    img1 = _make_pattern_image(1)
    monkeypatch.setattr(collector, "_capture_screen_pil", lambda hwnd=0: img1.copy())

    # Fake RapidOCR engine returning numpy-processed text
    fake_engine = MagicMock(
        return_value=([[[[0, 0]], "Meeting notes password=supersecret", 0.99]], [0.01])
    )
    monkeypatch.setattr(collector, "_get_ocr_engine", lambda: fake_engine)

    # Ensure Image.save is never called
    save_spy = MagicMock(side_effect=AssertionError("Image.save must never be called"))
    monkeypatch.setattr(Image.Image, "save", save_spy)

    before_files = set(os.listdir(tmp_path))
    res1 = collector.sync_now()
    assert res1["capture_method"] == "ram_ocr"
    assert fake_engine.call_count == 1
    assert isinstance(fake_engine.call_args[0][0], np.ndarray)

    # Same frame -> skipped by dHash
    res2 = collector.sync_now()
    assert res2["skipped"] == "dhash_unchanged"
    assert fake_engine.call_count == 1

    # Different frame -> OCR runs again
    img2 = _make_pattern_image(2)
    monkeypatch.setattr(collector, "_capture_screen_pil", lambda hwnd=0: img2.copy())
    res3 = collector.sync_now()
    assert res3["capture_method"] == "ram_ocr"
    assert fake_engine.call_count == 2

    after_files = set(os.listdir(tmp_path))
    assert before_files == after_files  # No image files written to disk
    save_spy.assert_not_called()

    rows = db._get_conn().execute("SELECT * FROM screen_ocr_records ORDER BY id").fetchall()
    assert len(rows) == 2
    assert "password=[REDACTED]" in rows[0]["ocr_text"]
    assert "supersecret" not in rows[0]["ocr_text"]


def test_screen_content_uia_backoff_and_password_suppression(env, monkeypatch) -> None:
    cfg, db, privacy, _ = env
    cfg.collectors.ram_ocr.enabled = False
    collector = ScreenContentCollector(cfg, db, privacy)

    monkeypatch.setattr(
        win32_utils,
        "get_foreground_window_info",
        lambda: WindowInfo(hwnd=500, pid=30, process_name="idea64.exe", window_title="IDE"),
    )
    monkeypatch.setattr(win32_utils, "extract_browser_url", lambda hwnd, proc: "")

    # Password field skips everything
    monkeypatch.setattr(win32_utils, "is_focused_control_password", lambda: True)
    res_pwd = collector.sync_now()
    assert res_pwd["skipped"] == "password_field"

    # UIA error triggers bounded backoff
    monkeypatch.setattr(win32_utils, "is_focused_control_password", lambda: False)
    calls = {"n": 0}

    def boom(*args, **kwargs):
        calls["n"] += 1
        raise RuntimeError("COM timeout")

    monkeypatch.setattr(win32_utils, "extract_uia_semantic_text", boom)
    collector.sync_now()
    collector.sync_now()  # Should be skipped due to backoff
    assert calls["n"] == 1
    assert collector._uia_consecutive_errors == 1
    assert collector._uia_backoff_until > time.monotonic()


# ----------------------------------------------------------------------
# KeyboardBufferCollector tests
# ----------------------------------------------------------------------
def test_keyboard_buffer_aggregation_backspace_flush_and_password_guard(env, monkeypatch) -> None:
    cfg, db, privacy, _ = env
    cfg.collectors.keyboard_buffer.max_buffer_chars = 50
    cfg.collectors.keyboard_buffer.idle_flush_sec = 0.05
    cfg.collectors.keyboard_buffer.capture_raw_keys = True
    collector = KeyboardBufferCollector(cfg, db, privacy)

    state = {"proc": "notepad.exe", "title": "Draft", "hwnd": 1, "pwd": False}
    monkeypatch.setattr(
        win32_utils,
        "get_foreground_window_info",
        lambda: WindowInfo(
            hwnd=state["hwnd"],
            pid=1,
            process_name=state["proc"],
            window_title=state["title"],
        ),
    )
    monkeypatch.setattr(win32_utils, "is_focused_control_password", lambda: state["pwd"])
    monkeypatch.setattr(win32_utils, "get_focused_control_text", lambda timeout_sec=0.12: ("", state["pwd"]))

    # Type "hellx" -> backspace -> "o " -> "sk-1234567890abcdef1234" -> enter
    for ch in "hellx":
        collector.handle_key_char(ch)
    collector.handle_special_key("backspace")
    collector.handle_key_char("o")
    collector.handle_special_key("space")
    for ch in "sk-1234567890abcdef1234":
        collector.handle_key_char(ch)
    collector.handle_special_key("enter")

    # Password field drops buffered text immediately
    for ch in "secret":
        collector.handle_key_char(ch)
    state["pwd"] = True
    collector.handle_key_char("!")
    assert collector._chars == []
    state["pwd"] = False

    # Window switch flushes previous buffer
    for ch in "first window":
        collector.handle_key_char(ch)
    state["hwnd"] = 2
    state["title"] = "Second"
    collector.handle_key_char("x")

    # Idle flush
    time.sleep(0.08)
    collector.sync_now()

    rows = db._get_conn().execute("SELECT * FROM input_buffers ORDER BY id").fetchall()
    assert len(rows) == 3
    assert rows[0]["text_content"] == "hello [REDACTED_API_KEY]"
    assert rows[0]["flush_reason"] == "enter"
    assert rows[1]["text_content"] == "first window"
    assert rows[1]["flush_reason"] == "window_change"
    assert rows[2]["text_content"] == "x"
    assert rows[2]["flush_reason"] == "idle"


# ----------------------------------------------------------------------
# ClipboardCollector tests
# ----------------------------------------------------------------------
def test_clipboard_collector_sequence_dedup_trim_and_privacy(env, monkeypatch) -> None:
    cfg, db, privacy, _ = env
    cfg.collectors.clipboard.max_length = 40
    collector = ClipboardCollector(cfg, db, privacy)

    state = {"seq": 10, "proc": "Code.exe", "title": "editor", "pwd": False, "text": "Bearer abcdef1234567890"}
    monkeypatch.setattr(win32_utils, "get_clipboard_sequence_number", lambda: state["seq"])
    monkeypatch.setattr(
        win32_utils,
        "get_foreground_window_info",
        lambda: WindowInfo(hwnd=1, pid=1, process_name=state["proc"], window_title=state["title"]),
    )
    monkeypatch.setattr(win32_utils, "is_focused_control_password", lambda: state["pwd"])
    monkeypatch.setattr(win32_utils, "get_focused_control_text", lambda timeout_sec=0.12: ("", state["pwd"]))
    monkeypatch.setattr(win32_utils, "get_clipboard_text", lambda: state["text"])

    res1 = collector.sync_now()
    assert "row_id" in res1

    # Unchanged sequence number -> skipped
    res2 = collector.sync_now()
    assert res2["skipped"] == "unchanged_seq"

    # New sequence number, same content -> deduplicated by hash
    state["seq"] = 11
    res3 = collector.sync_now()
    assert res3["skipped"] == "duplicate_hash"

    # Password field -> skipped
    state["seq"] = 12
    state["pwd"] = True
    state["text"] = "my_secret_pwd"
    res4 = collector.sync_now()
    assert res4["skipped"] == "password_field"

    # Long text -> trimmed to max_length
    state["seq"] = 13
    state["pwd"] = False
    state["text"] = "A" * 100
    res5 = collector.sync_now()
    assert res5["chars"] == 40

    rows = db._get_conn().execute("SELECT * FROM clipboard_events ORDER BY id").fetchall()
    assert len(rows) == 2
    assert rows[0]["content"] == "Bearer [REDACTED]"
    assert rows[1]["content"] == "A" * 40
