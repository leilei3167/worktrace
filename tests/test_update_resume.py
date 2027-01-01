"""Behavioral tests for resumable WorkTrace update downloads."""

from __future__ import annotations

import hashlib
import io
import json
import time
import zipfile
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

from worktrace.config import AppConfig
from worktrace.services.updater import ActiveWorkTracker, UpdateService

_REPO = "leilei3167/worktrace"
_TAG = "v0.3.1"
_ASSET_NAME = f"WorkTrace-{_TAG}-windows-x64.zip"
_ASSET_URL = f"https://github.com/{_REPO}/releases/download/{_TAG}/{_ASSET_NAME}"
_CHECKSUM_URL = f"https://github.com/{_REPO}/releases/download/{_TAG}/SHA256SUMS.txt"


def _make_update_zip(
    payload_size: int = 196_608,
    *,
    exe_bytes: bytes = b"MZ-worktrace-resumed",
    seed: int = 7,
) -> bytes:
    """Build a valid WorkTrace zip archive containing WorkTrace.exe and deterministic payload."""
    buf = io.BytesIO()
    payload = bytes((i * 31 + seed) % 251 for i in range(payload_size))
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("WorkTrace/WorkTrace.exe", exe_bytes)
        zf.writestr("WorkTrace/payload.bin", payload)
    return buf.getvalue()


class _ScriptedByteStream(httpx.SyncByteStream):
    """Stream that emits chunks up to fail_after bytes and optionally raises or truncates."""

    def __init__(
        self,
        data: bytes,
        *,
        chunk_size: int = 16_384,
        fail_after: int | None = None,
        error: Exception | None = None,
        silent_truncate: bool = False,
        on_chunk: list[int] | None = None,
    ) -> None:
        self._data = data
        self._chunk_size = chunk_size
        self._fail_after = fail_after
        self._error = error or httpx.ReadError("simulated connection drop")
        self._silent_truncate = silent_truncate
        self._on_chunk = on_chunk

    def __iter__(self):
        sent = 0
        limit = (
            len(self._data)
            if self._fail_after is None
            else min(len(self._data), self._fail_after)
        )
        while sent < limit:
            end = min(limit, sent + self._chunk_size)
            chunk = self._data[sent:end]
            sent = end
            if self._on_chunk is not None:
                self._on_chunk.append(len(chunk))
            yield chunk
        if (
            not self._silent_truncate
            and self._fail_after is not None
            and self._fail_after < len(self._data)
        ):
            raise self._error


def _wait_download_settled(svc: UpdateService, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        st = svc.status()
        if st["state"] not in ("downloading", "verifying"):
            return st
        time.sleep(0.01)
    raise AssertionError(f"Download did not settle within {timeout}s: {svc.status()}")


def _prepare_update_service(
    data_dir: Path,
    *,
    tag: str = _TAG,
    asset_name: str = _ASSET_NAME,
    asset_url: str = _ASSET_URL,
    checksum_url: str = _CHECKSUM_URL,
    cfg: AppConfig | None = None,
) -> UpdateService:
    """Create an UpdateService populated via the public check_for_updates() interface."""
    svc = UpdateService(cfg or AppConfig(), "0.3.0", data_dir, ActiveWorkTracker())
    real_client = httpx.Client

    assets = [{"name": asset_name, "browser_download_url": asset_url}]
    if checksum_url:
        assets.append({"name": "SHA256SUMS.txt", "browser_download_url": checksum_url})

    def _check_handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "github.com":
            return httpx.Response(
                302,
                headers={"Location": f"https://github.com/{_REPO}/releases/tag/{tag}"},
            )
        return httpx.Response(
            200,
            json={
                "tag_name": tag,
                "body": "Release notes",
                "published_at": "2027-01-01T00:00:00Z",
                "html_url": f"https://github.com/{_REPO}/releases/tag/{tag}",
                "assets": assets,
            },
        )

    with patch(
        "worktrace.services.updater.httpx.Client",
        side_effect=lambda **kw: real_client(transport=httpx.MockTransport(_check_handler), **kw),
    ):
        st = svc.check_for_updates(force=True)
    assert st["state"] == "update_available"
    return svc


def _run_download(svc: UpdateService, handler) -> dict:
    real_client = httpx.Client
    with patch(
        "worktrace.services.updater.httpx.Client",
        side_effect=lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw),
    ):
        res = svc.start_download()
        assert res["ok"] is True
        return _wait_download_settled(svc)


