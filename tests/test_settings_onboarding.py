"""Onboarding persistence. The wizard and settings controls run in frontend/src/settings."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from worktrace.web.app import create_app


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
