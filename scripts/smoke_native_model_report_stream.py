"""Exercise a staged native report through a fake loopback SSE provider."""

import argparse
import asyncio
import json
import socket
from contextlib import closing, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread

from scripts.native_probe import native_client
from scripts.r01_fixture import FIXTURE_DATE, seed_fixture
from scripts.smoke_native_model_report import count_reports
from worktrace.config import RedactionRule, load_config, save_config
from worktrace.storage.db import WorkTraceDB

ROUTE = "/api/report/generate-llm-stream"
FIRST = "# Synthetic streamed report\n\nEarly \u5de5\u4f5c summary.\n"
LAST = "\nFinal recorded notes."
BROWSER = Path(__file__).resolve().parents[1] / "frontend" / "scripts" / "smoke_native_model_report_stream.mjs"
PRIVATE_DIAGNOSTIC = "fixture-upstream-private-diagnostic"


@contextmanager
def fake_stream(mode="complete", last=LAST):
    calls = []
    release = Event()
    peer_closed = Event()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_args):
            pass

        def do_POST(self):
            self.close_connection = True
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            calls.append((self.path, json.loads(raw)))
            if mode == "redirect":
                self.send_response(307)
                self.send_header("Location", "/redirected")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if mode in {"json", "wrong-type"}:
                body = json.dumps({"choices": [{"message": {"content": FIRST + last}}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json" if mode == "json" else "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Transfer-Encoding", "chunked")
            self.send_header("Connection", "close")
            self.end_headers()

            def write(data):
                self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
                self.wfile.flush()

            def delta(text):
                payload = json.dumps({"choices": [{"delta": {"content": text}}]}, ensure_ascii=False)
                encoded = f"data: {payload}\r\n\r\n".encode("utf-8")
                # Split every multibyte rune and the CRLF separator across HTTP chunks.
                for start in range(0, len(encoded), 2):
                    write(encoded[start:start + 2])

            try:
                write(b": fixture heartbeat\r\n\r\n")
                delta(FIRST)
                if mode == "cancel":
                    self.connection.settimeout(6)
                    try:
                        if self.connection.recv(1, socket.MSG_PEEK) == b"":
                            peer_closed.set()
                    except ConnectionResetError:
                        peer_closed.set()
                    except TimeoutError:
                        pass
                    return
                if mode == "error":
                    write(f'event: error\ndata: {{"error":"{PRIVATE_DIAGNOSTIC}"}}\n\n'.encode())
                if mode == "length":
                    write(b'data: {"choices":[{"finish_reason":"length"}]}\n\n')
                    write(b"data: [DONE]\n\n")
                if mode == "complete" and release.wait(timeout=10):
                    delta(last)
                    write(b"data: [DONE]\n\n")
                self.wfile.write(b"0\r\n\r\n")
            except (BrokenPipeError, ConnectionResetError):
                pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", calls, release, peer_closed
        finally:
            release.set()
            server.shutdown()
            worker.join()


async def smoke(exe: Path) -> None:
    with TemporaryDirectory(prefix="worktrace_native_model_stream_") as directory, fake_stream() as (base, calls, release, _):
        data_dir = Path(directory) / "history"
        seed_fixture(data_dir)
        (data_dir / ".worktrace-native-copy").write_bytes(b"worktrace-native-isolated-copy-v1\n")
        cfg = load_config(data_dir)
        cfg.llm.enabled = True
        cfg.llm.base_url = f"{base}/v1"
        cfg.llm.model = "synthetic-stream-model"
        save_config(cfg, data_dir)
        count = count_reports(data_dir)
        messages = []
        async with native_client(exe, data_dir, "--write-copy") as client:
            async with client.stream("POST", ROUTE, json={"date": FIXTURE_DATE}, timeout=8) as response:
                if response.status_code != 200:
                    raise RuntimeError(f"Streamed report endpoint returned HTTP {response.status_code}")
                assert response.headers["content-type"].startswith("text/event-stream")
                async for line in response.aiter_lines():
                    if line.startswith("data:"):
                        event = json.loads(line.removeprefix("data:").strip())
                        messages.append(event)
                        if event["type"] == "delta" and not release.is_set():
                            assert count_reports(data_dir) == count
                            release.set()
        assert [event.get("stage") for event in messages[:2]] == ["aggregating", "generating"]
        assert "".join(event["content"] for event in messages if event["type"] == "delta") == FIRST + LAST
        done = messages[-1]
        assert done["type"] == "done" and done["markdown"] == FIRST + LAST
        assert len(calls) == 1 and calls[0][0] == "/v1/chat/completions" and calls[0][1]["stream"] is True
        with closing(WorkTraceDB(data_dir / "worktrace.db")) as legacy:
            saved = legacy.get_saved_report(done["saved_report_id"])
            assert saved["markdown"] == FIRST + LAST and saved["report_date"] == FIXTURE_DATE


async def browser_smoke(exe: Path) -> None:
    with TemporaryDirectory(prefix="worktrace_native_browser_stream_") as directory, fake_stream() as (base, _, release, _):
        data_dir = Path(directory) / "history"
        seed_fixture(data_dir)
        with closing(WorkTraceDB(data_dir / "worktrace.db")) as legacy:
            legacy.set_state("onboarding_completed", "1")
            legacy.set_state("onboarding_dismissed_banner", "1")
        (data_dir / ".worktrace-native-copy").write_bytes(b"worktrace-native-isolated-copy-v1\n")
        cfg = load_config(data_dir)
        cfg.llm.enabled = True
        cfg.llm.base_url = f"{base}/v1"
        save_config(cfg, data_dir)
        count = count_reports(data_dir)
        async with native_client(exe, data_dir, "--write-copy") as client:
            process = await asyncio.create_subprocess_exec(
                "node", str(BROWSER), str(client.base_url), FIXTURE_DATE, FIRST, LAST,
                stdout=asyncio.subprocess.PIPE,
            )
            assert process.stdout is not None
            try:
                first = await asyncio.wait_for(process.stdout.readline(), 25)
                assert first.strip() == b"first-delta-visible" and count_reports(data_dir) == count
                release.set()
                assert await asyncio.wait_for(process.wait(), 15) == 0
            finally:
                if process.returncode is None:
                    process.kill()
                    await process.wait()
        assert count_reports(data_dir) == count + 1


async def read_events(client):
    async with client.stream("POST", ROUTE, json={"date": FIXTURE_DATE}, timeout=8) as response:
        response.raise_for_status()
        return [json.loads(line.removeprefix("data:").strip()) async for line in response.aiter_lines()
                if line.startswith("data:")]


async def stream_guards(exe: Path) -> None:
    with TemporaryDirectory(prefix="worktrace_native_stream_guards_") as directory:
        data_dir = Path(directory) / "history"
        seed_fixture(data_dir)
        (data_dir / ".worktrace-native-copy").write_bytes(b"worktrace-native-isolated-copy-v1\n")
        cfg = load_config(data_dir)
        count = count_reports(data_dir)
        async with native_client(exe, data_dir, "--write-copy") as client:
            with fake_stream() as (base, calls, _, _):
                cfg.llm.base_url = f"{base}/v1"
                cfg.llm.enabled = False
                save_config(cfg, data_dir)
                assert (await read_events(client))[0]["reason"] == "llm_not_configured" and not calls
                assert not (await client.get("/api/report")).raise_for_status().json()["llm_configured"]
                cfg.llm.enabled = True
                cfg.llm.base_url = f"{base.replace('127.0.0.1', 'localhost')}/v1"
                save_config(cfg, data_dir)
                assert (await read_events(client))[0]["reason"] == "llm_not_configured" and not calls
                cfg.llm.base_url = f"{base}/v1"
                save_config(cfg, data_dir)
                assert (await client.post(ROUTE, json={"date": FIXTURE_DATE, "save_prompt": True})).status_code == 422
                assert (await client.get("/api/report")).raise_for_status().json()["llm_configured"] and not calls
                async with native_client(exe, data_dir) as read_only:
                    assert (await read_only.post(ROUTE, json={"date": FIXTURE_DATE})).status_code == 409
                    assert not (await read_only.get("/api/report")).raise_for_status().json()["llm_configured"]

            for mode in ("disconnect", "error", "length", "wrong-type", "redirect"):
                with fake_stream(mode) as (base, calls, _, _):
                    cfg.llm.base_url = f"{base}/v1"
                    save_config(cfg, data_dir)
                    messages = await read_events(client)
                    assert messages[-1]["type"] == "error" and messages[-1]["reason"] == "stream_error"
                    assert not any(event["type"] == "done" for event in messages)
                    assert PRIVATE_DIAGNOSTIC not in json.dumps(messages)
                    assert len(calls) == 1 and calls[0][0] == "/v1/chat/completions"
                    assert count_reports(data_dir) == count

            with fake_stream("cancel") as (base, _, _, provider_closed):
                cfg.llm.base_url = f"{base}/v1"
                save_config(cfg, data_dir)
                async with client.stream("POST", ROUTE, json={"date": FIXTURE_DATE}, timeout=8) as response:
                    async for line in response.aiter_lines():
                        if line.startswith("data:") and json.loads(line.removeprefix("data:"))["type"] == "delta":
                            break
                assert await asyncio.to_thread(provider_closed.wait, 5)
                assert count_reports(data_dir) == count

            with fake_stream("json") as (base, _, _, _):
                cfg.llm.base_url = f"{base}/v1"
                save_config(cfg, data_dir)
                messages = await read_events(client)
                assert messages[-1]["type"] == "done" and messages[-1]["markdown"] == FIRST + LAST

            with fake_stream(last="Bearer\nfixture-stream-bearer-value\n" + LAST) as (base, _, release, _):
                cfg.llm.base_url = f"{base}/v1"
                save_config(cfg, data_dir)
                release.set()
                messages = await read_events(client)
                assert messages[-1]["type"] == "done"
                assert "fixture-stream-bearer-value" not in json.dumps(messages)
                assert "[REDACTED]" in messages[-1]["markdown"]

            with fake_stream(last="fixture multiline\nprotected value\n" + LAST) as (base, _, release, _):
                cfg.llm.base_url = f"{base}/v1"
                cfg.privacy.redaction_rules = [RedactionRule(name="fixture", pattern=r"fixture multiline\s+protected value")]
                save_config(cfg, data_dir)
                release.set()
                messages = await read_events(client)
                assert messages[-1]["type"] == "done"
                assert "protected value" not in json.dumps(messages)
                assert "[REDACTED]" in messages[-1]["markdown"]
        assert count_reports(data_dir) == count + 3


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    parser.add_argument("--browser", action="store_true")
    args = parser.parse_args()
    exe = args.exe.resolve(strict=True)
    asyncio.run(smoke(exe))
    asyncio.run(stream_guards(exe))
    if args.browser:
        asyncio.run(browser_smoke(exe))
    print("Native loopback report stream produced output before saving and completed the legacy report.")


if __name__ == "__main__":
    main()
