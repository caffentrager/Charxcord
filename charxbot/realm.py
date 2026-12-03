"""RisuRealm(realm.risuai.net)에서 charx를 받아오기.

디스코드에는 올릴 수 있는 파일 크기 제한이 있어서, 메인 채널에 Realm 캐릭터 주소를 붙여 넣으면 봇이 직접 내려받는다.
주소는 `https://realm.risuai.net/character/<UUID>` 형식만 받는다. 내려받는 곳은 항상 우리가 만든 고정 주소
(`https://realm.risuai.net/api/v1/download/charx-v3/<UUID>`)라서, 메시지에 적힌 다른 호스트로는 요청이 가지 않는다(SSRF 방지).
리다이렉트는 따라가지 않고, 받는 도중 크기 한도를 넘으면 중단한다. 받은 파일은 다른 charx와 똑같이 메모리에서 파싱한다.
"""
from __future__ import annotations

import asyncio
import re
from typing import Awaitable, Callable

import aiohttp

from .charx import CharxError

HOST = "realm.risuai.net"
_ID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_URL = re.compile(rf"https://{re.escape(HOST)}/character/({_ID})(?![0-9a-f-])", re.I)
MAX_PER_MESSAGE = 4
USER_AGENT = "Charxcord/1.0"
TIMEOUT = aiohttp.ClientTimeout(total=180, connect=15)


def find_ids(text: str) -> list[str]:
    """메시지에서 Realm 캐릭터 주소를 찾아 UUID(소문자) 목록으로. 중복은 빼고 순서를 지키며 MAX_PER_MESSAGE개까지."""
    seen: list[str] = []
    for m in _URL.finditer(text or ""):
        cid = m.group(1).lower()
        if cid not in seen:
            seen.append(cid)
    return seen[:MAX_PER_MESSAGE]


def download_url(card_id: str) -> str:
    assert re.fullmatch(_ID, card_id), card_id  # find_ids를 거친 값만 온다
    return f"https://{HOST}/api/v1/download/charx-v3/{card_id}"


async def download(session: aiohttp.ClientSession, card_id: str, max_bytes: int) -> bytes:
    """Realm에서 charx를 받는다. 실패하면 사용자에게 보여 줘도 되는 CharxError."""
    try:
        async with session.get(download_url(card_id), allow_redirects=False, timeout=TIMEOUT,
                               headers={"User-Agent": USER_AGENT, "Accept": "*/*"}) as r:
            if r.status in (403, 404):  # 없는 ID도 403으로 온다
                raise CharxError("Realm에서 그 캐릭터를 받을 수 없어요. 주소가 틀렸거나 지워진·비공개 카드일 수 있어요.")
            if 300 <= r.status < 400:
                raise CharxError("Realm이 다른 곳으로 넘기려 해서 받지 않았어요.")
            if r.status != 200:
                raise CharxError(f"Realm에서 받지 못했어요. (HTTP {r.status})")
            if r.content_length and r.content_length > max_bytes:
                raise CharxError(f"카드가 너무 커요. (최대 {max_bytes // (1024 * 1024)}MB)")
            buf = bytearray()
            async for part in r.content.iter_chunked(1 << 20):
                buf += part
                if len(buf) > max_bytes:
                    raise CharxError(f"카드가 너무 커요. (최대 {max_bytes // (1024 * 1024)}MB)")
            return bytes(buf)
    except asyncio.TimeoutError:
        raise CharxError("Realm에서 받는 데 너무 오래 걸려서 멈췄어요. 잠시 후 다시 시도해 주세요.") from None
    except aiohttp.ClientError:
        raise CharxError("Realm에 연결하지 못했어요. 잠시 후 다시 시도해 주세요.") from None


class RealmSource:
    """디스코드 첨부 파일처럼 쓰는 Realm 카드: `.filename`, `.size`, `await .read()`."""

    def __init__(self, card_id: str, get_session: Callable[[], Awaitable[aiohttp.ClientSession]], max_bytes: int) -> None:
        self.card_id, self._get_session, self.max_bytes = card_id, get_session, max_bytes
        self.filename = f"Realm {card_id[:8]}"
        self.size = 0  # 받기 전에는 모른다. 한도는 내려받는 동안 지킨다

    async def read(self) -> bytes:
        return await download(await self._get_session(), self.card_id, self.max_bytes)
