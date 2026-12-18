"""WorkTrace collectors package."""

from worktrace.collectors.ai_agent_collector import AIAgentCollector
from worktrace.collectors.base import BaseCollector
from worktrace.collectors.clipboard_collector import ClipboardCollector
from worktrace.collectors.feishu_collector import (
    FeishuLocalCollector,
    FeishuOpenAPICollector,
    ImapMailCollector,
)
from worktrace.collectors.git_file_collector import (
    GitCommitsCollector,
    WorkspaceFilesCollector,
)
from worktrace.collectors.input_collector import KeyboardBufferCollector
from worktrace.collectors.manager import CollectorManager
from worktrace.collectors.ocr_collector import ScreenContentCollector
from worktrace.collectors.window_collector import WindowCollector

__all__ = [
    "AIAgentCollector",
    "BaseCollector",
    "ClipboardCollector",
    "CollectorManager",
    "FeishuLocalCollector",
    "FeishuOpenAPICollector",
    "GitCommitsCollector",
    "ImapMailCollector",
    "KeyboardBufferCollector",
    "ScreenContentCollector",
    "WindowCollector",
    "WorkspaceFilesCollector",
]
