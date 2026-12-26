"""Optional OpenAI-compatible LLM work-card summarizer for WorkTrace."""

from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timedelta
from typing import Any, Iterator
from urllib.parse import urlparse

import httpx

from worktrace.config import AppConfig
from worktrace.services.aggregator import WorkAggregator
from worktrace.storage.db import WorkTraceDB

_ANTI_HALLUCINATION_RULES = """严格质量与反幻觉规则：
- 仅总结用户真人实际参与操作并有明确主题/产出的工作活动；
- 严禁将累计停留不足 1 分钟且无实际编辑/输入/提交佐证的短暂误切窗口（如误点 VS Code、资源管理器、截图工具）单独生成工作卡片；
- 严禁生成没有具体沟通对象/议题/结论的空壳沟通卡片（如仅笼统写“在飞书/微信查看回复消息”必须直接忽略不生成！）；
- 严禁将仅浏览他人群聊、查看合并转发聊天记录（未本人发言/回复）生成工作卡片；
- `screen_context_others` 为屏幕中同事之间的讨论上下文，绝不可将他人发言误写成「用户本人提出/反馈/决定」，仅 `my_messages` 代表用户本人的发言；
- 严禁将纯浏览行业新闻/资讯文章且无实际产出、停留较短（< 5 分钟）的随手阅读单独生成工作卡片；
- 每张卡片必须准确填写基于原始事件时间的 start_time 和 end_time（HH:MM 格式）。"""

_DEFAULT_SYSTEM_PROMPT = f"""你是一个工作活动整理助手。请根据提供的本地工作记录，按时间顺序归纳出覆盖全天各时段的高信噪比工作事件卡片（通常 3~10 张，按实际工作主题数量决定，避免遗漏上午或下午的实质工作）。
{_ANTI_HALLUCINATION_RULES}
严格输出 JSON 数组，不要输出多余解释。每张卡片包含以下字段：
- title: 简短工作标题（中文或中英混合）
- start_time: 开始时间（HH:MM，如 "09:30"，必须基于原始事件时间）
- end_time: 结束时间（HH:MM，如 "11:45"，必须基于原始事件时间）
- category: 分类（coding / ai_collab / communication / meeting / research / ops / other）
- project: 所属项目名（未知可留空 ""）
- summary: 1~2 句客观总结，严禁编造未记录的事实
- key_outputs: 字符串数组，列出关键产出或进展"""

_BASE_REPORT_GUARDRAILS = """你是一个专业的研发与办公工作总结助手。请严格基于提供的本地工作数据生成 Markdown {report_label}。
核心原则：
1. 严禁编造数据中不存在的项目、任务、结论或数字。
2. 工作卡片中标记 `is_manual: true` / `[手动记录]` 的条目为用户手动补充的关键事项，必须优先保留与体现，并沿用其 `time_point` 时间点。
3. 严禁套用与用户要求冲突的固定模板。"""

_FALLBACK_REPORT_STRUCTURE = (
    "请用清晰、精炼、可直接用于团队同步的中文要点整理"
    "（按实际工作主题或项目分组，突出真实产出、关键推进与后续计划，无数据的方面直接省略）。"
)

_DEFAULT_ASSIST_PROMPT = f"""你是一个实时工作记录提取助手。请根据最近一段时间内的窗口切换、屏幕文本/OCR、键盘输入、飞书沟通、AI 对话（含最新轮次）、Git 提交及可选屏幕截图，提取高信噪比的工作事件卡片变更。
{_ANTI_HALLUCINATION_RULES}
增量更新与去重规则：
- 若新活动是某张已有且 `editable: true` 卡片的直接延续（同一项目/主题），请返回 `"action": "update"` 并填写 `"target_card_id": <已有卡片id>`，更新其 `end_time`、`summary` 和 `key_outputs`；
- 严禁修改 `editable: false`（手动记录）的卡片，也不要为其生成 `action: "update"`；
- 若是全新主题/项目的工作活动，返回 `"action": "create"`；
- 若没有实质性的新工作活动（例如仅短暂切换或重复内容），请直接返回空数组 `[]`。
严格输出 JSON 数组，不要输出多余解释。每项包含：
- action: "create" 或 "update"（默认 "create"）
- target_card_id: 当 action 为 "update" 时必填（整数，来自 existing_cards 的 id）
- title: 简短工作标题
- start_time: 开始时间（HH:MM，必须基于原始事件时间）
- end_time: 结束时间（HH:MM，必须基于原始事件时间）
- category: coding / ai_collab / communication / meeting / research / ops / other
- project: 所属项目名（未知可留空 ""）
- summary: 1~2 句客观总结，严禁编造
- key_outputs: 关键产出字符串数组"""

