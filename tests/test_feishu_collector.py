"""Unit tests for Feishu dual-mode collector, OpenAPI connector, and IMAP mail sync."""

from __future__ import annotations

import email.header
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Optional

import httpx
import pytest

from worktrace.collectors.feishu_collector import (
    IM_CONNECTOR_REGISTRY,
    IM_PLATFORM_METADATA,
    BaseIMConnector,
    DingTalkConnector,
    FeishuLocalCollector,
    FeishuOpenAPICollector,
    FeishuOpenAPIConnector,
    ImapMailCollector,
    ImapMailConnector,
    WeComConnector,
    classify_feishu_context,
    register_im_connector,
)
from worktrace.config import AppConfig, FeishuOpenAPIConfig, ImapConfig
from worktrace.privacy import PrivacyGuard
from worktrace.storage.db import WorkTraceDB


@pytest.fixture()
def env(tmp_path: Path):
    cfg = AppConfig()
    db = WorkTraceDB(tmp_path / "worktrace_test.db")
    privacy = PrivacyGuard(cfg)
    try:
        yield cfg, db, privacy
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 1. Context Classification Tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "uia", "expected_cat", "expected_peer"),
    [
        ("张三 - 飞书", None, "chat", "张三"),
        ("Alice Smith - Feishu", None, "chat", "Alice Smith"),
        ("Bob - Lark", None, "chat", "Bob"),
        ("WorkTrace研发群 (12) - 飞书", None, "group_chat", "WorkTrace研发群 (12)"),
        ("Backend Sync", ["15 members", "Pinned"], "group_chat", "Backend Sync"),
        ("Q4架构设计 - 云文档 - 飞书", None, "doc", "Q4架构设计 - 云文档"),
        ("Roadmap Wiki - Lark", None, "doc", "Roadmap Wiki"),
        ("项目排期 - 多维表格 - 飞书", None, "doc", "项目排期 - 多维表格"),
        ("收件箱 - 飞书邮箱 - 飞书", None, "mail", "收件箱 - 飞书邮箱"),
        ("Compose - Feishu Mail - Feishu", None, "mail", "Compose - Feishu Mail"),
        ("周会 - 视频会议 - 飞书", None, "meeting", "周会 - 视频会议"),
        ("Calendar - Lark", None, "meeting", "Calendar"),
        ("我的任务 - 飞书", None, "task", "我的任务"),
        ("Leave Approval - Feishu", None, "task", "Leave Approval"),
    ],
)
def test_classify_feishu_context(
    title: str,
    uia: Optional[list[str]],
    expected_cat: str,
    expected_peer: str,
) -> None:
    cat, peer = classify_feishu_context(title, uia)
    assert cat == expected_cat
    assert peer == expected_peer


# ---------------------------------------------------------------------------
# 2. FeishuLocalCollector Tests
# ---------------------------------------------------------------------------


def test_feishu_local_session_merging_and_correlation(env) -> None:
    cfg, db, privacy = env

    # Seed input_buffers and screen_ocr_records for Feishu
    from datetime import datetime

    ts_now = datetime.now().astimezone().isoformat()
    db.insert_input_buffer(
        started_at=ts_now,
        ended_at=ts_now,
        process_name="Feishu.exe",
        window_title="WorkTrace研发群 - 飞书",
        text_content="Deploying fix with token sk-secretapikey1234567890abcd",
    )
    db.insert_ocr_record(
        captured_at=ts_now,
        process_name="Feishu.exe",
        window_title="WorkTrace研发群 - 飞书",
        ocr_text="CI pipeline green on main",
    )

    state = {
        "hwnd": 1001,
        "proc": "Feishu.exe",
        "title": "WorkTrace研发群 (8) - 飞书",
        "uia": ["Alice: please check PR #12"],
    }

    collector = FeishuLocalCollector(
        cfg,
        db,
        privacy,
        foreground_provider=lambda: (state["hwnd"], state["proc"], state["title"]),
        uia_provider=lambda _hwnd: list(state["uia"]),
    )

    # Two consecutive polls in the same group chat should merge into 1 session
    res1 = collector.sync_now()
    assert res1["ok"] is True
    assert res1["merged"] is False

    state["uia"] = ["Bob: looks good to me"]
    res2 = collector.sync_now()
    assert res2["ok"] is True
    assert res2["merged"] is True
    assert db.query_im_activities(platform="feishu") == []

    # Switching to a doc flushes the group_chat session
    state["hwnd"] = 1002
    state["title"] = "Release Notes - 云文档 - 飞书"
    state["uia"] = ["v1.0.0 changelog"]
    res3 = collector.sync_now()
    assert res3["ok"] is True
    assert res3["flushed_id"] is not None

    rows = db.query_im_activities(platform="feishu")
    assert len(rows) == 1
    row = rows[0]
    assert row["source_mode"] == "local_uia"
    assert row["category"] == "group_chat"
    assert row["peer_or_channel"] == "WorkTrace研发群 (8)"
    assert row["direction"] == "mixed"
    assert "Alice: please check PR #12" in row["summary_text"]
    assert "Bob: looks good to me" in row["summary_text"]
    assert "CI pipeline green on main" in row["summary_text"]
    assert "[REDACTED_API_KEY]" in row["summary_text"]
    assert "sk-secretapikey1234567890abcd" not in row["summary_text"]

    # Switching away from Feishu flushes the doc session
    state["proc"] = "Code.exe"
    state["title"] = "main.py - Visual Studio Code"
    res4 = collector.sync_now()
    assert res4["ok"] is True
    assert res4["active"] is False

    rows = db.query_im_activities(platform="feishu")
    assert len(rows) == 2
    assert rows[0]["category"] == "doc"
    assert rows[0]["peer_or_channel"] == "Release Notes - 云文档"


