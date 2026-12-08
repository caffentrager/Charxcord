"""llama-server(OpenAI 호환 /v1/chat/completions) 호출."""
from __future__ import annotations

import json
import time
from typing import Callable

import aiohttp

from .config import Settings
from .debuglog import LLMLog


class LLMHTTPError(Exception):
    """모델 서버가 HTTP 오류를 돌려준 경우(연결 자체 실패와 구분한다)."""

    def __init__(self, status: int, body: str) -> None:
        super().__init__(f"HTTP {status}: {body[:200]}")
        self.status, self.body = status, body

    @property
    def context_overflow(self) -> bool:
        low = self.body.lower()
        return self.status == 400 and ("context" in low or "exceed" in low)


class Reply(str):
    """모델 답변 텍스트(str)에 이번 요청의 토큰 수·속도(stats)를 덧붙인 것. 일반 문자열처럼 쓰면 된다."""

    stats: dict | None = None

    def __new__(cls, text: str, stats: dict | None = None):
        obj = super().__new__(cls, text)
        obj.stats = stats
        return obj


async def read_stream(resp, on_delta: Callable[[str], None], t0: float) -> tuple[str, dict, float | None]:
    """OpenAI 호환 SSE 응답을 읽는다. (전체 글, usage·timings가 든 dict, 첫 토큰까지 걸린 초)."""
    text, meta, first = "", {}, None
    async for raw in resp.content:
        line = raw.decode("utf-8", "replace").strip()
        if not line.startswith("data:"):
            continue
        body = line[5:].strip()
        if body == "[DONE]":
            break
        try:
            chunk = json.loads(body)
        except ValueError:
            continue
        if not isinstance(chunk, dict):
            continue
        for key in ("usage", "timings", "model"):
            if chunk.get(key):
                meta[key] = chunk[key]
        choices = chunk.get("choices")
        delta = (choices[0].get("delta") or {}).get("content") if isinstance(choices, list) and choices else None
        if isinstance(delta, str) and delta:
            if first is None:
                first = time.monotonic() - t0
            text += delta
            on_delta(text)
    return text, meta, first


def request_stats(data: dict, model: str, seconds: float, first_token: float | None = None) -> dict:
    """llama-server 응답의 usage·timings에서 토큰 수와 속도를 뽑는다(없는 값은 None)."""
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    timings = data.get("timings") if isinstance(data.get("timings"), dict) else {}

    def num(v):
        return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None
    return {"model": data.get("model") if isinstance(data.get("model"), str) else model,
            "prompt_tokens": num(usage.get("prompt_tokens")), "completion_tokens": num(usage.get("completion_tokens")),
            "tokens_per_second": num(timings.get("predicted_per_second")), "prompt_per_second": num(timings.get("prompt_per_second")),
            "seconds": round(seconds, 2), "first_token": None if first_token is None else round(first_token, 2)}


class LLMClient:
    def __init__(self, settings: Settings) -> None:
        self.s = settings
        self.session: aiohttp.ClientSession | None = None
        self.log = LLMLog(settings.data_dir / "llm_log") if settings.llm_log else None

    async def start(self) -> None:
        if self.session is None:
            self.session = aiohttp.ClientSession()

    async def close(self) -> None:
        if self.session:
            await self.session.close()
            self.session = None

    @property
    def base_url(self) -> str:
        return self.s.llm_url.rsplit("/v1/", 1)[0]

    async def chat(self, system: str, messages: list[dict], *, max_tokens: int | None = None,
                   temperature: float | None = None, top_p: float | None = None, top_k: int | None = None,
                   timeout: float = 120, backend: str | None = None,
                   on_delta: Callable[[str], None] | None = None) -> "Reply":
        """모델을 한 번 부른다. backend가 있으면 그 경로(로컬이 아닌 CLI 브리지 등)로, 모르는 이름이면 로컬로 보낸다.
        on_delta를 주면 스트리밍으로 받으면서 그때까지 나온 글 전체를 on_delta(글)로 알려 준다(첫 토큰 시간도 잰다)."""
        await self.start()
        route = self.s.backends().get(backend or "local") or self.s.backends()["local"]
        if route["key"]:
            headers = {"Authorization": f"Bearer {route['key']}"}  # 키는 요청 머리글에만 쓰고 기록하지 않는다
        else:
            headers = {}
        if route["url"] != self.s.llm_url:
            timeout = max(timeout, 200)  # CLI는 요청마다 프로세스를 띄워서 로컬 서버보다 느리다
        payload = {
            "model": route["model"],
            "messages": [{"role": "system", "content": system}, *messages],
            "max_tokens": max_tokens or self.s.max_tokens,
            "temperature": self.s.temperature if temperature is None else temperature,
            "top_p": self.s.top_p if top_p is None else top_p,
            "top_k": self.s.top_k if top_k is None else top_k,
            "stream": on_delta is not None,
        }
        if on_delta is not None:
            payload["stream_options"] = {"include_usage": True}
        first_token: float | None = None
        t0 = time.monotonic()
        try:
            async with self.session.post(route["url"], json=payload, headers=headers,
                                         timeout=aiohttp.ClientTimeout(total=timeout)) as r:
                if r.status >= 400:
                    raise LLMHTTPError(r.status, await r.text())
                if on_delta is None:
                    data = await r.json()
                    out = (data["choices"][0]["message"].get("content") or "").strip()
                else:
                    text, data, first_token = await read_stream(r, on_delta, t0)
                    out = text.strip()
        except Exception as e:  # noqa: BLE001  기록만 남기고 그대로 다시 던진다
            if self.log:
                self.log.record(payload, elapsed=time.monotonic() - t0, error=f"{type(e).__name__}: {e}"[:300])
            raise
        if self.log:
            self.log.record(payload, output=out, elapsed=time.monotonic() - t0,
                            usage=data.get("usage"))
        return Reply(out, request_stats(data, route["model"], time.monotonic() - t0, first_token))
