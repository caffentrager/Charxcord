"""대화 세션 관리: 분기·복제, 보관·복원, 비공개·공유.

- 분기: 봇이 올린 답변 메시지에서 '여기서 분기'를 고르면, 그 답변까지의 대화를 이어받는 새 채널이 만들어진다.
  복제는 가장 최근 답변에서 분기하는 것이다. 새 채널은 같은 카드·페르소나·설정을 쓰고 대화 기록은 서로 따로 이어진다.
- 보관: 대화는 그대로 두고 채널을 잠재운다(봇이 답하지 않고, 이름 앞에 '보관-'). 복원하면 다시 쓴다.
- 비공개·공유: 채널 권한을 고쳐서 올린 사람과 공유한 사람만 보이게 한다. 봇에게 '역할 관리' 권한이 있어야 한다.
"""
from __future__ import annotations

import copy
import logging
import time

import discord

from .textutil import channel_name

log = logging.getLogger("charxbot.sessions")
NO_MENTIONS = discord.AllowedMentions.none()
ARCHIVE_PREFIX = "보관-"
NEED_ROLES = "봇에게 '역할 관리' 권한이 있어야 채널 공개 범위를 바꿀 수 있어요. (서버 설정 → 역할에서 봇 역할에 켜 주세요)"


class SessionManager:
    def __init__(self, bot) -> None:
        self.bot = bot
        self._hint_at: dict[int, float] = {}

    # ---- 분기·복제 ----
    def branch_history(self, channel_id: int, message_id: int) -> list[dict] | None:
        """message_id가 속한 답변까지의 대화 기록(복사본). 그 답변을 찾을 수 없으면 None."""
        entry = self.bot.msgmap.find(channel_id, message_id)
        if entry is None:
            return None
        hist = self.bot.histories.get(channel_id)
        for i in range(len(hist) - 1, -1, -1):
            if hist[i]["role"] == "assistant" and hist[i]["content"] == entry["text"]:
                return copy.deepcopy(hist[:i + 1])
        return None

    def last_answer_history(self, channel_id: int) -> list[dict] | None:
        """가장 최근 답변까지의 대화 기록(복제용)."""
        hist = self.bot.histories.get(channel_id)
        for i in range(len(hist) - 1, -1, -1):
            if hist[i]["role"] == "assistant":
                return copy.deepcopy(hist[:i + 1])
        return None

    async def branch(self, guild: discord.Guild, source, rec: dict, history: list[dict], label: str):
        """history를 이어받는 새 채널을 만든다. (새 채널, None) 또는 (None, 사용자에게 보여 줄 오류)."""
        bot, s = self.bot, self.bot.s
        char = bot.library.get(rec["character"])
        if char is None:
            return None, "캐릭터 카드를 찾을 수 없어요."
        if not guild.me.guild_permissions.manage_channels:
            return None, "채널을 만들려면 봇에게 '채널 관리' 권한이 필요해요."
        if bot.bindings.count_in_guild(guild.id) >= s.max_channels_per_guild:
            return None, f"캐릭터 채널은 서버당 {s.max_channels_per_guild}개까지예요. 채널을 정리해 주세요."
        existing = {ch.name for ch in guild.text_channels}
        base = name = f"{channel_name(char.name)[:60]}-{label}"
        n = 2
        while name in existing:
            name, n = f"{base}-{n}", n + 1
        try:
            new = await guild.create_text_channel(
                name, category=getattr(source, "category", None), topic=f"{char.name} · {label} · 원본 #{getattr(source, 'name', '')}"[:1000],
                reason=f"{label}: {source}")
        except discord.HTTPException as e:
            log.warning("분기 채널 만들기 실패: %s", e)
            return None, "채널을 만들지 못했어요. 봇의 권한과 서버의 채널 수 제한을 확인해 주세요."
        new_rec = bot.bindings.bind(new.id, rec["character"], rec["owner_id"], rec["owner_name"], rec["guild_id"])
        for key in ("persona", "conf"):
            if rec.get(key):
                new_rec[key] = copy.deepcopy(rec[key])
        new_rec["branch_of"] = getattr(source, "id", None)
        bot.bindings.save()
        bot.histories.reset(new.id, *history)
        last = history[-1]["content"] if history else ""
        try:
            await new.send(f"🌿 **{label}** — {getattr(source, 'mention', '원본 채널')}에서 이어받은 대화예요. 아래는 이어받은 마지막 답변이에요.",
                           allowed_mentions=NO_MENTIONS)
            pieces, embeds = bot.answer_parts(last)
            for i, piece in enumerate(pieces):
                await new.send(piece, allowed_mentions=NO_MENTIONS, **({"embeds": embeds} if i == len(pieces) - 1 and embeds else {}))
            if not pieces and embeds:
                await new.send(embeds=embeds, allowed_mentions=NO_MENTIONS)
        except discord.HTTPException:
            log.exception("분기 채널 안내 전송 실패")
        return new, None

    # ---- 보관·복원 ----
    async def archive(self, channel, rec: dict) -> str | None:
        if rec.get("archived"):
            return "이미 보관된 채널이에요."
        await self.bot.clear_controls(channel.id)  # 이전 답변의 조작 버튼을 치운다
        rec["archived"] = True
        rec["archived_name"] = channel.name
        self.bot.bindings.save()
        try:
            await channel.edit(name=(ARCHIVE_PREFIX + channel.name)[:100], topic=("📦 보관됨 · " + (channel.topic or ""))[:1000],
                               reason="/캐릭터 보관")
        except discord.HTTPException as e:  # 이름을 못 바꿔도(권한·변경 횟수 제한) 보관 자체는 된다
            log.info("보관 채널 이름 변경 실패(무시): %s", e)
        return None

    async def restore(self, channel, rec: dict) -> str | None:
        if not rec.get("archived"):
            return "보관된 채널이 아니에요."
        name = rec.pop("archived_name", None) or channel.name.removeprefix(ARCHIVE_PREFIX)
        rec.pop("archived", None)
        self.bot.bindings.save()
        topic = (channel.topic or "").removeprefix("📦 보관됨 · ")
        try:
            await channel.edit(name=name[:100], topic=topic[:1000], reason="/캐릭터 복원")
        except discord.HTTPException as e:
            log.info("복원 채널 이름 변경 실패(무시): %s", e)
        return None

    def archived_hint_due(self, channel_id: int) -> bool:
        """보관된 채널에서 말을 걸 때 안내를 너무 자주 하지 않도록(10분에 한 번)."""
        now = time.monotonic()
        if now - self._hint_at.get(channel_id, -1e9) < 600:
            return False
        self._hint_at[channel_id] = now
        return True

    # ---- 비공개·공유 ----
    async def _member(self, guild: discord.Guild, user_id: int):
        return guild.get_member(user_id) or await guild.fetch_member(user_id)

    async def set_private(self, channel, rec: dict, on: bool) -> str | None:
        guild = channel.guild
        try:
            if on:
                await channel.set_permissions(guild.default_role, view_channel=False, reason="/캐릭터 비공개")
                await channel.set_permissions(guild.me, view_channel=True, send_messages=True, read_message_history=True,
                                              reason="/캐릭터 비공개")
                for uid in {rec["owner_id"], *rec.get("shared", [])}:
                    await channel.set_permissions(await self._member(guild, uid), view_channel=True, send_messages=True,
                                                  read_message_history=True, reason="/캐릭터 비공개")
            else:
                await channel.set_permissions(guild.default_role, overwrite=None, reason="/캐릭터 공개")
        except discord.Forbidden:
            return NEED_ROLES
        except discord.HTTPException as e:
            log.warning("공개 범위 변경 실패: %s", e)
            return "공개 범위를 바꾸지 못했어요. 잠시 후 다시 시도해 주세요."
        if on:
            rec["private"] = True
        else:
            rec.pop("private", None)
        self.bot.bindings.save()
        return None

    async def share(self, channel, rec: dict, member, on: bool) -> str | None:
        if member.id == rec["owner_id"]:
            return "올린 사람은 항상 볼 수 있어요."
        shared = [x for x in rec.get("shared", []) if x != member.id]
        if on:
            shared.append(member.id)
        try:
            if on:
                await channel.set_permissions(member, view_channel=True, send_messages=True, read_message_history=True,
                                              reason="/캐릭터 공유")
            else:
                await channel.set_permissions(member, overwrite=None, reason="/캐릭터 공유해제")
        except discord.Forbidden:
            return NEED_ROLES
        except discord.HTTPException as e:
            log.warning("공유 권한 변경 실패: %s", e)
            return "권한을 바꾸지 못했어요. 잠시 후 다시 시도해 주세요."
        if shared:
            rec["shared"] = shared
        else:
            rec.pop("shared", None)
        self.bot.bindings.save()
        return None

    @staticmethod
    def may_talk(rec: dict, author) -> bool:
        """비공개 채널에서 캐릭터가 답할 사람: 올린 사람, 공유받은 사람, 채널 관리 권한이 있는 사람. 공개 채널은 누구나."""
        if not rec.get("private"):
            return True
        perms = getattr(author, "guild_permissions", None)
        return author.id == rec["owner_id"] or author.id in rec.get("shared", []) or bool(perms and perms.manage_channels)
