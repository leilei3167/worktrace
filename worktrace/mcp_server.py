"""Dual-transport (stdio & Streamable HTTP) MCP server for WorkTrace."""

from __future__ import annotations

import json
import logging
import re
import sys
from datetime import date as date_cls
from datetime import datetime, timedelta
from typing import Any, Callable

try:
    from mcp.server.mcpserver import MCPServer
except ImportError:  # pragma: no cover - fallback for mcp 1.x
    from mcp.server.fastmcp import FastMCP as MCPServer  # type: ignore[no-redef]

from worktrace.config import AppConfig, get_data_dir, load_config
from worktrace.services.aggregator import (
    WorkAggregator,
    _card_dedup_key,
    _card_sort_key,
    _resolve_time_point,
    _safe_json_list,
)
from worktrace.storage.db import WorkTraceDB

_REL_DAYS_RE = re.compile(r"^-?(\d+)d$", re.IGNORECASE)
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")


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


def _local_today_date() -> date_cls:
    return datetime.now().astimezone().date()


def _local_today() -> str:
    return _local_today_date().isoformat()


def _to_json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)


def _resolve_date_input(raw: str, today: date_cls | None = None) -> str:
    """Resolve a single date string supporting relative Chinese/English expressions.

    Supported formats:
      - ``""`` -> ``""``
      - ``"today"`` / ``"今天"`` -> today
      - ``"yesterday"`` / ``"昨天"`` -> today - 1 day
      - ``"前天"`` -> today - 2 days
      - ``"大前天"`` -> today - 3 days
      - ``"Nd"`` / ``"-Nd"`` (e.g. ``"2d"``, ``"7d"``) -> today - N days
      - ``"this_week"`` / ``"本周"`` -> Monday of current week
      - ``"last_week"`` / ``"上周"`` -> Monday of previous week
      - ``"YYYY-MM-DD"`` -> normalized ISO date prefix
    """
    text = (raw or "").strip()
    if not text:
        return ""
    ref = today if today is not None else _local_today_date()
    low = text.lower()
    if low in ("today", "今天", "今日"):
        return ref.isoformat()
    if low in ("yesterday", "昨天", "昨日"):
        return (ref - timedelta(days=1)).isoformat()
    if low == "前天":
        return (ref - timedelta(days=2)).isoformat()
    if low == "大前天":
        return (ref - timedelta(days=3)).isoformat()
    if low in ("this_week", "本周"):
        return (ref - timedelta(days=ref.weekday())).isoformat()
    if low in ("last_week", "上周"):
        monday = ref - timedelta(days=ref.weekday())
        return (monday - timedelta(days=7)).isoformat()
    m = _REL_DAYS_RE.match(low)
    if m:
        return (ref - timedelta(days=int(m.group(1)))).isoformat()
    if _ISO_DATE_RE.match(text):
        return text[:10]
    return text


def _resolve_date_range(
    start_date: str = "",
    end_date: str = "",
    default_to_today: bool = False,
    today: date_cls | None = None,
) -> tuple[str, str]:
    """Resolve a ``(start_date, end_date)`` pair with relative date and lookback semantics."""
    ref = today if today is not None else _local_today_date()
    raw_s = (start_date or "").strip()
    raw_e = (end_date or "").strip()
    low_s = raw_s.lower()

    if not raw_s and not raw_e:
        if default_to_today:
            t = ref.isoformat()
            return t, t
        return "", ""

    if low_s in ("this_week", "本周") and not raw_e:
        monday = ref - timedelta(days=ref.weekday())
        sunday = monday + timedelta(days=6)
        return monday.isoformat(), sunday.isoformat()

    if low_s in ("last_week", "上周") and not raw_e:
        monday = ref - timedelta(days=ref.weekday()) - timedelta(days=7)
        sunday = monday + timedelta(days=6)
        return monday.isoformat(), sunday.isoformat()

    if _REL_DAYS_RE.match(low_s) and not raw_e:
        resolved_s = _resolve_date_input(raw_s, today=ref)
        return resolved_s, ref.isoformat()

    resolved_s = _resolve_date_input(raw_s, today=ref)
    resolved_e = _resolve_date_input(raw_e, today=ref)
    if resolved_s and not resolved_e:
        resolved_e = resolved_s
    elif resolved_e and not resolved_s:
        resolved_s = resolved_e
    return resolved_s, resolved_e


