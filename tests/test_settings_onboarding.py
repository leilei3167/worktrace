"""Domain, API, and UI-contract tests for Config Center sub-tabs and Onboarding Wizard."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from worktrace.web.app import create_app

REPO_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = REPO_ROOT / "worktrace" / "web" / "static"


@pytest.mark.integration
def test_onboarding_state_matrix_and_status_summary(tmp_path: Path) -> None:
    """Verify fresh, already_has_llm, skipped, completed, banner_dismissed states."""
    # 1. Fresh install (no LLM, no flags) -> wizard pops, banner hidden
    app = create_app(data_dir=tmp_path / "fresh", start_collectors=False)
    with TestClient(app) as client:
        res = client.get("/api/onboarding")
        assert res.status_code == 200
        data = res.json()
        assert data == {
            "completed": False,
            "skipped": False,
            "banner_dismissed": False,
            "llm_configured": False,
            "should_show_wizard": True,
            "show_llm_banner": False,
        }

        status_res = client.get("/api/status")
        assert status_res.status_code == 200
        status_data = status_res.json()
        assert "onboarding" in status_data
        assert status_data["onboarding"]["should_show_wizard"] is True
        assert status_data["onboarding"]["show_llm_banner"] is False

        # 2. Skip onboarding -> wizard stops, light LLM banner appears
        res_skip = client.post("/api/onboarding", json={"skipped": True})
        assert res_skip.status_code == 200
        skipped_data = res_skip.json()
        assert skipped_data["skipped"] is True
        assert skipped_data["completed"] is False
        assert skipped_data["should_show_wizard"] is False
        assert skipped_data["show_llm_banner"] is True

        # 3. Dismiss banner -> banner hidden too
        res_dismiss = client.post("/api/onboarding", json={"banner_dismissed": True})
        assert res_dismiss.status_code == 200
        dismissed_data = res_dismiss.json()
        assert dismissed_data["banner_dismissed"] is True
        assert dismissed_data["skipped"] is True
        assert dismissed_data["should_show_wizard"] is False
        assert dismissed_data["show_llm_banner"] is False

        # 4. Complete onboarding -> persists completed=True
        res_done = client.post(
            "/api/onboarding", json={"completed": True, "banner_dismissed": False}
        )
        assert res_done.status_code == 200
        done_data = res_done.json()
        assert done_data["completed"] is True
        assert done_data["banner_dismissed"] is False
        assert done_data["should_show_wizard"] is False
        assert done_data["show_llm_banner"] is True

        # Verify persistence across fresh GET
        res_after = client.get("/api/onboarding")
        assert res_after.status_code == 200
        assert res_after.json() == done_data

    # 5. Existing user with LLM already configured -> never auto-popped, no banner
    app_llm = create_app(data_dir=tmp_path / "has_llm", start_collectors=False)
    with TestClient(app_llm) as client:
        cfg = client.get("/api/config").json()
        cfg["llm"]["enabled"] = True
        cfg["llm"]["base_url"] = "https://api.example.com/v1"
        cfg["llm"]["api_key"] = "dummy-key-for-test"
        cfg["llm"]["model"] = "test-model"
        put_res = client.put("/api/config", json=cfg)
        assert put_res.status_code == 200

        res_llm = client.get("/api/onboarding")
        assert res_llm.status_code == 200
        llm_data = res_llm.json()
        assert llm_data["llm_configured"] is True
        assert llm_data["should_show_wizard"] is False
        assert llm_data["show_llm_banner"] is False


PRESERVED_CONFIG_IDS = [
    "tab-config",
    "btn-save-config",
    "cfg-collectors-panel",
    "cfg-col-window",
    "cfg-col-uia",
    "cfg-col-ocr",
    "cfg-col-kbd",
    "cfg-col-clip",
    "cfg-col-feishu-local",
    "cfg-col-feishu-api",
    "cfg-col-imap",
    "cfg-col-git",
    "cfg-col-files",
    "cfg-col-ai",
    "cfg-kbd-raw",
    "cfg-ai-agy",
    "cfg-ai-dsh",
    "cfg-ai-codex",
    "cfg-ai-claude",
    "cfg-ai-pi",
    "cfg-win-poll",
    "cfg-win-afk",
    "cfg-ocr-poll",
    "cfg-kbd-idle",
    "cfg-ai-poll",
    "cfg-git-poll",
    "cfg-auto-start",
    "autostart-status-badge",
    "btn-autostart-repair",
    "btn-autostart-refresh",
    "autostart-status-msg",
    "cfg-priv-pwd-guard",
    "cfg-priv-retention",
    "cfg-priv-procs",
    "cfg-priv-titles",
    "cfg-priv-domains",
    "cfg-priv-redaction",
    "del-start",
    "del-end",
    "btn-delete-range",
    "btn-cleanup-old",
    "cfg-watched-dirs",
    "cfg-git-author",
    "cfg-git-autodiscover",
    "btn-git-scan-defaults",
    "git-defaults-panel",
    "cfg-ai-custom-paths",
    "cfg-fs-appid",
    "cfg-fs-secret",
    "cfg-fs-token",
    "cfg-fs-chats",
    "cfg-fs-mail",
    "cfg-imap-host",
    "cfg-imap-port",
    "cfg-imap-box",
    "cfg-imap-user",
    "cfg-imap-pass",
    "cfg-imap-ssl",
    "cfg-llm-card",
    "cfg-llm-enabled",
    "cfg-llm-url",
    "cfg-llm-model",
    "cfg-llm-key",
    "cfg-llm-interval",
    "cfg-llm-assist",
    "cfg-llm-multimodal",
    "cfg-llm-min-events",
    "cfg-llm-min-interval",
    "llm-trigger-status",
    "cfg-llm-extract-interval",
    "cfg-llm-im-policy",
    "cfg-user-display-name",
    "cfg-user-aliases",
    "cfg-llm-prompt",
    "cfg-llm-report-prompt",
    "cfg-llm-auto-daily",
    "cfg-llm-auto-daily-time",
    "btn-llm-test",
    "btn-llm-gen",
    "btn-llm-extract-now",
    "cfg-update-card",
    "cfg-update-status",
    "btn-cfg-check-update",
    "btn-cfg-apply-update",
    "cfg-update-enabled",
    "cfg-update-interval",
    "cfg-update-proxy",
    "btn-auto-setup-mcp",
    "mcp-auto-setup-result",
    "mcp-mode-seg",
    "mcp-client-select",
    "btn-copy-mcp",
    "mcp-snippet-pre",
    "lark-mcp-desc",
    "lark-mcp-pre",
    "btn-copy-lark-mcp",
]


@pytest.mark.contract
def test_config_center_subtabs_collapse_and_preserved_ids() -> None:
    """Config Center uses 5 sub-tabs, collapsible advanced sections, and keeps all legacy IDs."""
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")

    for subtab in ("ai", "mcp", "collectors", "privacy", "general"):
        assert f'data-cfg-tab="{subtab}"' in html, f"Missing config sub-tab button: {subtab}"
        assert f'id="cfg-pane-{subtab}"' in html, f"Missing config sub-tab pane: {subtab}"

    assert html.count('<details class="adv-collapse">') >= 3
    assert "重新打开新手引导" in html
    assert 'id="btn-reopen-onboarding"' in html

    for elem_id in PRESERVED_CONFIG_IDS:
        assert f'id="{elem_id}"' in html, f"Legacy ID removed from index.html: {elem_id}"


@pytest.mark.contract
def test_onboarding_wizard_modal_banner_and_js_markers() -> None:
    """3-step Onboarding Wizard, LLM warning callout, banner, and JS wiring exist."""
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    css = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")

    # Dashboard light banner
    for marker in (
        'id="onboarding-llm-banner"',
        'id="btn-ob-banner-config"',
        'id="btn-ob-banner-dismiss"',
    ):
        assert marker in html, f"Missing banner element: {marker}"

    # 3-step wizard modal
    for marker in (
        'id="onboarding-modal"',
        'data-ob-step="1"',
        'data-ob-step="2"',
        'data-ob-step="3"',
        'id="ob-llm-url"',
        'id="ob-llm-model"',
        'id="ob-llm-key"',
        'id="btn-ob-llm-test"',
        'id="btn-ob-mcp-setup"',
        'id="ob-mcp-result"',
        'id="ob-watched-dirs"',
        'id="ob-auto-start"',
        'id="btn-ob-autostart-repair"',
        'id="btn-ob-prev"',
        'id="btn-ob-next"',
        'id="btn-ob-skip"',
        'id="btn-ob-finish"',
    ):
        assert marker in html, f"Missing wizard element: {marker}"

    assert "不配置 LLM 生成 AI 工作卡片，日报/周报总结效果会明显下降" in html

    # JS handlers and API integration
    for js_marker in (
        "switchConfigSubTab",
        "/api/onboarding",
        "/api/mcp/auto-setup",
        "/api/autostart/status",
        "/api/autostart/repair",
        "btn-reopen-onboarding",
        "onboarding-llm-banner",
    ):
        assert js_marker in js, f"Missing JS marker: {js_marker}"

    # CSS classes for sub-tabs, collapse, banner, and wizard
    for css_marker in (
        ".cfg-subtabs",
        ".cfg-pane",
        ".adv-collapse",
        ".onboarding-banner",
        ".ob-stepper",
        ".ob-callout",
    ):
        assert css_marker in css, f"Missing CSS rule: {css_marker}"