def test_resumes_download_after_network_interruption_and_fetches_only_remaining_bytes(
    tmp_path: Path,
) -> None:
    zip_bytes = _make_update_zip(196_608)
    total_size = len(zip_bytes)
    cut_at = 98_304
    sha256_hex = hashlib.sha256(zip_bytes).hexdigest()
    etag = '"worktrace-v031-etag"'

    asset_requests: list[dict[str, str | None]] = []
    transferred_chunks: list[int] = []
    attempt = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempt
        url = str(request.url)
        if url.endswith("SHA256SUMS.txt"):
            return httpx.Response(200, text=f"{sha256_hex}  {_ASSET_NAME}\n")
        if url.endswith(".zip"):
            attempt += 1
            range_hdr = request.headers.get("range")
            if_range_hdr = request.headers.get("if-range")
            asset_requests.append({"range": range_hdr, "if_range": if_range_hdr})

            if attempt == 1:
                assert range_hdr is None
                return httpx.Response(
                    200,
                    headers={
                        "content-length": str(total_size),
                        "accept-ranges": "bytes",
                        "etag": etag,
                    },
                    stream=_ScriptedByteStream(
                        zip_bytes,
                        fail_after=cut_at,
                        on_chunk=transferred_chunks,
                    ),
                )

            assert range_hdr == f"bytes={cut_at}-"
            assert if_range_hdr == etag
            remaining = zip_bytes[cut_at:]
            return httpx.Response(
                206,
                headers={
                    "content-range": f"bytes {cut_at}-{total_size - 1}/{total_size}",
                    "content-length": str(len(remaining)),
                    "etag": etag,
                },
                stream=_ScriptedByteStream(remaining, on_chunk=transferred_chunks),
            )
        return httpx.Response(404)

    svc = _prepare_update_service(tmp_path)
    st1 = _run_download(svc, _handler)
    assert st1["state"] == "error"

    part_file = tmp_path / "updates" / _TAG / f"{_ASSET_NAME}.part"
    meta_file = tmp_path / "updates" / _TAG / f"{_ASSET_NAME}.part.meta.json"
    assert part_file.is_file()
    assert part_file.stat().st_size == cut_at
    assert meta_file.is_file()

    st2 = _run_download(svc, _handler)
    assert st2["state"] == "ready_to_install"
    assert st2["downloaded_bytes"] == total_size
    assert st2["total_bytes"] == total_size
    assert st2["progress_pct"] == 100.0
    assert Path(st2["staged_app_dir"], "WorkTrace.exe").read_bytes() == b"MZ-worktrace-resumed"
    assert not part_file.exists()
    assert not meta_file.exists()

    assert len(asset_requests) == 2
    assert asset_requests[0]["range"] is None
    assert asset_requests[1]["range"] == f"bytes={cut_at}-"
    assert sum(transferred_chunks) == total_size


