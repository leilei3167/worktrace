"""Isolated acceptance preview for the WorkTrace Web Console (Phase 0).

Seeds a simulated workday into a throwaway data directory, starts the FastAPI
console on 127.0.0.1 with collectors off, and never reads or writes real user
data. Reviewers can then walk every page without touching production records.
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterator, Sequence

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402
from fastapi.responses import JSONResponse  # noqa: E402

from worktrace.storage.db import WorkTraceDB  # noqa: E402
from worktrace.web.app import create_app  # noqa: E402

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 18798
HEARTBEAT_STEP_SEC = 60

# (start, end, process, app, title, category, project, url, is_afk)
_WORKDAY_BLOCKS: tuple[tuple[str, str, str, str, str, str, str, str, bool], ...] = (
    ("09:05", "10:35", "Code.exe", "Visual Studio Code", "worktrace - app.py", "coding", "WorkTrace", "", False),
    ("10:35", "11:15", "chrome.exe", "Google Chrome", "WorkTrace 设计规范 - 内部文档", "browsing", "", "https://docs.example.com/worktrace/design", False),
    ("11:15", "12:00", "Feishu.exe", "飞书", "研发日报群 - 飞书", "communication", "", "", False),
    ("12:00", "13:00", "LockApp.exe", "锁屏", "离开工位 - 午休", "afk", "", "", True),
    ("13:00", "14:40", "Code.exe", "Visual Studio Code", "worktrace - preview_ui.py", "coding", "WorkTrace", "", False),
    ("14:40", "15:30", "WindowsTerminal.exe", "Windows Terminal", "pytest tests/test_ui_preview.py", "coding", "WorkTrace", "", False),
    ("15:30", "16:20", "chrome.exe", "Google Chrome", "Pull requests - worktrace", "browsing", "", "https://github.com/example/worktrace/pulls", False),
    ("16:20", "17:10", "Notion.exe", "Notion", "发布说明草稿 - Notion", "writing", "WorkTrace", "", False),
    ("17:10", "17:50", "Feishu.exe", "飞书", "产品-小林 - 飞书", "communication", "", "", False),
)

_LONG_CARD_TITLE = (
    "重构控制台交互层：统一导航壳层、状态管理与命令面板，同时补齐键盘可达性、焦点恢复"
    "与减少动态效果支持，并分别在 1440×900 与 960×720 验收视口下回归检查"
)

_WORK_CARDS: tuple[dict[str, Any], ...] = (
    {
        "start_time": "09:05",
        "end_time": "11:15",
        "title": "搭建 Web 控制台总览与隔离预览脚本",
        "category": "coding",
        "project": "WorkTrace",
        "summary": "补齐总览时长与多应用耗时的展示，并提供不碰真实数据的验收预览。",
        "key_outputs": [
            "总览页展示 7h 45m 活跃时长与五个应用占比",
            "新增 scripts/preview_ui.py 隔离预览脚本",
        ],
        "generated_by": "rule",
    },
    {
        "start_time": "13:00",
        "end_time": "15:30",
        "title": _LONG_CARD_TITLE,
        "category": "coding",
        "project": "WorkTrace",
        "summary": (
            "这条卡片故意使用超长标题，用来检查卡片标题在多行换行、截断与"
            "详情面板中的排版表现，确保长标题不会遮挡时长标签和操作按钮。"
        ),
        "key_outputs": [
            "卡片标题在 1440×900 与 960×720 下均不溢出",
            "长标题卡片在时间轴与总览中保持一致排序",
            "详情面板保留完整标题与摘要",
        ],
        "generated_by": "rule",
    },
    {
        "start_time": "15:30",
        "end_time": "16:20",
        "title": "与团队评审控制台验收清单",
        "category": "communication",
        "project": "WorkTrace",
        "summary": "手工记录的评审卡片，与团队逐项确认验收规范里的检查项。",
        "key_outputs": ["确认正常、空、长标题、失败与编辑中五种截图场景"],
        "generated_by": "manual",
    },
    {
        "start_time": "16:20",
        "end_time": "17:50",
        "title": "整理发布说明与周报草稿",
        "category": "writing",
        "project": "WorkTrace",
        "summary": "把当天改动整理成发布说明，并准备周报里的要点。",
        "key_outputs": ["发布说明草稿", "周报要点三条"],
        "generated_by": "rule",
    },
)

_AI_SESSIONS: tuple[dict[str, Any], ...] = (
    {
        "tool": "claude",
        "external_id": "preview-session-1",
        "title": "实现控制台隔离预览脚本",
        "workspace_path": "C:/demo/worktrace",
        "start_time": "09:10",
        "end_time": "10:20",
        "turns": (
            {
                "time": "09:10",
                "user_prompt": "总览页要展示整天时长和多个应用的占比，预览数据该怎么准备？",
                "assistant_reply": "用一天的工作块生成窗口心跳，再按应用汇总，就能得到总时长与占比。",
                "model": "gpt-4o",
            },
            {
                "time": "09:40",
                "user_prompt": "预览脚本怎么保证不读到我的真实数据？",
                "assistant_reply": "把数据目录指到临时目录，并把 WORKTRACE_DATA_DIR 钉在预览目录上。",
                "model": "gpt-4o",
            },
            {
                "time": "10:05",
                "user_prompt": "长标题的卡片用什么内容测试比较合适？",
                "assistant_reply": "写一条超过六十个字的真实标题，覆盖卡片换行与详情面板。",
                "model": "gpt-4o",
            },
        ),
    },
    {
        "tool": "codex",
        "external_id": "preview-session-2",
        "title": "补齐预览脚本的 pytest 用例",
        "workspace_path": "C:/demo/worktrace",
        "start_time": "13:20",
        "end_time": "14:10",
        "turns": (
            {
                "time": "13:20",
                "user_prompt": "给预览脚本写哪些行为测试？",
                "assistant_reply": "按用户能看到的页面数据测，覆盖时长、卡片、原始记录、AI、飞书、Git 和历史报告。",
                "model": "gpt-4o-mini",
            },
            {
                "time": "13:50",
                "user_prompt": "引导页开关怎么验证？",
                "assistant_reply": "默认跳过时 should_show_wizard 为假，传 --onboarding 时为真。",
                "model": "gpt-4o-mini",
            },
        ),
    },
)

_IM_RECORDS: tuple[dict[str, Any], ...] = (
    {
        "time": "11:20",
        "platform": "feishu",
        "category": "group_chat",
        "peer_or_channel": "研发日报群",
        "summary_text": "同步控制台验收范围与隔离预览脚本的使用方式",
        "direction": "mixed",
        "duration_sec": 150.0,
    },
    {
        "time": "16:05",
        "platform": "imap",
        "category": "mail",
        "peer_or_channel": "release@example.com",
        "summary_text": "上周发布说明草稿与验收清单",
        "direction": "viewed",
        "duration_sec": 60.0,
        "source_mode": "imap",
    },
    {
        "time": "17:15",
        "platform": "feishu",
        "category": "chat",
        "peer_or_channel": "产品-小林",
        "summary_text": "确认 1440×900 与 960×720 两个验收视口的检查清单",
        "direction": "sent",
        "duration_sec": 90.0,
    },
)

_GIT_EVENTS: tuple[dict[str, Any], ...] = (
    {
        "time": "14:05",
        "event_type": "file_modified",
        "branch": "feat/console-preview",
        "title_or_path": "worktrace/web/static/app.js",
        "detail": "调整卡片标题换行样式",
    },
    {
        "time": "14:20",
        "event_type": "git_commit",
        "branch": "feat/console-preview",
        "commit_hash": "1a2b3c4",
        "title_or_path": "feat(ui): add isolated preview script",
        "detail": "新增隔离预览脚本与模拟工作日数据",
    },
    {
        "time": "17:35",
        "event_type": "git_commit",
        "branch": "feat/console-preview",
        "commit_hash": "5d6e7f8",
        "title_or_path": "test(ui): cover preview demo workday",
        "detail": "覆盖时长、卡片、原始记录、AI、飞书、Git 与历史报告",
    },
)

_GIT_REPO = "C:/demo/worktrace"
_GIT_AUTHOR = "demo-dev"

_RAW_RECORDS: dict[str, Any] = {
    "ocr": {
        "time": "09:30",
        "process_name": "Code.exe",
        "window_title": "worktrace - app.py",
        "ocr_text": "def build_preview_app(data_dir): 返回隔离的 FastAPI 应用",
        "capture_method": "uia_semantic",
    },
    "input": {
        "start_time": "09:12",
        "end_time": "09:13",
        "process_name": "Code.exe",
        "window_title": "worktrace - app.py",
        "text_content": "预览脚本必须隔离真实数据目录",
        "flush_reason": "idle",
    },
    "clipboard": {
        "time": "10:02",
        "process_name": "chrome.exe",
        "window_title": "WorkTrace 设计规范 - 内部文档",
        "content": "https://docs.example.com/worktrace/design",
    },
}

_SAVED_REPORT_SPECS: tuple[dict[str, Any], ...] = (
    {
        "day_offset": 0,
        "report_type": "daily",
        "source": "manual",
        "style": "concise",
        "markdown": (
            "# 日报\n\n"
            "## 完成\n"
            "- 搭建 Web 控制台总览与隔离预览脚本\n"
            "- 与团队评审控制台验收清单\n\n"
            "## 待办\n"
            "- 补齐 960×720 视口的键盘可达性检查\n"
        ),
    },
    {
        "day_offset": -1,
        "report_type": "daily",
        "source": "auto",
        "style": "detailed",
        "markdown": (
            "# 日报\n\n"
            "## 完成\n"
            "- 梳理控制台导航壳层与页面职责边界\n"
            "- 确认预览数据不得包含真实用户记录\n"
        ),
    },
    {
        "day_offset": -2,
        "report_type": "daily",
        "source": "manual",
        "style": "concise",
        "markdown": (
            "# 日报\n\n"
            "## 完成\n"
            "- 记录控制台交互与验收规范\n"
        ),
    },
    {
        "day_offset": -7,
        "report_type": "weekly",
        "source": "manual",
        "style": "concise",
        "span_days": 4,
        "markdown": (
            "# 周报\n\n"
            "## 本周进展\n"
            "- 完成控制台总览与轨迹库页面的现状盘点\n"
            "- 确定隔离预览作为独立验收入口\n"
        ),
    },
)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run the WorkTrace console against an isolated simulated workday.",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help=f"Port for the preview console (default: {DEFAULT_PORT}).",
    )
    parser.add_argument(
        "--onboarding",
        action="store_true",
        help="Keep the onboarding wizard visible instead of skipping it.",
    )
    return parser.parse_args(list(argv) if argv is not None else None)


def _local_tz() -> Any:
    return datetime.now().astimezone().tzinfo


def _day_dt(day: date, hhmm: str, tz: Any) -> datetime:
    hour, minute = (int(part) for part in hhmm.split(":"))
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=tz)


def _iter_heartbeats(day: date, start_hm: str, end_hm: str, tz: Any) -> Iterator[str]:
    cur = _day_dt(day, start_hm, tz)
    end = _day_dt(day, end_hm, tz)
    while cur <= end:
        yield cur.isoformat()
        cur += timedelta(seconds=HEARTBEAT_STEP_SEC)


def _seed_ai_sessions(db: WorkTraceDB, day: date, tz: Any) -> None:
    for spec in _AI_SESSIONS:
        session_id = db.upsert_ai_session(
            tool=spec["tool"],
            external_id=spec["external_id"],
            title=spec["title"],
            workspace_path=spec["workspace_path"],
            started_at=_day_dt(day, spec["start_time"], tz).isoformat(),
            updated_at=_day_dt(day, spec["end_time"], tz).isoformat(),
        )
        db.replace_ai_turns(
            session_id=session_id,
            turns=[
                {
                    "turn_index": idx,
                    "timestamp": _day_dt(day, turn["time"], tz).isoformat(),
                    "user_prompt": turn["user_prompt"],
                    "assistant_reply": turn["assistant_reply"],
                    "model": turn["model"],
                }
                for idx, turn in enumerate(spec["turns"])
            ],
        )


def _seed_im_records(db: WorkTraceDB, day: date, tz: Any) -> None:
    for spec in _IM_RECORDS:
        start = _day_dt(day, spec["time"], tz)
        duration = float(spec.get("duration_sec", 0.0))
        db.insert_im_activity(
            timestamp=start.isoformat(),
            platform=spec["platform"],
            source_mode=spec.get("source_mode", "local_uia"),
            category=spec["category"],
            peer_or_channel=spec["peer_or_channel"],
            summary_text=spec["summary_text"],
            direction=spec["direction"],
            ended_at=(start + timedelta(seconds=duration)).isoformat(),
            duration_sec=duration,
            external_id=f"preview-{spec['platform']}-{spec['time']}",
        )


def _seed_git_events(db: WorkTraceDB, day: date, tz: Any) -> None:
    for spec in _GIT_EVENTS:
        db.insert_git_or_file_event(
            timestamp=_day_dt(day, spec["time"], tz).isoformat(),
            event_type=spec["event_type"],
            repo_or_root=_GIT_REPO,
            branch=spec["branch"],
            commit_hash=spec.get("commit_hash", ""),
            author=_GIT_AUTHOR,
            title_or_path=spec["title_or_path"],
            detail=spec.get("detail", ""),
        )


def _seed_raw_records(db: WorkTraceDB, day: date, tz: Any) -> None:
    ocr = _RAW_RECORDS["ocr"]
    db.insert_ocr_record(
        captured_at=_day_dt(day, ocr["time"], tz).isoformat(),
        process_name=ocr["process_name"],
        window_title=ocr["window_title"],
        ocr_text=ocr["ocr_text"],
        capture_method=ocr["capture_method"],
    )
    inp = _RAW_RECORDS["input"]
    db.insert_input_buffer(
        started_at=_day_dt(day, inp["start_time"], tz).isoformat(),
        ended_at=_day_dt(day, inp["end_time"], tz).isoformat(),
        process_name=inp["process_name"],
        window_title=inp["window_title"],
        text_content=inp["text_content"],
        flush_reason=inp["flush_reason"],
    )
    clip = _RAW_RECORDS["clipboard"]
    db.insert_clipboard_event(
        captured_at=_day_dt(day, clip["time"], tz).isoformat(),
        process_name=clip["process_name"],
        window_title=clip["window_title"],
        content=clip["content"],
    )


def _seed_saved_reports(db: WorkTraceDB, day: date) -> None:
    for spec in _SAVED_REPORT_SPECS:
        report_date = (day + timedelta(days=int(spec["day_offset"]))).isoformat()
        if spec["report_type"] == "weekly":
            end_date = report_date
            start_date = (
                day + timedelta(days=int(spec["day_offset"]) - int(spec.get("span_days", 4)))
            ).isoformat()
        else:
            start_date = report_date
            end_date = report_date
        db.insert_saved_report(
            report_type=spec["report_type"],
            report_date=report_date,
            start_date=start_date,
            end_date=end_date,
            markdown=spec["markdown"],
            source=spec["source"],
            style=spec["style"],
            model="gpt-4o" if spec["source"] == "auto" else "",
        )


def seed_demo_workday(db: WorkTraceDB, day: date | None = None) -> str:
    """Write the simulated workday into ``db`` and return the seeded ISO date."""
    target_day = day or datetime.now().astimezone().date()
    tz = _local_tz()

    for start_hm, end_hm, process, app, title, category, project, url, is_afk in _WORKDAY_BLOCKS:
        for ts in _iter_heartbeats(target_day, start_hm, end_hm, tz):
            db.upsert_window_heartbeat(
                timestamp=ts,
                process_name=process,
                app_name=app,
                window_title=title,
                url=url,
                category=category,
                is_afk=is_afk,
                project_hint=project,
                heartbeat_gap_sec=float(HEARTBEAT_STEP_SEC),
            )

    for card in _WORK_CARDS:
        db.insert_work_card(date=target_day.isoformat(), **card)

    _seed_ai_sessions(db, target_day, tz)
    _seed_im_records(db, target_day, tz)
    _seed_git_events(db, target_day, tz)
    _seed_raw_records(db, target_day, tz)
    _seed_saved_reports(db, target_day)

    return target_day.isoformat()


def build_preview_app(data_dir: str | Path, *, onboarding: bool = False) -> Any:
    """Build the console app over a seeded, isolated ``data_dir``."""
    # create_mcp_server resolves get_data_dir() without an override, so pin the
    # process-wide fallback to the preview directory before building the app.
    os.environ["WORKTRACE_DISABLE_HOST_AI_AUTODISCOVER"] = "1"
    resolved = Path(data_dir)
    os.environ["WORKTRACE_DATA_DIR"] = str(resolved)

    app = create_app(data_dir=resolved, start_collectors=False)
    @app.middleware('http')
    async def isolate_preview(request, call_next):
        path = request.url.path
        if path == '/api/git/defaults':
            return JSONResponse(dict(detected_author='', detected_email='', suggested_dirs=[], detected_repos=[]))
        if path.startswith('/mcp') or (request.method != 'GET' and not (
            path in {'/api/control/pause', '/api/control/resume', '/api/onboarding'}
            or path.split('/')[1:3] in (['api', 'work-cards'], ['api', 'reports'])
        )):
            return JSONResponse({'detail': '隔离预览不允许操作主机或调用外部服务'}, status_code=403)
        response = await call_next(request)
        response.headers['X-WorkTrace-Preview'] = 'isolated'
        return response

    app.state.preview_date = seed_demo_workday(app.state.db)
    if not onboarding:
        app.state.db.set_state("onboarding_completed", "1")
        app.state.db.set_state("onboarding_dismissed_banner", "1")
    return app


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    with tempfile.TemporaryDirectory(prefix="worktrace-preview-") as tmp_dir:
        app = build_preview_app(Path(tmp_dir), onboarding=args.onboarding)
        print(f"WorkTrace 验收预览：http://{DEFAULT_HOST}:{args.port}/", flush=True)
        print(f"隔离数据目录：{tmp_dir}", flush=True)
        try:
            uvicorn.run(app, host=DEFAULT_HOST, port=args.port, log_level="warning")
        except KeyboardInterrupt:
            print("预览已停止。", flush=True)
        finally:
            app.state.db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
