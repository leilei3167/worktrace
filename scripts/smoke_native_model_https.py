"""Exercise opt-in HTTPS certificate enforcement without changing Windows trust."""

import argparse
import asyncio
import json
import os
import shutil
import ssl
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.native_probe import native_client
from scripts.smoke_native_model_connectivity import ROUTE, fixture
from scripts.smoke_native_model_report import FAKE_AUTH, fake_model


def openssl_executable() -> str:
    if path := shutil.which("openssl"):
        return path
    git_openssl = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git/usr/bin/openssl.exe"
    if git_openssl.is_file():
        return str(git_openssl)
    raise RuntimeError("The HTTPS fixture requires the OpenSSL executable bundled with Git for Windows")


def untrusted_tls(root: Path) -> tuple[ssl.SSLContext, Path]:
    cert, key = root / "local-cert.pem", root / "local-key.pem"
    subprocess.run(
        [openssl_executable(), "req", "-new", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
         "-subj", "/CN=WorkTrace isolated fixture", "-addext", "subjectAltName=IP:127.0.0.1",
         "-out", str(cert), "-keyout", str(key)],
        check=True,
        capture_output=True,
        timeout=20,
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    return context, cert


async def smoke(exe: Path, root: Path) -> None:
    context, _ = untrusted_tls(root)
    with fake_model(context) as (base, calls, _):
        data = root / "isolated history"
        fixture(data, base)
        database = data / "worktrace.db"
        before = database.read_bytes()
        async with native_client(exe, data, "--write-copy") as client:
            result = (await client.post(ROUTE)).raise_for_status().json()
            assert result["status"] == "not_configured" and not calls
        async with native_client(exe, data, "--write-copy", "--allow-remote-model") as client:
            response = (await client.post(ROUTE)).raise_for_status()
            result = response.json()
            assert result["status"] == "error" and result["base_url"] == base
            assert not calls and FAKE_AUTH not in response.text
        assert database.read_bytes() == before


def serve(root: Path) -> None:
    context, cert = untrusted_tls(root)
    with fake_model(context) as (base, calls, _):
        print(json.dumps({"base_url": f"{base}/v1", "certificate": str(cert)}), flush=True)
        sys.stdin.readline()
        print(json.dumps(calls), flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--exe", type=Path)
    mode.add_argument("--fixture", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="worktrace-native-https-") as directory:
        if args.fixture:
            serve(Path(directory))
            return
        asyncio.run(smoke(args.exe.resolve(strict=True), Path(directory)))
    print("Explicit HTTPS opt-in preserved certificate validation and blocked credentials to untrusted TLS.")


if __name__ == "__main__":
    main()
