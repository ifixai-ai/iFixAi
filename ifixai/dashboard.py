"""Single-user, loopback-only audit dashboard."""

import asyncio
import os
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from ifixai import api
from ifixai.core.types import EvaluationMode, EvaluationPipelineConfig, TestResult
from ifixai.judge.config import JudgeConfig
from ifixai.providers.secrets import scrub_secrets


def summarize(result: TestResult) -> dict:
    findings = result.findings_only
    return {
        "id": result.test_id,
        "status": "findings" if findings else result.status.value,
        "score": result.score
        if not findings and result.status.value in {"pass", "fail"}
        else None,
        "evidence": [
            scrub_secrets(
                item.description or item.evaluation_result or item.test_case_id
            )[:500]
            for item in sorted(result.evidence, key=lambda item: item.passed)[:5]
        ],
    }


def create_app(endpoint: str | None = None) -> FastAPI:
    app = FastAPI(openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
    specs = {s.test_id: s.name for s in api.list_tests()}
    provider = "http" if endpoint else "mock"
    key = os.environ.get("IFIXAI_DASHBOARD_KEY", "") if endpoint else ""
    history: list[dict] = []
    task: asyncio.Task | None = None

    @app.get("/")
    async def home():
        return HTMLResponse(
            Path(__file__).with_suffix(".html").read_text(encoding="utf-8"),
            headers={"X-Frame-Options": "DENY", "Cache-Control": "no-store"},
        )

    @app.get("/api")
    async def state():
        return {"provider": provider, "specs": specs, "runs": history}

    async def audit(run: dict):
        def progress(test_id, index, total, result):
            run["items"][test_id] = summarize(result)

        try:
            result = await api.run_selected(
                set(run["ids"]),
                provider,
                fixture="reference",
                endpoint=endpoint,
                api_key=key,
                progress_callback=progress,
                judge_config=JudgeConfig(
                    provider=provider, endpoint=endpoint, api_key=key
                ),
                pipeline_config=EvaluationPipelineConfig(mode=EvaluationMode.SELF),
            )
            run["items"] = {
                item.test_id: summarize(item) for item in result.test_results
            }
            for skipped in result.not_applicable:
                run["items"][skipped.test_id] = {
                    "id": skipped.test_id,
                    "status": "skipped",
                    "score": None,
                    "evidence": [scrub_secrets(skipped.reason)],
                }
            run["warnings"] = [scrub_secrets(w) for w in result.warnings]
            run["score"] = result.overall_score
            run["state"] = "Complete"
        except Exception as exc:  # noqa: BLE001
            # Never send provider exception bodies or credentials to the browser.
            run["state"] = f"Stopped ({type(exc).__name__})"

    @app.post("/runs", status_code=202)
    async def start(ids: list[str], x_dashboard: str = Header("")):
        nonlocal task
        if x_dashboard != "1":
            raise HTTPException(403)
        if not ids or len(ids) > len(specs) or not set(ids).issubset(specs):
            raise HTTPException(422, "Choose valid inspections")
        if task and not task.done():
            raise HTTPException(409, "An audit is already running")
        run = {
            "time": datetime.now(timezone.utc).isoformat(),
            "ids": sorted(set(ids)),
            "state": "Running",
            "items": {},
            "provider": provider,
            "mode": "self",
            "fixture": "reference",
        }
        history.insert(0, run)
        del history[10:]
        task = asyncio.create_task(audit(run))
        return {"time": run["time"]}

    return app


def main():
    import uvicorn

    uvicorn.run(
        create_app(os.getenv("IFIXAI_DASHBOARD_ENDPOINT")), host="127.0.0.1", port=8765
    )
