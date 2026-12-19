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

_DEFAULT_SYSTEM_PROMPT = """你是一个工作活动整理助手。请根据提供的本地工作记录，归纳出 2~6 张高信噪比的工作事件卡片（Work Cards）。
严格输出 JSON 数组，不要输出多余解释。每张卡片包含以下字段：
- title: 简短工作标题（中文或中英混合）
- start_time: 开始时间（HH:MM，如 "09:30"，未知可留空 ""）
- end_time: 结束时间（HH:MM，如 "11:45"，未知可留空 ""）
- category: 分类（coding / ai_collab / communication / meeting / research / ops / other）
- project: 所属项目名（未知可留空 ""）
- summary: 1~2 句客观总结，严禁编造未记录的事实
- key_outputs: 字符串数组，列出关键产出或进展"""

_DEFAULT_REPORT_PROMPT = """你是一个专业的研发与办公工作总结助手。请根据提供的结构化工作数据，生成一份清晰、客观、可直接用于团队同步的 Markdown {report_label}。
要求：
1. 严禁编造数据中不存在的项目、任务或数字。
2. 包含「核心产出与进展」、「AI 协作与开发记录」、「沟通与会议」、「时间分布概览」等小节（无数据的部分可简略或跳过）。
3. 语言精炼专业，突出实际产出与关键结论。"""

_DEFAULT_ASSIST_PROMPT = """你是一个实时工作记录提取助手。请根据最近一段时间内的窗口切换、屏幕文本/OCR、键盘输入、飞书沟通、AI 对话、Git 提交及可选屏幕截图，提取 1~3 张高信噪比的工作事件卡片。
严格输出 JSON 数组，不要输出多余解释。每张卡片包含：
- title: 简短工作标题
- start_time: 开始时间（HH:MM，未知可留空 ""）
- end_time: 结束时间（HH:MM，未知可留空 ""）
- category: coding / ai_collab / communication / meeting / research / ops / other
- project: 所属项目名（未知可留空 ""）
- summary: 1~2 句客观总结，严禁编造
- key_outputs: 关键产出字符串数组"""

_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)


def _local_now_iso() -> str:
    return datetime.now().astimezone().isoformat()