def test_resumes_across_multiple_interruptions_and_redirects_without_retransfer(
    tmp_path: Path,
) -> None:
    zip_bytes = _make_update_zip(262_144)
    total_size = len(zip_bytes)
    sha256_hex = hashlib.sha256(zip_bytes).hexdigest()
    cut1 = 81_920
    cut2 = 180_224
    last_modified = "Wed, 01 Jan 2027 00:00:00 GMT"

    range_headers: list[str | None] = []
    if_range_headers: list[str | None] = []
    transferred_chunks: list[int] = []
    attempt = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempt
        url = str(request.url)
        if url.endswith("SHA256SUMS.txt"):
            return httpx.Response(200, text=f"{sha256_hex}  {_ASSET_NAME}\n")
        if url == _ASSET_URL:
            # Simulate GitHub Releases 302 redirect to an ephemeral CDN URL.
            return httpx.Response(
                302,
                headers={"Location": f"https://cdn.example.invalid/token-{attempt + 1}/{_ASSET_NAME}"},
            )
        if request.url.host == "cdn.example.invalid":
            attempt += 1
            range_hdr = request.headers.get("range")
            range_headers.append(range_hdr)
            if_range_headers.append(request.headers.get("if-range"))

            if attempt == 1:
                return httpx.Response(
                    200,
                    headers={
                        "content-length": str(total_size),
                        # Weak ETag must not be sent in If-Range; Last-Modified should be used.
                        "etag": 'W/"weak-tag"',
                        "last-modified": last_modified,
                    },
                    stream=_ScriptedByteStream(
                        zip_bytes,
                        fail_after=cut1,
                        on_chunk=transferred_chunks,
                    ),
                )
            if attempt == 2:
                assert range_hdr == f"bytes={cut1}-"
                rem = zip_bytes[cut1:]
                return httpx.Response(
                    206,
                    headers={
                        "content-range": f"bytes {cut1}-{total_size - 1}/{total_size}",
                        "content-length": str(len(rem)),
                        "last-modified": last_modified,
                    },
                    stream=_ScriptedByteStream(
                        rem,
                        fail_after=cut2 - cut1,
                        on_chunk=transferred_chunks,
                    ),
                )
            assert range_hdr == f"bytes={cut2}-"
            rem = zip_bytes[cut2:]
            return httpx.Response(
                206,
                headers={
                    "content-range": f"bytes {cut2}-{total_size - 1}/{total_size}",
                    "content-length": str(len(rem)),
                    "last-modified": last_modified,
                },
                stream=_ScriptedByteStream(rem, on_chunk=transferred_chunks),
            )
        return httpx.Response(404)

    svc = _prepare_update_service(tmp_path)
    assert _run_download(svc, _handler)["state"] == "error"
    assert _run_download(svc, _handler)["state"] == "error"
    st3 = _run_download(svc, _handler)

    assert st3["state"] == "ready_to_install"
    assert range_headers == [None, f"bytes={cut1}-", f"bytes={cut2}-"]
    assert if_range_headers == [None, last_modified, last_modified]
    assert sum(transferred_chunks) == total_size


def test_restarts_from_scratch_when_server_ignores_range_and_returns_200(
    tmp_path: Path,
) -> None:
    zip_bytes = _make_update_zip(131_072)
    total_size = len(zip_bytes)
    cut_at = 65_536
    sha256_hex = hashlib.sha256(zip_bytes).hexdigest()

    seen_ranges: list[str | None] = []
    attempt = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempt
        url = str(request.url)
        if url.endswith("SHA256SUMS.txt"):
            return httpx.Response(200, text=f"{sha256_hex}  {_ASSET_NAME}\n")
        if url.endswith(".zip"):
            attempt += 1
            seen_ranges.append(request.headers.get("range"))
            if attempt == 1:
                return httpx.Response(
                    200,
                    headers={"content-length": str(total_size)},
                    stream=_ScriptedByteStream(zip_bytes, fail_after=cut_at),
                )
            # Server does not support Range and sends full 200 OK instead of 206.
            return httpx.Response(
                200,
                headers={"content-length": str(total_size)},
                stream=_ScriptedByteStream(zip_bytes),
            )
        return httpx.Response(404)

    svc = _prepare_update_service(tmp_path)
    assert _run_download(svc, _handler)["state"] == "error"
    st2 = _run_download(svc, _handler)

    assert st2["state"] == "ready_to_install"
    assert st2["downloaded_bytes"] == total_size
    assert seen_ranges == [None, f"bytes={cut_at}-"]
    assert Path(st2["staged_app_dir"], "WorkTrace.exe").read_bytes() == b"MZ-worktrace-resumed"


