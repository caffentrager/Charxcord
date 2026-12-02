"""대화 엔진: 캐릭터 카드 + 채널 기억 + 새 메시지 → 답변."""
from __future__ import annotations

import asyncio
import logging

import aiohttp

from . import prompt
from .charx import Character
from .config import Settings
from .llm import LLMClient, LLMHTTPError
from .store import HistoryStore
from .textutil import format_user_turn, time_context, truncate

log = logging.getLogger("charxbot.chat")

SCENE_START = "(대화 시작)"  # 기억이 캐릭터의 인사로 시작할 때 앞에 붙이는 자리표시 사용자 턴. 채팅 템플릿이 user로 시작하길 요구한다.


def fit_history(hist: list[dict], budget: int) -> list[dict]:
    """최근 대화부터 글자 수 예산 안에서만 남기고, 항상 user 턴으로 시작하게 맞춘다."""
    kept: list[dict] = []
    used = 0
    for msg in reversed(hist):
        used += len(msg["content"])
        if used > budget:
            break
        kept.append(msg)
    kept.reverse()
    if kept and kept[0]["role"] != "user":
        kept.insert(0, {"role": "user", "content": SCENE_START})
    return kept


class ChatEngine:
    def __init__(self, settings: Settings, llm: LLMClient, histories: HistoryStore) -> None:
        self.s, self.llm, self.histories = settings, llm, histories

    def system_prompt(self, c: Character, owner: str, scan_text: str) -> str:
        persona = prompt.build_persona(c, owner, self.s.persona_char_budget)
        extra = prompt.build_dynamic(c, owner, scan_text, self.s.lore_char_budget,
                                     time_context() if self.s.inject_time else "")
        return "\n\n".join(p for p in (persona, extra) if p)

    async def opening(self, c: Character, owner: str) -> str:
        """채널을 열 때 올릴 첫 인사. 카드에 first_mes가 있으면 그대로, 없으면 모델이 짧은 첫 장면을 쓴다."""
        text = prompt.greeting(c, owner)
        if text:
            return text
        ask = [{"role": "user", "content": f"({c.name}이(가) 이 대화를 처음 여는 인사나 짧은 장면을 써 줘. 3문장 이내.)"}]
        try:
            text = await self.llm.chat(self.system_prompt(c, owner, ""), ask, max_tokens=300)
        except (LLMHTTPError, aiohttp.ClientError, asyncio.TimeoutError) as e:
            log.warning("첫 인사 생성 실패: %r", e)
            text = ""
        return text or f"…{c.name}이(가) 당신을 바라봅니다."

    async def reply(self, channel_id: int, c: Character, owner: str, speaker: str,
                    text: str) -> tuple[str | None, str | None]:
        """(답변, None) 또는 (None, 사용자에게 보여줄 오류 안내). 성공하면 이번 주고받음을 기억에 저장한다."""
        user_turn = format_user_turn(speaker, truncate(text, self.s.max_input_chars))
        hist = self.histories.get(channel_id)
        scan = "\n".join([*(m["content"] for m in hist[-self.s.lore_scan_messages:]), text])
        system = self.system_prompt(c, owner, scan)
        post = prompt.post_history(c, owner)
        sent = f"{user_turn}\n\n(캐릭터 지침: {post})" if post else user_turn
        try:
            out = await self._ask(system, [*fit_history(hist, self.s.history_char_budget), {"role": "user", "content": sent}])
        except LLMHTTPError as e:
            log.warning("LLM HTTP 오류: %s", e)
            if e.context_overflow and hist:
                self.histories.delete(channel_id)  # 기억이 너무 길면 비우고 현재 메시지만으로 한 번 더 시도
                try:
                    out = await self._ask(system, [{"role": "user", "content": sent}])
                except (LLMHTTPError, aiohttp.ClientError, asyncio.TimeoutError) as e2:
                    log.warning("재시도도 실패: %r", e2)
                    return None, "모델 서버가 오류를 냈어요. 잠시 후 다시 시도해 주세요."
            elif e.context_overflow:
                return None, "캐릭터 설정이나 메시지가 너무 길어서 처리하지 못했어요. 메시지를 줄이거나 PERSONA_CHAR_BUDGET을 낮춰 주세요."
            else:
                return None, "모델 서버가 오류를 냈어요. 잠시 후 다시 시도해 주세요."
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            log.warning("LLM 연결 실패: %r", e)
            return None, "지금 모델 서버에 연결할 수 없어요. 잠시 후 다시 시도해 주세요."
        if not out:
            return None, "빈 응답이 왔어요. 다시 말해 주세요."
        self.histories.append(channel_id, {"role": "user", "content": user_turn}, {"role": "assistant", "content": out})
        return out, None

    async def _ask(self, system: str, messages: list[dict]) -> str:
        return await self.llm.chat(system, messages)
