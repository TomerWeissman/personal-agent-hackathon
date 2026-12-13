"""The widget service stops within seconds on SIGTERM while a page holds its event and live-view streams open
(Tomer's 8898 had to be killed twice). Starts the real service in a subprocess; no browser, no store."""

import os
import signal
import socket
import subprocess
import sys
import time

import httpx
import pytest

pytestmark = pytest.mark.slow


def _port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_sigterm_with_open_streams_stops_in_seconds(tmp_path):
    port = _port()
    base = f"http://127.0.0.1:{port}"
    env = {**os.environ, "EC_WIDGET_PUBLIC": "1", "EC_WIDGET_PAGE": "demo", "EC_WIDGET_PORT": str(port),
           "EC_WIDGET_DATA_DIR": str(tmp_path), "EC_WIDGET_PUBLIC_URL": base, "EC_WIDGET_TRUST_FORWARDED": "0",
           "EC_POLITENESS_FILE": str(tmp_path / "visits.json")}  # fmt: skip
    server = subprocess.Popen([sys.executable, "-m", "everything_checkout.widget.app"], env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # fmt: skip
    try:
        for _ in range(100):
            try:
                if httpx.get(base + "/healthz", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.1)
        page = httpx.get(base + "/").text
        token = page.split('name="ec-csrf" content="', 1)[1].split('"', 1)[0]
        streams = [httpx.Client(timeout=None) for _ in range(2)]
        opened = [streams[0].stream("GET", base + "/api/events", params={"s": token}).__enter__(),
                  streams[1].stream("GET", base + "/api/watch", params={"s": token}).__enter__()]  # fmt: skip
        assert all(answer.status_code == 200 for answer in opened)
        time.sleep(0.5)
        started = time.monotonic()
        server.send_signal(signal.SIGTERM)
        server.wait(timeout=15)
        assert time.monotonic() - started < 10
    finally:
        if server.poll() is None:
            server.kill()


def test_a_stuck_engine_cannot_hold_shutdown(tmp_path, monkeypatch):
    """The lifespan bounds every step: an engine whose close never returns is given up on, and its browser
    driver is stopped."""
    import asyncio

    from fastapi.testclient import TestClient

    from everything_checkout.widget import app as app_mod
    from tests.test_widget_app import FakeEngine

    stopped = []

    class Driver:
        async def stop(self):
            stopped.append(True)

    class Stuck(FakeEngine):
        browser = type("B", (), {"_pw": Driver()})()

        async def close(self):
            await asyncio.sleep(3600)

    monkeypatch.setattr(app_mod, "ENGINE_CLOSE_S", 0.3)
    config = app_mod.WidgetConfig.from_env({"EC_WIDGET_DATA_DIR": str(tmp_path)})
    started = time.monotonic()
    with TestClient(app_mod.create_widget_app(config, engine=Stuck())) as client:
        client.get("/healthz")
    assert time.monotonic() - started < 3 and stopped == [True]
