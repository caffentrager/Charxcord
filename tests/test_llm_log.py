import asyncio
import json

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from charxbot.config import Settings
from charxbot.llm import LLMClient, LLMHTTPError


async def _with_server(handler, fn):
    app = web.Application()
    app.router.add_post("/v1/chat/completions", handler)
    async with TestServer(app) as srv:
        return await fn(f"http://127.0.0.1:{srv.port}/v1/chat/completions")


def test_exact_payload_and_output_are_logged(tmp_path):
    seen = {}

    async def handler(request):
        seen["body"] = await request.json()
        return web.json_response({"choices": [{"message": {"content": "응답입니다"}}], "usage": {"completion_tokens": 3}})

    async def go(url):
        llm = LLMClient(Settings(data_dir=tmp_path, llm_url=url, llm_log=True, max_tokens=2048))
        try:
            return await llm.chat("시스템", [{"role": "user", "content": "누워봐"}])
        finally:
            await llm.close()

    assert asyncio.run(_with_server(handler, go)) == "응답입니다"
    entry = json.loads(next((tmp_path / "llm_log").glob("*.jsonl")).read_text(encoding="utf-8").splitlines()[-1])
    assert entry["payload"] == seen["body"]  # 서버가 받은 JSON과 기록이 정확히 같다
    assert entry["payload"]["max_tokens"] == 2048 and entry["output"] == "응답입니다" and entry["usage"] == {"completion_tokens": 3}
    last = (tmp_path / "llm_log" / "last.txt").read_text(encoding="utf-8")
    assert "--- [system]" in last and "--- [user]" in last and "누워봐" in last and "=== OUTPUT" in last and "응답입니다" in last


def test_http_errors_are_logged_and_still_raised(tmp_path):
    async def handler(request):
        return web.Response(status=500, text="boom")

    async def go(url):
        llm = LLMClient(Settings(data_dir=tmp_path, llm_url=url, llm_log=True))
        try:
            await llm.chat("s", [{"role": "user", "content": "u"}])
        finally:
            await llm.close()

    with pytest.raises(LLMHTTPError):
        asyncio.run(_with_server(handler, go))
    assert "오류: LLMHTTPError" in (tmp_path / "llm_log" / "last.txt").read_text(encoding="utf-8")


def test_logging_is_off_by_default(tmp_path):
    async def handler(request):
        return web.json_response({"choices": [{"message": {"content": "x"}}]})

    async def go(url):
        llm = LLMClient(Settings(data_dir=tmp_path, llm_url=url))
        try:
            await llm.chat("s", [{"role": "user", "content": "u"}])
        finally:
            await llm.close()

    asyncio.run(_with_server(handler, go))
    assert not (tmp_path / "llm_log").exists()
