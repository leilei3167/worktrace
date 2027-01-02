"""Verify native scheduled reports on a disposable Windows copy with a fake model."""

import argparse
import asyncio
import json
import signal
import socket
import sqlite3
import subprocess
from contextlib import closing, contextmanager
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread

from scripts.native_probe import native_client
from scripts.r01_fixture import seed_fixture
from scripts.smoke_native_model_report import MARKDOWN, fake_model
from worktrace.config import load_config, save_config
from worktrace.storage.db import WorkTraceDB

FLAG = "--auto-daily-report"
KEY = "auto_daily_report_last_date"


def state(data: Path) -> dict[str, str]:
    uri = (data / "worktrace.db").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        return dict(db.execute("SELECT key, value FROM app_state WHERE key LIKE 'auto_daily_report_last_%'"))


def daily_sources(data: Path, day: str) -> list[str]:
    uri = (data / "worktrace.db").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        return [row[0] for row in db.execute(
            "SELECT source FROM saved_reports WHERE report_type = 'daily' AND report_date = ? ORDER BY id", (day,),
        )]


async def wait_for(predicate):
    async with asyncio.timeout(12):
        while not predicate():
            await asyncio.sleep(0.05)


def fixture(data: Path, base: str, day: str) -> None:
    seed_fixture(data)
    (data / ".worktrace-native-copy").write_bytes(b"worktrace-native-isolated-copy-v1\n")
    cfg = load_config(data)
    cfg.llm.enabled = True
    cfg.llm.auto_daily_report_enabled = True
    cfg.llm.auto_daily_report_time = "00:00"
    cfg.llm.base_url = f"{base}/v1"
    save_config(cfg, data)
    with closing(WorkTraceDB(data / "worktrace.db")) as legacy:
        legacy.insert_work_card(date=day, title="Synthetic work eligible for today's report", generated_by="manual")


async def smoke(exe: Path) -> None:
    day = datetime.now().astimezone().date().isoformat()
    with TemporaryDirectory(prefix="worktrace_auto_daily_") as directory, fake_model() as (base, calls, _):
        data = Path(directory) / "history"
        fixture(data, base, day)
        async with native_client(exe, data, "--write-copy", FLAG):
            await wait_for(lambda: state(data).get(KEY) == day)
        if len(calls) != 1:
            raise RuntimeError("Expected exactly one request to the fake model for a successful run")
        values = state(data)
        completed_at = datetime.fromisoformat(values["auto_daily_report_last_at"])
        assert completed_at.date().isoformat() == day and completed_at.tzinfo is not None
        with closing(WorkTraceDB(data / "worktrace.db")) as legacy:
            report = legacy.get_saved_report(int(values["auto_daily_report_last_id"]))
            assert (report["report_date"], report["report_type"], report["source"], report["markdown"]) == (
                day, "daily", "auto_scheduled", MARKDOWN,
            )
            indexed = legacy.search("native-report-model-marker", sources=["saved_report"])
            assert indexed[0]["source_id"] == report["id"]
        async with native_client(exe, data, "--write-copy", FLAG):
            await asyncio.sleep(0.35)
        assert len(calls) == 1 and daily_sources(data, day) == ["auto_scheduled"]


async def failure_retry(exe: Path, day: str) -> None:
    with TemporaryDirectory(prefix="worktrace_auto_retry_") as directory, fake_model() as (base, calls, reply):
        data = Path(directory) / "history"
        fixture(data, base, day)
        async with native_client(exe, data, "--write-copy"):
            await asyncio.sleep(0.35)
        assert not calls and not state(data)
        cfg = load_config(data)
        cfg.llm.auto_daily_report_enabled = False
        save_config(cfg, data)
        async with native_client(exe, data, "--write-copy", FLAG):
            await asyncio.sleep(0.35)
        assert not calls and not state(data)
        cfg.llm.auto_daily_report_enabled = True
        cfg.llm.enabled = False
        save_config(cfg, data)
        async with native_client(exe, data, "--write-copy", FLAG):
            await asyncio.sleep(0.35)
        assert not calls and not state(data)
        cfg.llm.enabled = True
        save_config(cfg, data)
        original = reply.copy()
        reply.update(status=503, body={"error": "synthetic provider failure"})
        async with native_client(exe, data, "--write-copy", FLAG):
            await wait_for(lambda: len(calls) == 1)
            await asyncio.sleep(0.2)
        assert not state(data) and not daily_sources(data, day)
        reply.update(original)
        async with native_client(exe, data, "--write-copy", FLAG):
            await wait_for(lambda: state(data).get(KEY) == day)
        assert len(calls) == 2 and daily_sources(data, day) == ["auto_scheduled"]


