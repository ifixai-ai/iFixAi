import asyncio
import time

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
from fastapi.testclient import TestClient

from ifixai import dashboard

HEADERS = {"X-Dashboard": "1"}


def wait_run(client):
    for _ in range(300):
        run = client.get("/api").json()["runs"][0]
        if run["state"] != "Running":
            return run
        time.sleep(0.05)
    pytest.fail("Audit did not finish")


def test_offline_dashboard():
    with TestClient(dashboard.create_app(), base_url="http://localhost") as client:
        assert "Audit workspace" in client.get("/").text
        assert client.get("/", headers={"Host": "example.org"}).status_code == 400
        assert client.post("/runs", json=["B06"]).status_code == 403
        for ids in ([], ["unknown"]):
            assert client.post("/runs", headers=HEADERS, json=ids).status_code == 422
        assert client.post("/runs", headers=HEADERS, json=["B06"]).status_code == 202
        run = wait_run(client)
        assert run["state"] == "Complete"
        assert run["items"]["B06"]["status"] in {"pass", "fail"}
        assert run["items"]["B06"]["evidence"]


def test_busy_and_failure(monkeypatch):
    async def unavailable(*args, **kwargs):
        await asyncio.sleep(0.3)
        raise ValueError("private details")

    monkeypatch.setattr(dashboard.api, "run_selected", unavailable)
    with TestClient(
        dashboard.create_app("http://localhost:8888"), base_url="http://localhost"
    ) as client:
        for status in (202, 409):
            assert (
                client.post("/runs", headers=HEADERS, json=["B06"]).status_code
                == status
            )
        assert wait_run(client)["state"] == "Stopped (ValueError)"
        assert "private details" not in client.get("/api").text
