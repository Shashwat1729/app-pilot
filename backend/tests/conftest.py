from __future__ import annotations

import socket
import threading
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
import pytest_asyncio
import uvicorn
from fastapi import FastAPI

from apppilot.observation.browser import BrowserRuntime
from demo_apps.app import router as demo_router


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture(scope="session")
def demo_server() -> Iterator[str]:
    app = FastAPI()
    app.include_router(demo_router)
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    t.join(timeout=5)


@pytest.fixture(autouse=True)
def _reset_demo(request: pytest.FixtureRequest) -> None:
    if "demo_server" in request.fixturenames:
        import httpx
        httpx.post(request.getfixturevalue("demo_server") + "/demo/__reset")


@pytest_asyncio.fixture
async def runtime() -> AsyncIterator[BrowserRuntime]:
    rt = BrowserRuntime(headless=True)
    yield rt
    await rt.shutdown()


@pytest.fixture
def tmp_artifacts(tmp_path: Path) -> Path:
    return tmp_path / "artifacts"
