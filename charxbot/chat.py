"""대화 엔진: 캐릭터 카드 + 채널 기억 + 새 메시지 → 답변."""
from __future__ import annotations

import asyncio
import logging
from typing import Callable

import aiohttp

from . import prompt
from .charx import Character
from .config import Settings
from .llm import LLMClient, LLMHTTPError
from .store import HistoryStore
from .textutil import SPEAKER_PREFIX, format_user_turn, strip_asset_tags, time_context, truncate

log = logging.getLogger("charxbot.chat")

CONTINUE_NUDGE = "(방금 쓴 네 답변의 바로 뒤를 이어서 써 줘. 앞의 내용을 반복하지 말고, 이어질 부분만 같은 문체로 쓴다.)"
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
        # 채널별 설정(온도, 최대 토큰, 로어북 끄기 등)을 돌려주는 함수. 봇이 연결한다. 기본은 설정 없음.
        self.conf_for: Callable[[int | str], dict] = lambda channel_id: {}
        self.last_stats: dict[int | str, dict] = {}  # 채널별 마지막 요청의 토큰 수·속도

    def main_prompt(self) -> str:
        """모든 캐릭터에 공통인 문체·규칙 지시. 매번 읽어서 봇을 끄지 않고도 고칠 수 있다. 없으면 빈 문자열(기본 지시를 쓴다)."""
        try:
            return self.s.main_prompt_file.read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    def conf(self, channel_id: int | str | None) -> dict:
        return self.conf_for(channel_id) if channel_id is not None else {}

    def dynamic_prompt(self, c: Character, owner: str, scan_text: str, channel_id: int | str | None = None) -> str:
        """이번 대화에서 켜진 로어북 항목과(선택) 시간대. 대화마다 달라진다. 채널 설정으로 로어북을 끄거나 항목을 뺄 수 있다."""
        conf = self.conf(channel_id)
        return prompt.build_dynamic(c, owner, scan_text, self.s.lore_char_budget,
                                    time_context() if self.s.inject_time else "",
                                    enabled=conf.get("lore", True), off=frozenset(conf.get("lore_off", ())))

    def system_prompt(self, c: Character, owner: str, scan_text: str, multi_user: bool = False, note: str = "",
                      channel_id: int | str | None = None) -> str:
        """맨 앞 system. LORE_POSITION=system이면 로어북도 여기에 붙고, end(기본)이면 대화 끝 system 메시지로 따로 간다."""
        persona = prompt.build_persona(c, owner, self.s.persona_char_budget, self.main_prompt(), multi_user, note)
        extra = self.dynamic_prompt(c, owner, scan_text, channel_id) if self.s.lore_position == "system" else ""
        return "\n\n".join(p for p in (persona, extra) if p)

    async def opening(self, c: Character, owner: str, choice: int | None = None) -> str:
        """채널을 열 때 올릴 첫 인사. choice가 있으면 greeting_options의 그 번째 인사. 카드에 first_mes가 있으면 그대로, 없으면 모델이 짧은 첫 장면을 쓴다."""
        if choice is not None:
            options = prompt.greeting_options(c, owner)
            if 0 <= choice < len(options):
                return options[choice]
        text = prompt.greeting(c, owner)
        if text:
            return text
        ask = [{"role": "user", "content": f"({c.name}이(가) 이 대화를 처음 여는 인사나 짧은 장면을 써 줘. 3문장 이내.)"}]
        try:
            text = await self.llm.chat(self.system_prompt(c, owner, ""), ask, max_tokens=300)
        except (LLMHTTPError, aiohttp.ClientError, asyncio.TimeoutError) as e:
            log.warning("첫 인사 생성 실패: %r", e)
            text = ""
        return strip_asset_tags(text) or f"…{c.name}이(가) 당신을 바라봅니다."

    def build_request(self, channel_id: int | str, c: Character, owner: str, speaker: str, text: str,
                      speaker_is_owner: bool = False, note: str = "") -> tuple[str, str, list[dict], str]:
        """모델에 보낼 요청을 조립한다(호출은 하지 않는다). (기억에 저장할 사용자 턴, system, messages, 마지막 user 내용)."""
        user_turn = format_user_turn(speaker, truncate(text, self.s.max_input_chars), labeled=not speaker_is_owner)
        hist = self.histories.get(channel_id)
        multi = not speaker_is_owner or any(m["content"].startswith(SPEAKER_PREFIX) for m in hist)
        depth = c.lore_scan_depth or self.s.lore_scan_messages  # 카드가 정한 스캔 깊이가 우선
        scan = "\n".join([*(m["content"] for m in hist[-depth:]), text])
        system = self.system_prompt(c, owner, scan, multi, note, channel_id)
        post = prompt.post_history(c, owner)
        sent = f"{user_turn}\n\n(캐릭터 지침: {post})" if post else user_turn
        messages = [*self.recent_history(channel_id, hist), {"role": "user", "content": sent}]
        if self.s.lore_position == "end":
            # Risu의 `@@depth 0`처럼 로어북을 생성 직전(마지막 메시지)에 둔다. 맨 앞 system에 묻어 두면 모델이 훨씬 덜 쓴다.
            lore = self.dynamic_prompt(c, owner, scan, channel_id)
            if lore:
                messages.append({"role": "system", "content": lore})
        return user_turn, system, messages, sent

    async def reply(self, channel_id: int | str, c: Character, owner: str, speaker: str,
                    text: str, speaker_is_owner: bool = False, note: str = "",
                    max_tokens: int | None = None, on_delta: Callable[[str], None] | None = None) -> tuple[str | None, str | None]:
        """(답변, None) 또는 (None, 사용자에게 보여줄 오류 안내). 성공하면 이번 주고받음을 기억에 저장한다.

        채널을 만든 사람({{user}})의 말은 표시 없이 그대로 보내고, 다른 사람의 말에만 `(말하는 사람: 이름)`을 붙인다.
        다른 사람이 한 번이라도 말했으면 그때부터 프롬프트에 화자 표시 안내를 넣는다."""
        user_turn, system, messages, sent = self.build_request(channel_id, c, owner, speaker, text, speaker_is_owner, note)
        hist = self.histories.get(channel_id)
        try:
            out = await self._ask(system, messages, max_tokens, channel_id, on_delta)
        except LLMHTTPError as e:
            log.warning("LLM HTTP 오류: %s", e)
            if e.context_overflow and hist:
                self.histories.delete(channel_id)  # 기억이 너무 길면 비우고 현재 메시지만으로 한 번 더 시도
                try:
                    tail = [m for m in messages[-1:] if m["role"] == "system"]  # 끝에 붙은 로어북은 유지
                    out = await self._ask(system, [{"role": "user", "content": sent}, *tail], max_tokens, channel_id, on_delta)
                except (LLMHTTPError, aiohttp.ClientError, asyncio.TimeoutError) as e2:
                    log.warning("재시도도 실패: %r", e2)
                    return None, "모델 서버가 오류를 냈어요. 잠시 후 다시 시도해 주세요." + self.backend_hint(channel_id)
            elif e.context_overflow:
                return None, "캐릭터 설정이나 메시지가 너무 길어서 처리하지 못했어요. 메시지를 줄이거나 PERSONA_CHAR_BUDGET을 낮춰 주세요."
            else:
                return None, "모델 서버가 오류를 냈어요. 잠시 후 다시 시도해 주세요." + self.backend_hint(channel_id)
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            log.warning("LLM 연결 실패: %r", e)
            return None, "지금 모델 서버에 연결할 수 없어요. 잠시 후 다시 시도해 주세요." + self.backend_hint(channel_id)
        out = strip_asset_tags(out)  # 카드가 시키는 감정 이미지 표식(<이름|감정>)은 디스코드에서 쓸 수 없어 지운다
        if not out:
            return None, "빈 응답이 왔어요. 다시 말해 주세요."
        self.histories.append(channel_id, {"role": "user", "content": user_turn}, {"role": "assistant", "content": out})
        return out, None

    async def regenerate(self, channel_id: int | str, c: Character, owner: str, speaker: str, text: str,
                         speaker_is_owner: bool = False, note: str = "",
                         on_delta: Callable[[str], None] | None = None) -> tuple[str | None, str | None]:
        """마지막 주고받음(사용자 입력 → 답변)을 지우고 같은 입력으로 답변을 다시 만든다. 실패하면 기억을 원래대로 돌려 놓는다.
        (새 답변, None) 또는 (None, 사용자에게 보여 줄 오류 안내)."""
        hist = self.histories.get(channel_id)
        if len(hist) < 2 or hist[-1]["role"] != "assistant" or hist[-2]["role"] != "user":
            return None, "다시 만들 답변이 없어요."
        saved = self.histories.drop_last(channel_id, 2)
        try:
            out, err = await self.reply(channel_id, c, owner, speaker, text, speaker_is_owner, note, on_delta=on_delta)
        except BaseException:  # 중지(취소)돼도 지웠던 기억을 되돌려 놓는다
            self.histories.append(channel_id, *saved)
            raise
        if err:
            self.histories.append(channel_id, *saved)
        return out, err

    async def continue_reply(self, channel_id: int | str, c: Character, owner: str, note: str = "",
                             on_delta: Callable[[str], None] | None = None) -> tuple[str | None, str | None]:
        """마지막 답변 뒤를 이어 쓴다. 이어 쓰라는 지시는 기억에 남기지 않고, 새로 나온 부분만 돌려준다."""
        hist = self.histories.get(channel_id)
        if not hist or hist[-1]["role"] != "assistant":
            return None, "이어 쓸 답변이 없어요."
        depth = c.lore_scan_depth or self.s.lore_scan_messages
        scan = "\n".join(m["content"] for m in hist[-depth:])
        multi = any(m["content"].startswith(SPEAKER_PREFIX) for m in hist)
        system = self.system_prompt(c, owner, scan, multi, note, channel_id)
        messages = [*self.recent_history(channel_id, hist), {"role": "user", "content": CONTINUE_NUDGE}]
        if self.s.lore_position == "end":
            lore = self.dynamic_prompt(c, owner, scan, channel_id)
            if lore:
                messages.append({"role": "system", "content": lore})
        try:
            out = await self._ask(system, messages, None, channel_id, on_delta)
        except LLMHTTPError as e:
            log.warning("이어쓰기 LLM HTTP 오류: %s", e)
            return None, ("캐릭터 설정이나 대화가 너무 길어서 이어 쓰지 못했어요." if e.context_overflow
                          else "모델 서버가 오류를 냈어요. 잠시 후 다시 시도해 주세요." + self.backend_hint(channel_id))
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            log.warning("이어쓰기 LLM 연결 실패: %r", e)
            return None, "지금 모델 서버에 연결할 수 없어요. 잠시 후 다시 시도해 주세요." + self.backend_hint(channel_id)
        out = strip_asset_tags(out)
        return (out, None) if out else (None, "이어 쓸 내용이 나오지 않았어요.")

    def backend_hint(self, channel_id: int | str) -> str:
        """채널이 로컬이 아닌 모델(CLI 브리지)을 쓰는 중이면 오류 안내 끝에 붙일 말."""
        name = self.conf(channel_id).get("backend")
        if not name or name == "local":
            return ""
        label = self.s.backends().get(name, {}).get("label", name)
        return f" (지금 모델: {label} — `/캐릭터 모델`에서 로컬로 바꿀 수 있어요)"

    def recent_history(self, channel_id: int | str, hist: list[dict]) -> list[dict]:
        """모델에 보낼 최근 대화: 최근 history_turns번만, 채널 설정의 글자 수 예산 안에서(항상 user 턴으로 시작)."""
        budget = self.conf(channel_id).get("history_chars") or self.s.history_char_budget
        return fit_history(hist[-self.s.history_turns * 2:], budget)

    async def _ask(self, system: str, messages: list[dict], max_tokens: int | None = None,
                   channel_id: int | str | None = None, on_delta: Callable[[str], None] | None = None) -> str:
        """채널 설정(온도·top_p·top_k·최대 토큰)을 얹어 모델을 부르고, 토큰 수·속도를 채널별로 기억해 둔다."""
        conf = self.conf(channel_id)
        kw = {k: conf[k] for k in ("temperature", "top_p", "top_k") if k in conf}
        limit = max_tokens or conf.get("max_tokens")
        if limit:
            kw["max_tokens"] = limit
        if conf.get("backend"):
            kw["backend"] = conf["backend"]
        if on_delta is not None:
            kw["on_delta"] = on_delta
        out = await self.llm.chat(system, messages, **kw)
        stats = getattr(out, "stats", None)
        if stats and channel_id is not None:
            self.last_stats[channel_id] = stats
        return out

