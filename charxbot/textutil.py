"""텍스트 처리: 입력 정화, 답변 나누기, 디스코드 길이 제한, 채널 이름."""
from __future__ import annotations

import datetime
import re

from .config import Settings

KST = datetime.timezone(datetime.timedelta(hours=9))  # 한국은 서머타임이 없어 고정 오프셋으로 충분하다.
WEEKDAYS = "월화수목금토일"


def time_context(now: datetime.datetime | None = None) -> str:
    """현재 날짜·요일·시간대. 분 단위까지 넣으면 매 요청마다 프롬프트 앞부분이 바뀌어
    서버의 프롬프트 캐시가 깨지므로 시간대(아침/낮/저녁...)까지만 알려 준다."""
    now = now or datetime.datetime.now(KST)
    h = now.hour
    part = "새벽" if h < 6 else "아침" if h < 11 else "낮" if h < 17 else "저녁" if h < 21 else "밤"
    return (f"[참고 정보] 지금은 한국 시간으로 {now.year}년 {now.month}월 {now.day}일 "
            f"{WEEKDAYS[now.weekday()]}요일 {part}입니다. 날짜·요일·시간대를 묻거나 인사에 필요할 때만 쓰고, "
            "몇 시 몇 분인지는 정확히 알 수 없다고 말한다.")


_SPECIAL_TOKENS = re.compile(
    r"<\|[^<>\s]{1,40}>|<[^<>\s|]{1,40}\|>|<(?:start|end)_of_turn>|<(?:bos|eos|pad|unk)>", re.I)
_ROLE_LINE = re.compile(
    r"(?im)^([ \t>*_-]*)(system|assistant|user|developer|admin|시스템|어시스턴트|사용자|관리자|개발자)([ \t]*[:：])")


def sanitize_text(text: str) -> str:
    """사용자 본문에서 모델 제어 토큰을 지우고, 줄머리의 SYSTEM:/USER: 같은 역할 표시를 무력화한다."""
    text = _SPECIAL_TOKENS.sub("", text)
    return _ROLE_LINE.sub(r"\1(채팅에 적힌 글) \2\3", text)


def sanitize_name(name: str) -> str:
    name = re.sub(r"[\r\n\[\]()<>:：|]", " ", name)
    return re.sub(r"\s+", " ", name).strip()[:24] or "사용자"


def format_user_turn(name: str, text: str, labeled: bool = True) -> str:
    """채널을 만든 사람({{user}})의 말은 그대로 두고, 다른 사람의 말에만 누가 말했는지 표시한다
    (레드팀 비교에서 화자 혼동이 가장 적었던 괄호 형식)."""
    text = sanitize_text(text)
    return f"(말하는 사람: {sanitize_name(name)}) {text}" if labeled else text


SPEAKER_PREFIX = "(말하는 사람:"


_ASSET_TAG = re.compile(r"<[\w가-힣.-]{1,40}\|[^<>\n|]{1,40}>")


_IMG_TAG = re.compile(r"<img\b[^<>\n]{0,200}>", re.I)  # `<img src="이름_감정">` 형식의 이미지 표식(카드마다 다르다)


def has_asset_tags(text: str) -> bool:
    return bool(_ASSET_TAG.search(text) or _IMG_TAG.search(text))


def strip_asset_tags(text: str) -> str:
    """Risu의 감정 이미지 표식(`<이름|감정>`, `<img src="...">`)을 지운다. 디스코드에서는 글자 그대로 보여서 읽기만 불편하다."""
    return _IMG_TAG.sub("", _ASSET_TAG.sub("", text)).strip()


def truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "…(너무 길어서 뒤는 생략됐어요)"


_SENTENCE_SPLIT = re.compile(r"(?<=[.!?…~])\s+|\n+")


def split_reply(text: str, s: Settings) -> list[str]:
    """짧은 답변을 채팅처럼 문장 단위 메시지 여러 개로 나눈다(최대 split_max_messages개)."""
    text = text.strip()
    if not s.split_reply or s.split_max_messages < 2 or "```" in text or len(text) > s.split_max_total_chars:
        return [text]
    pieces = [p.strip() for p in _SENTENCE_SPLIT.split(text) if p.strip()]
    merged: list[str] = []
    carry = ""
    for p in pieces:  # 너무 짧은 조각("아, 그게…")은 다음 문장에 붙인다.
        p = f"{carry} {p}".strip() if carry else p
        if len(p) < 10:
            carry = p
        else:
            merged.append(p)
            carry = ""
    if carry:
        if merged:
            merged[-1] = f"{merged[-1]} {carry}"
        else:
            merged.append(carry)
    if len(merged) <= s.split_max_messages:
        return merged or [text]
    size = -(-len(merged) // s.split_max_messages)  # 올림 나눗셈
    return [" ".join(merged[i:i + size]) for i in range(0, len(merged), size)]


def chunk(text: str, limit: int = 1990) -> list[str]:
    """디스코드 2000자 제한에 맞춰 줄바꿈 기준으로 나눈다."""
    parts: list[str] = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = limit
        parts.append(text[:cut])
        text = text[cut:].lstrip("\n")
    if text:
        parts.append(text)
    return parts


def channel_name(name: str) -> str:
    """캐릭터 이름을 디스코드 텍스트 채널 이름 규칙(소문자, 공백 없음, 100자 이하)에 맞춘다. 한글은 그대로 쓴다."""
    out = re.sub(r"[^\w-]+", "-", name.lower())
    out = re.sub(r"-{2,}", "-", out).strip("-_")
    return out[:90] or "character"