@pytest.mark.parametrize(
    "case_name,bad_headers",
    [
        ("missing_content_range", {}),
        ("wildcard_total", {"content-range": "bytes 65536-131279/*"}),
        ("unsatisfiable_star", {"content-range": "bytes */131280"}),
        ("wrong_unit", {"content-range": "items 65536-131279/131280"}),
        ("wrong_start_offset", {"content-range": "bytes 0-131279/131280"}),
        ("wrong_end_offset", {"content-range": "bytes 65536-100000/131280"}),
        ("total_length_mismatch", {"content-range": "bytes 65536-200000/200001"}),
        (
            "content_length_mismatch",
            {"content-range": "bytes 65536-131279/131280", "content-length": "123"},
        ),
        (
            "etag_mismatch",
            {"content-range": "bytes 65536-131279/131280", "etag": '"other-etag"'},
        ),
        (
            "compressed_206",
            {"content-range": "bytes 65536-131279/131280", "content-encoding": "gzip"},
        ),
    ],
)
def test_rejects_invalid_206_response_cleans_cache_and_allows_clean_retry(
    tmp_path: Path,
    case_name: str,
    bad_headers: dict[str, str],
) -> None:
    zip_bytes = _make_update_zip(131_072)
    total_size = len(zip_bytes)
    cut_at = 65_536
    sha256_hex = hashlib.sha256(zip_bytes).hexdigest()
    original_etag = '"original-etag"'

    # Adjust template total size in parametrized headers to exact archive size.
    normalized_headers = {
        k: v.replace("131280", str(total_size)).replace("131279", str(total_size - 1))
        for k, v in bad_headers.items()
    }

    seen_ranges: list[str | None] = []
    attempt = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempt
        url = str(request.url)
        if url.endswith("SHA256SUMS.txt"):
            return httpx.Response(200, text=f"{sha256_hex}  {_ASSET_NAME}\n")
        if url.endswith(".zip"):
            attempt += 1
            seen_ranges.append(request.headers.get("range"))
            if attempt == 1:
                return httpx.Response(
                    200,
                    headers={"content-length": str(total_size), "etag": original_etag},
                    stream=_ScriptedByteStream(zip_bytes, fail_after=cut_at),
                )
            if attempt == 2:
                return httpx.Response(
                    206,
                    headers=normalized_headers,
                    stream=_ScriptedByteStream(zip_bytes[cut_at:]),
                )
            return httpx.Response(
                200,
                headers={"content-length": str(total_size), "etag": original_etag},
                stream=_ScriptedByteStream(zip_bytes),
            )
        return httpx.Response(404)

    svc = _prepare_update_service(tmp_path / case_name)
    assert _run_download(svc, _handler)["state"] == "error"

    st2 = _run_download(svc, _handler)
    assert st2["state"] == "error"

    staging_root = tmp_path / case_name / "updates" / _TAG
    assert not (staging_root / f"{_ASSET_NAME}.part").exists()
    assert not (staging_root / f"{_ASSET_NAME}.part.meta.json").exists()

    st3 = _run_download(svc, _handler)
    assert st3["state"] == "ready_to_install"
    assert seen_ranges == [None, f"bytes={cut_at}-", None]


