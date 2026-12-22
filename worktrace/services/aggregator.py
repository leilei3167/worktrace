"""Local work aggregator, report context builder, and daily Markdown memory writer."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import date as date_cls
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

from worktrace.config import get_data_dir
from worktrace.services.duration import (
    build_live_duration_snapshot,
    compute_event_clipped_duration,
    format_duration_compact,
    format_duration_hms,
    resolve_day_bounds,
)
from worktrace.storage.db import WorkTraceDB


def _local_now() -> datetime:
    return datetime.now().astimezone()


def _local_today() -> str:
    return _local_now().date().isoformat()


def _parse_iso_dt(ts: str) -> Optional[datetime]:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=_local_now().tzinfo)
        return dt.astimezone()
    except ValueError:
        return None


def _extract_domain(url: str) -> str:
    raw = (url or "").strip()
    if not raw:
        return ""
    if "://" not in raw:
        raw = f"https://{raw}"
    try:
        parsed = urlparse(raw)
        return (parsed.hostname or "").lower()
    except ValueError:
        return ""


def _truncate(text: str, max_len: int = 240) -> str:
    cleaned = " ".join((text or "").split())
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max(0, max_len - 1)].rstrip() + "…"


def _format_duration(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}h {minutes}m"
    if minutes > 0:
        return f"{minutes}m {secs}s" if secs else f"{minutes}m"
    return f"{secs}s"


def _event_duration_sec(ev: dict[str, Any]) -> float:
    dur = float(ev.get("duration_sec") or 0.0)
    if dur > 0:
        return dur
    s = _parse_iso_dt(str(ev.get("started_at") or ""))
    e = _parse_iso_dt(str(ev.get("ended_at") or ""))
    if s and e and e >= s:
        return (e - s).total_seconds()
    return 0.0


def _safe_json_list(raw: Any) -> list[Any]:
    if isinstance(raw, list):
        return raw
    if not raw or not isinstance(raw, str):
        return []
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, list) else []
    except json.JSONDecodeError:
        return []


_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def _is_valid_hhmm(val: str) -> bool:
    return bool(_HHMM_RE.match((val or "").strip()[:5]))


def _resolve_time_point(card: dict[str, Any]) -> str:
    """Extract clean HH:MM single time point (preferring valid end_time, else start_time, else created_at)."""
    end_t = str(card.get("end_time") or "").strip()
    if _is_valid_hhmm(end_t):
        return end_t[:5]
    start_t = str(card.get("start_time") or "").strip()
    if _is_valid_hhmm(start_t):
        return start_t[:5]
    created = str(card.get("created_at") or "").strip()
    if "T" in created:
        time_part = created.split("T", 1)[1][:5]
        if _is_valid_hhmm(time_part):
            return time_part
    return "--:--"


def _card_sort_key(card: dict[str, Any]) -> str:
    """Return HH:MM sort key for a work card, preferring valid end_time so cross-midnight cards sort accurately."""
    tp = _resolve_time_point(card)
    return "00:00" if tp == "--:--" else tp


def _card_dedup_key(card: dict[str, Any]) -> tuple[Any, ...]:
    """Build dedup key for work cards; manual cards are NEVER deduplicated away."""
    if card.get("generated_by") == "manual":
        return ("manual", int(card.get("id") or 0))
    return (
        str(card.get("date") or ""),
        str(card.get("start_time") or ""),
        str(card.get("end_time") or ""),
        str(card.get("title") or ""),
    )


class WorkAggregator:
    """Aggregates raw WorkTrace SQLite records into structured summaries, reports, timelines, and memories."""

    def __init__(self, db: WorkTraceDB, data_dir: Path | None = None) -> None:
        self.db = db
        self.data_dir = Path(data_dir) if data_dir is not None else get_data_dir()

    # ------------------------------------------------------------------
    # Core aggregation
    # ------------------------------------------------------------------
    def build_summary(
        self,
        start_date: str,
        end_date: str,
        include_raw_details: bool = False,
        live_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Alias for ``get_work_summary`` exposing clipped totals and ``live_duration``."""
        return self.get_work_summary(
            start_date=start_date,
            end_date=end_date,
            include_raw_details=include_raw_details,
            live_context=live_context,
        )

    def get_work_summary(
        self,
        start_date: str,
        end_date: str,
        include_raw_details: bool = False,
        live_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Aggregate all activity tables across ``[start_date, end_date]``."""
        start = (start_date or "").strip() or _local_today()
        end = (end_date or "").strip() or start
        local_tz = _local_now().tzinfo
        range_start, range_end = resolve_day_bounds(start, end, tz=local_tz)
        today_str = _local_today()
        is_today = start == today_str and end == today_str

        # 1. Window events (cross-midnight clipped, active vs AFK, top apps, top domains/URLs, top projects)
        query_overlapping = getattr(self.db, "query_window_events_overlapping", None)
        if callable(query_overlapping):
            window_events = query_overlapping(
                start_date=start, end_date=end, include_afk=True, limit=5000
            )
        else:
            window_events = self.db.query_window_events(
                start_date=start, end_date=end, include_afk=True, limit=5000
            )
        active_sec = 0.0
        afk_sec = 0.0
        app_durations: dict[tuple[str, str], float] = defaultdict(float)
        domain_stats: dict[str, dict[str, Any]] = {}
        url_stats: dict[str, dict[str, Any]] = {}
        project_durations: dict[str, float] = defaultdict(float)

        for ev in window_events:
            dur = compute_event_clipped_duration(
                ev, range_start, range_end, fallback_tz=local_tz
            )
            if dur <= 0.0:
                continue
            is_afk = bool(ev.get("is_afk"))
            if is_afk:
                afk_sec += dur
                continue

            active_sec += dur
            proc = str(ev.get("process_name") or "").strip()
            app = str(ev.get("app_name") or proc or "unknown").strip()
            app_durations[(app, proc)] += dur

            proj = str(ev.get("project_hint") or "").strip()
            if proj:
                project_durations[proj] += dur

            raw_url = str(ev.get("url") or "").strip()
            if raw_url:
                domain = _extract_domain(raw_url)
                if domain:
                    d_entry = domain_stats.setdefault(
                        domain, {"domain": domain, "duration_sec": 0.0, "visit_count": 0}
                    )
                    d_entry["duration_sec"] += dur
                    d_entry["visit_count"] += 1

                u_key = raw_url[:200]
                u_entry = url_stats.setdefault(
                    u_key,
                    {
                        "url": u_key,
                        "domain": domain,
                        "title": _truncate(str(ev.get("window_title") or ""), 80),
                        "duration_sec": 0.0,
                        "visit_count": 0,
                    },
                )
                u_entry["duration_sec"] += dur
                u_entry["visit_count"] += 1

        top_apps = [
            {
                "app_name": app,
                "process_name": proc,
                "duration_sec": round(dur, 1),
                "duration_formatted": _format_duration(dur),
                "pct": round((dur / active_sec * 100.0), 1) if active_sec > 0 else 0.0,
            }
            for (app, proc), dur in sorted(
                app_durations.items(), key=lambda x: x[1], reverse=True
            )[:15]
        ]

        top_domains = [
            {
                "domain": item["domain"],
                "duration_sec": round(item["duration_sec"], 1),
                "visit_count": item["visit_count"],
            }
            for item in sorted(
                domain_stats.values(), key=lambda x: x["duration_sec"], reverse=True
            )[:15]
        ]

        top_urls = [
            {
                "url": item["url"],
                "domain": item["domain"],
                "title": item["title"],
                "duration_sec": round(item["duration_sec"], 1),
                "visit_count": item["visit_count"],
            }
            for item in sorted(
                url_stats.values(), key=lambda x: x["duration_sec"], reverse=True
            )[:15]
        ]

        top_projects = [
            {"project": proj, "duration_sec": round(dur, 1)}
            for proj, dur in sorted(
                project_durations.items(), key=lambda x: x[1], reverse=True
            )[:15]
        ]

        # 2. Work cards (manual cards are NEVER deduplicated away)
        raw_cards = self.db.query_work_cards(start_date=start, end_date=end, limit=100)
        deduped_cards: dict[tuple[Any, ...], dict[str, Any]] = {}
        for c in raw_cards:
            key = _card_dedup_key(c)
            existing = deduped_cards.get(key)
            if existing is None or int(c.get("id") or 0) > int(existing.get("id") or 0):
                deduped_cards[key] = c
        work_cards = [
            {
                "id": c.get("id"),
                "date": c.get("date", ""),
                "start_time": c.get("start_time", ""),
                "end_time": c.get("end_time", ""),
                "time_point": _resolve_time_point(c),
                "is_manual": (c.get("generated_by") == "manual"),
                "title": c.get("title", ""),
                "category": c.get("category", ""),
                "project": c.get("project", ""),
                "summary": c.get("summary", ""),
                "key_outputs": _safe_json_list(c.get("key_outputs_json")),
                "source_refs": _safe_json_list(c.get("source_refs_json")),
                "generated_by": c.get("generated_by", "rule"),
            }
            for c in deduped_cards.values()
        ]

        # 3. AI sessions (bounded previews)
        raw_ai = self.db.query_ai_sessions(
            start_date=start, end_date=end, limit=30, include_turns=True
        )
        ai_sessions = []
        for sess in raw_ai:
            turns = sess.get("turns") or []
            prompts_preview = [
                _truncate(str(t.get("user_prompt") or ""), 200)
                for t in turns
                if (t.get("user_prompt") or "").strip()
            ][:5]
            last_reply = ""
            for t in reversed(turns):
                reply = str(t.get("assistant_reply") or "").strip()
                if reply:
                    last_reply = _truncate(reply, 280)
                    break
            ai_sessions.append(
                {
                    "id": sess.get("id"),
                    "tool": sess.get("tool", ""),
                    "title": sess.get("title", ""),
                    "workspace_path": sess.get("workspace_path", ""),
                    "started_at": sess.get("started_at", ""),
                    "updated_at": sess.get("updated_at", ""),
                    "turn_count": sess.get("turn_count", len(turns)),
                    "user_prompts_preview": prompts_preview,
                    "assistant_reply_preview": last_reply,
                }
            )

        # 4. IM & Mail activities grouped by platform & category
        raw_im = self.db.query_im_activities(start_date=start, end_date=end, limit=200)
        im_grouped: dict[str, dict[str, Any]] = {}
        for item in raw_im:
            platform = str(item.get("platform") or "other")
            category = str(item.get("category") or "chat")
            plat_bucket = im_grouped.setdefault(
                platform, {"total": 0, "by_category": {}}
            )
            plat_bucket["total"] += 1
            cat_bucket = plat_bucket["by_category"].setdefault(
                category, {"count": 0, "items": []}
            )
            cat_bucket["count"] += 1
            if len(cat_bucket["items"]) < 15:
                cat_bucket["items"].append(
                    {
                        "timestamp": item.get("timestamp", ""),
                        "peer_or_channel": item.get("peer_or_channel", ""),
                        "summary_text": _truncate(str(item.get("summary_text") or ""), 200),
                        "direction": item.get("direction", "mixed"),
                    }
                )

        # 5. Git commits & modified workspace files
        raw_git_files = self.db.query_git_and_file_events(
            start_date=start, end_date=end, limit=500
        )
        git_commits: list[dict[str, Any]] = []
        file_counts: dict[tuple[str, str], dict[str, Any]] = {}
        for ev in raw_git_files:
            ev_type = str(ev.get("event_type") or "")
            if ev_type == "git_commit":
                git_commits.append(
                    {
                        "timestamp": ev.get("timestamp", ""),
                        "repo": ev.get("repo_or_root", ""),
                        "branch": ev.get("branch", ""),
                        "commit_hash": ev.get("commit_hash", ""),
                        "author": ev.get("author", ""),
                        "message": ev.get("title_or_path", ""),
                        "detail": _truncate(str(ev.get("detail") or ""), 200),
                    }
                )
            else:
                root = str(ev.get("repo_or_root") or "")
                path = str(ev.get("title_or_path") or "")
                key = (root, path)
                entry = file_counts.setdefault(
                    key,
                    {
                        "repo_or_root": root,
                        "path": path,
                        "event_count": 0,
                        "last_event_type": ev_type,
                        "last_timestamp": ev.get("timestamp", ""),
                    },
                )
                entry["event_count"] += 1
                if str(ev.get("timestamp") or "") > entry["last_timestamp"]:
                    entry["last_timestamp"] = ev.get("timestamp", "")
                    entry["last_event_type"] = ev_type

        top_modified_files = sorted(
            file_counts.values(), key=lambda x: x["event_count"], reverse=True
        )[:25]

        ctx = live_context or {}
        live_duration = build_live_duration_snapshot(
            total_active_sec=active_sec,
            total_afk_sec=afk_sec,
            server_ts=ctx.get("server_ts"),
            current_idle_sec=float(ctx.get("current_idle_sec") or 0.0),
            is_paused=bool(ctx.get("is_paused", False)),
            is_locked=bool(ctx.get("is_locked", False)),
            afk_threshold_sec=float(ctx.get("afk_threshold_sec", 180.0)),
            is_today=bool(ctx.get("is_today", is_today)),
            has_active_collectors=bool(ctx.get("has_active_collectors", True)),
        )

        summary: dict[str, Any] = {
            "start_date": start,
            "end_date": end,
            "total_active_sec": round(active_sec, 1),
            "total_afk_sec": round(afk_sec, 1),
            "total_active_formatted": format_duration_compact(active_sec),
            "total_afk_formatted": format_duration_compact(afk_sec),
            "total_active_hms": format_duration_hms(active_sec),
            "total_afk_hms": format_duration_hms(afk_sec),
            "live_duration": live_duration,
            "top_apps": top_apps,
            "top_domains": top_domains,
            "top_urls": top_urls,
            "top_projects": top_projects,
            "work_cards": work_cards,
            "ai_sessions": ai_sessions,
            "im_activities": {
                "total": len(raw_im),
                "by_platform": im_grouped,
            },
            "git_commits": git_commits[:50],
            "top_modified_files": top_modified_files,
        }

        if include_raw_details:
            summary["raw_details"] = self._collect_raw_details(start, end)

        return summary

    def _collect_raw_details(self, start: str, end: str) -> dict[str, Any]:
        # Deduplicated OCR/UIA snippets
        ocr_rows = self.db.query_ocr_records(start_date=start, end_date=end, limit=120)
        seen_ocr: set[str] = set()
        ocr_snippets: list[dict[str, Any]] = []
        for row in ocr_rows:
            snippet = _truncate(str(row.get("ocr_text") or ""), 240)
            if not snippet or snippet in seen_ocr:
                continue
            seen_ocr.add(snippet)
            ocr_snippets.append(
                {
                    "captured_at": row.get("captured_at", ""),
                    "process_name": row.get("process_name", ""),
                    "window_title": row.get("window_title", ""),
                    "capture_method": row.get("capture_method", ""),
                    "text": snippet,
                }
            )
            if len(ocr_snippets) >= 20:
                break

        input_rows = self.db.query_input_buffers(start_date=start, end_date=end, limit=60)
        input_buffers = [
            {
                "started_at": row.get("started_at", ""),
                "process_name": row.get("process_name", ""),
                "window_title": row.get("window_title", ""),
                "text": _truncate(str(row.get("text_content") or ""), 200),
            }
            for row in input_rows[:20]
            if (row.get("text_content") or "").strip()
        ]

        clip_rows = self.db.query_clipboard_events(start_date=start, end_date=end, limit=60)
        seen_clip: set[str] = set()
        clipboard_items: list[dict[str, Any]] = []
        for row in clip_rows:
            content = _truncate(str(row.get("content") or ""), 200)
            if not content or content in seen_clip:
                continue
            seen_clip.add(content)
            clipboard_items.append(
                {
                    "captured_at": row.get("captured_at", ""),
                    "process_name": row.get("process_name", ""),
                    "window_title": row.get("window_title", ""),
                    "content": content,
                }
            )
            if len(clipboard_items) >= 20:
                break

        return {
            "ocr_snippets": ocr_snippets,
            "input_buffers": input_buffers,
            "clipboard_items": clipboard_items,
        }

    # ------------------------------------------------------------------
    # Report rendering & context
    # ------------------------------------------------------------------
    def _resolve_report_range(
        self,
        report_type: str = "daily",
        date: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> tuple[str, str]:
        s = (start_date or "").strip()
        e = (end_date or "").strip()
        d_str = (date or "").strip()

        if s and e:
            return s, e

        if report_type == "weekly":
            if d_str:
                ref = date_cls.fromisoformat(d_str[:10])
                monday = ref - timedelta(days=ref.weekday())
                sunday = monday + timedelta(days=6)
                return monday.isoformat(), sunday.isoformat()
            if s and not e:
                start_d = date_cls.fromisoformat(s[:10])
                return start_d.isoformat(), (start_d + timedelta(days=6)).isoformat()
            if e and not s:
                end_d = date_cls.fromisoformat(e[:10])
                return (end_d - timedelta(days=6)).isoformat(), end_d.isoformat()
            ref = _local_now().date()
            monday = ref - timedelta(days=ref.weekday())
            sunday = monday + timedelta(days=6)
            return monday.isoformat(), sunday.isoformat()

        # Daily
        target = d_str[:10] if d_str else (s[:10] if s else _local_today())
        return target, target

    def render_markdown_report(
        self,
        summary: dict[str, Any],
        report_type: str = "daily",
        style: str = "concise",
    ) -> str:
        """Render a ready-to-copy Chinese Markdown daily or weekly report."""
        start = summary.get("start_date", "")
        end = summary.get("end_date", "")
        detailed = style == "detailed"

        if report_type == "weekly":
            header = f"# 周报 ({start} ~ {end})"
        else:
            header = f"# 日报 ({start})"

        lines: list[str] = [
            header,
            "",
            f"- 活跃时长：**{summary.get('total_active_formatted', '0s')}** | 离开/空闲：**{summary.get('total_afk_formatted', '0s')}**",
        ]

        top_projects = summary.get("top_projects") or []
        if top_projects:
            proj_str = "、".join(
                f"{p['project']} ({_format_duration(p['duration_sec'])})"
                for p in top_projects[:5]
            )
            lines.append(f"- 涉及项目：{proj_str}")
        lines.append("")

        # 1. 核心产出 / 代码与研发
        lines.append("## 核心产出 / 代码与研发")
        commits = summary.get("git_commits") or []
        files = summary.get("top_modified_files") or []
        if commits:
            limit_c = 15 if detailed else 8
            for c in commits[:limit_c]:
                short_hash = str(c.get("commit_hash") or "")[:7]
                repo = Path(str(c.get("repo") or "")).name or str(c.get("repo") or "")
                branch = c.get("branch") or ""
                prefix = f"[{repo}" + (f"/{branch}]" if branch else "]")
                lines.append(f"- `{short_hash}` {prefix} {c.get('message', '')}")
        if files:
            limit_f = 10 if detailed else 5
            file_items = ", ".join(
                f"`{Path(f['path']).name or f['path']}` ({f['event_count']}次)"
                for f in files[:limit_f]
            )
            lines.append(f"- 高频改动文件：{file_items}")
        if not commits and not files:
            lines.append("- 暂无 Git 提交或文件变更记录")
        lines.append("")

        # 2. AI 协作任务
        lines.append("## AI 协作任务")
        ai_sessions = summary.get("ai_sessions") or []
        if ai_sessions:
            limit_ai = 12 if detailed else 6
            for sess in ai_sessions[:limit_ai]:
                tool = sess.get("tool") or "ai"
                title = sess.get("title") or "(未命名会话)"
                turns = sess.get("turn_count", 0)
                ws = Path(str(sess.get("workspace_path") or "")).name
                ws_tag = f" `{ws}`" if ws else ""
                lines.append(f"- **[{tool}]** {title}{ws_tag}（{turns} 轮）")
                prompts = sess.get("user_prompts_preview") or []
                if prompts:
                    lines.append(f"  - 需求/提问：{_truncate(prompts[0], 140)}")
                if detailed and sess.get("assistant_reply_preview"):
                    lines.append(f"  - 结果摘要：{_truncate(sess['assistant_reply_preview'], 160)}")
        else:
            lines.append("- 暂无 AI 协作会话记录")
        lines.append("")

        # 3. 飞书沟通与邮件
        lines.append("## 飞书沟通与邮件")
        im_data = summary.get("im_activities") or {}
        by_platform = im_data.get("by_platform") or {}
        if by_platform:
            for plat, pdata in by_platform.items():
                by_cat = pdata.get("by_category") or {}
                cat_summary = "、".join(f"{cat}:{cdata['count']}" for cat, cdata in by_cat.items())
                lines.append(f"- **{plat}**（共 {pdata.get('total', 0)} 条：{cat_summary}）")
                for cat, cdata in by_cat.items():
                    for item in (cdata.get("items") or [])[: (5 if detailed else 3)]:
                        peer = item.get("peer_or_channel") or cat
                        txt = item.get("summary_text") or ""
                        lines.append(f"  - [{cat}] {peer}: {txt}")
        else:
            lines.append("- 暂无 IM 或邮件记录")
        lines.append("")

        # 4. 应用与时间分布
        lines.append("## 应用与时间分布")
        top_apps = summary.get("top_apps") or []
        if top_apps:
            for app in top_apps[: (10 if detailed else 6)]:
                lines.append(
                    f"- {app['app_name']}：{_format_duration(app['duration_sec'])}（{app['pct']}%）"
                )
        else:
            lines.append("- 暂无应用使用记录")

        top_domains = summary.get("top_domains") or []
        if top_domains:
            dom_str = "、".join(
                f"{d['domain']} ({_format_duration(d['duration_sec'])})"
                for d in top_domains[: (8 if detailed else 5)]
            )
            lines.append(f"- 常访问域名：{dom_str}")
        lines.append("")

        # 5. 工作事件卡片
        lines.append("## 工作事件卡片")
        cards = summary.get("work_cards") or []
        if cards:
            for card in cards:
                tp = card.get("time_point") or _resolve_time_point(card)
                time_tag = f"[{tp}] " if tp and tp != "--:--" else ""
                is_manual = bool(card.get("is_manual") or card.get("generated_by") == "manual")
                manual_tag = "[手动记录] " if is_manual else ""
                proj_tag = f"（{card['project']}）" if card.get("project") else ""
                lines.append(f"- {time_tag}{manual_tag}**{card.get('title', '未命名')}**{proj_tag}：{card.get('summary', '')}")
                for out in (card.get("key_outputs") or [])[:4]:
                    lines.append(f"  - {out}")
        else:
            lines.append("- 暂无工作事件卡片")

        return "\n".join(lines).strip() + "\n"

    def generate_report_context(
        self,
        report_type: str = "daily",
        date: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        style: str = "concise",
        user_report_prompt: str = "",
    ) -> dict[str, Any]:
        """Build complete report context with 3-tier prompt priority for AI Agents.

        Priority:
          1. User's explicit instructions in the current chat turn (highest)
          2. User's saved ``user_report_prompt`` (config.llm.report_prompt)
          3. Minimal neutral factual summary (no rigid forced template)
        """
        rtype = (report_type or "daily").strip().lower()
        if rtype not in ("daily", "weekly"):
            rtype = "daily"
        resolved_style = "detailed" if style == "detailed" else "concise"

        s_date, e_date = self._resolve_report_range(
            report_type=rtype,
            date=date,
            start_date=start_date,
            end_date=end_date,
        )
        summary = self.get_work_summary(
            s_date, e_date, include_raw_details=(resolved_style == "detailed")
        )
        saved_daily_reports: list[dict[str, Any]] = []
        if rtype == "weekly":
            saved_daily = self.db.get_best_daily_reports_in_range(s_date, e_date)
            saved_daily_reports = [
                {
                    "id": r["id"],
                    "date": r["report_date"],
                    "source": r["source"],
                    "source_label": "手动生成" if r["source"] == "manual" else "AI 自动生成",
                    "updated_at": r["updated_at"],
                    "markdown": str(r["markdown"] or "")[:2000],
                }
                for r in saved_daily
            ]
            if saved_daily_reports:
                summary["saved_daily_reports"] = saved_daily_reports

        custom_prompt = (user_report_prompt or "").strip()

        if custom_prompt:
            template_source = "user_custom_prompt"
            markdown_draft = ""
            instructions_for_agent = (
                "请严格遵循以下三级优先级生成报告：\n"
                "1. 【最高优先级】若用户在当前对话中提出了具体的格式、字数、语气、删减或内容要求，必须优先按用户本次要求输出；\n"
                "2. 【次优先级】否则严格按照 `user_report_prompt` 原文规定的结构、标题、语气和风格生成，不要擅自替换成其他固定模板；\n"
                "3. 【事实底线】所有内容必须严格基于 `summary` 中的真实记录（优先体现 `work_cards`，尤其是标记 `is_manual: true` 的手动记录），严禁编造数据中不存在的项目、任务、会议或时间。"
            )
            formatting_guidelines = (
                "优先级：(1) 用户当前对话指令 > (2) 严格遵循 user_report_prompt 模板与风格 > (3) 仅基于 summary 真实记录。"
                "已省略默认 markdown_draft，请勿套用固定五段式模板。"
            )
        else:
            template_source = "none"
            markdown_draft = self.render_markdown_report(
                summary, report_type=rtype, style=resolved_style
            )
            instructions_for_agent = (
                "请严格遵循以下三级优先级生成报告：\n"
                "1. 【最高优先级】若用户在当前对话中提出了具体的格式、字数、语气、删减或内容要求，必须优先按用户本次要求输出；\n"
                "2. 【次优先级】当前未配置自定义模板（`user_report_prompt` 为空），请基于 `summary` 中的真实事实清晰、精炼地组织要点（优先体现 `work_cards` 与 `[手动记录]`，无数据的模块直接省略，不要机械照抄空模板小节）；\n"
                "3. 【事实底线】严禁编造未记录的提交、会议、任务结果或时间统计。"
            )
            formatting_guidelines = (
                "优先级：(1) 用户当前对话指令 > (2) 无自定义模板时按实际主题精炼总结（省略空小节，勿照搬固定空模板）> (3) 仅基于 summary 真实记录。"
                "优先体现 work_cards 与 [手动记录]，时间统计保持与 summary 一致。"
            )

        if saved_daily_reports:
            instructions_for_agent += (
                "\n4. 【周报参考】本次返回包含 `saved_daily_reports`（本周已保存的每日日报，手动生成版本优先级更高），"
                "请优先结合这些已保存日报与 `work_cards` 汇总本周核心脉络与产出，并补充遗漏细节。"
            )

        result: dict[str, Any] = {
            "report_type": rtype,
            "style": resolved_style,
            "start_date": s_date,
            "end_date": e_date,
            "template_source": template_source,
            "user_report_prompt": custom_prompt,
            "instructions_for_agent": instructions_for_agent,
            "formatting_guidelines": formatting_guidelines,
            "summary": summary,
            "markdown_draft": markdown_draft,
        }
        if rtype == "weekly":
            result["saved_daily_reports"] = saved_daily_reports
        return result

    # ------------------------------------------------------------------
    # Dedicated work-cards timeline (cross-midnight safe)
    # ------------------------------------------------------------------
    def get_work_cards_timeline(
        self,
        date: str,
        project: str = "",
        category: str = "",
    ) -> list[dict[str, Any]]:
        """Return deduplicated work cards for ``date`` sorted newest-first by ``_card_sort_key``."""
        target = (date or "").strip()[:10] or _local_today()
        proj_filter = (project or "").strip().lower()
        cat_filter = (category or "").strip().lower()

        raw_cards = self.db.query_work_cards(start_date=target, end_date=target, limit=200)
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
            if proj_filter and proj_filter not in c_proj.lower():
                continue
            if cat_filter and c_cat.lower() != cat_filter:
                continue

            start_t = str(c.get("start_time") or "").strip()
            end_t = str(c.get("end_time") or "").strip()
            time_point = _resolve_time_point(c)
            is_manual = (c.get("generated_by") == "manual")
            is_cross_day = bool(start_t and end_t and start_t > end_t)
            if start_t and end_t:
                time_range = f"{start_t} - {end_t}"
            elif start_t or end_t:
                time_range = start_t or end_t
            else:
                time_range = ""

            results.append(
                {
                    "id": c.get("id"),
                    "source": "work_card",
                    "date": c.get("date", target),
                    "start_time": start_t,
                    "end_time": end_t,
                    "time_point": time_point,
                    "is_manual": is_manual,
                    "time_range": time_range,
                    "is_cross_day": is_cross_day,
                    "title": c.get("title", ""),
                    "category": c_cat,
                    "project": c_proj,
                    "summary": str(c.get("summary") or ""),
                    "key_outputs": _safe_json_list(c.get("key_outputs_json")),
                    "source_refs": _safe_json_list(c.get("source_refs_json")),
                    "generated_by": c.get("generated_by", "rule"),
                    "created_at": c.get("created_at", ""),
                }
            )

        results.sort(
            key=lambda card: (_card_sort_key(card), int(card.get("id") or 0)),
            reverse=True,
        )
        return results

    # ------------------------------------------------------------------
    # Chronological timeline
    # ------------------------------------------------------------------
    def get_timeline(
        self,
        date: str,
        granularity: str = "session",
        limit: int = 100,
        sources: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Return newest-first merged timeline for ``date``."""
        target = (date or "").strip()[:10] or _local_today()
        gran = "raw" if granularity == "raw" else "session"

        allowed_sources: set[str] | None = None
        if sources:
            alias_map = {
                "window": {"window"},
                "ai": {"ai_session", "ai_turn"},
                "ai_session": {"ai_session", "ai_turn"},
                "ai_turn": {"ai_turn"},
                "im": {"im_activity"},
                "feishu": {"im_activity"},
                "im_activity": {"im_activity"},
                "git": {"git_file", "git_commit", "file_modified", "file_created", "file_deleted"},
                "file": {"git_file", "git_commit", "file_modified", "file_created", "file_deleted"},
                "git_file": {"git_file", "git_commit", "file_modified", "file_created", "file_deleted"},
                "card": {"work_card"},
                "work_card": {"work_card"},
                "ocr": {"screen_ocr"},
                "screen_ocr": {"screen_ocr"},
                "input": {"input_buffer"},
                "input_buffer": {"input_buffer"},
            }
            allowed_sources = set()
            for s in sources:
                norm = s.strip().lower()
                if norm in alias_map:
                    allowed_sources.update(alias_map[norm])
                elif norm:
                    allowed_sources.add(norm)

        items: list[dict[str, Any]] = []

        # Window events
        if allowed_sources is None or "window" in allowed_sources:
            win_events = self.db.query_window_events(
                start_date=target, end_date=target, include_afk=False, limit=500
            )
            for ev in win_events:
                dur = _event_duration_sec(ev)
                if gran == "session" and dur < 5.0:
                    continue
                dur_fmt = _format_duration(dur)
                url = str(ev.get("url") or "")
                items.append(
                    {
                        "id": ev.get("id"),
                        "timestamp": ev.get("started_at", ""),
                        "source": "window",
                        "title": f"{ev.get('app_name') or ev.get('process_name')} - {ev.get('window_title', '')}".strip(" -"),
                        "detail": f"duration={dur_fmt}" + (f", url={url}" if url else ""),
                        "duration_formatted": dur_fmt,
                        "full_detail": (
                            f"App: {ev.get('app_name') or ev.get('process_name')}\n"
                            f"Window: {ev.get('window_title', '')}\n"
                            f"Duration: {dur_fmt}"
                            + (f"\nURL: {url}" if url else "")
                        ),
                        "project": ev.get("project_hint", ""),
                        "meta": {
                            "process_name": ev.get("process_name", ""),
                            "app_name": ev.get("app_name", ""),
                            "window_title": ev.get("window_title", ""),
                            "url": url,
                            "category": ev.get("category", ""),
                            "duration_sec": round(dur, 1),
                            "started_at": ev.get("started_at", ""),
                            "ended_at": ev.get("ended_at", ""),
                        },
                    }
                )

        # AI sessions / turns
        if allowed_sources is None or bool(allowed_sources & {"ai_session", "ai_turn"}):
            ai_sessions = self.db.query_ai_sessions(
                start_date=target, end_date=target, limit=50, include_turns=True
            )
            for sess in ai_sessions:
                turns = sess.get("turns") or []
                proj_name = Path(str(sess.get("workspace_path") or "")).name
                if gran == "raw" and turns:
                    tool_name = str(sess.get("tool") or "")
                    sess_title = str(sess.get("title") or "")
                    for t in turns:
                        ts = t.get("timestamp") or sess.get("updated_at") or sess.get("started_at") or ""
                        user_p = str(t.get("user_prompt") or "")
                        asst_r = str(t.get("assistant_reply") or "")
                        turn_idx = int(t.get("turn_index", 0) or 0)
                        prompt_title = _truncate(user_p, 72) if user_p.strip() else sess_title
                        turn_title = f"[{tool_name}] #{turn_idx + 1} {prompt_title}".strip()
                        turn_detail = (
                            f"回复：{_truncate(asst_r, 160)}"
                            if asst_r.strip()
                            else f"所属会话：{_truncate(sess_title, 80)}"
                        )
                        full_t = f"所属会话：{sess_title}\n\n【用户提问】\n{user_p}\n\n【助手答复】\n{asst_r}"
                        items.append(
                            {
                                "id": t.get("id"),
                                "timestamp": ts,
                                "source": "ai_turn",
                                "title": turn_title,
                                "detail": turn_detail,
                                "full_detail": full_t.strip(),
                                "project": proj_name,
                                "meta": {
                                    "tool": tool_name,
                                    "workspace_path": sess.get("workspace_path", ""),
                                    "session_id": sess.get("id"),
                                    "session_title": sess_title,
                                    "turn_index": turn_idx,
                                    "model": t.get("model", ""),
                                },
                            }
                        )
                else:
                    ts = sess.get("started_at") or sess.get("updated_at") or ""
                    turn_previews = [
                        f"[{t.get('turn_index', idx)}] {t.get('user_prompt') or ''}"
                        for idx, t in enumerate(turns[:10])
                    ]
                    items.append(
                        {
                            "id": sess.get("id"),
                            "timestamp": ts,
                            "source": "ai_session",
                            "title": f"[{sess.get('tool')}] {sess.get('title')}",
                            "detail": f"{sess.get('turn_count', len(turns))} turns",
                            "full_detail": "\n\n".join(turn_previews)
                            if turn_previews
                            else f"{sess.get('title', '')} ({sess.get('turn_count', len(turns))} turns)",
                            "project": proj_name,
                            "meta": {
                                "tool": sess.get("tool", ""),
                                "workspace_path": sess.get("workspace_path", ""),
                                "turn_count": sess.get("turn_count", len(turns)),
                                "started_at": sess.get("started_at", ""),
                                "updated_at": sess.get("updated_at", ""),
                            },
                        }
                    )

        # IM activities
        if allowed_sources is None or "im_activity" in allowed_sources:
            im_rows = self.db.query_im_activities(start_date=target, end_date=target, limit=200)
            for im in im_rows:
                im_dur = float(im.get("duration_sec") or 0.0)
                im_dur_fmt = _format_duration(im_dur)
                full_im = str(im.get("summary_text") or "")
                items.append(
                    {
                        "id": im.get("id"),
                        "timestamp": im.get("timestamp", ""),
                        "source": "im_activity",
                        "title": f"[{im.get('platform')}/{im.get('category')}] {im.get('peer_or_channel', '')}".strip(),
                        "detail": _truncate(full_im, 180),
                        "duration_formatted": im_dur_fmt,
                        "full_detail": full_im,
                        "project": "",
                        "meta": {
                            "platform": im.get("platform", ""),
                            "category": im.get("category", ""),
                            "peer_or_channel": im.get("peer_or_channel", ""),
                            "direction": im.get("direction", ""),
                            "source_mode": im.get("source_mode", ""),
                            "duration_sec": round(im_dur, 1),
                        },
                    }
                )

        # Git & file events
        if allowed_sources is None or bool(
            allowed_sources & {"git_file", "git_commit", "file_modified", "file_created", "file_deleted"}
        ):
            git_rows = self.db.query_git_and_file_events(
                start_date=target, end_date=target, limit=300
            )
            for gf in git_rows:
                ev_type = gf.get("event_type", "git_file")
                if allowed_sources is not None and ev_type not in allowed_sources and "git_file" not in allowed_sources:
                    continue
                full_gf = str(gf.get("detail") or gf.get("repo_or_root") or "")
                items.append(
                    {
                        "id": gf.get("id"),
                        "timestamp": gf.get("timestamp", ""),
                        "source": ev_type,
                        "title": gf.get("title_or_path", ""),
                        "detail": _truncate(full_gf, 160),
                        "full_detail": full_gf,
                        "project": Path(str(gf.get("repo_or_root") or "")).name,
                        "meta": {
                            "event_type": ev_type,
                            "repo_or_root": gf.get("repo_or_root", ""),
                            "branch": gf.get("branch", ""),
                            "commit_hash": gf.get("commit_hash", ""),
                            "author": gf.get("author", ""),
                        },
                    }
                )

        # Work cards
        if allowed_sources is None or "work_card" in allowed_sources:
            cards = self.db.query_work_cards(start_date=target, end_date=target, limit=50)
            for c in cards:
                start_t = str(c.get("start_time") or "").strip()
                end_t = str(c.get("end_time") or "").strip()
                is_cross_day = bool(start_t and end_t and start_t > end_t)
                if is_cross_day or not start_t:
                    ts = f"{target}T{_card_sort_key(c)}"
                else:
                    ts = f"{target}T{start_t}"
                full_card = str(c.get("summary") or "")
                key_outputs = _safe_json_list(c.get("key_outputs_json"))
                items.append(
                    {
                        "id": c.get("id"),
                        "timestamp": ts,
                        "source": "work_card",
                        "title": c.get("title", ""),
                        "detail": _truncate(full_card, 180),
                        "full_detail": full_card,
                        "project": c.get("project", ""),
                        "meta": {
                            "category": c.get("category", ""),
                            "project": c.get("project", ""),
                            "start_time": start_t,
                            "end_time": end_t,
                            "is_cross_day": is_cross_day,
                            "generated_by": c.get("generated_by", ""),
                            "key_outputs": key_outputs,
                        },
                    }
                )

        if gran == "raw" or (allowed_sources is not None and "screen_ocr" in allowed_sources):
            if allowed_sources is None or "screen_ocr" in allowed_sources:
                for ocr in self.db.query_ocr_records(start_date=target, end_date=target, limit=100):
                    full_ocr = str(ocr.get("ocr_text") or "")
                    items.append(
                        {
                            "id": ocr.get("id"),
                            "timestamp": ocr.get("captured_at", ""),
                            "source": "screen_ocr",
                            "title": f"{ocr.get('process_name')} - {ocr.get('window_title', '')}".strip(" -"),
                            "detail": _truncate(full_ocr, 160),
                            "full_detail": full_ocr,
                            "project": "",
                            "meta": {
                                "process_name": ocr.get("process_name", ""),
                                "window_title": ocr.get("window_title", ""),
                                "url": ocr.get("url", ""),
                                "capture_method": ocr.get("capture_method", ""),
                            },
                        }
                    )
        if gran == "raw" or (allowed_sources is not None and "input_buffer" in allowed_sources):
            if allowed_sources is None or "input_buffer" in allowed_sources:
                for inp in self.db.query_input_buffers(start_date=target, end_date=target, limit=100):
                    full_inp = str(inp.get("text_content") or "")
                    items.append(
                        {
                            "id": inp.get("id"),
                            "timestamp": inp.get("started_at", ""),
                            "source": "input_buffer",
                            "title": f"{inp.get('process_name')} - {inp.get('window_title', '')}".strip(" -"),
                            "detail": _truncate(full_inp, 160),
                            "full_detail": full_inp,
                            "project": "",
                            "meta": {
                                "process_name": inp.get("process_name", ""),
                                "window_title": inp.get("window_title", ""),
                                "flush_reason": inp.get("flush_reason", ""),
                            },
                        }
                    )

        items.sort(key=lambda x: str(x.get("timestamp") or ""), reverse=True)
        return items[:limit]

    # ------------------------------------------------------------------
    # Daily Markdown memory writer (Codex memories style)
    # ------------------------------------------------------------------
    def write_daily_memory(self, date: str | None = None) -> Path:
        """Write a human- and agent-readable daily Markdown memory to ``<data_dir>/memories/YYYY-MM-DD.md``."""
        target = (date or "").strip()[:10] or _local_today()
        memories_dir = self.data_dir / "memories"
        memories_dir.mkdir(parents=True, exist_ok=True)
        memory_path = memories_dir / f"{target}.md"

        summary = self.get_work_summary(target, target, include_raw_details=True)
        generated_at = _local_now().isoformat(timespec="seconds")

        lines: list[str] = [
            f"# WorkTrace Memory: {target}",
            "",
            f"- Generated: `{generated_at}`",
            f"- Active Time: `{summary['total_active_formatted']}` | AFK Time: `{summary['total_afk_formatted']}`",
        ]
        if summary["top_projects"]:
            lines.append(
                "- Projects: "
                + ", ".join(
                    f"`{p['project']}` ({_format_duration(p['duration_sec'])})"
                    for p in summary["top_projects"][:6]
                )
            )
        lines.append("")

        # Work Cards
        lines.append("## Work Cards")
        if summary["work_cards"]:
            for card in summary["work_cards"]:
                tp = card.get("time_point") or _resolve_time_point(card)
                time_tag = f"[{tp}] " if tp and tp != "--:--" else ""
                is_manual = bool(card.get("is_manual") or card.get("generated_by") == "manual")
                manual_tag = "[手动记录] " if is_manual else ""
                lines.append(f"- {time_tag}{manual_tag}**{card['title']}** ({card['category'] or 'general'} / {card['project'] or 'n/a'}): {card['summary']}")
                for out in card["key_outputs"]:
                    lines.append(f"  - {out}")
        else:
            lines.append("- (none)")
        lines.append("")

        # Code & Git
        lines.append("## Code & Git")
        if summary["git_commits"]:
            for c in summary["git_commits"][:20]:
                lines.append(f"- `{c['commit_hash'][:7]}` [{c['branch']}] {c['message']}")
        if summary["top_modified_files"]:
            lines.append("- Modified files: " + ", ".join(f"`{f['path']}` ({f['event_count']})" for f in summary["top_modified_files"][:12]))
        if not summary["git_commits"] and not summary["top_modified_files"]:
            lines.append("- (none)")
        lines.append("")

        # AI Sessions
        lines.append("## AI Sessions")
        if summary["ai_sessions"]:
            for sess in summary["ai_sessions"][:15]:
                lines.append(f"- **[{sess['tool']}]** {sess['title']} ({sess['turn_count']} turns, `{sess['workspace_path']}`)")
                for p in sess["user_prompts_preview"][:2]:
                    lines.append(f"  - Prompt: {p}")
        else:
            lines.append("- (none)")
        lines.append("")

        # IM & Mail
        lines.append("## IM & Mail")
        by_plat = summary["im_activities"]["by_platform"]
        if by_plat:
            for plat, pdata in by_plat.items():
                for cat, cdata in pdata["by_category"].items():
                    for item in cdata["items"][:5]:
                        lines.append(f"- [{plat}/{cat}] {item['peer_or_channel']}: {item['summary_text']}")
        else:
            lines.append("- (none)")
        lines.append("")

        # Apps & Domains
        lines.append("## Top Apps & Domains")
        if summary["top_apps"]:
            for app in summary["top_apps"][:10]:
                lines.append(f"- {app['app_name']}: {_format_duration(app['duration_sec'])} ({app['pct']}%)")
        if summary["top_domains"]:
            lines.append("- Domains: " + ", ".join(f"{d['domain']} ({_format_duration(d['duration_sec'])})" for d in summary["top_domains"][:10]))
        lines.append("")

        # Key Screen / Input Highlights
        raw = summary.get("raw_details") or {}
        ocr = raw.get("ocr_snippets") or []
        if ocr:
            lines.append("## Screen Highlights")
            for snip in ocr[:8]:
                lines.append(f"- [{snip['process_name']}] {snip['text']}")
            lines.append("")

        memory_path.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")
        return memory_path