def _local_today() -> str:
    return datetime.now().astimezone().date().isoformat()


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
        cards.append(
            {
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

    def generate_work_cards(self, date: str | None = None) -> dict[str, Any]:
        """Generate and persist structured work cards for ``date`` (defaults to local today)."""
        target_date = (date or "").strip()[:10] or _local_today()
        ready, status, msg = self._check_ready()
        if not ready:
            return {
                "ok": False,
                "skipped": True,
                "status": status,
                "message": msg,
                "date": target_date,
                "cards_created": 0,
                "cards": [],
            }

        _, base_url, api_key, model, custom_prompt = self._get_llm_settings()

        summary = self._aggregator.get_work_summary(
            target_date, target_date, include_raw_details=True
        )
        timeline = self._aggregator.get_timeline(target_date, granularity="session", limit=80)

        compact_context = {
            "date": target_date,
            "total_active": summary["total_active_formatted"],
            "top_apps": summary["top_apps"][:8],
            "top_projects": summary["top_projects"][:8],
            "git_commits": summary["git_commits"][:20],
            "top_modified_files": summary["top_modified_files"][:12],
            "ai_sessions": summary["ai_sessions"][:10],
            "im_activities": summary["im_activities"],
            "timeline": timeline[:60],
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

        cards = _parse_cards_json(raw_content)
        self._db.delete_work_cards_for_date(target_date, generated_by_prefix="llm:")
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
        _, base_url, api_key, model, _ = self._get_llm_settings()
        with self._lock:
            saved_report_prompt = (self._config.llm.report_prompt or "").strip()

        rtype = (
            "weekly"
            if report_type == "weekly"
            else ("custom" if (start_date and end_date) else "daily")
        )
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
        effective_prompt = (custom_prompt or "").strip() or saved_report_prompt
        system_prompt = _DEFAULT_REPORT_PROMPT.format(report_label=report_label)
        if effective_prompt:
            system_prompt = f"{system_prompt}\n\n用户自定义要求：\n{effective_prompt}"

        compact_summary = {
            "report_type": rtype,
            "start_date": start,
            "end_date": end,
            "style": style,
            "total_active_formatted": summary["total_active_formatted"],
            "total_afk_formatted": summary["total_afk_formatted"],
            "top_apps": summary["top_apps"][:10],
            "top_projects": summary["top_projects"][:10],
            "work_cards": summary["work_cards"][:20],
            "ai_sessions": summary["ai_sessions"][:15],
            "im_activities": summary["im_activities"],
            "git_commits": summary["git_commits"][:30],
            "top_modified_files": summary["top_modified_files"][:15],
        }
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

        return {
            "ok": True,
            "llm_configured": True,
            "report_type": rtype,
            "start_date": start,
            "end_date": end,
            "model": model,
            "markdown": markdown,
            "summary": summary,
        }

    def stream_report(
        self,
        report_type: str = "daily",
        date: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        style: str = "concise",
        custom_prompt: str | None = None,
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

        yield {
            "type": "stage",
            "stage": "generating",
            "message": f"正在调用 {model} 流式生成...",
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
        yield {
            "type": "done",
            "markdown": full_md,
            "model": model,
            "start_date": start,
            "end_date": end,
            "char_count": len(full_md),
        }

    def extract_activity_summary(
        self,
        date: str | None = None,
        window_minutes: int | None = None,
        screenshot_b64: str | None = None,
    ) -> dict[str, Any]:
        """Extract high-signal work cards from recent activity (with optional multimodal screenshot)."""
        ready, status, msg = self._check_ready()
        target_date = (date or "").strip()[:10] or _local_today()
        if not ready:
            return {
                "ok": False,
                "skipped": status,
                "message": msg,
                "date": target_date,
                "cards_created": 0,
                "cards": [],
            }

        _, base_url, api_key, model, custom_prompt = self._get_llm_settings()
        with self._lock:
            default_win = int(self._config.llm.extraction_interval_min or 15)
            use_multimodal_cfg = bool(self._config.llm.use_multimodal)

        win_min = max(1, int(window_minutes or default_win))
        if target_date == _local_today():
            since_iso = (
                datetime.now().astimezone() - timedelta(minutes=win_min)
            ).isoformat()
        else:
            since_iso = f"{target_date}T00:00:00"

        window_events = self._db.query_window_events(
            start_date=since_iso, end_date=target_date, include_afk=False, limit=100
        )
        ocr_records = self._db.query_ocr_records(
            start_date=since_iso, end_date=target_date, limit=50
        )
        input_buffers = self._db.query_input_buffers(
            start_date=since_iso, end_date=target_date, limit=50
        )
        im_activities = self._db.query_im_activities(
            start_date=since_iso, end_date=target_date, limit=50
        )
        ai_sessions = self._db.query_ai_sessions(
            start_date=since_iso, end_date=target_date, limit=20, include_turns=False
        )
        git_files = self._db.query_git_and_file_events(
            start_date=since_iso, end_date=target_date, limit=100
        )

        if (
            not window_events
            and not ocr_records
            and not input_buffers
            and not im_activities
            and not ai_sessions
            and not git_files
            and not screenshot_b64
        ):
            return {
                "ok": True,
                "skipped": "no_recent_activity",
                "date": target_date,
                "cards_created": 0,
                "cards": [],
            }

        recent_context = {
            "date": target_date,
            "window_minutes": win_min,
            "window_events": [
                {
                    "app": ev.get("app_name") or ev.get("process_name"),
                    "title": ev.get("window_title", ""),
                    "url": ev.get("url", ""),
                    "duration_sec": ev.get("duration_sec", 0),
                }
                for ev in window_events[:25]
            ],
            "screen_ocr": [
                {
                    "process": r.get("process_name", ""),
                    "title": r.get("window_title", ""),
                    "text": str(r.get("ocr_text") or "")[:400],
                }
                for r in ocr_records[:15]
            ],
            "input_buffers": [
                {
                    "process": b.get("process_name", ""),
                    "text": str(b.get("text_content") or "")[:300],
                }
                for b in input_buffers[:15]
            ],
            "im_activities": [
                {
                    "platform": im.get("platform", ""),
                    "category": im.get("category", ""),
                    "peer": im.get("peer_or_channel", ""),
                    "summary": str(im.get("summary_text") or "")[:300],
                }
                for im in im_activities[:15]
            ],
            "ai_sessions": [
                {
                    "tool": s.get("tool", ""),
                    "title": s.get("title", ""),
                    "workspace": s.get("workspace_path", ""),
                }
                for s in ai_sessions[:10]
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

        system_prompt = _DEFAULT_ASSIST_PROMPT
        if custom_prompt:
            system_prompt = f"{system_prompt}\n\n补充要求：{custom_prompt}"

        text_prompt = (
            f"以下是最近 {win_min} 分钟（{target_date}）的工作活动数据，请提取高信噪比的工作记录卡片：\n"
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

        cards = _parse_cards_json(raw_content)
        existing_cards = self._db.query_work_cards(
            start_date=target_date, end_date=target_date, limit=200
        )
        existing_keys = {
            (
                str(c.get("date") or ""),
                str(c.get("start_time") or ""),
                str(c.get("title") or ""),
            )
            for c in existing_cards
        }

        created_cards: list[dict[str, Any]] = []
        created_at = _local_now_iso()
        for card in cards:
            dedup_key = (target_date, card["start_time"], card["title"])
            if dedup_key in existing_keys:
                continue
            existing_keys.add(dedup_key)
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

        memory_path = self._aggregator.write_daily_memory(target_date)
        return {
            "ok": True,
            "date": target_date,
            "model": model,
            "used_multimodal": used_multimodal,
            "cards_created": len(created_cards),
            "cards": created_cards,
            "memory_path": str(memory_path),
        }
