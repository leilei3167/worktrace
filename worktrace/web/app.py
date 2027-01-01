"""FastAPI REST backend, static Web Console, and mounted /mcp Streamable HTTP endpoint."""

from __future__ import annotations

import json
import logging
import re
import sys
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from fastapi import Body, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import worktrace
from worktrace.collectors import win32_utils
from worktrace.collectors.custom_agent_parser import (
    normalize_tool_id,
    preview_custom_source,
)
from worktrace.collectors.manager import CollectorManager
from worktrace.collectors.ocr_collector import capture_redacted_screenshot_jpeg_b64
from worktrace.config import AppConfig, CustomAgentSourceConfig, get_data_dir, load_config
from worktrace.mcp_server import create_mcp_server
from worktrace.privacy import PrivacyGuard
from worktrace.services.autostart import (
    apply_windows_autostart,
    get_autostart_status,
    repair_autostart,
)
from worktrace.services.updater import ActiveWorkTracker, UpdateService
from worktrace.storage.db import WorkTraceDB

logger = logging.getLogger("worktrace.web")

def _resolve_static_dir() -> Path:
    """Resolve static web assets directory in both dev and PyInstaller frozen mode."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidate = Path(meipass) / "worktrace" / "web" / "static"
        if candidate.exists():
            return candidate
    return Path(__file__).resolve().parent / "static"


STATIC_DIR = _resolve_static_dir()


def _local_today() -> str:
    return datetime.now().astimezone().date().isoformat()


def _apply_windows_autostart(enabled: bool) -> dict[str, Any]:
    """Configure or remove the Windows HKCU Run entry for WorkTrace."""
    return apply_windows_autostart(enabled)


def _local_now_hhmm() -> str:
    return datetime.now().astimezone().strftime("%H:%M")


_TIME_INPUT_RE = re.compile(r"^(\d{1,2}):(\d{1,2})(?::\d{1,2})?$")


def _normalize_time_point(raw_time: Optional[str]) -> str:
    s = (raw_time or "").strip()
    if not s:
        return _local_now_hhmm()
    m = _TIME_INPUT_RE.match(s)
    if not m:
        raise HTTPException(status_code=400, detail="Invalid time format; expected HH:MM")
    hour, minute = int(m.group(1)), int(m.group(2))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise HTTPException(status_code=400, detail="Invalid time value; expected 00:00..23:59")
    return f"{hour:02d}:{minute:02d}"


def _normalize_date_str(raw_date: Optional[str]) -> str:
    s = (raw_date or "").strip()[:10]
    if not s:
        return _local_today()
    try:
        datetime.strptime(s, "%Y-%m-%d")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid date format; expected YYYY-MM-DD") from exc
    return s


class CreateWorkCardRequest(BaseModel):
    date: Optional[str] = None
    time: Optional[str] = None
    title: str
    summary: str = ""
    project: str = ""
    category: str = "other"
    key_outputs: list[str] = Field(default_factory=list)


class PauseRequest(BaseModel):
    minutes: float = Field(default=30.0, ge=0.1, le=1440.0)


class SyncRequest(BaseModel):
    targets: Optional[list[str]] = None


class DateRequest(BaseModel):
    date: Optional[str] = None


class GenerateCardsRequest(BaseModel):
    date: Optional[str] = None
    force_regenerate: bool = False
    mode: Optional[str] = None


class DeleteRangeRequest(BaseModel):
    start_iso: str
    end_iso: str
    tables: Optional[list[str]] = None


class McpAutoSetupRequest(BaseModel):
    client: str = "all"
    transport: str = "http"
    dry_run: bool = False


class GenerateLLMReportRequest(BaseModel):
    report_type: str = "daily"
    date: Optional[str] = None
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    style: str = "concise"
    custom_prompt: Optional[str] = None
    save_prompt: bool = False


class ExtractNowRequest(BaseModel):
    window_minutes: Optional[int] = Field(default=None, ge=1, le=1440)
    use_multimodal: Optional[bool] = None


class SaveReportRequest(BaseModel):
    report_type: str = "daily"
    date: Optional[str] = None
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    markdown: str
    style: str = "concise"
    source: str = "manual"


class UpdateReportRequest(BaseModel):
    markdown: str
    source: Optional[str] = None


class OnboardingUpdateRequest(BaseModel):
    completed: Optional[bool] = None
    skipped: Optional[bool] = None
    banner_dismissed: Optional[bool] = None


def _build_mcp_snippets(cfg: AppConfig, data_dir: Path) -> dict[str, Any]:
    host = cfg.server.host or "127.0.0.1"
    port = int(cfg.server.port or 18765)
    http_url = f"http://{host}:{port}/mcp"

    http_entry = {
        "type": "http",
        "url": http_url,
    }
    if getattr(sys, "frozen", False):
        worktrace_exe = str(Path(sys.executable))
        stdio_entry = {
            "command": worktrace_exe,
            "args": ["--mcp-stdio"],
            "env": {
                "WORKTRACE_DATA_DIR": str(data_dir),
            },
        }
        stdio_command = f'"{worktrace_exe}" --mcp-stdio'
    else:
        python_exe = str(Path(sys.executable))
        stdio_entry = {
            "command": python_exe,
            "args": ["-m", "worktrace.mcp_server"],
            "env": {
                "WORKTRACE_DATA_DIR": str(data_dir),
            },
        }
        stdio_command = f'"{python_exe}" -m worktrace.mcp_server'
    lark_mcp_entry = {
        "command": "npx",
        "args": [
            "-y",
            "@larksuiteoapi/lark-mcp",
            "mcp",
            "-a",
            cfg.feishu_openapi.app_id or "<FEISHU_APP_ID>",
            "-s",
            cfg.feishu_openapi.app_secret or "<FEISHU_APP_SECRET>",
        ],
    }

    return {
        "http_url": http_url,
        "stdio_command": stdio_command,
        "clients": {
            "agy": {
                "label": "Antigravity (agy)",
                "streamable_http": {"mcpServers": {"worktrace": http_entry}},
                "stdio": {"mcpServers": {"worktrace": stdio_entry}},
            },
            "codex": {
                "label": "Codex",
                "streamable_http": {"mcpServers": {"worktrace": http_entry}},
                "stdio": {"mcpServers": {"worktrace": stdio_entry}},
            },
            "dsh": {
                "label": "DSH",
                "streamable_http": {"mcpServers": {"worktrace": http_entry}},
                "stdio": {"mcpServers": {"worktrace": stdio_entry}},
            },
            "claude_desktop": {
                "label": "Claude Desktop",
                "streamable_http": {"mcpServers": {"worktrace": http_entry}},
                "stdio": {"mcpServers": {"worktrace": stdio_entry}},
            },
        },
        "lark_mcp": {
            "package": "@larksuiteoapi/lark-mcp",
            "description": "飞书官方 MCP 服务，可与 WorkTrace 联合接入同一客户端，用于实时查询云文档、多维表格、日历与发送消息。",
            "config": {"mcpServers": {"lark-mcp": lark_mcp_entry}},
        },
    }


def create_app(
    data_dir: str | Path | None = None,
    start_collectors: bool = False,
) -> FastAPI:
    """Create the WorkTrace FastAPI application with REST API, Web Console, and /mcp mount."""
    resolved_dir = get_data_dir(data_dir)
    config = load_config(resolved_dir)
    db = WorkTraceDB(resolved_dir / "worktrace.db")
    privacy = PrivacyGuard(config)
    work_tracker = ActiveWorkTracker()
    manager = CollectorManager(
        config=config,
        db=db,
        privacy=privacy,
        data_dir=resolved_dir,
        work_tracker=work_tracker,
    )
    updater = UpdateService(
        config=config,
        current_version=worktrace.__version__,
        data_dir=resolved_dir,
        work_tracker=work_tracker,
        manager=manager,
        db=db,
    )
    manager.attach_updater(updater)
    mcp_srv = create_mcp_server(
        db=db,
        config=config,
        status_provider=manager.status,
        config_provider=lambda: manager.config,
    )
    mcp_app = mcp_srv.streamable_http_app(streamable_http_path="/")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if start_collectors:
            manager.start_all()
        try:
            if hasattr(mcp_srv, "session_manager"):
                async with mcp_srv.session_manager.run():
                    yield
            else:
                yield
        finally:
            manager.stop_all()
            db.close()

    app = FastAPI(
        title="WorkTrace",
        version=worktrace.__version__,
        description="Local Windows Work-Activity Tracker, Web Console & MCP Server",
        lifespan=lifespan,
    )

    app.state.data_dir = resolved_dir
    app.state.config = config
    app.state.db = db
    app.state.privacy = privacy
    app.state.manager = manager
    app.state.aggregator = manager.aggregator
    app.state.llm_summarizer = manager.llm_summarizer
    app.state.mcp_server = mcp_srv
    app.state.work_tracker = work_tracker
    app.state.updater = updater
    app.state.request_shutdown = None

    app.mount("/mcp", mcp_app)
    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", include_in_schema=False)
    def serve_index() -> FileResponse:
        index = STATIC_DIR / "ui" / "index.html"
        if not index.is_file():
            raise HTTPException(status_code=503, detail="请先运行 scripts/build_ui.ps1 构建控制台")
        return FileResponse(index, headers={"Cache-Control": "no-cache"})

    def _build_live_context(is_today: bool) -> dict[str, Any]:
        locked_fn = getattr(win32_utils, "is_workstation_locked", None)
        try:
            idle_sec = float(win32_utils.get_idle_seconds() or 0.0)
        except Exception:
            idle_sec = 0.0
        try:
            is_locked = bool(locked_fn()) if callable(locked_fn) else False
        except Exception:
            is_locked = False
        win_collector = manager.collectors.get("window")
        has_active = bool(
            win_collector is not None and win_collector.is_enabled(manager.config)
        )
        return {
            "current_idle_sec": idle_sec,
            "is_paused": manager.privacy.is_paused(),
            "is_locked": is_locked,
            "afk_threshold_sec": float(manager.config.collectors.window.afk_threshold_sec),
            "is_today": is_today,
            "has_active_collectors": has_active,
        }

    def _build_onboarding_state() -> dict[str, Any]:
        completed = db.get_state("onboarding_completed", "0") == "1"
        skipped = db.get_state("onboarding_skipped", "0") == "1"
        banner_dismissed = db.get_state("onboarding_dismissed_banner", "0") == "1"
        llm_configured = bool(manager.llm_summarizer.is_configured())
        should_show_wizard = not completed and not skipped and not llm_configured
        show_llm_banner = (
            (not llm_configured)
            and (not banner_dismissed)
            and (completed or skipped)
        )
        return {
            "completed": completed,
            "skipped": skipped,
            "banner_dismissed": banner_dismissed,
            "llm_configured": llm_configured,
            "should_show_wizard": should_show_wizard,
            "show_llm_banner": show_llm_banner,
        }

    @app.get("/api/onboarding")
    def get_onboarding() -> dict[str, Any]:
        return _build_onboarding_state()

    @app.post("/api/onboarding")
    def update_onboarding(
        req: OnboardingUpdateRequest = Body(default_factory=OnboardingUpdateRequest),
    ) -> dict[str, Any]:
        if req.completed is not None:
            db.set_state("onboarding_completed", "1" if req.completed else "0")
        if req.skipped is not None:
            db.set_state("onboarding_skipped", "1" if req.skipped else "0")
        if req.banner_dismissed is not None:
            db.set_state(
                "onboarding_dismissed_banner", "1" if req.banner_dismissed else "0"
            )
        return _build_onboarding_state()

    @app.get("/api/status")
    def get_status() -> dict[str, Any]:
        payload = manager.status()
        payload["version"] = worktrace.__version__
        payload["update"] = updater.brief_status()
        payload["data_dir"] = str(resolved_dir)
        payload["server"] = {
            "host": manager.config.server.host,
            "port": manager.config.server.port,
        }
        payload["llm_configured"] = manager.llm_summarizer.is_configured()
        payload["report_prompt"] = manager.config.llm.report_prompt
        payload["weekly_report_prompt"] = manager.config.llm.weekly_report_prompt
        today = _local_today()
        today_summary = manager.aggregator.get_work_summary(
            today,
            today,
            include_raw_details=False,
            live_context=_build_live_context(is_today=True),
        )
        payload["live_duration"] = today_summary.get("live_duration")
        payload["auto_start_status"] = get_autostart_status()
        payload["onboarding"] = _build_onboarding_state()
        return payload

    @app.get("/api/summary")
    def get_summary(
        date: Optional[str] = Query(default=None),
        start_date: Optional[str] = Query(default=None),
        end_date: Optional[str] = Query(default=None),
        include_raw_details: bool = Query(default=False),
    ) -> dict[str, Any]:
        today = _local_today()
        start = (start_date or date or "").strip()[:10] or today
        end = (end_date or start).strip()[:10] or start
        is_today = start == today and end == today
        return manager.aggregator.get_work_summary(
            start,
            end,
            include_raw_details=include_raw_details,
            live_context=_build_live_context(is_today=is_today),
        )

    @app.get("/api/autostart/status")
    def get_autostart_status_endpoint() -> dict[str, Any]:
        return get_autostart_status()

    @app.post("/api/autostart/repair")
    def repair_autostart_endpoint() -> dict[str, Any]:
        result = repair_autostart()
        if result.get("ok") and result.get("repaired"):
            cfg = manager.config.model_copy(deep=True)
            cfg.server.auto_start = True
            updated = manager.update_config(cfg)
            app.state.config = updated
        return result

    @app.get("/api/dashboard")
    def get_dashboard(date: Optional[str] = Query(default=None)) -> dict[str, Any]:
        today = _local_today()
        target = (date or "").strip()[:10] or today
        summary = manager.aggregator.get_work_summary(
            target,
            target,
            include_raw_details=False,
            live_context=_build_live_context(is_today=(target == today)),
        )
        cards = db.query_work_cards(start_date=target, end_date=target, limit=50)
        return {
            "date": target,
            "summary": summary,
            "work_cards": cards,
            "status": manager.status(),
        }

    @app.get("/api/work-cards")
    def get_work_cards(
        date: Optional[str] = Query(default=None),
        project: str = Query(default=""),
        category: str = Query(default=""),
    ) -> dict[str, Any]:
        target = (date or "").strip()[:10] or _local_today()
        cards = manager.aggregator.get_work_cards_timeline(
            date=target,
            project=project,
            category=category,
        )
        return {
            "date": target,
            "count": len(cards),
            "llm_configured": manager.llm_summarizer.is_configured(),
            "cards": cards,
        }

    @app.post("/api/work-cards")
    def create_work_card(req: CreateWorkCardRequest) -> dict[str, Any]:
        raw_title = (req.title or "").strip()
        if not raw_title:
            raise HTTPException(status_code=400, detail="title must not be empty")
        target_date = _normalize_date_str(req.date)
        time_pt = _normalize_time_point(req.time)
        clean_title = privacy.redact(raw_title)
        clean_summary = privacy.redact((req.summary or "").strip())
        clean_project = privacy.redact((req.project or "").strip())
        clean_category = (req.category or "other").strip() or "other"
        clean_outputs = [
            privacy.redact(str(x).strip())
            for x in (req.key_outputs or [])
            if str(x).strip()
        ]
        created_at = datetime.now().astimezone().isoformat()
        card_id = db.insert_work_card(
            date=target_date,
            start_time=time_pt,
            end_time=time_pt,
            title=clean_title,
            category=clean_category,
            project=clean_project,
            summary=clean_summary,
            key_outputs=clean_outputs,
            source_refs=[],
            generated_by="manual",
            created_at=created_at,
        )
        manager.aggregator.write_daily_memory(target_date)
        card = {
            "id": card_id,
            "source": "work_card",
            "date": target_date,
            "start_time": time_pt,
            "end_time": time_pt,
            "time_point": time_pt,
            "time_range": time_pt,
            "is_cross_day": False,
            "is_manual": True,
            "title": clean_title,
            "category": clean_category,
            "project": clean_project,
            "summary": clean_summary,
            "key_outputs": clean_outputs,
            "source_refs": [],
            "generated_by": "manual",
            "created_at": created_at,
        }
        return {"ok": True, "id": card_id, "card": card}

    @app.delete("/api/work-cards/{card_id}")
    def delete_work_card(card_id: int) -> dict[str, Any]:
        deleted = db.delete_work_card(card_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Work card not found")
        return {"ok": True, "deleted_id": card_id}

    @app.get("/api/git/defaults")
    def get_git_defaults() -> dict[str, Any]:
        from worktrace.collectors.git_file_collector import (
            detect_local_git_identity,
            discover_common_workspace_dirs,
            discover_git_repos,
        )

        identity = detect_local_git_identity()
        suggested_dirs = discover_common_workspace_dirs()
        detected_repos = [
            str(p) for p in discover_git_repos(suggested_dirs, max_depth=2)
        ]
        return {
            "detected_author": identity["name"],
            "detected_email": identity["email"],
            "suggested_dirs": suggested_dirs,
            "detected_repos": detected_repos,
        }

    @app.get("/api/timeline")
    def get_timeline(
        date: Optional[str] = Query(default=None),
        granularity: str = Query(default="session"),
        limit: int = Query(default=100, ge=1, le=1000),
        sources: Optional[str] = Query(default=None),
    ) -> dict[str, Any]:
        target = (date or "").strip()[:10] or _local_today()
        source_list: list[str] | None = None
        if sources:
            parsed = [s.strip() for s in sources.split(",") if s.strip()]
            source_list = parsed or None
        items = manager.aggregator.get_timeline(
            target, granularity=granularity, limit=limit, sources=source_list
        )
        return {
            "date": target,
            "granularity": granularity,
            "count": len(items),
            "items": items,
        }

    @app.get("/api/item-detail")
    def get_item_detail(
        source: str = Query(...),
        id: int = Query(..., ge=1),
    ) -> dict[str, Any]:
        item = db.get_item_detail(source, id)
        if item is None:
            raise HTTPException(status_code=404, detail="Item not found")
        return {"ok": True, "item": item}

    @app.get("/api/search")
    def search_records(
        q: str = Query(default=""),
        start_date: Optional[str] = Query(default=None),
        end_date: Optional[str] = Query(default=None),
        sources: Optional[str] = Query(default=None),
        limit: int = Query(default=50, ge=1, le=500),
    ) -> dict[str, Any]:
        source_list: list[str] | None = None
        if sources:
            parsed = [s.strip() for s in sources.split(",") if s.strip()]
            source_list = parsed or None
        results = (
            db.search(
                query=q,
                start_date=start_date or None,
                end_date=end_date or None,
                sources=source_list,
                limit=limit,
            )
            if q.strip()
            else []
        )
        return {"query": q, "count": len(results), "results": results}

    @app.get("/api/ai-sessions")
    def get_ai_sessions(
        start_date: Optional[str] = Query(default=None),
        end_date: Optional[str] = Query(default=None),
        tool: Optional[str] = Query(default=None),
        q: Optional[str] = Query(default=None),
        limit: int = Query(default=30, ge=1, le=200),
    ) -> dict[str, Any]:
        sessions = db.query_ai_sessions(
            start_date=start_date or None,
            end_date=end_date or None,
            tool=tool or None,
            query=q or None,
            limit=limit,
            include_turns=True,
        )
        return {"count": len(sessions), "sessions": sessions}

    @app.get("/api/ai-sources/tools")
    def get_ai_source_tools() -> dict[str, Any]:
        ai_cfg = manager.config.collectors.ai_agents
        builtin_defs = [
            ("agy", "Antigravity (agy)", bool(ai_cfg.agy)),
            ("dsh", "DSH (dsh)", bool(ai_cfg.dsh)),
            ("codex", "Codex", bool(ai_cfg.codex)),
            ("claude", "Claude Code", bool(ai_cfg.claude)),
            ("pi", "Pi Agent (pi)", bool(ai_cfg.pi)),
        ]
        by_id: dict[str, dict[str, Any]] = {}
        for tid, label, enabled in builtin_defs:
            by_id[tid] = {
                "id": tid,
                "name": label,
                "builtin": True,
                "enabled": enabled,
                "parser": tid,
            }
        for src in ai_cfg.custom_sources or []:
            tid = normalize_tool_id(src.id or src.name)
            by_id[tid] = {
                "id": tid,
                "name": src.name or tid,
                "builtin": False,
                "enabled": bool(src.enabled),
                "parser": src.parser or "auto",
            }

        ai_collector = manager.collectors.get("ai_agents")
        discovered: list[dict[str, Any]] = []
        discover = getattr(ai_collector, "get_discovered_sources", None)
        if discover is not None:
            discovered = discover()
            for item in discovered:
                tid = str(item.get("id") or "").strip()
                if tid and tid not in by_id:
                    by_id[tid] = {
                        "id": tid,
                        "name": tid,
                        "builtin": False,
                        "enabled": not bool(item.get("excluded")),
                        "parser": "auto",
                        "auto_discovered": True,
                    }

        for tid in db.list_ai_session_tools():
            if tid and tid not in by_id:
                by_id[tid] = {
                    "id": tid,
                    "name": tid,
                    "builtin": False,
                    "enabled": True,
                    "parser": "historical",
                }

        return {
            "tools": list(by_id.values()),
            "discovered": discovered,
            "auto_discover": bool(ai_cfg.auto_discover),
            "auto_discover_exclude": list(ai_cfg.auto_discover_exclude or []),
        }

    @app.post("/api/ai-sources/test")
    def test_ai_source(source: CustomAgentSourceConfig) -> dict[str, Any]:
        return preview_custom_source(source, privacy=manager.privacy, max_files=20)

    @app.get("/api/im-records")
    def get_im_records(
        start_date: Optional[str] = Query(default=None),
        end_date: Optional[str] = Query(default=None),
        platform: Optional[str] = Query(default=None),
        category: Optional[str] = Query(default=None),
        q: Optional[str] = Query(default=None),
        limit: int = Query(default=50, ge=1, le=500),
    ) -> dict[str, Any]:
        records = db.query_im_activities(
            start_date=start_date or None,
            end_date=end_date or None,
            platform=platform or None,
            category=category or None,
            query=q or None,
            limit=limit,
        )
        return {"count": len(records), "records": records}

    @app.get("/api/git-files")
    def get_git_files(
        start_date: Optional[str] = Query(default=None),
        end_date: Optional[str] = Query(default=None),
        event_type: Optional[str] = Query(default=None),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict[str, Any]:
        events = db.query_git_and_file_events(
            start_date=start_date or None,
            end_date=end_date or None,
            event_type=event_type or None,
            limit=limit,
        )
        return {"count": len(events), "events": events}

    @app.get("/api/report")
    def get_report(
        report_type: str = Query(default="daily"),
        date: Optional[str] = Query(default=None),
        start_date: Optional[str] = Query(default=None),
        end_date: Optional[str] = Query(default=None),
        style: str = Query(default="concise"),
    ) -> dict[str, Any]:
        rtype = (report_type or "daily").strip().lower()
        effective_prompt = (
            (manager.config.llm.weekly_report_prompt or "").strip()
            or (manager.config.llm.report_prompt or "").strip()
            if rtype == "weekly"
            else (manager.config.llm.report_prompt or "").strip()
        )
        payload = manager.aggregator.generate_report_context(
            report_type=report_type,
            date=date or None,
            start_date=start_date or None,
            end_date=end_date or None,
            style=style,
            user_report_prompt=effective_prompt,
        )
        payload["llm_configured"] = manager.llm_summarizer.is_configured()
        payload["report_prompt"] = manager.config.llm.report_prompt
        payload["weekly_report_prompt"] = manager.config.llm.weekly_report_prompt
        return payload

    @app.post("/api/report/generate-llm")
    def generate_llm_report(
        req: GenerateLLMReportRequest = Body(default_factory=GenerateLLMReportRequest),
    ) -> dict[str, Any]:
        if req.save_prompt and req.custom_prompt is not None:
            updated_cfg = manager.config.model_copy(deep=True)
            if (req.report_type or "").strip().lower() == "weekly":
                updated_cfg.llm.weekly_report_prompt = req.custom_prompt
            else:
                updated_cfg.llm.report_prompt = req.custom_prompt
            manager.update_config(updated_cfg)
            app.state.config = updated_cfg
        with work_tracker.track("generate_report"):
            return manager.llm_summarizer.generate_report(
                report_type=req.report_type,
                date=req.date,
                start_date=req.start_date,
                end_date=req.end_date,
                style=req.style,
                custom_prompt=req.custom_prompt,
            )

    @app.post("/api/report/generate-llm-stream")
    def generate_llm_report_stream(
        req: GenerateLLMReportRequest = Body(default_factory=GenerateLLMReportRequest),
    ) -> StreamingResponse:
        if req.save_prompt and req.custom_prompt is not None:
            updated_cfg = manager.config.model_copy(deep=True)
            if (req.report_type or "").strip().lower() == "weekly":
                updated_cfg.llm.weekly_report_prompt = req.custom_prompt
            else:
                updated_cfg.llm.report_prompt = req.custom_prompt
            manager.update_config(updated_cfg)
            app.state.config = updated_cfg

        def _event_gen():
            with work_tracker.track("generate_report_stream"):
                for ev in manager.llm_summarizer.stream_report(
                    report_type=req.report_type,
                    date=req.date,
                    start_date=req.start_date,
                    end_date=req.end_date,
                    style=req.style,
                    custom_prompt=req.custom_prompt,
                ):
                    yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"

        return StreamingResponse(
            _event_gen(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    @app.get("/api/reports")
    def list_saved_reports(
        report_type: Optional[str] = Query(default=None),
        start_date: Optional[str] = Query(default=None),
        end_date: Optional[str] = Query(default=None),
        source: Optional[str] = Query(default=None),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict[str, Any]:
        items = db.query_saved_reports(
            report_type=report_type,
            start_date=start_date,
            end_date=end_date,
            source=source,
            limit=limit,
        )
        return {"count": len(items), "reports": items}

    @app.get("/api/reports/calendar")
    def get_reports_calendar(
        month: Optional[str] = Query(default=None),
    ) -> dict[str, Any]:
        ym = (month or "").strip()[:7] or datetime.now().astimezone().strftime("%Y-%m")
        return db.get_saved_reports_calendar(ym)

    @app.get("/api/reports/{report_id}")
    def get_saved_report_detail(report_id: int) -> dict[str, Any]:
        item = db.get_saved_report(report_id)
        if item is None:
            raise HTTPException(status_code=404, detail="Saved report not found")
        return {"ok": True, "report": item}

    @app.post("/api/reports")
    def create_saved_report(req: SaveReportRequest) -> dict[str, Any]:
        md = (req.markdown or "").strip()
        if not md:
            raise HTTPException(status_code=400, detail="markdown must not be empty")
        rtype = "weekly" if (req.report_type or "").strip().lower() == "weekly" else "daily"
        s_date, e_date = manager.aggregator._resolve_report_range(
            report_type=rtype,
            date=req.date,
            start_date=req.start_date,
            end_date=req.end_date,
        )
        r_date = e_date if rtype == "weekly" else s_date
        report_id = db.insert_saved_report(
            report_type=rtype,
            report_date=r_date,
            start_date=s_date,
            end_date=e_date,
            markdown=md,
            source=(req.source or "manual").strip() or "manual",
            style=(req.style or "concise").strip() or "concise",
            model="",
            prompt_used="",
        )
        item = db.get_saved_report(report_id)
        return {"ok": True, "id": report_id, "report": item}

    @app.put("/api/reports/{report_id}")
    def update_saved_report_endpoint(report_id: int, req: UpdateReportRequest) -> dict[str, Any]:
        md = (req.markdown or "").strip()
        if not md:
            raise HTTPException(status_code=400, detail="markdown must not be empty")
        updated = db.update_saved_report(report_id, markdown=md, source=req.source)
        if not updated:
            raise HTTPException(status_code=404, detail="Saved report not found")
        item = db.get_saved_report(report_id)
        return {"ok": True, "report": item}

    @app.delete("/api/reports/{report_id}")
    def delete_saved_report_endpoint(report_id: int) -> dict[str, Any]:
        deleted = db.delete_saved_report(report_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Saved report not found")
        return {"ok": True, "deleted_id": report_id}

    @app.get("/api/config")
    def get_config() -> dict[str, Any]:
        return manager.config.model_dump()

    @app.put("/api/config")
    def update_config(new_cfg: AppConfig) -> dict[str, Any]:
        prev_autostart = bool(manager.config.server.auto_start)
        updated = manager.update_config(new_cfg)
        app.state.config = updated
        ai_collector = manager.collectors.get("ai_agents")
        invalidate = getattr(ai_collector, "invalidate_autodiscover_cache", None)
        if invalidate is not None:
            invalidate()
        autostart_result: dict[str, Any] = {
            "changed": prev_autostart != bool(updated.server.auto_start),
            "enabled": bool(updated.server.auto_start),
        }
        if prev_autostart != bool(updated.server.auto_start):
            autostart_result.update(
                _apply_windows_autostart(bool(updated.server.auto_start))
            )
        return {
            "ok": True,
            "config": updated.model_dump(),
            "autostart": autostart_result,
        }

    @app.post("/api/control/pause")
    def control_pause(req: PauseRequest = Body(default_factory=PauseRequest)) -> dict[str, Any]:
        return manager.pause_for(req.minutes)

    @app.post("/api/control/resume")
    def control_resume() -> dict[str, Any]:
        return manager.resume()

    @app.post("/api/control/sync")
    def control_sync(req: Optional[SyncRequest] = Body(default=None)) -> dict[str, Any]:
        return manager.sync_now(targets=req.targets if req is not None else None)

    @app.post("/api/llm/test")
    def test_llm() -> dict[str, Any]:
        return manager.llm_summarizer.test_connection()

    @app.post("/api/llm/generate-cards")
    def generate_llm_cards(
        req: Optional[GenerateCardsRequest] = Body(default=None),
    ) -> dict[str, Any]:
        with work_tracker.track("generate_cards"):
            if req is None:
                res = manager.llm_summarizer.generate_work_cards(
                    date=None, force_regenerate=False
                )
            else:
                force = bool(req.force_regenerate) or (
                    (req.mode or "").strip().lower() == "regenerate"
                )
                res = manager.llm_summarizer.generate_work_cards(
                    date=req.date, force_regenerate=force
                )
        if isinstance(res, dict) and res.get("ok"):
            manager.mark_auto_card_synced(reason="manual_generate", reset_streak=True)
        return res

    @app.post("/api/llm/extract-now")
    def extract_llm_now(
        req: Optional[ExtractNowRequest] = Body(default=None),
    ) -> dict[str, Any]:
        info = win32_utils.get_foreground_window_info()
        is_pwd = win32_utils.is_focused_control_password()
        url = win32_utils.extract_browser_url(info.hwnd, info.process_name)
        blocked, reason = privacy.is_blocked(
            process_name=info.process_name,
            window_title=info.window_title,
            url=url or None,
            is_password=is_pwd,
        )
        if blocked:
            return {
                "ok": False,
                "skipped": "privacy_blocked",
                "reason": reason,
                "cards_created": 0,
                "cards": [],
            }
        want_mm = (
            manager.config.llm.use_multimodal
            if (req is None or req.use_multimodal is None)
            else bool(req.use_multimodal)
        )
        with work_tracker.track("extract_now"):
            screenshot_b64 = (
                capture_redacted_screenshot_jpeg_b64() if want_mm else None
            )
            res = manager.llm_summarizer.extract_activity_summary(
                window_minutes=req.window_minutes if req is not None else None,
                screenshot_b64=screenshot_b64,
            )
        if isinstance(res, dict) and res.get("ok"):
            manager.mark_auto_card_synced(reason="manual_extract", reset_streak=True)
        return res

    @app.post("/api/memory/write")
    def write_memory(req: Optional[DateRequest] = Body(default=None)) -> dict[str, Any]:
        path = manager.aggregator.write_daily_memory(
            date=req.date if req is not None else None
        )
        return {"ok": True, "memory_path": str(path)}

    @app.post("/api/data/delete-range")
    def delete_data_range(req: DeleteRangeRequest) -> dict[str, Any]:
        deleted = db.delete_range(
            start_iso=req.start_iso,
            end_iso=req.end_iso,
            tables=req.tables,
        )
        return {"ok": True, "deleted": deleted}

    @app.post("/api/data/cleanup")
    def cleanup_old_data() -> dict[str, Any]:
        days = int(manager.config.privacy.raw_retention_days)
        deleted = db.cleanup_old_raw_data(days)
        return {"ok": True, "retention_days": days, "deleted": deleted}

    @app.get("/api/mcp-snippets")
    def get_mcp_snippets() -> dict[str, Any]:
        return _build_mcp_snippets(manager.config, resolved_dir)

    @app.post("/api/mcp/auto-setup")
    def auto_setup_mcp(
        req: McpAutoSetupRequest = Body(default_factory=McpAutoSetupRequest),
    ) -> dict[str, Any]:
        from worktrace.mcp_setup import setup_mcp_clients

        host = manager.config.server.host or "127.0.0.1"
        port = int(manager.config.server.port or 18765)
        http_url = f"http://{host}:{port}/mcp"
        return setup_mcp_clients(
            client=req.client,
            transport=req.transport,
            http_url=http_url,
            data_dir=resolved_dir,
            dry_run=req.dry_run,
        )

    @app.get("/api/update/status")
    def get_update_status() -> dict[str, Any]:
        return updater.status()

    @app.post("/api/update/check")
    def check_update() -> dict[str, Any]:
        return updater.check_for_updates(force=True)

    @app.post("/api/update/download")
    def download_update() -> dict[str, Any]:
        return updater.start_download()

    @app.post("/api/update/apply")
    def apply_update() -> dict[str, Any]:
        return updater.apply_update()

    return app