def create_mcp_server(
    db: WorkTraceDB | None = None,
    config: AppConfig | None = None,
    status_provider: Callable[[], dict[str, Any]] | None = None,
    config_provider: Callable[[], AppConfig] | None = None,
) -> MCPServer:
    """Create and configure the WorkTrace MCP server with 11 tools and 2 dynamic prompts.

    Can be mounted into FastAPI via ``mcp.streamable_http_app()`` at ``/mcp``
    or run directly over ``stdio`` via ``mcp.run(transport="stdio")``.
    """
    _configure_stderr_logging()
    data_dir = get_data_dir()
    resolved_db = db if db is not None else WorkTraceDB(data_dir / "worktrace.db")
    aggregator = WorkAggregator(resolved_db, data_dir=data_dir)

    def _get_config() -> AppConfig:
        if config_provider is not None:
            return config_provider()
        if config is not None:
            return config
        return load_config(data_dir)

    mcp = MCPServer(
        "WorkTrace",
        instructions=(
            "WorkTrace is the user's local Windows work-activity tracker.\n"
            "Intent-to-tool routing rules:\n"
            "1. Daily/Weekly Report (仅当用户明确要求写日报/周报/总结汇报时): call `generate_report_context`. "
            "Prompt priority MUST be: (a) user's current chat instructions > (b) `user_report_prompt` returned by the tool "
            "> (c) neutral factual summary (do NOT force a rigid template).\n"
            "2. General Recall (我今天/昨天/前天干了啥、本周进展): call `get_work_cards` first and answer naturally in plain prose "
            "(NEVER apply a daily/weekly report template to casual recall questions!).\n"
            "3. Topic / Location Lookup (前几天和AI聊了个XX方案、找不到项目地址了、改过哪个文件): call `find_related_work(query=...)` first "
            "to get cross-source matches and `discovered_locations` (workspace_paths, urls, projects).\n"
            "4. Feishu / IM / Mail queries: call `get_im_and_mail_records`.\n"
            "5. Full untruncated record drill-down: call `get_record_detail(source, id)`.\n"
            "6. Saved historical daily/weekly reports (已保存的日报/周报回溯与周报参考): call `get_saved_reports`.\n"
            "7. All date-accepting tools support relative dates: today/今天, yesterday/昨天, 前天, 大前天, Nd (e.g. 2d/7d), this_week/本周, last_week/上周, YYYY-MM-DD."
        ),
    )

    @mcp.tool()
    def get_work_cards(
        start_date: str = "",
        end_date: str = "",
        project: str = "",
        category: str = "",
        query: str = "",
        limit: int = 50,
    ) -> str:
        """查询去重后的工作事件卡片（AI 生成 + 手动记录，按时间倒序）。适合回答“我今天/昨天/前天干了啥”“本周进展”。
        Get deduplicated AI + manual work cards newest-first. Supports relative dates.
        """
        s, e = _resolve_date_range(start_date, end_date, default_to_today=True)
        proj_filter = (project or "").strip().lower()
        cat_filter = (category or "").strip().lower()
        q_filter = (query or "").strip().lower()

        raw_cards = resolved_db.query_work_cards(
            start_date=s, end_date=e, limit=max(100, int(limit or 50) * 2)
        )
        deduped: dict[tuple[Any, ...], dict[str, Any]] = {}
        for c in raw_cards:
            key = _card_dedup_key(c)
            existing = deduped.get(key)
            if existing is None or int(c.get("id") or 0) > int(existing.get("id") or 0):
                deduped[key] = c

        results: list[dict[str, Any]] = []
        for c in deduped.values():
            c_proj = str(c.get("project") or "").strip()
            c_cat = str(c.get("category") or "").strip()
            c_title = str(c.get("title") or "").strip()
            c_summary = str(c.get("summary") or "").strip()
            c_outputs = _safe_json_list(c.get("key_outputs_json"))
            if proj_filter and proj_filter not in c_proj.lower():
                continue
            if cat_filter and c_cat.lower() != cat_filter:
                continue
            if q_filter:
                haystack = " ".join(
                    [c_title, c_summary, c_proj, " ".join(str(x) for x in c_outputs)]
                ).lower()
                if q_filter not in haystack:
                    continue

            results.append(
                {
                    "id": c.get("id"),
                    "date": c.get("date", ""),
                    "start_time": str(c.get("start_time") or "").strip(),
                    "end_time": str(c.get("end_time") or "").strip(),
                    "time_point": _resolve_time_point(c),
                    "is_manual": str(c.get("generated_by") or "") == "manual",
                    "project": c_proj,
                    "category": c_cat,
                    "title": c_title,
                    "summary": c_summary,
                    "key_outputs": c_outputs,
                    "generated_by": c.get("generated_by", "rule"),
                }
            )

        results.sort(
            key=lambda card: (
                str(card.get("date") or ""),
                _card_sort_key(card),
                int(card.get("id") or 0),
            ),
            reverse=True,
        )
        capped = results[: max(1, int(limit or 50))]
        return _to_json(
            {
                "start_date": s,
                "end_date": e,
                "count": len(capped),
                "cards": capped,
            }
        )

    @mcp.tool()
    def find_related_work(
        query: str,
        days: int = 14,
        start_date: str = "",
        end_date: str = "",
        limit: int = 15,
    ) -> str:
        """跨源关联检索某个主题/项目/方案（同时搜 AI 对话轮次、工作卡片、Git/文件、窗口 URL、飞书/邮件、OCR/剪贴板），并提取项目路径、URL 与项目名。
        Cross-source lookup returning matching records plus discovered_locations (workspace_paths, urls, projects).
        """
        ref = _local_today_date()
        if (start_date or "").strip() or (end_date or "").strip():
            s, e = _resolve_date_range(start_date, end_date, default_to_today=False, today=ref)
        elif days and int(days) > 0:
            s = (ref - timedelta(days=int(days))).isoformat()
            e = ref.isoformat()
        else:
            s, e = "", ""
        res = resolved_db.find_related_records(
            query=query,
            start_date=s or None,
            end_date=e or None,
            limit=limit,
        )
        return _to_json(res)

    @mcp.tool()
    def get_record_detail(source: str, id: int) -> str:
        """获取单条记录的完整未截断详情（如 ai_turn、ai_session、work_card、im_activity、git_file、window、screen_ocr、clipboard、input_buffer）。
        Fetch full untruncated record detail by source type and row ID.
        """
        detail = resolved_db.get_item_detail(source=source, item_id=id)
        if detail is None:
            return _to_json(
                {
                    "found": False,
                    "source": source,
                    "id": id,
                    "error": "Record not found",
                }
            )
        return _to_json({"found": True, "record": detail})

    @mcp.tool()
    def get_work_summary(
        start_date: str = "",
        end_date: str = "",
        include_raw_details: bool = False,
    ) -> str:
        """获取指定日期范围的工作汇总（活跃时长、Top应用/域名/项目、工作卡片、AI会话、飞书/邮件、Git提交与文件改动）。支持相对日期。
        Get structured work summary for a date range [start_date, end_date]. Supports relative dates (today/昨天/前天/7d/this_week/last_week).
        """
        s, e = _resolve_date_range(start_date, end_date, default_to_today=True)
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
        """仅用于生成日报或周报：返回结构化工作数据、实时读取的用户自定义模板 `user_report_prompt` 及三级优先级指令。普通回顾/查询请改用 `get_work_cards` 或 `find_related_work`。
        Generate daily/weekly report context with live user_report_prompt and 3-tier priority instructions. Supports relative dates.
        """
        ref = _local_today_date()
        resolved_date = _resolve_date_input(date, today=ref) if (date or "").strip() else ""
        resolved_start, resolved_end = "", ""
        if (start_date or "").strip() or (end_date or "").strip():
            resolved_start, resolved_end = _resolve_date_range(
                start_date, end_date, default_to_today=False, today=ref
            )
        cfg_llm = _get_config().llm
        if (report_type or "").strip().lower() == "weekly":
            live_prompt = (cfg_llm.weekly_report_prompt or "").strip() or (
                cfg_llm.report_prompt or ""
            ).strip()
        else:
            live_prompt = (cfg_llm.report_prompt or "").strip()
        ctx = aggregator.generate_report_context(
            report_type=report_type,
            date=resolved_date or None,
            start_date=resolved_start or None,
            end_date=resolved_end or None,
            style=style,
            user_report_prompt=live_prompt,
        )
        return _to_json(ctx)

    @mcp.tool()
    def get_saved_reports(
        report_type: str = "",
        start_date: str = "",
        end_date: str = "",
        source: str = "",
        limit: int = 20,
    ) -> str:
        """查询已保存的历史日报与周报（区分手动生成与 AI 自动生成）。支持相对日期。
        Query persisted daily/weekly reports by type, date range, and source. Supports relative dates.
        """
        s, e = _resolve_date_range(start_date, end_date, default_to_today=False)
        rows = resolved_db.query_saved_reports(
            report_type=report_type or None,
            start_date=s or None,
            end_date=e or None,
            source=source or None,
            limit=limit,
        )
        items = [
            {
                "id": r["id"],
                "report_type": r["report_type"],
                "report_date": r["report_date"],
                "start_date": r["start_date"],
                "end_date": r["end_date"],
                "source": r["source"],
                "source_label": "手动生成" if r["source"] == "manual" else "AI 自动生成",
                "style": r["style"],
                "model": r["model"],
                "markdown": r["markdown"],
                "created_at": r["created_at"],
                "updated_at": r["updated_at"],
            }
            for r in rows
        ]
        return _to_json({"count": len(items), "reports": items})

    @mcp.tool()
    def search_activities(
        query: str,
        start_date: str = "",
        end_date: str = "",
        sources: list[str] | None = None,
        limit: int = 30,
    ) -> str:
        """全文检索本地工作记录（支持中文子串与英文 FTS5 检索），可按来源过滤（ocr/input/clipboard/ai/im/git/card）。支持相对日期。
        Full-text search across all indexed local work activities (supports CJK, English, and relative dates).
        """
        s, e = _resolve_date_range(start_date, end_date, default_to_today=False)
        results = resolved_db.search(
            query=query,
            start_date=s or None,
            end_date=e or None,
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
        """查询本地 AI 编程/对话工具会话记录（Antigravity/Codex/Claude Code/Pi Agent 及自动发现或自定义配置的 Agent 源）。提供 `query` 时优先返回匹配的对话轮次（附 workspace_path 与 source_file）。支持相对日期。
        Query captured AI agent sessions and turns. Accepts built-in, auto-discovered, or custom source tool IDs. When query is given, matching turns are prioritized first.
        """
        s, e = _resolve_date_range(start_date, end_date, default_to_today=False)
        if not s and not e and not query:
            today_str = _local_today()
            s = today_str
            e = today_str
        sessions = resolved_db.query_ai_sessions(
            start_date=s or None,
            end_date=e or None,
            tool=tool or None,
            query=query or None,
            limit=limit,
            include_turns=True,
        )
        q_terms = [t.strip().lower() for t in re.split(r"\s+", (query or "").strip()) if t.strip()]
        compact = []
        for sess in sessions:
            turns = sess.get("turns") or []
            if q_terms:
                matching: list[dict[str, Any]] = []
                non_matching: list[dict[str, Any]] = []
                for t in turns:
                    hay = (
                        f"{t.get('user_prompt') or ''} {t.get('assistant_reply') or ''}"
                    ).lower()
                    if any(term in hay for term in q_terms):
                        matching.append(t)
                    else:
                        non_matching.append(t)
                ordered_turns = (matching + non_matching)[:10]
            else:
                ordered_turns = turns[:10]

            compact.append(
                {
                    "id": sess.get("id"),
                    "tool": sess.get("tool"),
                    "title": sess.get("title"),
                    "workspace_path": sess.get("workspace_path"),
                    "source_file": sess.get("source_file", ""),
                    "started_at": sess.get("started_at"),
                    "updated_at": sess.get("updated_at"),
                    "turn_count": sess.get("turn_count", len(turns)),
                    "turns": [
                        {
                            "id": t.get("id"),
                            "turn_index": t.get("turn_index"),
                            "timestamp": t.get("timestamp"),
                            "user_prompt": (t.get("user_prompt") or "")[:400],
                            "assistant_reply": (t.get("assistant_reply") or "")[:400],
                            "model": t.get("model", ""),
                        }
                        for t in ordered_turns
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
        """查询飞书/IM 沟通、群聊、文档、会议与邮件记录。支持相对日期。
        Query captured IM & mail records with relative date support.
        """
        s, e = _resolve_date_range(start_date, end_date, default_to_today=False)
        rows = resolved_db.query_im_activities(
            start_date=s or None,
            end_date=e or None,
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
        sources: list[str] | None = None,
        limit: int = 80,
    ) -> str:
        """按时间顺序返回指定日期的合并工作时间线，支持按 `sources` 过滤与相对日期；长详情自动截断至 300 字符并提示调用 `get_record_detail`。
        Get chronological merged work timeline. Supports relative dates, source filtering, and compact detail capping.
        """
        target = _resolve_date_input(date) or _local_today()
        timeline = aggregator.get_timeline(
            date=target, granularity=granularity, limit=limit, sources=sources
        )
        compact_items: list[dict[str, Any]] = []
        for item in timeline:
            entry = dict(item)
            fd = str(entry.get("full_detail") or "")
            if len(fd) > 300:
                entry["full_detail"] = fd[:300]
                entry["detail_hint"] = "Use get_record_detail(source, id) for full content"
            compact_items.append(entry)
        return _to_json(
            {
                "date": target,
                "granularity": granularity,
                "count": len(compact_items),
                "items": compact_items,
            }
        )

    @mcp.tool()
    def get_collector_status() -> str:
        """获取 WorkTrace 采集器运行状态、数据库统计信息与隐私配置状态。
        Get collector health/lifecycle status and SQLite storage statistics.
        """
        cfg = _get_config()
        stats = resolved_db.get_stats()
        payload: dict[str, Any] = {
            "db_stats": stats,
            "llm_enabled": bool(cfg.llm.enabled),
            "watched_dirs": list(cfg.watched_dirs),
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
        """生成工作日报的动态 Prompt 模板 / Dynamic daily work report prompt template."""
        target = _resolve_date_input(date) or _local_today()
        custom_prompt = (_get_config().llm.report_prompt or "").strip()
        if custom_prompt:
            return (
                f"请调用 `generate_report_context(report_type='daily', date='{target}', style='concise')` "
                f"获取我在 {target} 的完整本地工作记录与配置，然后按以下优先级输出中文工作日报：\n"
                "1. 【最高优先级】若我在本次对话中提出了具体格式、字数、语气或删减要求，必须优先按本次指令执行；\n"
                f"2. 【次优先级】否则严格按照以下用户预设模板与风格生成：\n{custom_prompt}\n"
                "3. 【事实底线】所有内容严格基于真实记录（优先体现工作卡片与手动记录），严禁编造任何未出现在记录中的工作内容。"
            )
        return (
            f"请调用 `generate_report_context(report_type='daily', date='{target}', style='concise')` "
            f"获取我在 {target} 的完整本地工作记录，然后按以下优先级输出中文工作日报：\n"
            "1. 【最高优先级】若我在本次对话中提出了具体格式、字数、语气或删减要求，必须优先按本次指令执行；\n"
            "2. 【次优先级】当前未预设固定模板，请按实际工作主题与项目清晰、精炼地整理要点（优先体现工作卡片与手动记录，无数据的部分直接省略）；\n"
            "3. 【事实底线】严禁编造任何未出现在记录中的工作内容。"
        )

    @mcp.prompt()
    def weekly_report(end_date: str = "") -> str:
        """生成工作周报的动态 Prompt 模板 / Dynamic weekly work report prompt template."""
        target = _resolve_date_input(end_date) or _local_today()
        custom_prompt = (_get_config().llm.report_prompt or "").strip()
        if custom_prompt:
            return (
                f"请调用 `generate_report_context(report_type='weekly', date='{target}', style='detailed')` "
                f"获取包含 {target} 所在周的完整本地工作记录与配置，然后按以下优先级输出中文工作周报：\n"
                "1. 【最高优先级】若我在本次对话中提出了具体格式、字数、语气或删减要求，必须优先按本次指令执行；\n"
                f"2. 【次优先级】否则严格按照以下用户预设模板与风格生成：\n{custom_prompt}\n"
                "3. 【事实底线】所有内容严格基于真实记录（优先体现工作卡片与手动记录），严禁编造任何未出现在记录中的工作内容。"
            )
        return (
            f"请调用 `generate_report_context(report_type='weekly', date='{target}', style='detailed')` "
            f"获取包含 {target} 所在周的完整本地工作记录，然后按以下优先级输出中文工作周报：\n"
            "1. 【最高优先级】若我在本次对话中提出了具体格式、字数、语气或删减要求，必须优先按本次指令执行；\n"
            "2. 【次优先级】当前未预设固定模板，请按实际工作主题与项目条理清晰、重点突出地整理要点（优先体现工作卡片与手动记录，无数据的部分直接省略）；\n"
            "3. 【事实底线】严禁编造任何未出现在记录中的工作内容。"
        )

    return mcp


def main() -> None:
    """Run the WorkTrace MCP server over stdio."""
    _configure_stderr_logging()
    server = create_mcp_server()
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
