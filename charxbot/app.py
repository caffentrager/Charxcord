"""디스코드 봇 본체: 메인 채널의 charx 업로드 → 캐릭터 채널 생성, 캐릭터 채널 대화."""
from __future__ import annotations

import asyncio
import logging
import sys
import time
from collections import defaultdict

import aiohttp
import discord
from discord import app_commands

from . import charx
from .charx import Character, CharxError
from .chat import ChatEngine
from .commands import register_commands
from .config import ROOT, Settings, load_env
from .llm import LLMClient
from .store import Bindings, HistoryStore, Library
from .textutil import channel_name, chunk, sanitize_name, split_reply

log = logging.getLogger("charxbot")
NO_MENTIONS = discord.AllowedMentions.none()  # 모델이 @everyone 등을 만들어도 핑이 가지 않게


class Bot(discord.Client):
    def __init__(self, settings: Settings, llm: LLMClient | None = None) -> None:
        intents = discord.Intents.default()
        intents.message_content = True  # 개발자 포털에서도 켜야 함
        super().__init__(intents=intents)
        self.s = settings
        self.llm = llm or LLMClient(settings)
        self.library = Library(settings.data_dir)
        self.bindings = Bindings(settings.data_dir)
        self.histories = HistoryStore(settings.data_dir, settings.history_turns * 2)
        self.engine = ChatEngine(settings, self.llm, self.histories)
        self.locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._last_upload: dict[int, float] = {}
        self.started = time.monotonic()
        self.tree = app_commands.CommandTree(self)
        register_commands(self)

    # ---- 조회 ----
    def main_channels(self) -> set[int]:
        """charx를 올리는 메인 채널: .env의 MAIN_CHANNEL_IDS + /메인채널 설정으로 추가한 채널."""
        return set(self.s.main_channel_ids) | self.bindings.main_channels()

    def character_of(self, channel_id: int) -> tuple[dict, Character] | None:
        rec = self.bindings.get(channel_id)
        char = self.library.get(rec["character"]) if rec else None
        return (rec, char) if rec and char else None

    def forget_channel(self, channel_id: int) -> None:
        """채널이 지워졌을 때 연결과 대화 기억을 정리하고, 아무도 안 쓰는 캐릭터 파일도 지운다."""
        rec = self.bindings.unbind(channel_id)
        self.histories.delete(channel_id)
        if rec and not self.bindings.uses(rec["character"]):
            self.library.remove(rec["character"])

    # ---- 생명주기 ----
    async def setup_hook(self) -> None:
        await self.llm.start()
        try:
            await self.tree.sync()
        except discord.HTTPException as e:  # 명령 등록이 거부돼도 대화 기능은 켜 둔다
            log.error("슬래시 명령 동기화 실패(대화는 계속 동작): %s", e)

    async def close(self) -> None:
        await self.llm.close()
        await super().close()

    async def on_ready(self) -> None:
        log.info("로그인: %s (id=%s) · 메인 채널 %d개 · 캐릭터 채널 %d개",
                 self.user, self.user.id, len(self.main_channels()), len(self.bindings.data["channels"]))

    async def on_guild_channel_delete(self, channel) -> None:
        if self.bindings.get(channel.id):
            self.forget_channel(channel.id)
        if channel.id in self.bindings.main_channels():
            self.bindings.remove_main(channel.id)

    # ---- 메시지 ----
    async def on_message(self, m: discord.Message) -> None:
        if m.author.bot or m.guild is None:
            return
        try:
            if self.bindings.get(m.channel.id):
                await self.handle_chat(m)
            elif m.channel.id in self.main_channels():
                files = [a for a in m.attachments if a.filename.lower().endswith(".charx")]
                if files:
                    await self.handle_upload(m, files[0])
                elif self.user in m.mentions:
                    await m.reply("`.charx` 파일을 이 채널에 올리면 캐릭터 이름으로 새 채널을 만들어 드려요.",
                                  mention_author=False, allowed_mentions=NO_MENTIONS)
        except Exception:  # noqa: BLE001  한 메시지의 오류가 봇 전체를 멈추지 않게
            log.exception("메시지 처리 중 오류")
            try:
                await m.reply("처리 중에 오류가 났어요. 잠시 후 다시 시도해 주세요.", mention_author=False,
                              allowed_mentions=NO_MENTIONS)
            except discord.HTTPException:
                pass

    async def handle_upload(self, m: discord.Message, att: discord.Attachment) -> None:
        s = self.s

        async def say(text: str) -> None:
            await m.reply(text, mention_author=False, allowed_mentions=NO_MENTIONS)

        wait = s.upload_cooldown - (time.monotonic() - self._last_upload.get(m.author.id, -1e9))
        if wait > 0:
            return await say(f"{int(wait) + 1}초 뒤에 다시 올려 주세요.")
        if att.size > s.max_charx_bytes:
            return await say(f"파일이 너무 커요. (최대 {s.max_charx_bytes // (1024 * 1024)}MB)")
        if not m.guild.me.guild_permissions.manage_channels or not isinstance(m.channel, discord.TextChannel):
            return await say("채널을 만들려면 봇에게 '채널 관리' 권한이 필요해요.")
        if self.bindings.count_in_guild(m.guild.id) >= s.max_channels_per_guild:
            return await say(f"캐릭터 채널은 서버당 {s.max_channels_per_guild}개까지예요. /캐릭터 삭제로 정리해 주세요.")
        self._last_upload[m.author.id] = time.monotonic()

        async with m.channel.typing():
            try:
                raw = await att.read()
                parsed = await asyncio.to_thread(charx.parse_charx, raw)
            except CharxError as e:
                return await say(f"charx를 읽지 못했어요: {e}")
            except discord.HTTPException:
                return await say("파일을 내려받지 못했어요. 다시 올려 주세요.")
            c = parsed.character
            owner = sanitize_name(m.author.display_name)
            opening = await self.engine.opening(c, owner)
            existing = {ch.name for ch in m.guild.text_channels}
            base, name, n = channel_name(c.name), channel_name(c.name), 2
            while name in existing:
                name, n = f"{base}-{n}", n + 1
            try:
                channel = await m.guild.create_text_channel(
                    name, category=m.channel.category, topic=f"{c.name} · 올린 사람: {owner}"[:1000],
                    reason=f"charx 업로드: {m.author}")
            except discord.HTTPException as e:
                log.warning("채널 생성 실패: %s", e)
                return await say("채널을 만들지 못했어요. 봇의 권한과 서버의 채널 수 제한을 확인해 주세요.")
            cid = self.library.add(raw, parsed)
            self.bindings.bind(channel.id, cid, m.author.id, owner, m.guild.id)
            try:
                await self.post_opening(channel, cid, opening)
            except discord.HTTPException:
                log.exception("첫 인사 전송 실패")
        await say(f"**{c.name}** 채널을 만들었어요: {channel.mention}")

    async def post_opening(self, channel: discord.abc.Messageable, character_id: str, opening: str) -> None:
        """첫 인사를 올리고 대화 기억의 시작으로 저장한다. 대표 이미지가 있으면 첫 메시지에 붙인다."""
        self.histories.reset(channel.id, {"role": "assistant", "content": opening})
        avatar = self.library.avatar(character_id)
        for i, piece in enumerate(chunk(opening)):
            if i == 0 and avatar:
                await channel.send(piece, file=discord.File(avatar), allowed_mentions=NO_MENTIONS)
            else:
                await channel.send(piece, allowed_mentions=NO_MENTIONS)

    async def handle_chat(self, m: discord.Message) -> None:
        got = self.character_of(m.channel.id)
        if got is None:
            return
        rec, char = got
        text = m.content.replace(f"<@{self.user.id}>", "").replace(f"<@!{self.user.id}>", "").strip()
        if not text or text.startswith("//"):  # `//`로 시작하면 사람끼리 하는 말이라 캐릭터가 끼지 않는다
            return
        async with self.locks[m.channel.id]:
            async with m.channel.typing():
                reply, error = await self.engine.reply(m.channel.id, char, rec["owner_name"], m.author.display_name, text,
                                                       speaker_is_owner=m.author.id == rec["owner_id"])
        if error:
            await m.reply(error, mention_author=False, allowed_mentions=NO_MENTIONS)
            return
        await self.send_reply(m, reply)

    async def send_reply(self, m: discord.Message, reply: str) -> None:
        first = True
        for part in split_reply(reply, self.s):
            for piece in chunk(part):
                if first:
                    await m.reply(piece, mention_author=False, allowed_mentions=NO_MENTIONS)
                    first = False
                    continue
                async with m.channel.typing():  # 채팅처럼 다음 말풍선 전에 잠깐 '입력 중'을 보여 준다.
                    await asyncio.sleep(min(self.s.split_delay_max, 0.4 + self.s.split_delay_per_char * len(piece)))
                await m.channel.send(piece, allowed_mentions=NO_MENTIONS)

    # ---- /상태 ----
    async def status_lines(self) -> list[str]:
        up = int(time.monotonic() - self.started)
        lines = []
        try:
            t0 = time.monotonic()
            async with self.llm.session.get(self.llm.base_url + "/health", timeout=aiohttp.ClientTimeout(total=5)) as r:
                code = r.status
            ms = int((time.monotonic() - t0) * 1000)
            lines.append(f"모델 서버: {'정상' if code == 200 else f'이상 (HTTP {code})'} · 응답 {ms}ms")
            try:
                async with self.llm.session.get(self.llm.base_url + "/props", timeout=aiohttp.ClientTimeout(total=5)) as r:
                    props = await r.json()
                slots = props.get("total_slots")
                ctx = (props.get("default_generation_settings") or {}).get("n_ctx")
                if slots or ctx:
                    lines.append(f"슬롯 {slots or '?'}개 · 컨텍스트 {ctx or '?'}토큰")
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
                pass
        except (aiohttp.ClientError, asyncio.TimeoutError):
            lines.append("모델 서버: 연결할 수 없음")
        lines.append(f"모델: {self.s.llm_model}")
        lines.append(f"봇 가동 시간: {up // 3600}시간 {up % 3600 // 60}분")
        lines.append(f"캐릭터 채널: {len(self.bindings.data['channels'])}개")
        return lines


def main() -> None:
    load_env(ROOT / ".env")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = Settings.from_env()
    if not settings.token:
        sys.exit("DISCORD_TOKEN이 없습니다. .env 파일을 만들어 토큰을 넣어 주세요 (.env.example 참고).")
    Bot(settings).run(settings.token, log_handler=None)