_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)
_NOISE_CARD_PROCESSES: frozenset[str] = frozenset(
    {
        "snipaste.exe",
        "explorer.exe",
        "searchhost.exe",
        "worktrace.exe",
        "shellexperiencehost.exe",
        "lockapp.exe",
        "startmenuexperiencehost.exe",
        "textinputhost.exe",
        "applicationframehost.exe",
    }
)
_GENERIC_IM_PEERS: frozenset[str] = frozenset({"", "feishu", "飞书", "lark", "wechat", "微信"})
_IM_PROCESSES: frozenset[str] = frozenset(
    {"feishu.exe", "lark.exe", "dingtalk.exe", "wxwork.exe", "weixin.exe", "wechat.exe"}
)
_BROWSER_PROCESSES: frozenset[str] = frozenset(
    {"chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "arc.exe", "ego.exe"}
)
_DEV_WORK_BROWSER_KEYWORDS: tuple[str, ...] = (
    "localhost",
    "127.0.0.1",
    "github.com",
    "gitlab",
    "docs",
    "文档",
    "api",
    "pr",
    "issue",
    "review",
    "dashboard",
    "jira",
    "confluence",
    "feishu",
    "lark",
    "worktrace",
    "figma",
    "notion",
    "linear",
)
_HOLLOW_COMM_RE = re.compile(r"(?:查看|回复|浏览|刷|收发).{0,6}(?:消息|聊天|通知|飞书|微信)")
_HHMM_EXTRACT_RE = re.compile(r"T(\d{2}:\d{2})")


_NORM_TITLE_RE = re.compile(r"[\s\W_]+", re.UNICODE)
_HHMM_PARSE_RE = re.compile(r"^(\d{1,2}):(\d{2})")


def _normalize_title_for_sim(title: str) -> str:
    return _NORM_TITLE_RE.sub("", (title or "").strip().lower())


def _title_similarity(a: str, b: str) -> float:
    na = _normalize_title_for_sim(a)
    nb = _normalize_title_for_sim(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    if len(na) == 1 or len(nb) == 1:
        return 1.0 if na == nb else 0.0
    grams_a = {na[i : i + 2] for i in range(len(na) - 1)}
    grams_b = {nb[i : i + 2] for i in range(len(nb) - 1)}
    if not grams_a or not grams_b:
        return 0.0
    inter = len(grams_a & grams_b)
    return (2.0 * inter) / (len(grams_a) + len(grams_b))


def _merge_outputs(old: list[str], new: list[str], cap: int = 10) -> list[str]:
    merged: list[str] = []
    seen: set[str] = set()
    for src in (old, new):
        for item in src or []:
            text = str(item or "").strip()
            if not text:
                continue
            key = text.lower()
            if key not in seen:
                seen.add(key)
                merged.append(text)
                if len(merged) >= cap:
                    return merged
    return merged


def _merge_summaries(old_summary: str, new_summary: str) -> str:
    old_s = (old_summary or "").strip()
    new_s = (new_summary or "").strip()
    if not old_s:
        return new_s
    if not new_s:
        return old_s
    if new_s.lower() in old_s.lower():
        return old_s
    if old_s.lower() in new_s.lower():
        return new_s
    if len(new_s) >= len(old_s) * 1.2:
        return new_s
    combined = f"{old_s}；{new_s}"
    return combined[:500]


def _hhmm_diff_minutes(t1: str, t2: str) -> int | None:
    m1 = _HHMM_PARSE_RE.match((t1 or "").strip())
    m2 = _HHMM_PARSE_RE.match((t2 or "").strip())
    if not m1 or not m2:
        return None
    min1 = int(m1.group(1)) * 60 + int(m1.group(2))
    min2 = int(m2.group(1)) * 60 + int(m2.group(2))
    return abs(min2 - min1)


def _decode_card_outputs(card: dict[str, Any]) -> list[str]:
    raw = card.get("key_outputs")
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    raw_json = card.get("key_outputs_json")
    if isinstance(raw_json, str) and raw_json.strip():
        try:
            parsed = json.loads(raw_json)
            if isinstance(parsed, list):
                return [str(x).strip() for x in parsed if str(x).strip()]
        except json.JSONDecodeError:
            return []
    return []


def _format_existing_card_struct(card: dict[str, Any]) -> dict[str, Any]:
    tp = str(card.get("end_time") or card.get("start_time") or "").strip()[:5]
    if not tp:
        created = str(card.get("created_at") or "").strip()
        m = _HHMM_EXTRACT_RE.search(created)
        tp = m.group(1) if m else "--:--"
    return {
        "id": card.get("id"),
        "time": tp,
        "start_time": str(card.get("start_time") or "").strip(),
        "end_time": str(card.get("end_time") or "").strip(),
        "project": str(card.get("project") or "").strip(),
        "category": str(card.get("category") or "").strip(),
        "title": str(card.get("title") or "未命名").strip(),
        "summary": str(card.get("summary") or "").strip()[:180],
        "key_outputs": _decode_card_outputs(card)[:5],
        "editable": str(card.get("generated_by") or "") != "manual",
    }


def _extract_hhmm_from_iso(ts: str) -> str:
    m = _HHMM_EXTRACT_RE.search(ts or "")
    return m.group(1) if m else ""


def _is_hollow_im_item(peer: str, summary: str) -> bool:
    s = (summary or "").strip()
    if not s:
        return True
    p = (peer or "").strip().lower()
    if p in _GENERIC_IM_PEERS and len(s) < 6:
        return True
    return False


def _is_hollow_comm_card(card: dict[str, Any]) -> bool:
    summary = str(card.get("summary") or "").strip()
    title = str(card.get("title") or "").strip()
    category = str(card.get("category") or "").strip().lower()
    if category == "communication" or "飞书" in title or "微信" in title or "消息" in title:
        if len(summary) < 25 and _HOLLOW_COMM_RE.search(summary):
            # If it mentions no concrete topic markers (quotes, colon, file, PR, bug, meeting, doc)
            if not re.search(r"[「」“”\"'：:《》]|bug|pr|api|需求|评审|设计|发布|修复|对接", summary, re.IGNORECASE):
                return True
    return False


def _backfill_card_times(
    cards: list[dict[str, Any]],
    earliest_hhmm: str,
    latest_hhmm: str,
) -> list[dict[str, Any]]:
    fallback_start = earliest_hhmm or latest_hhmm or datetime.now().astimezone().strftime("%H:%M")
    fallback_end = latest_hhmm or earliest_hhmm or fallback_start
    for card in cards:
        if not str(card.get("start_time") or "").strip():
            card["start_time"] = fallback_start
        if not str(card.get("end_time") or "").strip():
            card["end_time"] = fallback_end
    return cards


def _collect_evidence_tokens(
    git_commits: list[dict[str, Any]],
    ai_sessions: list[dict[str, Any]],
    input_buffers: list[dict[str, Any]],
    ocr_records: list[dict[str, Any]],
) -> set[str]:
    tokens: set[str] = set()
    for g in git_commits:
        for key in ("repo", "repo_or_root", "title_or_path", "message"):
            v = str(g.get(key) or "").strip().lower()
            if v:
                tokens.add(v)
    for s in ai_sessions:
        for key in ("workspace_path", "workspace", "title"):
            v = str(s.get(key) or "").strip().lower()
            if v:
                tokens.add(v)
    for b in input_buffers:
        if len(str(b.get("text_content") or b.get("text") or "").strip()) >= 2:
            p = str(b.get("process_name") or b.get("process") or "").strip().lower()
            if p:
                tokens.add(p)
    for r in ocr_records:
        if len(str(r.get("ocr_text") or r.get("text") or "").strip()) >= 20:
            p = str(r.get("process_name") or r.get("process") or "").strip().lower()
            if p:
                tokens.add(p)
    return tokens


def _has_corroborating_evidence(proc: str, project: str, evidence_tokens: set[str]) -> bool:
    p = (proc or "").strip().lower()
    if p and p in evidence_tokens:
        return True
    proj = (project or "").strip().lower()
    if proj:
        for tok in evidence_tokens:
            if proj in tok or tok in proj:
                return True
    return False


def _get_user_identity_tokens(cfg: AppConfig) -> list[str]:
    profile = getattr(cfg, "user_profile", None)
    if profile is None:
        return []
    tokens: list[str] = []
    seen: set[str] = set()
    for raw in [profile.display_name, *(profile.aliases or [])]:
        tok = (raw or "").strip()
        if tok and tok.lower() not in seen:
            seen.add(tok.lower())
            tokens.append(tok)
    return tokens


def _is_im_participated(im: dict[str, Any]) -> bool:
    direction = str(im.get("direction") or "").strip().lower()
    category = str(im.get("category") or "").strip().lower()
    return direction in ("sent", "mixed") or category in ("doc", "meeting")


def _is_im_mentioned(text: str, identity_tokens: list[str]) -> bool:
    if not text or not identity_tokens:
        return False
    low = text.lower()
    for tok in identity_tokens:
        if f"@{tok.lower()}" in low:
            return True
    return False


def _split_im_typed_and_screen(summary_text: str) -> tuple[str, str]:
    typed_parts: list[str] = []
    screen_parts: list[str] = []
    for raw_line in (summary_text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("[Typed]"):
            typed_parts.append(line[len("[Typed]") :].strip())
        elif line.startswith("[Screen]"):
            screen_parts.append(line[len("[Screen]") :].strip())
        else:
            screen_parts.append(line)
    return " ; ".join(p for p in typed_parts if p), " ; ".join(p for p in screen_parts if p)


def _has_nearby_input(
    ts_iso: str,
    proc: str,
    input_buffers: list[dict[str, Any]],
    window_sec: float = 90.0,
) -> bool:
    dt_target = _parse_iso_for_cmp(ts_iso)
    if dt_target is None:
        return False
    proc_low = (proc or "").strip().lower()
    for b in input_buffers:
        b_proc = str(b.get("process_name") or b.get("process") or "").strip().lower()
        if proc_low and b_proc and b_proc != proc_low:
            continue
        b_text = str(b.get("text_content") or b.get("text") or "").strip()
        if len(b_text) < 2:
            continue
        b_ts = str(b.get("started_at") or b.get("ended_at") or b.get("timestamp") or "")
        dt_b = _parse_iso_for_cmp(b_ts)
        if dt_b is None:
            continue
        if abs((dt_target - dt_b).total_seconds()) <= window_sec:
            return True
    return False


def _is_casual_short_browser(ev: dict[str, Any], evidence_tokens: set[str]) -> bool:
    proc = str(
        ev.get("process_name")
        or ((ev.get("meta") or {}).get("process_name"))
        or ""
    ).strip().lower()
    if proc not in _BROWSER_PROCESSES:
        return False
    duration = float(ev.get("duration_sec") or 0.0)
    if duration >= 300.0:
        return False
    project = str(ev.get("project_hint") or ev.get("project") or "")
    if _has_corroborating_evidence(proc, project, evidence_tokens):
        return False
    title = str(ev.get("window_title") or ev.get("title") or "").lower()
    url = str(ev.get("url") or ((ev.get("meta") or {}).get("url")) or "").lower()
    hay = f"{title} {url}"
    if any(kw in hay for kw in _DEV_WORK_BROWSER_KEYWORDS):
        return False
    return True


def _format_im_item_for_llm(im: dict[str, Any], participation: str) -> dict[str, Any]:
    summary_text = str(im.get("summary_text") or "")
    my_messages, screen_context_others = _split_im_typed_and_screen(summary_text)
    return {
        "platform": im.get("platform", ""),
        "category": im.get("category", ""),
        "peer": im.get("peer_or_channel", ""),
        "participation": participation,
        "my_messages": my_messages[:300],
        "screen_context_others": screen_context_others[:300],
        "summary": summary_text[:300],
    }


def _classify_im_participation(
    im: dict[str, Any],
    policy: str,
    identity_tokens: list[str],
) -> str | None:
    if _is_im_participated(im):
        return "participated"
    norm_policy = (policy or "participated_only").strip().lower()
    if norm_policy == "include_mentioned":
        combined = f"{im.get('peer_or_channel') or ''}\n{im.get('summary_text') or ''}"
        if _is_im_mentioned(combined, identity_tokens):
            return "mentioned_only"
        return None
    if norm_policy == "all":
        return "viewed_only"
    return None


def _filter_im_grouped(
    im_grouped: dict[str, Any],
    policy: str = "participated_only",
    identity_tokens: list[str] | None = None,
) -> dict[str, Any]:
    id_tokens = identity_tokens or []
    by_plat = im_grouped.get("by_platform") or {}
    filtered_plat: dict[str, Any] = {}
    total = 0
    for plat, pdata in by_plat.items():
        new_cats: dict[str, Any] = {}
        plat_total = 0
        for cat, cdata in (pdata.get("by_category") or {}).items():
            items: list[dict[str, Any]] = []
            for it in (cdata.get("items") or []):
                if _is_hollow_im_item(
                    str(it.get("peer_or_channel") or ""),
                    str(it.get("summary_text") or ""),
                ):
                    continue
                participation = _classify_im_participation(it, policy, id_tokens)
                if participation is None:
                    continue
                items.append(_format_im_item_for_llm(it, participation))
            if items:
                new_cats[cat] = {"count": len(items), "items": items}
                plat_total += len(items)
        if plat_total:
            filtered_plat[plat] = {"total": plat_total, "by_category": new_cats}
            total += plat_total
    return {"total": total, "by_platform": filtered_plat}


def _sample_uniform(items: list[dict[str, Any]], max_items: int) -> list[dict[str, Any]]:
    if max_items <= 0 or not items:
        return []
    if len(items) <= max_items:
        return list(items)
    if max_items == 1:
        return [items[0]]
    step = (len(items) - 1) / float(max_items - 1)
    indices = sorted({int(round(i * step)) for i in range(max_items)})
    return [items[idx] for idx in indices]


def _build_full_day_activity_blocks(
    window_events: list[dict[str, Any]],
    evidence_tokens: set[str],
    max_blocks: int = 80,
) -> list[dict[str, Any]]:
    ordered = sorted(
        window_events,
        key=lambda ev: str(ev.get("started_at") or ""),
    )
    merged: list[dict[str, Any]] = []
    bucket_index: dict[tuple[str, str, str], dict[str, Any]] = {}

    for ev in ordered:
        if bool(ev.get("is_afk")):
            continue
        proc = str(ev.get("process_name") or "").strip()
        proc_low = proc.lower()
        if proc_low in _NOISE_CARD_PROCESSES:
            continue
        if _is_casual_short_browser(ev, evidence_tokens):
            continue
        dur = float(ev.get("duration_sec") or 0.0)
        project = str(ev.get("project_hint") or "").strip()
        if dur < 15.0 and not _has_corroborating_evidence(proc, project, evidence_tokens):
            continue

        started_at = str(ev.get("started_at") or "")
        ended_at = str(ev.get("ended_at") or started_at)
        start_hhmm = _extract_hhmm_from_iso(started_at)
        end_hhmm = _extract_hhmm_from_iso(ended_at) or start_hhmm
        hour_bucket = start_hhmm[:2] if len(start_hhmm) >= 2 else ""
        title = str(ev.get("window_title") or "").strip()
        app = str(ev.get("app_name") or proc).strip()
        url = str(ev.get("url") or "").strip()

        key = (hour_bucket, proc_low, title)
        existing = bucket_index.get(key)
        if existing is not None:
            existing["duration_sec"] = round(float(existing["duration_sec"]) + dur, 1)
            existing["sessions"] = int(existing["sessions"]) + 1
            if end_hhmm and (not existing["end_time"] or end_hhmm > existing["end_time"]):
                existing["end_time"] = end_hhmm
            if start_hhmm and (not existing["start_time"] or start_hhmm < existing["start_time"]):
                existing["start_time"] = start_hhmm
            if not existing["url"] and url:
                existing["url"] = url
            if not existing["project"] and project:
                existing["project"] = project
        else:
            block: dict[str, Any] = {
                "start_time": start_hhmm,
                "end_time": end_hhmm,
                "app": app,
                "title": title[:140],
                "url": url[:200],
                "project": project,
                "duration_sec": round(dur, 1),
                "sessions": 1,
                "_hour": hour_bucket,
            }
            bucket_index[key] = block
            merged.append(block)

    if len(merged) > max_blocks:
        by_hour: dict[str, list[dict[str, Any]]] = {}
        for block in merged:
            by_hour.setdefault(str(block.get("_hour") or ""), []).append(block)
        hour_keys = sorted(by_hour.keys())
        per_hour = max(1, max_blocks // max(1, len(hour_keys)))
        selected: list[dict[str, Any]] = []
        leftover: list[dict[str, Any]] = []
        for hk in hour_keys:
            ranked = sorted(
                by_hour[hk],
                key=lambda b: float(b.get("duration_sec") or 0.0),
                reverse=True,
            )
            selected.extend(ranked[:per_hour])
            leftover.extend(ranked[per_hour:])
        if len(selected) < max_blocks and leftover:
            leftover.sort(key=lambda b: float(b.get("duration_sec") or 0.0), reverse=True)
            selected.extend(leftover[: max_blocks - len(selected)])
        elif len(selected) > max_blocks:
            selected.sort(key=lambda b: float(b.get("duration_sec") or 0.0), reverse=True)
            selected = selected[:max_blocks]
        merged = sorted(selected, key=lambda b: (str(b.get("start_time") or ""), str(b.get("end_time") or "")))

    for block in merged:
        block.pop("_hour", None)
    return merged


def _build_full_day_im_activities(
    raw_im_rows: list[dict[str, Any]],
    policy: str,
    identity_tokens: list[str],
    max_items: int = 40,
) -> list[dict[str, Any]]:
    ordered = sorted(raw_im_rows, key=lambda r: str(r.get("timestamp") or ""))
    filtered: list[dict[str, Any]] = []
    for im in ordered:
        if _is_hollow_im_item(
            str(im.get("peer_or_channel") or ""),
            str(im.get("summary_text") or ""),
        ):
            continue
        participation = _classify_im_participation(im, policy, identity_tokens)
        if participation is None:
            continue
        item = _format_im_item_for_llm(im, participation)
        item["time"] = _extract_hhmm_from_iso(str(im.get("timestamp") or ""))
        filtered.append(item)
    return _sample_uniform(filtered, max_items)


def _sample_chronological_highlights(
    items: list[dict[str, Any]],
    ts_key: str,
    max_items: int,
) -> list[dict[str, Any]]:
    ordered = sorted(items, key=lambda r: str(r.get(ts_key) or ""))
    return _sample_uniform(ordered, max_items)


def _time_bounds_from_timestamps(timestamps: list[str]) -> tuple[str, str]:
    hhmms = sorted(h for h in (_extract_hhmm_from_iso(t) for t in timestamps) if h)
    if not hhmms:
        return "", ""
    return hhmms[0], hhmms[-1]


def _local_now_iso() -> str:
    return datetime.now().astimezone().isoformat()


def _local_today() -> str:
    return datetime.now().astimezone().date().isoformat()


def _parse_iso_for_cmp(ts: str) -> datetime | None:
    raw = (ts or "").strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.now().astimezone().tzinfo)
        return dt
    except ValueError:
        return None


def _is_strictly_after(ts: str, bound: str) -> bool:
    if not bound:
        return True
    ts_str = (ts or "").strip()
    if not ts_str:
        return False
    dt_ts = _parse_iso_for_cmp(ts_str)
    dt_b = _parse_iso_for_cmp(bound)
    if dt_ts is not None and dt_b is not None:
        return dt_ts > dt_b
    return ts_str > bound


def _latest_ai_card_since_iso(cards: list[dict[str, Any]], target_date: str) -> str | None:
    ai_cards = [
        c for c in cards if str(c.get("generated_by") or "").startswith("llm")
    ]
    if not ai_cards:
        return None
    created_vals = [str(c.get("created_at") or "").strip() for c in ai_cards if str(c.get("created_at") or "").strip()]
    if created_vals:
        return max(created_vals)
    end_vals = [str(c.get("end_time") or c.get("start_time") or "").strip() for c in ai_cards if str(c.get("end_time") or c.get("start_time") or "").strip()]
    if end_vals:
        return f"{target_date}T{max(end_vals)}"
    return None


def _format_existing_card_line(card: dict[str, Any]) -> str:
    tp = str(card.get("end_time") or card.get("start_time") or "").strip()[:5]
    if not tp:
        created = str(card.get("created_at") or "").strip()
        m = _HHMM_EXTRACT_RE.search(created)
        tp = m.group(1) if m else "--:--"
    title = str(card.get("title") or "未命名").strip()
    return f"[{tp}] {title}"


def _is_local_ollama(base_url: str) -> bool:
    try:
        host = (urlparse(base_url).hostname or "").lower()
        return host in ("localhost", "127.0.0.1", "::1")
    except ValueError:
        return False


def _parse_cards_json(raw_text: str) -> list[dict[str, Any]]:
    text = (raw_text or "").strip()
    if not text:
        return []

    fence_match = _FENCE_RE.search(text)
    if fence_match:
        text = fence_match.group(1).strip()

    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        # Try locating the outermost JSON array
        start_idx = text.find("[")
        end_idx = text.rfind("]")
        if start_idx == -1 or end_idx <= start_idx:
            return []
        try:
            parsed = json.loads(text[start_idx : end_idx + 1])
        except json.JSONDecodeError:
            return []

    if isinstance(parsed, dict):
        for key in ("work_cards", "cards", "items", "data"):
            if isinstance(parsed.get(key), list):
                parsed = parsed[key]
                break
        else:
            return []

    if not isinstance(parsed, list):
        return []

    cards: list[dict[str, Any]] = []
    for item in parsed:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        summary = str(item.get("summary") or "").strip()
        if not title and not summary:
            continue
        key_outputs = item.get("key_outputs")
        if not isinstance(key_outputs, list):
            key_outputs = [str(key_outputs)] if key_outputs else []
        raw_action = str(item.get("action") or "create").strip().lower()
        action = "update" if raw_action == "update" else "create"
        raw_target_id = item.get("target_card_id")
        target_card_id: int | None = None
        if raw_target_id is not None and str(raw_target_id).strip() != "":
            try:
                target_card_id = int(raw_target_id)
            except (TypeError, ValueError):
                target_card_id = None
        cards.append(
            {
                "action": action,
                "target_card_id": target_card_id,
                "title": title or "工作事件",
                "start_time": str(item.get("start_time") or "").strip()[:16],
                "end_time": str(item.get("end_time") or "").strip()[:16],
                "category": str(item.get("category") or "other").strip(),
                "project": str(item.get("project") or "").strip(),
                "summary": summary,
                "key_outputs": [str(x).strip() for x in key_outputs if str(x).strip()],
            }
        )
    return cards


class LLMSummarizer:
    """Condenses daily raw activities into structured ``work_cards`` via an OpenAI-compatible API."""

    def __init__(
        self,
        config: AppConfig,
        db: WorkTraceDB,
        aggregator: WorkAggregator,
    ) -> None:
        self._lock = threading.RLock()
        self._config = config
        self._db = db
        self._aggregator = aggregator

    def update_config(self, config: AppConfig) -> None:
        """Hot-reload LLM configuration."""
        with self._lock:
            self._config = config

    def _get_llm_settings(self) -> tuple[bool, str, str, str, str]:
        with self._lock:
            llm = self._config.llm
            return (
                bool(llm.enabled),
                (llm.base_url or "https://api.openai.com/v1").strip().rstrip("/"),
                (llm.api_key or "").strip(),
                (llm.model or "gpt-4o-mini").strip(),
                (llm.custom_prompt or "").strip(),
            )

    def _check_ready(self) -> tuple[bool, str, str]:
        enabled, base_url, api_key, _, _ = self._get_llm_settings()
        if not enabled:
            return False, "disabled", "LLM summarizer is disabled in config."
        if not base_url:
            return False, "missing_base_url", "LLM base_url is not configured."
        if not api_key and not _is_local_ollama(base_url):
            return False, "missing_api_key", "LLM api_key is required for non-local endpoints."
        return True, "ready", ""

    def is_configured(self) -> bool:
        """Return True when LLM is enabled and has an API key (or targets a local endpoint)."""
        ready, _, _ = self._check_ready()
        return ready

    def _build_headers(self, api_key: str) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        return headers

    def test_connection(self) -> dict[str, Any]:
        """Perform a lightweight connectivity and auth check against the configured LLM endpoint."""
        ready, status, msg = self._check_ready()
        _, base_url, api_key, model, _ = self._get_llm_settings()
        if not ready:
            return {
                "ok": False,
                "status": status,
                "message": msg,
                "base_url": base_url,
                "model": model,
            }

        url = f"{base_url}/chat/completions"
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": "Reply with OK."}],
            "max_tokens": 5,
            "temperature": 0,
        }
        try:
            with httpx.Client(timeout=15.0) as client:
                resp = client.post(url, headers=self._build_headers(api_key), json=payload)
                resp.raise_for_status()
                data = resp.json()
            reply = ""
            choices = data.get("choices") or []
            if choices and isinstance(choices[0], dict):
                reply = str((choices[0].get("message") or {}).get("content") or "").strip()
            return {
                "ok": True,
                "status": "connected",
                "base_url": base_url,
                "model": model,
                "reply": reply,
            }
        except Exception as exc:
            return {
                "ok": False,
                "status": "error",
                "base_url": base_url,
                "model": model,
                "error": f"{type(exc).__name__}: {exc}",
            }

    def generate_work_cards(
        self,
        date: str | None = None,
        force_regenerate: bool = False,
    ) -> dict[str, Any]:
        """Generate and persist structured work cards for ``date`` (defaults to local today).

        When ``force_regenerate=False`` (default), performs strictly incremental append
        without deleting existing AI or manual cards.
        When ``force_regenerate=True``, deletes previous AI cards (``llm*`` prefix,
        covering both ``llm:`` and ``llm_assist:``) while preserving ``manual`` cards,
        and regenerates the entire day's AI work cards fresh.
        """
        target_date = (date or "").strip()[:10] or _local_today()
        ready, status, msg = self._check_ready()
        if not ready:
            return {
                "ok": False,
                "skipped": True,
                "status": status,
                "message": msg,
                "mode": "regenerate" if force_regenerate else "incremental",
                "date": target_date,
                "cards_created": 0,
                "cards": [],
            }

        if not force_regenerate:
            existing_cards = self._db.query_work_cards(
                start_date=target_date, end_date=target_date, limit=200
            )
            inferred_since = _latest_ai_card_since_iso(existing_cards, target_date)
            if inferred_since is None:
                inferred_since = f"{target_date}T00:00:00"
            return self.extract_activity_summary(
                date=target_date,
                since_iso=inferred_since,
            )

        _, base_url, api_key, model, custom_prompt = self._get_llm_settings()
        with self._lock:
            im_policy = (self._config.llm.im_card_policy or "participated_only").strip().lower()
            identity_tokens = _get_user_identity_tokens(self._config)
            user_profile = self._config.user_profile

        summary = self._aggregator.get_work_summary(
            target_date, target_date, include_raw_details=False
        )
        all_windows = self._db.query_window_events(
            start_date=target_date, end_date=target_date, include_afk=False, limit=5000
        )
        all_im = self._db.query_im_activities(
            start_date=target_date, end_date=target_date, limit=500
        )
        all_ocr = self._db.query_ocr_records(
            start_date=target_date, end_date=target_date, limit=400
        )
        all_inputs = self._db.query_input_buffers(
            start_date=target_date, end_date=target_date, limit=200
        )
        all_ai_turns = self._db.query_ai_turns_since(
            f"{target_date}T00:00:00", end_date=target_date, limit=30
        )

        evidence_tokens = _collect_evidence_tokens(
            summary.get("git_commits") or [],
            summary.get("ai_sessions") or [],
            all_inputs,
            all_ocr,
        )
        filtered_apps = [
            app
            for app in (summary.get("top_apps") or [])
            if str(app.get("process_name") or "").strip().lower() not in _NOISE_CARD_PROCESSES
            and (
                float(app.get("duration_sec") or 0.0) >= 60.0
                or _has_corroborating_evidence(str(app.get("process_name") or ""), "", evidence_tokens)
            )
        ]
        filtered_projects = [
            proj
            for proj in (summary.get("top_projects") or [])
            if float(proj.get("duration_sec") or 0.0) >= 60.0
            or _has_corroborating_evidence("", str(proj.get("project") or ""), evidence_tokens)
        ]
        activity_blocks = _build_full_day_activity_blocks(
            all_windows, evidence_tokens, max_blocks=80
        )
        filtered_im_list = _build_full_day_im_activities(
            all_im,
            policy=im_policy,
            identity_tokens=identity_tokens,
            max_items=40,
        )

        seen_ocr: set[str] = set()
        eligible_ocr: list[dict[str, Any]] = []
        for r in sorted(all_ocr, key=lambda x: str(x.get("captured_at") or "")):
            proc = str(r.get("process_name") or "").strip().lower()
            if (
                im_policy == "participated_only"
                and proc in _IM_PROCESSES
                and not _has_nearby_input(
                    str(r.get("captured_at") or ""),
                    proc,
                    all_inputs,
                    window_sec=90.0,
                )
            ):
                continue
            text = " ".join(str(r.get("ocr_text") or "").split())[:300]
            if not text or text in seen_ocr:
                continue
            seen_ocr.add(text)
            eligible_ocr.append(
                {
                    "time": _extract_hhmm_from_iso(str(r.get("captured_at") or "")),
                    "captured_at": str(r.get("captured_at") or ""),
                    "process": r.get("process_name", ""),
                    "title": r.get("window_title", ""),
                    "text": text,
                }
            )
        screen_highlights = [
            {k: v for k, v in item.items() if k != "captured_at"}
            for item in _sample_chronological_highlights(
                eligible_ocr, ts_key="captured_at", max_items=25
            )
        ]

        eligible_inputs = [
            {
                "time": _extract_hhmm_from_iso(str(b.get("started_at") or "")),
                "started_at": str(b.get("started_at") or ""),
                "process": b.get("process_name", ""),
                "title": b.get("window_title", ""),
                "text": " ".join(str(b.get("text_content") or "").split())[:260],
            }
            for b in all_inputs
            if str(b.get("text_content") or "").strip()
        ]
        input_highlights = [
            {k: v for k, v in item.items() if k != "started_at"}
            for item in _sample_chronological_highlights(
                eligible_inputs, ts_key="started_at", max_items=20
            )
        ]

        timestamps: list[str] = []
        timestamps.extend(str(ev.get("started_at") or "") for ev in all_windows if ev.get("started_at"))
        timestamps.extend(str(ev.get("ended_at") or "") for ev in all_windows if ev.get("ended_at"))
        timestamps.extend(str(g.get("timestamp") or "") for g in (summary.get("git_commits") or []) if g.get("timestamp"))
        timestamps.extend(str(im.get("timestamp") or "") for im in all_im if im.get("timestamp"))
        timestamps.extend(str(r.get("captured_at") or "") for r in all_ocr if r.get("captured_at"))
        timestamps.extend(str(b.get("started_at") or "") for b in all_inputs if b.get("started_at"))
        timestamps.extend(str(t.get("timestamp") or "") for t in all_ai_turns if t.get("timestamp"))
        earliest_hhmm, latest_hhmm = _time_bounds_from_timestamps(timestamps)

        compact_context: dict[str, Any] = {
            "date": target_date,
            "total_active": summary["total_active_formatted"],
            "top_apps": filtered_apps[:10],
            "top_projects": filtered_projects[:10],
            "git_commits": summary["git_commits"][:30],
            "top_modified_files": summary["top_modified_files"][:15],
            "ai_sessions": summary["ai_sessions"][:15],
            "ai_turns": [
                {
                    "time": _extract_hhmm_from_iso(str(t.get("timestamp") or "")),
                    "tool": t.get("tool", ""),
                    "workspace": t.get("workspace_path", ""),
                    "session_title": t.get("session_title", ""),
                    "user_prompt": str(t.get("user_prompt") or "")[:240],
                    "assistant_reply": str(t.get("assistant_reply") or "")[:280],
                }
                for t in all_ai_turns[:25]
            ],
            "im_activities": filtered_im_list,
            "activity_blocks": activity_blocks,
            "screen_highlights": screen_highlights,
            "input_highlights": input_highlights,
            "timeline": activity_blocks,
        }
        if user_profile.display_name or user_profile.aliases:
            compact_context["current_user"] = {
                "display_name": user_profile.display_name,
                "aliases": list(user_profile.aliases),
            }

        system_prompt = _DEFAULT_SYSTEM_PROMPT
        if custom_prompt:
            system_prompt = f"{_DEFAULT_SYSTEM_PROMPT}\n\n补充要求：{custom_prompt}"

        url = f"{base_url}/chat/completions"
        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {
                    "role": "user",
                    "content": (
                        f"以下是 {target_date} 的工作记录 JSON，请生成结构化工作事件卡片：\n"
                        + json.dumps(compact_context, ensure_ascii=False)
                    ),
                },
            ],
            "temperature": 0.2,
        }

        try:
            with httpx.Client(timeout=60.0) as client:
                resp = client.post(url, headers=self._build_headers(api_key), json=payload)
                resp.raise_for_status()
                data = resp.json()
        except Exception as exc:
            return {
                "ok": False,
                "skipped": False,
                "status": "error",
                "date": target_date,
                "error": f"{type(exc).__name__}: {exc}",
                "cards_created": 0,
                "cards": [],
            }

        raw_content = ""
        choices = data.get("choices") or []
        if choices and isinstance(choices[0], dict):
            raw_content = str((choices[0].get("message") or {}).get("content") or "")

        cards = [c for c in _parse_cards_json(raw_content) if not _is_hollow_comm_card(c)]
        cards = _backfill_card_times(cards, earliest_hhmm, latest_hhmm)
        self._db.delete_work_cards_for_date(target_date, generated_by_prefix="llm")
        created_ids: list[int] = []
        created_at = _local_now_iso()
        for card in cards:
            card_id = self._db.insert_work_card(
                date=target_date,
                start_time=card["start_time"],
                end_time=card["end_time"],
                title=card["title"],
                category=card["category"],
                project=card["project"],
                summary=card["summary"],
                key_outputs=card["key_outputs"],
                source_refs=[],
                generated_by=f"llm:{model}",
                created_at=created_at,
            )
            card["id"] = card_id
            created_ids.append(card_id)

        memory_path = self._aggregator.write_daily_memory(target_date)

        return {
            "ok": True,
            "skipped": False,
            "mode": "regenerate",
            "date": target_date,
            "model": model,
            "cards_created": len(created_ids),
            "cards": cards,
            "memory_path": str(memory_path),
        }

    def _prepare_report_request(
        self,
        report_type: str = "daily",
        date: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        style: str = "concise",
        custom_prompt: str | None = None,
    ) -> dict[str, Any]:
        rtype = (
            "weekly"
            if report_type == "weekly"
            else ("custom" if (start_date and end_date) else "daily")
        )
        _, base_url, api_key, model, _ = self._get_llm_settings()
        with self._lock:
            saved_daily_prompt = (self._config.llm.report_prompt or "").strip()
            saved_weekly_prompt = (self._config.llm.weekly_report_prompt or "").strip()

        start, end = self._aggregator._resolve_report_range(
            report_type=report_type,
            date=date,
            start_date=start_date,
            end_date=end_date,
        )
        include_raw = style == "detailed"
        summary = self._aggregator.get_work_summary(
            start, end, include_raw_details=include_raw
        )

        report_label = "周报" if rtype == "weekly" else "日报"
        req_prompt = (custom_prompt or "").strip()
        saved_prompt = (
            (saved_weekly_prompt or saved_daily_prompt)
            if rtype == "weekly"
            else saved_daily_prompt
        )
        base = _BASE_REPORT_GUARDRAILS.format(report_label=report_label)
        if req_prompt:
            system_prompt = (
                f"{base}\n\n"
                f"请严格按照以下用户本次指定的模板与要求生成（最高优先级）：\n{req_prompt}"
            )
        elif saved_prompt:
            system_prompt = (
                f"{base}\n\n"
                f"请严格按照以下用户预设的日报/周报模板与风格生成：\n{saved_prompt}"
            )
        else:
            system_prompt = f"{base}\n\n{_FALLBACK_REPORT_STRUCTURE}"

        formatted_cards = [
            {
                "time_point": c.get("time_point", "--:--"),
                "is_manual": bool(c.get("is_manual") or c.get("generated_by") == "manual"),
                "label": f"[手动记录] {c.get('title', '')}"
                if (c.get("is_manual") or c.get("generated_by") == "manual")
                else c.get("title", ""),
                "title": c.get("title", ""),
                "category": c.get("category", ""),
                "project": c.get("project", ""),
                "summary": c.get("summary", ""),
                "key_outputs": c.get("key_outputs", []),
                "generated_by": c.get("generated_by", ""),
            }
            for c in (summary["work_cards"][:20])
        ]
        compact_summary = {
            "report_type": rtype,
            "start_date": start,
            "end_date": end,
            "style": style,
            "total_active_formatted": summary["total_active_formatted"],
            "total_afk_formatted": summary["total_afk_formatted"],
            "top_apps": summary["top_apps"][:10],
            "top_projects": summary["top_projects"][:10],
            "work_cards": formatted_cards,
            "ai_sessions": summary["ai_sessions"][:15],
            "im_activities": summary["im_activities"],
            "git_commits": summary["git_commits"][:30],
            "top_modified_files": summary["top_modified_files"][:15],
        }
        referenced_daily_dates: list[str] = []
        if rtype == "weekly":
            saved_daily = self._db.get_best_daily_reports_in_range(start, end)
            if saved_daily:
                referenced_daily_dates = [str(r["report_date"]) for r in saved_daily]
                compact_summary["saved_daily_reports"] = [
                    {
                        "date": r["report_date"],
                        "source": r["source"],
                        "source_label": "手动生成" if r["source"] == "manual" else "AI 自动生成",
                        "markdown": str(r["markdown"] or "")[:3000],
                    }
                    for r in saved_daily
                ]
                system_prompt += (
                    "\n\n参考规则：数据中包含 saved_daily_reports（本周已保存的每日日报，"
                    "其中手动生成版本优先级更高），请以这些日报为核心脉络进行汇总提炼，"
                    "并结合 work_cards 与原始记录补充遗漏细节。"
                )
        if include_raw and "raw_details" in summary:
            compact_summary["raw_details"] = summary["raw_details"]

        return {
            "base_url": base_url,
            "api_key": api_key,
            "model": model,
            "report_type": rtype,
            "start_date": start,
            "end_date": end,
            "report_label": report_label,
            "effective_prompt": req_prompt or saved_prompt,
            "referenced_daily_dates": referenced_daily_dates,
            "referenced_daily_count": len(referenced_daily_dates),
            "system_prompt": system_prompt,
            "user_content": (
                f"请基于以下 {start} 至 {end} 的工作活动数据生成 Markdown {report_label}：\n"
                + json.dumps(compact_summary, ensure_ascii=False)
            ),
            "summary": summary,
        }

    def generate_report(
        self,
        report_type: str = "daily",
        date: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        style: str = "concise",
        custom_prompt: str | None = None,
        save_to_db: bool = True,
        source: str = "manual",
    ) -> dict[str, Any]:
        """Generate a daily/weekly Markdown report using the configured LLM."""
        if not self.is_configured():
            return {
                "ok": False,
                "llm_configured": False,
                "reason": "llm_not_configured",
                "message": "请先在配置中心启用并配置 LLM 接口后自动生成日报/周报",
            }

        req = self._prepare_report_request(
            report_type=report_type,
            date=date,
            start_date=start_date,
            end_date=end_date,
            style=style,
            custom_prompt=custom_prompt,
        )
        base_url = req["base_url"]
        api_key = req["api_key"]
        model = req["model"]
        rtype = req["report_type"]
        start = req["start_date"]
        end = req["end_date"]
        summary = req["summary"]

        url = f"{base_url}/chat/completions"
        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": req["system_prompt"]},
                {"role": "user", "content": req["user_content"]},
            ],
            "temperature": 0.3,
        }

        try:
            with httpx.Client(timeout=60.0) as client:
                resp = client.post(url, headers=self._build_headers(api_key), json=payload)
                resp.raise_for_status()
                data = resp.json()
        except Exception as exc:
            return {
                "ok": False,
                "llm_configured": True,
                "report_type": rtype,
                "start_date": start,
                "end_date": end,
                "model": model,
                "error": f"{type(exc).__name__}: {exc}",
            }

        markdown = ""
        choices = data.get("choices") or []
        if choices and isinstance(choices[0], dict):
            markdown = str((choices[0].get("message") or {}).get("content") or "").strip()

        report_date = end if rtype == "weekly" else start
        saved_report_id: int | None = None
        if save_to_db and markdown:
            saved_report_id = self._db.insert_saved_report(
                report_type=rtype,
                report_date=report_date,
                start_date=start,
                end_date=end,
                markdown=markdown,
                source=source,
                style=style,
                model=model,
                prompt_used=req.get("effective_prompt", ""),
            )

        res: dict[str, Any] = {
            "ok": True,
            "llm_configured": True,
            "report_type": rtype,
            "report_date": report_date,
            "start_date": start,
            "end_date": end,
            "model": model,
            "source": source,
            "markdown": markdown,
            "summary": summary,
        }
        if rtype == "weekly":
            res["referenced_daily_dates"] = req.get("referenced_daily_dates", [])
            res["referenced_daily_count"] = req.get("referenced_daily_count", 0)
        if saved_report_id is not None:
            res["saved_report_id"] = saved_report_id
        return res

    def stream_report(
        self,
        report_type: str = "daily",
        date: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        style: str = "concise",
        custom_prompt: str | None = None,
        save_to_db: bool = True,
        source: str = "manual",
    ) -> Iterator[dict[str, Any]]:
        """Stream a daily/weekly Markdown report via SSE-compatible event dicts."""
        if not self.is_configured():
            yield {
                "type": "error",
                "reason": "llm_not_configured",
                "message": "请先在配置中心配置并启用 LLM",
            }
            return

        yield {
            "type": "stage",
            "stage": "aggregating",
            "message": "正在汇总本地工作轨迹、AI 对话与飞书记录...",
        }

        req = self._prepare_report_request(
            report_type=report_type,
            date=date,
            start_date=start_date,
            end_date=end_date,
            style=style,
            custom_prompt=custom_prompt,
        )
        base_url = req["base_url"]
        api_key = req["api_key"]
        model = req["model"]
        start = req["start_date"]
        end = req["end_date"]
        rtype = req["report_type"]
        ref_dates = req.get("referenced_daily_dates", [])
        ref_count = req.get("referenced_daily_count", 0)

        if rtype == "weekly" and ref_count > 0:
            short_dates = ", ".join(d[5:] if len(d) >= 10 else d for d in ref_dates)
            stage_msg = (
                f"已汇总本周工作轨迹并参考当周 {ref_count} 份日报（{short_dates}），"
                f"正在调用 {model} 流式生成周报..."
            )
        elif rtype == "weekly":
            stage_msg = (
                f"已汇总本周工作轨迹（当周暂无已保存日报），正在调用 {model} 流式生成周报..."
            )
        else:
            stage_msg = f"正在调用 {model} 流式生成日报..."

        yield {
            "type": "stage",
            "stage": "generating",
            "message": stage_msg,
            "referenced_daily_count": ref_count,
            "referenced_daily_dates": ref_dates,
        }

        url = f"{base_url}/chat/completions"
        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": req["system_prompt"]},
                {"role": "user", "content": req["user_content"]},
            ],
            "temperature": 0.3,
            "stream": True,
        }

        chunks: list[str] = []
        try:
            with httpx.Client(timeout=90.0) as client:
                with client.stream(
                    "POST",
                    url,
                    headers=self._build_headers(api_key),
                    json=payload,
                ) as resp:
                    resp.raise_for_status()
                    content_type = (resp.headers.get("content-type") or "").lower()
                    if "application/json" in content_type:
                        raw_bytes = resp.read()
                        data = json.loads(raw_bytes.decode("utf-8"))
                        choices = data.get("choices") or []
                        content = ""
                        if choices and isinstance(choices[0], dict):
                            content = str(
                                (choices[0].get("message") or {}).get("content") or ""
                            )
                        if content:
                            chunks.append(content)
                            yield {"type": "delta", "content": content}
                    else:
                        for raw_line in resp.iter_lines():
                            line = (raw_line or "").strip()
                            if not line or line.startswith(":"):
                                continue
                            if not line.startswith("data:"):
                                continue
                            data_str = line[5:].strip()
                            if data_str == "[DONE]":
                                break
                            try:
                                event_obj = json.loads(data_str)
                            except json.JSONDecodeError:
                                continue
                            choices = event_obj.get("choices") or []
                            if not choices or not isinstance(choices[0], dict):
                                continue
                            choice0 = choices[0]
                            delta_text = str(
                                (choice0.get("delta") or {}).get("content") or ""
                            )
                            if not delta_text:
                                msg_text = str(
                                    (choice0.get("message") or {}).get("content") or ""
                                )
                                delta_text = msg_text
                            if delta_text:
                                chunks.append(delta_text)
                                yield {"type": "delta", "content": delta_text}
        except Exception as exc:
            yield {
                "type": "error",
                "reason": "stream_error",
                "message": f"{type(exc).__name__}: {exc}",
            }
            return

        full_md = "".join(chunks)
        rtype = req["report_type"]
        report_date = end if rtype == "weekly" else start
        saved_report_id: int | None = None
        if save_to_db and full_md.strip():
            saved_report_id = self._db.insert_saved_report(
                report_type=rtype,
                report_date=report_date,
                start_date=start,
                end_date=end,
                markdown=full_md,
                source=source,
                style=style,
                model=model,
                prompt_used=req.get("effective_prompt", ""),
            )
        done_event: dict[str, Any] = {
            "type": "done",
            "markdown": full_md,
            "model": model,
            "report_type": rtype,
            "report_date": report_date,
            "start_date": start,
            "end_date": end,
            "source": source,
            "char_count": len(full_md),
        }
        if rtype == "weekly":
            done_event["referenced_daily_count"] = ref_count
            done_event["referenced_daily_dates"] = ref_dates
        if saved_report_id is not None:
            done_event["saved_report_id"] = saved_report_id
        yield done_event

    def extract_activity_summary(
        self,
        date: str | None = None,
        window_minutes: int | None = None,
        screenshot_b64: str | None = None,
        since_iso: str | None = None,
    ) -> dict[str, Any]:
        """Incrementally extract high-signal work cards from recent activity (with optional multimodal screenshot).

        Always incremental: NEVER deletes existing AI or manual work cards.
        """
        ready, status, msg = self._check_ready()
        target_date = (date or "").strip()[:10] or _local_today()
        if not ready:
            return {
                "ok": False,
                "skipped": status,
                "message": msg,
                "mode": "incremental",
                "date": target_date,
                "cards_created": 0,
                "cards": [],
            }

        _, base_url, api_key, model, custom_prompt = self._get_llm_settings()
        with self._lock:
            default_win = int(self._config.llm.extraction_interval_min or 15)
            use_multimodal_cfg = bool(self._config.llm.use_multimodal)
            im_policy = (self._config.llm.im_card_policy or "participated_only").strip().lower()
            identity_tokens = _get_user_identity_tokens(self._config)
            user_profile = self._config.user_profile

        existing_cards = self._db.query_work_cards(
            start_date=target_date, end_date=target_date, limit=200
        )

        win_min = max(1, int(window_minutes or default_win))
        strict_after = False
        explicit_since = (since_iso or "").strip()
        if explicit_since:
            effective_since = explicit_since
            strict_after = True
        elif window_minutes is None:
            inferred_since = _latest_ai_card_since_iso(existing_cards, target_date)
            if inferred_since:
                effective_since = inferred_since
                strict_after = True
            elif target_date == _local_today():
                effective_since = (
                    datetime.now().astimezone() - timedelta(minutes=win_min)
                ).isoformat()
            else:
                effective_since = f"{target_date}T00:00:00"
        else:
            if target_date == _local_today():
                effective_since = (
                    datetime.now().astimezone() - timedelta(minutes=win_min)
                ).isoformat()
            else:
                effective_since = f"{target_date}T00:00:00"

        win_query_start = (
            target_date
            if effective_since[:10] == target_date
            else effective_since
        )
        window_events = self._db.query_window_events(
            start_date=win_query_start, end_date=target_date, include_afk=False, limit=500
        )
        ocr_records = self._db.query_ocr_records(
            start_date=effective_since, end_date=target_date, limit=50
        )
        input_buffers = self._db.query_input_buffers(
            start_date=effective_since, end_date=target_date, limit=50
        )
        im_activities = self._db.query_im_activities(
            start_date=effective_since, end_date=target_date, limit=50
        )
        ai_sessions = self._db.query_ai_sessions(
            start_date=effective_since, end_date=target_date, limit=20, include_turns=False
        )
        ai_turns = self._db.query_ai_turns_since(
            effective_since, end_date=target_date, limit=25
        )
        git_files = self._db.query_git_and_file_events(
            start_date=effective_since, end_date=target_date, limit=100
        )

        if strict_after:
            window_events = [
                ev
                for ev in window_events
                if _is_strictly_after(str(ev.get("started_at") or ""), effective_since)
                or _is_strictly_after(str(ev.get("ended_at") or ""), effective_since)
            ]
            ocr_records = [
                r for r in ocr_records if _is_strictly_after(str(r.get("captured_at") or ""), effective_since)
            ]
            input_buffers = [
                b for b in input_buffers if _is_strictly_after(str(b.get("started_at") or ""), effective_since)
            ]
            im_activities = [
                im for im in im_activities if _is_strictly_after(str(im.get("timestamp") or ""), effective_since)
            ]
            ai_sessions = [
                s for s in ai_sessions if _is_strictly_after(str(s.get("updated_at") or s.get("started_at") or ""), effective_since)
            ]
            ai_turns = [
                t for t in ai_turns if _is_strictly_after(str(t.get("timestamp") or ""), effective_since)
            ]
            git_files = [
                g for g in git_files if _is_strictly_after(str(g.get("timestamp") or ""), effective_since)
            ]

        evidence_tokens = _collect_evidence_tokens(
            git_files, ai_sessions, input_buffers, ocr_records
        )
        filtered_windows = [
            ev
            for ev in window_events
            if str(ev.get("process_name") or "").strip().lower() not in _NOISE_CARD_PROCESSES
            and (
                float(ev.get("duration_sec") or 0.0) >= 60.0
                or _has_corroborating_evidence(
                    str(ev.get("process_name") or ""),
                    str(ev.get("project_hint") or ""),
                    evidence_tokens,
                )
            )
            and not _is_casual_short_browser(ev, evidence_tokens)
        ]
        filtered_ocr = [
            r
            for r in ocr_records
            if not (
                im_policy == "participated_only"
                and str(r.get("process_name") or "").strip().lower() in _IM_PROCESSES
                and not _has_nearby_input(
                    str(r.get("captured_at") or ""),
                    str(r.get("process_name") or ""),
                    input_buffers,
                    window_sec=90.0,
                )
            )
        ]
        filtered_im: list[dict[str, Any]] = []
        for im in im_activities:
            if _is_hollow_im_item(
                str(im.get("peer_or_channel") or ""),
                str(im.get("summary_text") or ""),
            ):
                continue
            participation = _classify_im_participation(im, im_policy, identity_tokens)
            if participation is None:
                continue
            filtered_im.append(_format_im_item_for_llm(im, participation))

        if (
            not filtered_windows
            and not filtered_ocr
            and not input_buffers
            and not filtered_im
            and not ai_sessions
            and not ai_turns
            and not git_files
            and not screenshot_b64
        ):
            return {
                "ok": True,
                "skipped": "no_recent_activity",
                "mode": "incremental",
                "date": target_date,
                "cards_created": 0,
                "cards_updated": 0,
                "cards": [],
                "updated_cards": [],
            }

        timestamps: list[str] = []
        timestamps.extend(str(ev.get("started_at") or "") for ev in filtered_windows)
        timestamps.extend(str(r.get("captured_at") or "") for r in filtered_ocr)
        timestamps.extend(str(b.get("started_at") or "") for b in input_buffers)
        timestamps.extend(str(im.get("timestamp") or "") for im in im_activities if not _is_hollow_im_item(str(im.get("peer_or_channel") or ""), str(im.get("summary_text") or "")) and _classify_im_participation(im, im_policy, identity_tokens) is not None)
        timestamps.extend(str(s.get("updated_at") or s.get("started_at") or "") for s in ai_sessions)
        timestamps.extend(str(t.get("timestamp") or "") for t in ai_turns)
        timestamps.extend(str(g.get("timestamp") or "") for g in git_files)
        earliest_hhmm, latest_hhmm = _time_bounds_from_timestamps(timestamps)

        recent_context: dict[str, Any] = {
            "date": target_date,
            "window_minutes": win_min,
            "window_events": [
                {
                    "app": ev.get("app_name") or ev.get("process_name"),
                    "title": ev.get("window_title", ""),
                    "url": ev.get("url", ""),
                    "duration_sec": ev.get("duration_sec", 0),
                }
                for ev in filtered_windows[:25]
            ],
            "screen_ocr": [
                {
                    "process": r.get("process_name", ""),
                    "title": r.get("window_title", ""),
                    "text": str(r.get("ocr_text") or "")[:400],
                }
                for r in filtered_ocr[:15]
            ],
            "input_buffers": [
                {
                    "process": b.get("process_name", ""),
                    "text": str(b.get("text_content") or "")[:300],
                }
                for b in input_buffers[:15]
            ],
            "im_activities": filtered_im[:15],
            "ai_sessions": [
                {
                    "tool": s.get("tool", ""),
                    "title": s.get("title", ""),
                    "workspace": s.get("workspace_path", ""),
                }
                for s in ai_sessions[:10]
            ],
            "ai_turns": [
                {
                    "time": _extract_hhmm_from_iso(str(t.get("timestamp") or "")),
                    "tool": t.get("tool", ""),
                    "workspace": t.get("workspace_path", ""),
                    "session_title": t.get("session_title", ""),
                    "user_prompt": str(t.get("user_prompt") or "")[:240],
                    "assistant_reply": str(t.get("assistant_reply") or "")[:280],
                }
                for t in ai_turns[:20]
            ],
            "git_and_files": [
                {
                    "type": g.get("event_type", ""),
                    "target": g.get("title_or_path", ""),
                    "detail": str(g.get("detail") or "")[:200],
                }
                for g in git_files[:20]
            ],
        }

        existing_card_lines = [_format_existing_card_line(c) for c in existing_cards]
        existing_card_structs = [_format_existing_card_struct(c) for c in existing_cards]
        if existing_card_structs:
            recent_context["existing_cards"] = existing_card_structs
        if user_profile.display_name or user_profile.aliases:
            recent_context["current_user"] = {
                "display_name": user_profile.display_name,
                "aliases": list(user_profile.aliases),
            }

        system_prompt = _DEFAULT_ASSIST_PROMPT
        if custom_prompt:
            system_prompt = f"{system_prompt}\n\n补充要求：{custom_prompt}"

        existing_notice = ""
        if existing_card_lines:
            existing_notice = (
                "\n已有卡片，请勿重复生成相同主题：\n"
                + "\n".join(f"- {line}" for line in existing_card_lines)
                + "\n"
            )

        text_prompt = (
            f"以下是最近增量工作活动数据（{target_date}，since={effective_since}），请仅提取尚未覆盖的高信噪比新工作记录卡片："
            f"{existing_notice}\n"
            + json.dumps(recent_context, ensure_ascii=False)
        )

        url = f"{base_url}/chat/completions"
        use_mm = bool(use_multimodal_cfg and screenshot_b64)

        def _call_llm(multimodal: bool) -> dict[str, Any]:
            if multimodal and screenshot_b64:
                user_content: Any = [
                    {"type": "text", "text": text_prompt},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/jpeg;base64,{screenshot_b64}"},
                    },
                ]
            else:
                user_content = text_prompt

            payload = {
                "model": model,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_content},
                ],
                "temperature": 0.2,
            }
            with httpx.Client(timeout=60.0) as client:
                resp = client.post(url, headers=self._build_headers(api_key), json=payload)
                resp.raise_for_status()
                return resp.json()

        used_multimodal = use_mm
        try:
            data = _call_llm(use_mm)
        except httpx.HTTPStatusError as exc:
            if use_mm and exc.response is not None and exc.response.status_code in (400, 422):
                used_multimodal = False
                try:
                    data = _call_llm(False)
                except Exception as retry_exc:
                    return {
                        "ok": False,
                        "date": target_date,
                        "error": f"{type(retry_exc).__name__}: {retry_exc}",
                        "cards_created": 0,
                        "cards": [],
                    }
            else:
                return {
                    "ok": False,
                    "date": target_date,
                    "error": f"{type(exc).__name__}: {exc}",
                    "cards_created": 0,
                    "cards": [],
                }
        except Exception as exc:
            return {
                "ok": False,
                "date": target_date,
                "error": f"{type(exc).__name__}: {exc}",
                "cards_created": 0,
                "cards": [],
            }

        raw_content = ""
        choices = data.get("choices") or []
        if choices and isinstance(choices[0], dict):
            raw_content = str((choices[0].get("message") or {}).get("content") or "")

        cards = [c for c in _parse_cards_json(raw_content) if not _is_hollow_comm_card(c)]
        cards = _backfill_card_times(cards, earliest_hhmm, latest_hhmm)
        existing_keys = {
            (
                str(c.get("date") or ""),
                str(c.get("start_time") or ""),
                str(c.get("title") or ""),
            )
            for c in existing_cards
        }
        existing_titles = {
            str(c.get("title") or "").strip().lower()
            for c in existing_cards
            if str(c.get("title") or "").strip()
        }
        editable_by_id: dict[int, dict[str, Any]] = {}
        for c in existing_cards:
            if str(c.get("generated_by") or "") != "manual" and c.get("id") is not None:
                cid = int(c["id"])
                editable_by_id[cid] = {
                    **c,
                    "id": cid,
                    "key_outputs": _decode_card_outputs(c),
                }

        def _apply_merge_into(target_id: int, target: dict[str, Any], card: dict[str, Any]) -> dict[str, Any] | None:
            merged_outputs = _merge_outputs(
                _decode_card_outputs(target),
                card.get("key_outputs") or [],
            )
            merged_summary = _merge_summaries(
                str(target.get("summary") or ""),
                str(card.get("summary") or ""),
            )
            new_end_time = str(card.get("end_time") or card.get("start_time") or "").strip()
            new_project = str(target.get("project") or "").strip() or str(card.get("project") or "").strip()
            new_category = str(target.get("category") or "").strip() or str(card.get("category") or "").strip()
            updated_ok = self._db.update_work_card(
                target_id,
                end_time=new_end_time or None,
                project=new_project,
                category=new_category,
                summary=merged_summary,
                key_outputs=merged_outputs,
            )
            if not updated_ok:
                return None
            refreshed = {
                **target,
                "end_time": max(str(target.get("end_time") or ""), new_end_time) if new_end_time else str(target.get("end_time") or ""),
                "project": new_project,
                "category": new_category,
                "summary": merged_summary,
                "key_outputs": merged_outputs,
                "action": "update",
                "target_card_id": target_id,
            }
            editable_by_id[target_id] = refreshed
            return refreshed

        created_cards: list[dict[str, Any]] = []
        updated_cards: list[dict[str, Any]] = []
        created_at = _local_now_iso()
        for card in cards:
            action = str(card.get("action") or "create").strip().lower()
            target_card_id = card.get("target_card_id")

            # Case A: explicit in-place update on an existing editable AI card
            if action == "update" and target_card_id is not None:
                target = editable_by_id.get(int(target_card_id))
                if target is None:
                    # Strictly skip manual cards or invalid IDs (never fall back to duplicate create)
                    continue
                refreshed = _apply_merge_into(int(target_card_id), target, card)
                if refreshed is not None:
                    updated_cards.append(refreshed)
                continue

            # Case B: create (exact dedup -> fuzzy merge guard -> insert)
            norm_title = str(card["title"] or "").strip().lower()
            dedup_key = (target_date, card["start_time"], card["title"])
            if dedup_key in existing_keys or (norm_title and norm_title in existing_titles):
                continue

            matched_id: int | None = None
            card_proj = str(card.get("project") or "").strip().lower()
            card_cat = str(card.get("category") or "").strip().lower()
            card_start = str(card.get("start_time") or card.get("end_time") or "").strip()
            for old_id, old in editable_by_id.items():
                old_title = str(old.get("title") or "")
                sim = _title_similarity(card["title"], old_title)
                old_proj = str(old.get("project") or "").strip().lower()
                old_cat = str(old.get("category") or "").strip().lower()
                same_proj = bool(card_proj and old_proj and card_proj == old_proj)
                same_cat = bool(card_cat and old_cat and card_cat == old_cat)
                old_ref_time = str(old.get("end_time") or old.get("start_time") or "").strip()
                time_gap = _hhmm_diff_minutes(old_ref_time, card_start)
                within_window = time_gap is None or time_gap <= 120
                if within_window and (
                    sim >= 0.72 or (same_proj and same_cat and sim >= 0.45)
                ):
                    matched_id = old_id
                    break

            if matched_id is not None:
                refreshed = _apply_merge_into(matched_id, editable_by_id[matched_id], card)
                if refreshed is not None:
                    updated_cards.append(refreshed)
                continue

            existing_keys.add(dedup_key)
            if norm_title:
                existing_titles.add(norm_title)
            card_id = self._db.insert_work_card(
                date=target_date,
                start_time=card["start_time"],
                end_time=card["end_time"],
                title=card["title"],
                category=card["category"],
                project=card["project"],
                summary=card["summary"],
                key_outputs=card["key_outputs"],
                source_refs=[],
                generated_by=f"llm_assist:{model}",
                created_at=created_at,
            )
            card["id"] = card_id
            created_cards.append(card)
            editable_by_id[card_id] = {
                **card,
                "id": card_id,
                "date": target_date,
                "generated_by": f"llm_assist:{model}",
            }

        memory_path_str: str | None = None
        if created_cards or updated_cards:
            memory_path_str = str(self._aggregator.write_daily_memory(target_date))
        else:
            existing_mem = getattr(self._aggregator, "memory_dir", None)
            if existing_mem is not None:
                candidate = existing_mem / f"{target_date}.md"
                if candidate.exists():
                    memory_path_str = str(candidate)

        result: dict[str, Any] = {
            "ok": True,
            "mode": "incremental",
            "date": target_date,
            "model": model,
            "used_multimodal": used_multimodal,
            "cards_created": len(created_cards),
            "cards_updated": len(updated_cards),
            "cards": created_cards,
            "updated_cards": updated_cards,
        }
        if memory_path_str is not None:
            result["memory_path"] = memory_path_str
        return result
