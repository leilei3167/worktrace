"""Start a native candidate over localhost for an isolated smoke test."""

import asyncio
import json
import subprocess
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

import httpx


@asynccontextmanager
async def native_client(exe: Path, data_dir: Path, *extra_args: str):
    proc = subprocess.Popen(
        [str(exe.resolve(strict=True)), "--headless", "--data-dir", str(data_dir.resolve()), "--port", "0", *extra_args],
        cwd=data_dir.parent, stdout=subprocess.PIPE,
    )
    assert proc.stdout is not None
    try:
        ready = await asyncio.wait_for(asyncio.to_thread(proc.stdout.readline), 10)
        if not ready:
            raise RuntimeError("Native candidate exited without a readiness message")
        url = urlsplit(f"http://{json.loads(ready)['listening']}")
        if url.hostname != "127.0.0.1" or not url.port:
            raise RuntimeError("Native candidate did not bind an isolated loopback port")
        async with httpx.AsyncClient(base_url=url.geturl(), trust_env=False) as client:
            yield client
    finally:
        if proc.poll() is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
        await asyncio.to_thread(proc.wait)
        proc.stdout.close()
