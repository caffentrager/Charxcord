"""llama-server(OpenAI 호환 /v1/chat/completions) 호출."""
from __future__ import annotations

import time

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
        return self.s.llm_url.split("/v1/")[0]

    async def chat(self, system: str, messages: list[dict], *, max_tokens: int | None = None,
                   temperature: float | None = None, timeout: float = 120) -> str:
        await self.start()
        payload = {
            "model": self.s.llm_model,
            "messages": [{"role": "system", "content": system}, *messages],
            "max_tokens": max_tokens or self.s.max_tokens,
            "temperature": self.s.temperature if temperature is None else temperature,
            "top_p": self.s.top_p,
            "top_k": self.s.top_k,
            "stream": False,
        }
        t0 = time.monotonic()
        try:
            async with self.session.post(self.s.llm_url, json=payload,
                                         timeout=aiohttp.ClientTimeout(total=timeout)) as r:
                if r.status >= 400:
                    raise LLMHTTPError(r.status, await r.text())
                data = await r.json()
            out = (data["choices"][0]["message"].get("content") or "").strip()
        except Exception as e:  # noqa: BLE001  기록만 남기고 그대로 다시 던진다
            if self.log:
                self.log.record(payload, elapsed=time.monotonic() - t0, error=f"{type(e).__name__}: {e}"[:300])
            raise
        if self.log:
            self.log.record(payload, output=out, elapsed=time.monotonic() - t0,
                            usage=data.get("usage"))
        return out
