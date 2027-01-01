from __future__ import annotations

import asyncio
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.bump_version import check_versions
from scripts.secret_guard import scan_repo
from worktrace import __version__
from worktrace.config import AppConfig
from worktrace.mcp_server import create_mcp_server
from worktrace.storage.db import WorkTraceDB

REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.contract
def test_version_single_source_consistency() -> None:
    ok, errors = check_versions(REPO_ROOT)
    assert ok, f"Version mismatch: {errors}"
    assert __version__


@pytest.mark.contract
def test_mcp_tools_documented_in_llms_and_readme(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WORKTRACE_DATA_DIR", str(tmp_path))
    db = WorkTraceDB(tmp_path / "wt.db")
    server = create_mcp_server(db=db, config=AppConfig())

    async def _list() -> set[str]:
        tools = await server.list_tools()
        return {t.name for t in tools}

    tool_names = asyncio.run(_list())
    assert len(tool_names) >= 1

    llms_text = (REPO_ROOT / "llms.txt").read_text(encoding="utf-8")
    readme_text = (REPO_ROOT / "README.md").read_text(encoding="utf-8")

    missing_in_llms = sorted(name for name in tool_names if name not in llms_text)
    missing_in_readme = sorted(name for name in tool_names if name not in readme_text)
    assert not missing_in_llms, f"llms.txt missing MCP tools: {missing_in_llms}"
    assert not missing_in_readme, f"README.md missing MCP tools: {missing_in_readme}"
    assert f"Available MCP Tools ({len(tool_names)})" in llms_text
    assert f"共 {len(tool_names)} 个工具" in readme_text


@pytest.mark.contract
def test_index_html_local_static_assets_exist() -> None:
    static_dir = REPO_ROOT / "worktrace" / "web" / "static"
    html = (static_dir / "ui" / "index.html").read_text(encoding="utf-8")
    refs = re.findall(r'(?:href|src)="(/static/[^"?#]+)', html)
    assert refs, "Expected at least one /static/ asset reference in index.html"
    missing = [ref for ref in refs if not (static_dir / ref.removeprefix("/static/")).is_file()]
    assert not missing, f"Missing static assets referenced by index.html: {missing}"


@pytest.mark.contract
def test_frontend_js_syntax_valid() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not installed")
    assets = REPO_ROOT / "worktrace" / "web" / "static" / "ui" / "assets"
    scripts = list(assets.glob("*.js"))
    assert scripts
    for script in scripts:
        proc = subprocess.run(
            [node, "--input-type=module", "--check"], input=script.read_bytes(), capture_output=True
        )
        assert proc.returncode == 0, f"{script.name}: {proc.stderr.decode()}"


@pytest.mark.contract
def test_repo_secret_guard_clean() -> None:
    # Disable dynamic local_username check here only if CI runner username collides with generic strings;
    # the secret_guard CLI runs full local checks in scripts/check.ps1.
    findings = scan_repo(REPO_ROOT, local_username=None)
    assert not findings, f"secret_guard found issues: {findings}"


@pytest.mark.contract
def test_scripts_package_importable() -> None:
    assert sys.version_info >= (3, 12)