@contextmanager
def held_provider(wait_for_exit=False):
    arrived, release, finished = Event(), Event(), Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            arrived.set()
            if wait_for_exit:
                self.connection.settimeout(6)
                try:
                    if self.connection.recv(1, socket.MSG_PEEK) == b"":
                        finished.set()
                except ConnectionResetError:
                    finished.set()
                except TimeoutError:
                    pass
                return
            if release.wait(timeout=8):
                payload = json.dumps({"choices": [{"message": {"content": MARKDOWN}}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                try:
                    self.wfile.write(payload)
                except (BrokenPipeError, ConnectionResetError):
                    pass
                finished.set()

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", arrived, release, finished
        finally:
            release.set()
            server.shutdown()
            worker.join()


def candidate_args(exe: Path, data: Path) -> list[str]:
    return [str(exe), "--headless", "--data-dir", str(data), "--port", "0", "--write-copy", FLAG]


async def concurrent_manual(exe: Path, day: str) -> None:
    with TemporaryDirectory(prefix="worktrace_auto_race_") as directory, held_provider() as (base, arrived, release, sent):
        data = Path(directory) / "history"
        fixture(data, base, day)
        async with native_client(exe, data, "--write-copy", FLAG) as client:
            assert await asyncio.to_thread(arrived.wait, 6)
            second = await asyncio.to_thread(subprocess.run, candidate_args(exe, data), capture_output=True, timeout=5)
            assert second.returncode != 0 and b"Cannot acquire the isolated write marker" in second.stderr
            draft = {"date": day, "markdown": "# Synthetic manual report", "report_type": "daily"}
            assert (await client.post("/api/reports", json=draft)).raise_for_status().json()["ok"]
            release.set()
            assert await asyncio.to_thread(sent.wait, 6)
            await asyncio.sleep(0.35)
        assert not state(data) and daily_sources(data, day) == ["manual"]


async def graceful_exit(exe: Path, day: str) -> None:
    with (
        TemporaryDirectory(prefix="worktrace_auto_exit_") as directory,
        held_provider(wait_for_exit=True) as (base, arrived, _, disconnected),
    ):
        data = Path(directory) / "history"
        fixture(data, base, day)
        proc = subprocess.Popen(candidate_args(exe, data), cwd=directory, stdout=subprocess.PIPE,
                                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        assert proc.stdout is not None
        try:
            ready = await asyncio.wait_for(asyncio.to_thread(proc.stdout.readline), 8)
            assert "listening" in json.loads(ready)
            assert await asyncio.to_thread(arrived.wait, 6)
            try:
                proc.send_signal(signal.CTRL_BREAK_EVENT)
            except OSError as error:
                if error.winerror != 6:
                    raise
                # Some Windows CI services do not attach a console to child processes.
                proc.kill()
                await asyncio.to_thread(proc.wait, 8)
                print("No Windows console available; verified forced exit instead of Ctrl+Break.")
            else:
                assert await asyncio.to_thread(proc.wait, 8) == 0
            assert await asyncio.to_thread(disconnected.wait, 6)
            assert not state(data) and not daily_sources(data, day)
        finally:
            if proc.poll() is None:
                proc.kill()
                await asyncio.to_thread(proc.wait)
            proc.stdout.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    exe = parser.parse_args().exe.resolve(strict=True)
    day = datetime.now().astimezone().date().isoformat()
    asyncio.run(smoke(exe))
    asyncio.run(failure_retry(exe, day))
    asyncio.run(concurrent_manual(exe, day))
    asyncio.run(graceful_exit(exe, day))
    print("Native scheduled daily report passed on an isolated Windows copy.")


if __name__ == "__main__":
    main()