def test_cleans_up_on_416_and_recovers_with_fresh_full_download(tmp_path: Path) -> None:
    zip_bytes = _make_update_zip(131_072)
    total_size = len(zip_bytes)
    cut_at = 65_536
    sha256_hex = hashlib.sha256(zip_bytes).hexdigest()

    seen_ranges: list[str | None] = []
    attempt = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempt
        url = str(request.url)
        if url.endswith("SHA256SUMS.txt"):
            return httpx.Response(200, text=f"{sha256_hex}  {_ASSET_NAME}\n")
        if url.endswith(".zip"):
            attempt += 1
            range_hdr = request.headers.get("range")
            seen_ranges.append(range_hdr)
            if attempt == 1:
                return httpx.Response(
                    200,
                    headers={"content-length": str(total_size)},
                    stream=_ScriptedByteStream(zip_bytes, fail_after=cut_at),
                )
            if range_hdr is not None:
                return httpx.Response(416, headers={"content-range": f"bytes */{total_size}"})
            return httpx.Response(
                200,
                headers={"content-length": str(total_size)},
                stream=_ScriptedByteStream(zip_bytes),
            )
        return httpx.Response(404)

    svc = _prepare_update_service(tmp_path)
    assert _run_download(svc, _handler)["state"] == "error"

    st2 = _run_download(svc, _handler)
    assert st2["state"] == "ready_to_install"
    assert seen_ranges == [None, f"bytes={cut_at}-", None]
    assert Path(st2["staged_app_dir"], "WorkTrace.exe").read_bytes() == b"MZ-worktrace-resumed"


def test_corrupted_part_fails_full_sha256_cleans_up_and_succeeds_on_retry(
    tmp_path: Path,
) -> None:
    zip_bytes = _make_update_zip(131_072)
    total_size = len(zip_bytes)
    cut_at = 65_536
    sha256_hex = hashlib.sha256(zip_bytes).hexdigest()

    seen_ranges: list[str | None] = []
    attempt = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempt
        url = str(request.url)
        if url.endswith("SHA256SUMS.txt"):
            return httpx.Response(200, text=f"{sha256_hex}  {_ASSET_NAME}\n")
        if url.endswith(".zip"):
            attempt += 1
            range_hdr = request.headers.get("range")
            seen_ranges.append(range_hdr)
            if attempt == 1:
                return httpx.Response(
                    200,
                    headers={"content-length": str(total_size)},
                    stream=_ScriptedByteStream(zip_bytes, fail_after=cut_at),
                )
            if attempt == 2:
                rem = zip_bytes[cut_at:]
                return httpx.Response(
                    206,
                    headers={
                        "content-range": f"bytes {cut_at}-{total_size - 1}/{total_size}",
                        "content-length": str(len(rem)),
                    },
                    stream=_ScriptedByteStream(rem),
                )
            return httpx.Response(
                200,
                headers={"content-length": str(total_size)},
                stream=_ScriptedByteStream(zip_bytes),
            )
        return httpx.Response(404)

    svc = _prepare_update_service(tmp_path)
    assert _run_download(svc, _handler)["state"] == "error"

    # Corrupt a byte inside the cached partial prefix.
    part_file = tmp_path / "updates" / _TAG / f"{_ASSET_NAME}.part"
    meta_file = tmp_path / "updates" / _TAG / f"{_ASSET_NAME}.part.meta.json"
    raw = bytearray(part_file.read_bytes())
    raw[1024] ^= 0xFF
    part_file.write_bytes(bytes(raw))

    st2 = _run_download(svc, _handler)
    assert st2["state"] == "error"
    assert "SHA256" in st2["last_error"]
    assert not part_file.exists()
    assert not meta_file.exists()
    assert list((tmp_path / "updates").rglob("*.zip")) == []

    st3 = _run_download(svc, _handler)
    assert st3["state"] == "ready_to_install"
    assert seen_ranges == [None, f"bytes={cut_at}-", None]


