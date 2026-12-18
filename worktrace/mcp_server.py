"""Dual-transport (stdio & Streamable HTTP) MCP server for WorkTrace."""

from __future__ import annotations

import json
import logging
import sys
from datetime import datetime
from typing import Any, Callable

try:
    from mcp.server.mcpserver import MCPServer
except ImportError:  # pragma: no cover - fallback for mcp 1.x
    from mcp.server.fastmcp import FastMCP as MCPServer  # type: ignore[no-redef]

from worktrace.config import AppConfig, get_data_dir, load_config
from worktrace.services.aggregator import WorkAggregator
from worktrace.storage.db import WorkTraceDB


def _configure_stderr_logging() -> None:
    """Ensure all logging goes strictly to stderr so stdout stays clean for stdio JSON-RPC."""
    root = logging.getLogger("worktrace")
    if not root.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(
            logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
        )
        root.addHandler(handler)
        root.setLevel(logging.INFO)


def _local_today() -> str:
    return datetime.now().astimezone().date().isoformat()


def _to_json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)


def create_mcp_server(
    db: WorkTraceDB | None = None,
    config: AppConfig | None = None,
    status_provider: Callable[[], dict[str, Any]] | None = None,
) -> MCPServer:
    """Create and configure the WorkTrace MCP server with 7 tools and 2 prompts.

    Can be mounted into FastAPI via ``mcp.streamable_http_app()`` at ``/mcp``
    or run directly over ``stdio`` via ``mcp.run(transport="stdio")``.
    """
    _configure_stderr_logging()
    data_dir = get_data_dir()
    resolved_db = db if db is not None else WorkTraceDB(data_dir / "worktrace.db")
    resolved_config = config if config is not None else load_config(data_dir)
    aggregator = WorkAggregator(resolved_db, data_dir=data_dir)

    mcp = MCPServer(
        "WorkTrace",
        instructions=(
            "WorkTrace is the user's local Windows work-activity tracker. "
            "Use these tools whenever the user asks what they worked on today/this week "
            "(我今天做了什么 / 生成日报 / 生成周报), searches past work, AI sessions, "
            "Feishu/IM/email records, or inspects their chronological work timeline."
        ),
    )

    @mcp.tool()
    def get_work_summary(
        start_date: str = "",
        end_date: str = "",
        include_raw_details: bool = False,
    ) -> str:
        """获取指定日期范围的工作汇总（活跃时长、Top应用/域名/项目、工作卡片、AI会话、飞书/邮件、Git提交与文件改动）。
        Get structured work summary for a date range [start_date, end_date] (YYYY-MM-DD). Defaults to local today.
        """
        today = _local_today()
        s = (start_date or "").strip() or today
        e = (end_date or "").strip() or s
        summary = aggregator.get_work_summary(
            start_date=s, end_date=e, include_raw_details=include_raw_details
        )
        return _to_json(summary)

    @mcp.tool()
    def generate_report_context(
        report_type: str = "daily",
        date: str = "",
        start_date: str = "",
        end_date: str = "",
        style: str = "concise",
    ) -> str:
        """生成日报或周报所需的完整上下文、Markdown 草稿与排版指南。当用户要求写日报/周报或总结工作时优先调用。
        Generate daily or weekly report context, Markdown draft, and formatting guidelines.
        report_type: 'daily' or 'weekly'; style: 'concise' or 'detailed'.
        """
        ctx = aggregator.generate_report_context(
            report_type=report_type,
            date=date or None,
            start_date=start_date or None,
            end_date=end_date or None,
            style=style,
        )
        return _to_json(ctx)

    @mcp.tool()
    def search_activities(
        query: str,
        start_date: str = "",
        end_date: str = "",
        sources: list[str] | None = None,
        limit: int = 30,
    ) -> str:
        """全文检索本地工作记录（支持中文子串与英文 FTS5 检索），可按来源过滤（ocr/input/clipboard/ai/im/git/card）。
        Full-text search across all indexed local work activities (supports CJK and English).
        """
        results = resolved_db.search(
            query=query,
            start_date=start_date or None,
            end_date=end_date or None,
            sources=sources,
            limit=limit,
        )
        return _to_json({"query": query, "count": len(results), "results": results})

    @mcp.tool()
    def get_ai_sessions(
        start_date: str = "",
        end_date: str = "",
        tool: str = "",
        query: str = "",
        limit: int = 20,
    ) -> str:
        """查询本地 AI 编程/对话工具会话记录（Antigravity/Codex/Claude Code 等），包含用户提问与回复摘要。
        Query captured AI agent sessions and turns (agy, codex, claude, dsh, etc.).
        """
        today = _local_today()
        s = (start_date or "").strip() or None
        e = (end_date or "").strip() or None
        if s is None and e is None and not query:
            s = today
            e = today
        sessions = resolved_db.query_ai_sessions(
            start_date=s,
            end_date=e,
            tool=tool or None,
            query=query or None,
            limit=limit,
            include_turns=True,
        )
        compact = []
        for sess in sessions:
            turns = sess.get("turns") or []
            compact.append(
                {
                    "id": sess.get("id"),
                    "tool": sess.get("tool"),
                    "title": sess.get("title"),
                    "workspace_path": sess.get("workspace_path"),
                    "started_at": sess.get("started_at"),
                    "updated_at": sess.get("updated_at"),
                    "turn_count": sess.get("turn_count", len(turns)),
                    "turns": [
                        {
                            "turn_index": t.get("turn_index"),
                            "timestamp": t.get("timestamp"),
                            "user_prompt": (t.get("user_prompt") or "")[:400],
                            "assistant_reply": (t.get("assistant_reply") or "")[:400],
                            "model": t.get("model", ""),
                        }
                        for t in turns[:10]
                    ],
                }
            )
        return _to_json({"count": len(compact), "sessions": compact})

    @mcp.tool()
    def get_im_and_mail_records(
        start_date: str = "",
        end_date: str = "",
        platform: str = "",
        category: str = "",
        query: str = "",
        limit: int = 30,
    ) -> str:
        """查询飞书/IM 沟通、群聊、文档、会议与邮件记录。
        Query captured IM & mail records (e.g. Feishu chat/group_chat/doc/mail/meeting/task, IMAP mail).
        """
        rows = resolved_db.query_im_activities(
            start_date=start_date or None,
            end_date=end_date or None,
            platform=platform or None,
            category=category or None,
            query=query or None,
            limit=limit,
        )
        return _to_json({"count": len(rows), "records": rows})

    @mcp.tool()
    def get_timeline(
        date: str = "",
        granularity: str = "session",
        limit: int = 100,
    ) -> str:
        """按时间顺序返回指定日期的合并工作时间线（窗口切换、AI对话、飞书沟通、Git提交、工作卡片等）。
        Get chronological merged work timeline for a date (YYYY-MM-DD, defaults to today).
        granularity: 'session' or 'raw'.
        """
        target = (date or "").strip() or _local_today()
        timeline = aggregator.get_timeline(
            date=target, granularity=granularity, limit=limit
        )
        return _to_json(
            {"date": target, "granularity": granularity, "count": len(timeline), "items": timeline}
        )

    @mcp.tool()
    def get_collector_status() -> str:
        """获取 WorkTrace 采集器运行状态、数据库统计信息与隐私配置状态。
        Get collector health/lifecycle status and SQLite storage statistics.
        """
        stats = resolved_db.get_stats()
        payload: dict[str, Any] = {
            "db_stats": stats,
            "llm_enabled": bool(resolved_config.llm.enabled),
            "watched_dirs": list(resolved_config.watched_dirs),
        }
        if status_provider is not None:
            try:
                payload["collectors"] = status_provider()
            except Exception as exc:
                payload["collectors_error"] = f"{type(exc).__name__}: {exc}"
        else:
            payload["collectors"] = "standalone_mcp_mode"
        return _to_json(payload)

    @mcp.prompt()
    def daily_report(date: str = "") -> str:
        """生成工作日报的 Prompt 模板 / Daily work report prompt template."""
        target = (date or "").strip() or _local_today()
        return (
            f"请调用 `generate_report_context(report_type='daily', date='{target}', style='concise')` "
            f"获取我在 {target} 的完整本地工作记录与草稿，然后整理成一份结构清晰、可直接发送的中文工作日报"
            "（包含：核心产出、代码与研发、AI 协作任务、沟通与邮件、应用与时间分布）。"
            "严禁编造任何未出现在记录中的工作内容。"
        )

    @mcp.prompt()
    def weekly_report(end_date: str = "") -> str:
        """生成工作周报的 Prompt 模板 / Weekly work report prompt template."""
        target = (end_date or "").strip() or _local_today()
        return (
            f"请调用 `generate_report_context(report_type='weekly', date='{target}', style='detailed')` "
            f"获取包含 {target} 所在周的完整本地工作记录与草稿，然后整理成一份条理清晰、重点突出的中文工作周报"
            "（包含：本周核心成果、项目与代码进展、AI 辅助研发总结、跨团队沟通与邮件、时间分配分析、下周计划建议）。"
            "严禁编造任何未出现在记录中的工作内容。"
        )

    return mcp


def main() -> None:
    """Run the WorkTrace MCP server over stdio."""
    _configure_stderr_logging()
    server = create_mcp_server()
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