def test_feishu_local_privacy_blocking(env) -> None:
    cfg, db, privacy = env

    collector = FeishuLocalCollector(
        cfg,
        db,
        privacy,
        foreground_provider=lambda: (2001, "Lark.exe", "Reset Password - Lark"),
        uia_provider=lambda _hwnd: ["Enter your password"],
    )
    res = collector.sync_now()
    assert res["ok"] is True
    assert res["blocked"] is True
    collector.flush()
    assert db.query_im_activities(platform="feishu") == []


# ---------------------------------------------------------------------------
# 3. FeishuOpenAPIConnector & Collector Tests
# ---------------------------------------------------------------------------


def test_feishu_openapi_sync_dedup_and_redaction(env) -> None:
    cfg, db, privacy = env
    cfg.collectors.feishu_openapi.enabled = True
    cfg.feishu_openapi = FeishuOpenAPIConfig(
        app_id="cli_test_app",
        app_secret="secret_val",
        sync_chats=True,
        sync_mail=True,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/open-apis/auth/v3/tenant_access_token/internal":
            return httpx.Response(
                200, json={"code": 0, "tenant_access_token": "t-mock-token"}
            )
        if path == "/open-apis/im/v1/chats":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "items": [
                            {
                                "chat_id": "oc_123",
                                "name": "Core Eng",
                                "chat_mode": "group",
                            }
                        ]
                    },
                },
            )
        if path == "/open-apis/im/v1/messages":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "items": [
                            {
                                "message_id": "om_001",
                                "create_time": "1734500000000",
                                "msg_type": "text",
                                "sender": {"sender_type": "user"},
                                "body": {
                                    "content": '{"text": "Auth Bearer mysecrettoken123"}'
                                },
                            }
                        ]
                    },
                },
            )
        if path == "/open-apis/mail/v1/user_mailboxes/me/messages":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "items": [
                            {
                                "message_id": "mail_999",
                                "subject": "Weekly Sync",
                                "snippet": "See agenda attached",
                                "head_from": {"name": "PM Lead"},
                                "internal_date": "1734500100000",
                            }
                        ]
                    },
                },
            )
        return httpx.Response(404, json={"code": 404})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    connector = FeishuOpenAPIConnector(
        cfg.feishu_openapi, privacy=privacy, http_client=client
    )
    collector = FeishuOpenAPICollector(cfg, db, privacy, connector=connector)

    res1 = collector.sync_now()
    assert res1["ok"] is True
    assert res1["fetched"] == 2
    assert res1["inserted"] == 2

    # Second run must deduplicate by external_id
    res2 = collector.sync_now()
    assert res2["ok"] is True
    assert res2["fetched"] == 2
    assert res2["inserted"] == 0

    rows = db.query_im_activities(platform="feishu")
    assert len(rows) == 2
    by_ext = {r["external_id"]: r for r in rows}
    assert by_ext["feishu_msg:om_001"]["category"] == "group_chat"
    assert by_ext["feishu_msg:om_001"]["summary_text"] == "Auth Bearer [REDACTED]"
    assert by_ext["feishu_mail:mail_999"]["category"] == "mail"
    assert by_ext["feishu_mail:mail_999"]["peer_or_channel"] == "PM Lead"


def test_feishu_openapi_unconfigured_fails_gracefully(env) -> None:
    cfg, db, privacy = env
    collector = FeishuOpenAPICollector(cfg, db, privacy)
    res = collector.sync_now()
    assert res["ok"] is False
    assert "not configured" in res["error"]
    assert collector.status()["last_error"] is not None


# ---------------------------------------------------------------------------
# 4. ImapMailConnector & Collector Tests
# ---------------------------------------------------------------------------


def _build_raw_email(
    subject: str,
    sender: str,
    to: str,
    body: str,
    msg_id: str,
    charset: str = "utf-8",
) -> bytes:
    msg = EmailMessage()
    msg["Subject"] = str(email.header.Header(subject, charset))
    msg["From"] = sender
    msg["To"] = to
    msg["Date"] = "Wed, 18 Dec 2024 10:00:00 +0800"
    msg["Message-ID"] = msg_id
    msg.set_content(body, charset=charset)
    return msg.as_bytes()


