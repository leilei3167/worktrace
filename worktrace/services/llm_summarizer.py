"""Optional OpenAI-compatible LLM work-card summarizer for WorkTrace."""

from __future__ import annotations

import json
import re
import threading
from datetime import datetime
from typing import Any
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
