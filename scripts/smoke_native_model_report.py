"""Exercise one isolated, non-streaming report through a fake loopback model."""

import argparse
import asyncio
import json
import os
import sqlite3
import ssl
from contextlib import closing, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch

from scripts.native_probe import native_client
from scripts.r01_fixture import FIXTURE_DATE, seed_fixture
from worktrace.config import RedactionRule, load_config, save_config
from worktrace.storage.db import WorkTraceDB

ROUTE = "/api/report/generate-llm"
MARKDOWN = "# Synthetic model report\n\nnative-report-model-marker"
FAKE_MODEL = "synthetic-report-model"
FAKE_AUTH = "unit-test-report-authorization"
PRIVATE_MARKERS = ("fixture-private-value", "fixture-raw-ocr", "fixture-card-source", "fixture-path-part",
                   "fixture-example.invalid", "fixture-mail-body", "fixture-keyboard", FAKE_AUTH)


@contextmanager
def fake_model(tls: ssl.SSLContext | None = None):
    calls = []
    reply = {"status": 200, "body": {"choices": [{"message": {"content": MARKDOWN}}]}, "headers": {}}

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_args):
            pass

        def do_POST(self):
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            calls.append((self.path, json.loads(raw), self.headers.get("Authorization")))
            body = json.dumps(reply["body"]).encode("utf-8")
            self.send_response(reply["status"])
            self.send_header("Content-Type", "application/json")
            self.send_header("Connection", "close")
            self.close_connection = True
            chunked = reply["headers"].get("Transfer-Encoding") == "chunked"
            if not chunked:
                self.send_header("Content-Length", str(len(body)))
            for key, value in reply["headers"].items():
                self.send_header(key, value)
            self.end_headers()
            try:
                if chunked:
                    for start in range(0, len(body), 16384):
                        chunk = body[start:start + 16384]
                        self.wfile.write(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
                    self.wfile.write(b"0\r\n\r\n")
                else:
                    self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        if tls is not None:
            server.socket = tls.wrap_socket(server.socket, server_side=True)
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            scheme = "https" if tls is not None else "http"
            yield f"{scheme}://127.0.0.1:{server.server_port}", calls, reply
        finally:
            server.shutdown()
            worker.join()


async def smoke(exe: Path) -> None:
    with TemporaryDirectory(prefix="worktrace_native_model_report_") as directory, fake_model() as (base, calls, _):
        data_dir = Path(directory) / "history"
        seed_fixture(data_dir)
        (data_dir / ".worktrace-native-copy").write_bytes(b"worktrace-native-isolated-copy-v1\n")
        cfg = load_config(data_dir)
        cfg.llm.enabled = True
        cfg.llm.base_url = f"{base}/v1///"
        cfg.llm.model = FAKE_MODEL
        save_config(cfg, data_dir)
        async with native_client(exe, data_dir, "--write-copy") as client:
            client.headers["Connection"] = "close"
            response = await client.post(ROUTE, json={"date": FIXTURE_DATE})
            if response.status_code != 200:
                raise RuntimeError(f"Non-streaming model report endpoint returned HTTP {response.status_code}")
            result = response.json()
        if not result["ok"] or result["markdown"] != MARKDOWN or len(calls) != 1:
            raise RuntimeError("The isolated report did not complete through the loopback model exactly once")
        path, payload, _ = calls[0]
        if path != "/v1/chat/completions" or payload["model"] != FAKE_MODEL:
            raise RuntimeError("Native OpenAI request changed the configured path or model")
        with closing(WorkTraceDB(data_dir / "worktrace.db")) as legacy:
            report = legacy.get_saved_report(result["saved_report_id"])
            if report is None or report["markdown"] != MARKDOWN or report["model"] != FAKE_MODEL:
                raise RuntimeError("Legacy storage could not read the saved generated report")
            matches = legacy.search("native-report-model-marker", sources=["saved_report"])
            if [item["source_id"] for item in matches] != [result["saved_report_id"]]:
                raise RuntimeError("Generated report was not indexed with its saved ID")


def count_reports(data_dir: Path) -> int:
    uri = (data_dir / "worktrace.db").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        return db.execute("SELECT COUNT(*) FROM saved_reports").fetchone()[0]


def seed_private_records(data_dir: Path) -> None:
    with closing(WorkTraceDB(data_dir / "worktrace.db")) as db:
        db.insert_work_card(
            FIXTURE_DATE, start_time="23:00", end_time="23:15", title="Fixture card available for reporting",
            summary="A useful result fixture-private-value",
            key_outputs=["publishable result", r"C:\fixture-path-part\some results", "https://fixture-example.invalid"],
            source_refs=["fixture-card-source"], generated_by="manual",
        )
        db.insert_ocr_record(captured_at=f"{FIXTURE_DATE}T23:20:00", process_name="synthetic.exe",
                             window_title="synthetic", ocr_text="fixture-raw-ocr")
        db.insert_input_buffer(f"{FIXTURE_DATE}T23:20:00", f"{FIXTURE_DATE}T23:21:00",
                               "synthetic.exe", "synthetic", "fixture-keyboard")
        db.insert_im_activity(timestamp=f"{FIXTURE_DATE}T23:24:00", platform="imap", category="mail",
                              peer_or_channel="fixture", summary_text="fixture-mail-body")
        db.insert_saved_report(
            report_type="daily", report_date="2025-03-08", start_date="2025-03-08", end_date="2025-03-08",
            markdown="Confirmed project update\nfixture-private-value", source="manual",
        )


async def guards(exe: Path) -> None:
    with (
        TemporaryDirectory(prefix="worktrace_native_model_guards_") as directory,
        fake_model() as (base, calls, reply), fake_model() as (proxy_base, proxy_calls, _),
        patch.dict(os.environ, {"HTTP_PROXY": proxy_base, "ALL_PROXY": proxy_base, "NO_PROXY": ""}),
    ):
        data_dir = Path(directory) / "history"
        seed_fixture(data_dir)
        seed_private_records(data_dir)
        cfg = load_config(data_dir)
        cfg.llm.enabled = True
        cfg.llm.base_url = f"{base}/v1"
        cfg.llm.model = FAKE_MODEL
        cfg.llm.api_key = FAKE_AUTH
        cfg.llm.report_prompt = "daily template should not win"
        cfg.llm.weekly_report_prompt = "weekly template selected"
        cfg.privacy.redaction_rules = [RedactionRule(name="fixture", pattern="fixture-private-value", replacement="[MASKED]")]
        save_config(cfg, data_dir)
        (data_dir / ".worktrace-native-copy").write_bytes(b"worktrace-native-isolated-copy-v1\n")
        count = count_reports(data_dir)
        day = {"date": FIXTURE_DATE, "style": "detailed", "custom_prompt": "prompt from this request"}
        async with native_client(exe, data_dir) as client:
            client.headers["Connection"] = "close"
            assert (await client.post(ROUTE, json=day)).status_code == 409
            assert (await client.get("/api/report")).raise_for_status().json()["llm_configured"] is False
        async with native_client(exe, data_dir, "--write-copy") as client:
            client.headers["Connection"] = "close"
            cfg.llm.enabled = False
            save_config(cfg, data_dir)
            result = (await client.post(ROUTE, json=day)).raise_for_status().json()
            assert result["ok"] is False and result["reason"] == "llm_not_configured"
            assert (await client.get("/api/report")).raise_for_status().json()["llm_configured"] is False
            cfg.llm.enabled = True
            cfg.llm.base_url = base.replace("127.0.0.1", "localhost")
            save_config(cfg, data_dir)
            result = (await client.post(ROUTE, json=day)).raise_for_status().json()
            assert result["ok"] is False and result["llm_configured"] is False
            assert (await client.get("/api/report")).raise_for_status().json()["llm_configured"] is False
            cfg.llm.base_url = f"{base}/v1"
            save_config(cfg, data_dir)
            config_path = data_dir / "config.json"
            original = config_path.read_bytes()
            assert (await client.post(ROUTE, json=day | {"save_prompt": True})).status_code == 422
            assert (await client.post(ROUTE, json=day | {"custom_prompt": "x" * 20000})).status_code == 413
            assert (await client.get("/api/report")).raise_for_status().json()["llm_configured"] is True
            assert config_path.read_bytes() == original and not calls and not proxy_calls
            assert count_reports(data_dir) == count

            generated = (await client.post(ROUTE, json=day)).raise_for_status().json()
            assert generated["ok"] and "raw_details" not in generated["summary"]
            assert len(calls) == 1 and not proxy_calls
            _, payload, authorization = calls.pop()
            assert authorization == f"Bearer {FAKE_AUTH}"
            outgoing = json.dumps(payload, ensure_ascii=False)
            assert all(marker not in outgoing for marker in PRIVATE_MARKERS)
            assert "Fixture card available for reporting" in outgoing and "[MASKED]" in outgoing
            assert "prompt from this request" in outgoing and "daily template should not win" not in outgoing

            weekly = (await client.post(ROUTE, json={"report_type": "weekly", "date": FIXTURE_DATE})).raise_for_status().json()
            assert weekly["ok"] and weekly["report_date"] == "2025-03-09" and "2025-03-08" in weekly["referenced_daily_dates"]
            _, payload, _ = calls.pop()
            outgoing = json.dumps(payload, ensure_ascii=False)
            assert "weekly template selected" in outgoing and "Confirmed project update" in outgoing
            assert all(marker not in outgoing for marker in PRIVATE_MARKERS)

            custom = (await client.post(ROUTE, json={"start_date": FIXTURE_DATE, "end_date": "2025-03-07"})).raise_for_status().json()
            assert custom["ok"] and custom["report_type"] == "custom" and custom["report_date"] == FIXTURE_DATE
            assert custom["end_date"] == "2025-03-07" and len(calls) == 1
            calls.clear()

            for status, body, headers in (
                (307, {"error": "fixture-upstream-private"}, {"Location": f"{base}/redirected"}),
                (429, {"error": "fixture-upstream-private"}, {}),
                (200, {"choices": []}, {}),
                (200, {"choices": [{"message": {"content": "X" * 270000}}]}, {}),
                (200, {"choices": [{"message": {"content": "X" * 270000}}]}, {"Transfer-Encoding": "chunked"}),
            ):
                reply.update(status=status, body=body, headers=headers)
                response = (await client.post(ROUTE, json=day)).raise_for_status()
                assert response.json()["ok"] is False and "saved_report_id" not in response.json()
                assert "fixture-upstream-private" not in response.text
                assert len(calls) == 1 and calls.pop()[0] == "/v1/chat/completions" and not proxy_calls
            assert config_path.read_bytes() == original and count_reports(data_dir) == count + 3


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    exe = parser.parse_args().exe.resolve(strict=True)
    asyncio.run(smoke(exe))
    asyncio.run(guards(exe))
    print("Native isolated non-streaming model report smoke passed.")


if __name__ == "__main__":
    main()