def test_disallows_resume_when_no_trusted_sha256_is_available(tmp_path: Path) -> None:
    zip_bytes = _make_update_zip(131_072)
    total_size = len(zip_bytes)
    cut_at = 65_536

    seen_ranges: list[str | None] = []
    attempt = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempt
        if str(request.url).endswith(".zip"):
            attempt += 1
            seen_ranges.append(request.headers.get("range"))
            if attempt == 1:
                return httpx.Response(
                    200,
                    headers={"content-length": str(total_size)},
                    stream=_ScriptedByteStream(zip_bytes, fail_after=cut_at),
                )
            return httpx.Response(
                200,
                headers={"content-length": str(total_size)},
                stream=_ScriptedByteStream(zip_bytes),
            )
        return httpx.Response(404)

    svc = _prepare_update_service(tmp_path, checksum_url="")
    st1 = _run_download(svc, _handler)
    assert st1["state"] == "error"

    part_file = tmp_path / "updates" / _TAG / f"{_ASSET_NAME}.part"
    meta_file = tmp_path / "updates" / _TAG / f"{_ASSET_NAME}.part.meta.json"
    assert not part_file.exists()
    assert not meta_file.exists()

    # Even if an untracked .part file exists on disk, resume must not happen without SHA256.
    part_file.write_bytes(zip_bytes[:cut_at])
    st2 = _run_download(svc, _handler)
    assert st2["state"] == "ready_to_install"
    assert seen_ranges == [None, None]


def test_discards_stale_cache_when_expected_sha256_or_url_or_metadata_changes(
    tmp_path: Path,
) -> None:
    zip_v1 = _make_update_zip(131_072, exe_bytes=b"MZ-v1", seed=1)
    zip_v2 = _make_update_zip(131_072, exe_bytes=b"MZ-v2", seed=2)
    sha_v1 = hashlib.sha256(zip_v1).hexdigest()
    sha_v2 = hashlib.sha256(zip_v2).hexdigest()
    cut_at = 65_536

    # 1. Expected SHA256 changes for the same tag/asset -> must discard old .part.
    current_zip = zip_v1
    current_sha = sha_v1
    seen_ranges: list[str | None] = []
    should_interrupt = True

    def _sha_change_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("SHA256SUMS.txt"):
            return httpx.Response(200, text=f"{current_sha}  {_ASSET_NAME}\n")
        if url.endswith(".zip"):
            seen_ranges.append(request.headers.get("range"))
            return httpx.Response(
                200,
                headers={"content-length": str(len(current_zip))},
                stream=_ScriptedByteStream(
                    current_zip,
                    fail_after=cut_at if should_interrupt else None,
                ),
            )
        return httpx.Response(404)

    svc = _prepare_update_service(tmp_path / "sha_change")
    assert _run_download(svc, _sha_change_handler)["state"] == "error"

    current_zip = zip_v2
    current_sha = sha_v2
    should_interrupt = False
    st2 = _run_download(svc, _sha_change_handler)
    assert st2["state"] == "ready_to_install"
    assert seen_ranges == [None, None]
    assert Path(st2["staged_app_dir"], "WorkTrace.exe").read_bytes() == b"MZ-v2"

    # 2. Orphan .part with missing/corrupt metadata -> must discard and start from byte 0.
    svc_orphan = _prepare_update_service(tmp_path / "orphan")
    staging = tmp_path / "orphan" / "updates" / _TAG
    staging.mkdir(parents=True, exist_ok=True)
    (staging / f"{_ASSET_NAME}.part").write_bytes(zip_v2[:cut_at])
    (staging / f"{_ASSET_NAME}.part.meta.json").write_text("{broken-json", encoding="utf-8")

    orphan_ranges: list[str | None] = []

    def _orphan_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("SHA256SUMS.txt"):
            return httpx.Response(200, text=f"{sha_v2}  {_ASSET_NAME}\n")
        if url.endswith(".zip"):
            orphan_ranges.append(request.headers.get("range"))
            return httpx.Response(
                200,
                headers={"content-length": str(len(zip_v2))},
                stream=_ScriptedByteStream(zip_v2),
            )
        return httpx.Response(404)

    st_orphan = _run_download(svc_orphan, _orphan_handler)
    assert st_orphan["state"] == "ready_to_install"
    assert orphan_ranges == [None]

    # 3. Asset URL changes (e.g. proxy prefix enabled) -> must discard previous endpoint cache.
    proxy_ranges: list[str | None] = []
    proxy_interrupt = True

    def _proxy_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("SHA256SUMS.txt"):
            return httpx.Response(200, text=f"{sha_v2}  {_ASSET_NAME}\n")
        if url.endswith(".zip"):
            proxy_ranges.append(request.headers.get("range"))
            return httpx.Response(
                200,
                headers={"content-length": str(len(zip_v2))},
                stream=_ScriptedByteStream(
                    zip_v2,
                    fail_after=cut_at if proxy_interrupt else None,
                ),
            )
        return httpx.Response(404)

    cfg = AppConfig()
    svc_proxy = _prepare_update_service(tmp_path / "proxy_switch", cfg=cfg)
    assert _run_download(svc_proxy, _proxy_handler)["state"] == "error"

    cfg2 = AppConfig()
    cfg2.update.download_proxy_prefix = "https://mirror.example.invalid"
    svc_proxy.update_config(cfg2)
    proxy_interrupt = False
    st_proxy = _run_download(svc_proxy, _proxy_handler)
    assert st_proxy["state"] == "ready_to_install"
    assert proxy_ranges == [None, None]


