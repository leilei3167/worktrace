"""Configuration management for WorkTrace."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from pydantic import BaseModel, Field

CONFIG_FILENAME = "config.json"


def get_data_dir(override: Optional[str | Path] = None) -> Path:
    """Resolve the WorkTrace data directory.

    Precedence:
    1. Explicit ``override`` argument
    2. ``WORKTRACE_DATA_DIR`` environment variable
    3. ``%LOCALAPPDATA%\\WorkTrace`` (or ``~/.local/share/WorkTrace`` fallback)
    """
    if override is not None and str(override).strip():
        path = Path(override).expanduser()
    elif env_dir := os.environ.get("WORKTRACE_DATA_DIR", "").strip():
        path = Path(env_dir).expanduser()
    else:
        local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app_data:
            path = Path(local_app_data) / "WorkTrace"
        else:
            path = Path.home() / ".local" / "share" / "WorkTrace"

    path.mkdir(parents=True, exist_ok=True)
    return path


class WindowCollectorConfig(BaseModel):
    enabled: bool = True
    poll_interval_sec: float = 2.0
    afk_threshold_sec: int = 180
    heartbeat_gap_sec: float = 30.0


class UIASemanticCollectorConfig(BaseModel):
    enabled: bool = True
    poll_interval_sec: float = 5.0
    max_depth: int = 4
    max_nodes: int = 80


class RamOCRCollectorConfig(BaseModel):
    enabled: bool = True
    poll_interval_sec: float = 10.0
    min_dhash_distance: int = 6
    fallback_only: bool = True


class KeyboardBufferCollectorConfig(BaseModel):
    enabled: bool = True
    idle_flush_sec: float = 4.0
    max_buffer_chars: int = 500
    capture_raw_keys: bool = False


class ClipboardCollectorConfig(BaseModel):
    enabled: bool = True
    poll_interval_sec: float = 1.5
    max_length: int = 4000


class FeishuLocalCollectorConfig(BaseModel):
    enabled: bool = True
    poll_interval_sec: float = 3.0


class FeishuOpenAPICollectorConfig(BaseModel):
    enabled: bool = False
    poll_interval_min: int = 15


class ImapMailCollectorConfig(BaseModel):
    enabled: bool = False
    poll_interval_min: int = 15


class GitCommitsCollectorConfig(BaseModel):
    enabled: bool = True
    poll_interval_min: int = 10
    author_filter: str = ""
    auto_discover_common_dirs: bool = True


class WorkspaceFilesCollectorConfig(BaseModel):
    enabled: bool = True
    debounce_sec: float = 3.0


class CustomAgentFieldMap(BaseModel):
    """Optional dot-path mapping for non-standard JSONL/JSON AI conversation schemas."""

    messages_path: str = ""
    role_path: str = ""
    content_path: str = ""
    user_prompt_path: str = ""
    assistant_reply_path: str = ""
    timestamp_path: str = ""
    workspace_path: str = ""
    model_path: str = ""
    session_id_path: str = ""
    title_path: str = ""
    user_roles: list[str] = Field(
        default_factory=lambda: ["user", "human", "user_input", "user/message"]
    )
    assistant_roles: list[str] = Field(
        default_factory=lambda: [
            "assistant",
            "agent",
            "model",
            "planner_response",
            "assistant/message",
        ]
    )


class CustomAgentSourceConfig(BaseModel):
    """Declarative configuration for a user-defined AI agent conversation source."""

    id: str = ""
    name: str = ""
    enabled: bool = True
    parser: str = "auto"  # auto | codex | claude | pi | agy | dsh | generic_jsonl | generic_json
    paths: list[str] = Field(default_factory=list)
    include_globs: list[str] = Field(
        default_factory=lambda: ["**/*.jsonl", "**/*.jsonl.zst", "**/*.jsonl.zstd"]
    )
    exclude_globs: list[str] = Field(
        default_factory=lambda: ["**/cache/**", "**/Cache/**", "**/logs/**", "**/node_modules/**"]
    )
    max_file_size_mb: int = 50
    field_map: CustomAgentFieldMap = Field(default_factory=CustomAgentFieldMap)


class AIAgentsCollectorConfig(BaseModel):
    enabled: bool = True
    poll_interval_sec: float = 30.0
    agy: bool = True
    dsh: bool = True
    codex: bool = True
    claude: bool = True
    pi: bool = True
    auto_discover: bool = True
    auto_discover_exclude: list[str] = Field(default_factory=list)
    custom_paths: list[str] = Field(default_factory=list)
    custom_sources: list[CustomAgentSourceConfig] = Field(default_factory=list)


class CollectorsConfig(BaseModel):
    window: WindowCollectorConfig = Field(default_factory=WindowCollectorConfig)
    uia_semantic: UIASemanticCollectorConfig = Field(
        default_factory=UIASemanticCollectorConfig
    )
    ram_ocr: RamOCRCollectorConfig = Field(default_factory=RamOCRCollectorConfig)
    keyboard_buffer: KeyboardBufferCollectorConfig = Field(
        default_factory=KeyboardBufferCollectorConfig
    )
    clipboard: ClipboardCollectorConfig = Field(
        default_factory=ClipboardCollectorConfig
    )
    feishu_local: FeishuLocalCollectorConfig = Field(
        default_factory=FeishuLocalCollectorConfig
    )
    feishu_openapi: FeishuOpenAPICollectorConfig = Field(
        default_factory=FeishuOpenAPICollectorConfig
    )
    imap_mail: ImapMailCollectorConfig = Field(
        default_factory=ImapMailCollectorConfig
    )
    git_commits: GitCommitsCollectorConfig = Field(
        default_factory=GitCommitsCollectorConfig
    )
    workspace_files: WorkspaceFilesCollectorConfig = Field(
        default_factory=WorkspaceFilesCollectorConfig
    )
    ai_agents: AIAgentsCollectorConfig = Field(
        default_factory=AIAgentsCollectorConfig
    )


class RedactionRule(BaseModel):
    name: str
    pattern: str
    replacement: str = "[REDACTED]"
    enabled: bool = True


def _default_blacklisted_processes() -> list[str]:
    return [
        "1password.exe",
        "bitwarden.exe",
        "keepass.exe",
        "keepassxc.exe",
        "lastpass.exe",
        "enpass.exe",
        "dashlane.exe",
        "roboform.exe",
        "credentialuibroker.exe",
        "logonui.exe",
    ]


def _default_blacklisted_title_keywords() -> list[str]:
    return [
        "inprivate",
        "incognito",
        "private browsing",
        "无痕",
        "隐私浏览",
        "1password",
        "bitwarden",
        "keepass",
        "网上银行",
        "网银",
        "支付宝",
        "微信支付",
        "password",
        "密码",
        "sign in",
        "log in",
    ]


def _default_blacklisted_domains() -> list[str]:
    return [
        "1password.com",
        "bitwarden.com",
        "accounts.google.com",
        "login.microsoftonline.com",
    ]


class PrivacyConfig(BaseModel):
    blacklisted_processes: list[str] = Field(
        default_factory=_default_blacklisted_processes
    )
    blacklisted_title_keywords: list[str] = Field(
        default_factory=_default_blacklisted_title_keywords
    )
    blacklisted_domains: list[str] = Field(
        default_factory=_default_blacklisted_domains
    )
    redaction_rules: list[RedactionRule] = Field(default_factory=list)
    raw_retention_days: int = 30
    enable_password_guard: bool = True


class FeishuOpenAPIConfig(BaseModel):
    app_id: str = ""
    app_secret: str = ""
    user_access_token: str = ""
    sync_chats: bool = True
    sync_mail: bool = True


class ImapConfig(BaseModel):
    host: str = ""
    port: int = 993
    use_ssl: bool = True
    username: str = ""
    password: str = ""
    mailbox: str = "INBOX"


class LLMConfig(BaseModel):
    enabled: bool = False
    base_url: str = "https://api.openai.com/v1"
    api_key: str = ""
    model: str = "gpt-4o-mini"
    schedule_interval_min: int = 60
    custom_prompt: str = ""
    assist_extraction: bool = True
    use_multimodal: bool = True
    extraction_interval_min: int = 15
    min_events_to_trigger: int = 20
    min_trigger_interval_min: int = 10
    max_stale_interval_min: int = 45
    report_prompt: str = ""
    weekly_report_prompt: str = ""
    im_card_policy: str = "participated_only"
    auto_daily_report_enabled: bool = True
    auto_daily_report_time: str = "20:00"


class UserProfileConfig(BaseModel):
    display_name: str = ""
    aliases: list[str] = Field(default_factory=list)


class ServerConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 18765
    auto_start: bool = False


class UpdateConfig(BaseModel):
    enabled: bool = True
    repo: str = "leilei3167/worktrace"
    check_interval_hours: int = 6
    download_proxy_prefix: str = ""


class AppConfig(BaseModel):
    collectors: CollectorsConfig = Field(default_factory=CollectorsConfig)
    privacy: PrivacyConfig = Field(default_factory=PrivacyConfig)
    watched_dirs: list[str] = Field(default_factory=list)
    feishu_openapi: FeishuOpenAPIConfig = Field(default_factory=FeishuOpenAPIConfig)
    imap: ImapConfig = Field(default_factory=ImapConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    user_profile: UserProfileConfig = Field(default_factory=UserProfileConfig)
    server: ServerConfig = Field(default_factory=ServerConfig)
    update: UpdateConfig = Field(default_factory=UpdateConfig)


def load_config(data_dir: Optional[str | Path] = None) -> AppConfig:
    """Load configuration from ``config.json`` inside ``data_dir``.

    Returns a default ``AppConfig`` if the file does not exist yet.
    """
    resolved_dir = get_data_dir(data_dir)
    config_path = resolved_dir / CONFIG_FILENAME
    if not config_path.exists():
        return AppConfig()
    raw = config_path.read_text(encoding="utf-8")
    return AppConfig.model_validate_json(raw)


def save_config(cfg: AppConfig, data_dir: Optional[str | Path] = None) -> Path:
    """Persist ``AppConfig`` to ``config.json`` inside ``data_dir``."""
    resolved_dir = get_data_dir(data_dir)
    config_path = resolved_dir / CONFIG_FILENAME
    config_path.write_text(
        cfg.model_dump_json(indent=2),
        encoding="utf-8",
    )
    return config_path