class _FakeIMAP4SSL:
    def __init__(self, mailboxes: dict[str, list[bytes]]) -> None:
        self._mailboxes = mailboxes
        self._selected = "INBOX"

    def login(self, user: str, password: str):
        return ("OK", [b"Logged in"])

    def select(self, mailbox: str = "INBOX", readonly: bool = True):
        if mailbox in self._mailboxes:
            self._selected = mailbox
            return ("OK", [str(len(self._mailboxes[mailbox])).encode()])
        return ("NO", [b"No such mailbox"])

    def search(self, charset: Any, *criteria: str):
        msgs = self._mailboxes.get(self._selected, [])
        if not msgs:
            return ("OK", [b""])
        nums = b" ".join(str(i + 1).encode() for i in range(len(msgs)))
        return ("OK", [nums])

    def fetch(self, num: bytes, parts: str):
        idx = int(num) - 1
        raw = self._mailboxes[self._selected][idx]
        return ("OK", [(b"1 (RFC822)", raw)])

    def logout(self):
        return ("BYE", [b"Logged out"])


def test_imap_mail_chinese_decoding_dedup_and_redaction(env, monkeypatch) -> None:
    cfg, db, privacy = env
    cfg.collectors.imap_mail.enabled = True
    cfg.imap = ImapConfig(
        host="imap.example.com",
        port=993,
        use_ssl=True,
        username="dev@example.com",
        password="app-password",
        mailbox="INBOX",
    )

    inbox_raw = _build_raw_email(
        subject="项目进度周报 - 测试",
        sender="alice@example.com",
        to="dev@example.com",
        body="请查收 token=ghp_1234567890abcdefghij1234",
        msg_id="<msg-101@example.com>",
        charset="gbk",
    )
    sent_raw = _build_raw_email(
        subject="Re: 发布计划",
        sender="dev@example.com",
        to="pm@example.com",
        body="已确认本周五上线。",
        msg_id="<msg-102@example.com>",
        charset="utf-8",
    )

    fake_imap = _FakeIMAP4SSL({"INBOX": [inbox_raw], "Sent": [sent_raw]})
    monkeypatch.setattr(
        "worktrace.collectors.feishu_collector.imaplib.IMAP4_SSL",
        lambda host, port: fake_imap,
    )

    collector = ImapMailCollector(cfg, db, privacy)
    res1 = collector.sync_now()
    assert res1["ok"] is True
    assert res1["fetched"] == 2
    assert res1["inserted"] == 2

    # Second run deduplicates by Message-ID
    res2 = collector.sync_now()
    assert res2["ok"] is True
    assert res2["fetched"] == 2
    assert res2["inserted"] == 0

    rows = db.query_im_activities(platform="imap")
    assert len(rows) == 2
    by_ext = {r["external_id"]: r for r in rows}

    inbox_row = by_ext["<msg-101@example.com>"]
    assert inbox_row["category"] == "mail"
    assert inbox_row["direction"] == "received"
    assert "项目进度周报 - 测试" in inbox_row["summary_text"]
    assert "[REDACTED_TOKEN]" in inbox_row["summary_text"]
    assert "ghp_1234567890abcdefghij1234" not in inbox_row["summary_text"]

    sent_row = by_ext["<msg-102@example.com>"]
    assert sent_row["direction"] == "sent"
    assert sent_row["peer_or_channel"] == "pm@example.com"


def test_imap_unconfigured_fails_gracefully(env) -> None:
    cfg, db, privacy = env
    collector = ImapMailCollector(cfg, db, privacy)
    res = collector.sync_now()
    assert res["ok"] is False
    assert "not configured" in res["error"]


# ---------------------------------------------------------------------------
# 5. BaseIMConnector Extensibility Tests
# ---------------------------------------------------------------------------


def test_base_im_connector_extensibility() -> None:
    assert issubclass(FeishuOpenAPIConnector, BaseIMConnector)
    assert issubclass(ImapMailConnector, BaseIMConnector)
    assert issubclass(DingTalkConnector, BaseIMConnector)
    assert issubclass(WeComConnector, BaseIMConnector)

    assert "feishu" in IM_CONNECTOR_REGISTRY
    assert "imap" in IM_CONNECTOR_REGISTRY
    assert "dingtalk" in IM_CONNECTOR_REGISTRY
    assert "wecom" in IM_CONNECTOR_REGISTRY
    assert IM_PLATFORM_METADATA["dingtalk"]["status"] == "planned"
    assert IM_PLATFORM_METADATA["wecom"]["status"] == "planned"

    with pytest.raises(NotImplementedError):
        DingTalkConnector().fetch_activities()

    with pytest.raises(NotImplementedError):
        WeComConnector().fetch_activities()

    class CustomSlackConnector(BaseIMConnector):
        platform = "slack"

        def fetch_activities(self, since_iso: Optional[str] = None) -> list[dict[str, Any]]:
            return [{"platform": self.platform, "category": "chat"}]

    register_im_connector("slack", CustomSlackConnector)
    try:
        assert IM_CONNECTOR_REGISTRY["slack"] is CustomSlackConnector
        assert CustomSlackConnector().fetch_activities() == [
            {"platform": "slack", "category": "chat"}
        ]
    finally:
        IM_CONNECTOR_REGISTRY.pop("slack", None)