def test_handles_silent_truncation_and_already_complete_part_idempotently(
    tmp_path: Path,
) -> None:
    zip_bytes = _make_update_zip(131_072)
    total_size = len(zip_bytes)
    cut_at = 65_536
    sha256_hex = hashlib.sha256(zip_bytes).hexdigest()

    # 1. Silent premature EOF (fewer bytes than Content-Length without raising) is resumable.
    seen_ranges: list[str | None] = []
    attempt = 0

    def _trunc_handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempt
        url = str(request.url)
        if url.endswith("SHA256SUMS.txt"):
            return httpx.Response(200, text=f"{sha256_hex}  {_ASSET_NAME}\n")
        if url.endswith(".zip"):
            attempt += 1
            seen_ranges.append(request.headers.get("range"))
            if attempt == 1:
                return httpx.Response(
                    200,
                    headers={"content-length": str(total_size)},
                    stream=_ScriptedByteStream(
                        zip_bytes,
                        fail_after=cut_at,
                        silent_truncate=True,
                    ),
                )
            rem = zip_bytes[cut_at:]
            return httpx.Response(
                206,
                headers={
                    "content-range": f"bytes {cut_at}-{total_size - 1}/{total_size}",
                    "content-length": str(len(rem)),
                },
                stream=_ScriptedByteStream(rem),
            )
        return httpx.Response(404)

    svc = _prepare_update_service(tmp_path / "trunc")
    assert _run_download(svc, _trunc_handler)["state"] == "error"
    st2 = _run_download(svc, _trunc_handler)
    assert st2["state"] == "ready_to_install"
    assert seen_ranges == [None, f"bytes={cut_at}-"]

    # 2. Already-complete valid .part verifies locally with zero extra zip transfer.
    svc_done = _prepare_update_service(tmp_path / "complete")
    staging = tmp_path / "complete" / "updates" / _TAG
    staging.mkdir(parents=True, exist_ok=True)
    (staging / f"{_ASSET_NAME}.part").write_bytes(zip_bytes)
    (staging / f"{_ASSET_NAME}.part.meta.json").write_text(
        json.dumps(
            {
                "version": 1,
                "asset_url": _ASSET_URL,
                "asset_name": _ASSET_NAME,
                "expected_sha256": sha256_hex,
                "total_bytes": total_size,
                "etag": "",
                "last_modified": "",
            }
        ),
        encoding="utf-8",
    )

    zip_requests = 0

    def _no_zip_handler(request: httpx.Request) -> httpx.Response:
        nonlocal zip_requests
        url = str(request.url)
        if url.endswith("SHA256SUMS.txt"):
            return httpx.Response(200, text=f"{sha256_hex}  {_ASSET_NAME}\n")
        if url.endswith(".zip"):
            zip_requests += 1
            return httpx.Response(500)
        return httpx.Response(404)

    st_done = _run_download(svc_done, _no_zip_handler)
    assert st_done["state"] == "ready_to_install"
    assert zip_requests == 0
    assert st_done["downloaded_bytes"] == total_size
