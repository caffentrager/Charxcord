"""슬래시 명령: /상태, /메인채널 …, /캐릭터 …"""
from __future__ import annotations

from typing import TYPE_CHECKING

import discord
from discord import app_commands

from . import prompt

if TYPE_CHECKING:
    from .app import Bot


def register_commands(bot: "Bot") -> None:
    tree = bot.tree

    @tree.command(name="상태", description="모델 서버와 봇의 현재 상태를 보여 줍니다")
    async def status(interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        await interaction.followup.send("\n".join(await bot.status_lines()), ephemeral=True)

    # ---- 메인 채널 ----
    main = app_commands.Group(name="메인채널", description="charx 파일을 올려 캐릭터 채널을 만드는 채널 관리 (채널 관리 권한 필요)",
                              guild_only=True, default_permissions=discord.Permissions(manage_channels=True))

    async def need_perm(interaction: discord.Interaction) -> bool:
        if interaction.permissions.manage_channels:
            return True
        await interaction.response.send_message("채널 관리 권한이 있어야 쓸 수 있어요.", ephemeral=True)
        return False

    @main.command(name="설정", description="이 채널을 charx 업로드용 메인 채널로 지정합니다")
    async def main_set(interaction: discord.Interaction) -> None:
        if not await need_perm(interaction):
            return
        if bot.bindings.get(interaction.channel_id):
            msg = "캐릭터 채널은 메인 채널로 쓸 수 없어요."
        else:
            bot.bindings.add_main(interaction.channel_id)
            msg = "이 채널에 `.charx` 파일을 올리면 캐릭터 이름으로 새 채널을 만들어요."
        await interaction.response.send_message(msg, ephemeral=True)

    @main.command(name="해제", description="이 채널의 메인 채널 지정을 풉니다")
    async def main_unset(interaction: discord.Interaction) -> None:
        if not await need_perm(interaction):
            return
        bot.bindings.remove_main(interaction.channel_id)
        note = " (.env의 MAIN_CHANNEL_IDS에도 있는 채널이라 계속 메인 채널이에요.)" \
            if interaction.channel_id in bot.s.main_channel_ids else ""
        await interaction.response.send_message("이 채널의 메인 채널 지정을 풀었어요." + note, ephemeral=True)

    @main.command(name="목록", description="이 서버의 메인 채널을 보여 줍니다")
    async def main_list(interaction: discord.Interaction) -> None:
        if not await need_perm(interaction):
            return
        mine = [c for c in (interaction.guild.get_channel(i) for i in sorted(bot.main_channels())) if c]
        await interaction.response.send_message(
            "\n".join(f"- {c.mention}" for c in mine) if mine else "메인 채널이 없어요. 원하는 채널에서 /메인채널 설정을 쓰세요.",
            ephemeral=True)

    tree.add_command(main)

    # ---- 캐릭터 채널 ----
    char = app_commands.Group(name="캐릭터", description="이 캐릭터 채널을 관리합니다", guild_only=True)

    async def current(interaction: discord.Interaction):
        got = bot.character_of(interaction.channel_id)
        if got is None:
            await interaction.response.send_message("여기는 캐릭터 채널이 아니에요.", ephemeral=True)
        return got

    @char.command(name="정보", description="이 채널의 캐릭터 정보를 봅니다")
    async def info(interaction: discord.Interaction) -> None:
        got = await current(interaction)
        if got is None:
            return
        rec, c = got
        desc = prompt.apply_macros(c.description, c.name, rec["owner_name"])
        lines = [f"**{c.name}**" + (f" · 제작 {c.creator}" if c.creator else ""),
                 f"올린 사람: {rec['owner_name']}",
                 f"로어북 {len(c.lorebook)}개 · 대체 인사 {len(c.alternate_greetings)}개" + (f" · 태그 {', '.join(c.tags[:8])}" if c.tags else ""),
                 desc[:500] + ("…" if len(desc) > 500 else "")]
        await interaction.response.send_message("\n".join(x for x in lines if x), ephemeral=True)

    @char.command(name="초기화", description="대화 기억을 지우고 처음 인사부터 다시 시작합니다")
    async def reset(interaction: discord.Interaction) -> None:
        got = await current(interaction)
        if got is None:
            return
        rec, c = got
        await interaction.response.defer(ephemeral=True)
        async with bot.locks[interaction.channel_id]:
            opening = await bot.engine.opening(c, rec["owner_name"])
            await bot.post_opening(interaction.channel, rec["character"], opening)
        await interaction.followup.send("대화를 처음부터 다시 시작했어요.", ephemeral=True)

    @char.command(name="삭제", description="이 캐릭터 채널을 지웁니다 (올린 사람 또는 채널 관리 권한)")
    async def delete(interaction: discord.Interaction) -> None:
        got = await current(interaction)
        if got is None:
            return
        rec, _ = got
        if interaction.user.id != rec["owner_id"] and not interaction.permissions.manage_channels:
            await interaction.response.send_message("올린 사람이나 채널 관리 권한이 있는 사람만 지울 수 있어요.", ephemeral=True)
            return
        await interaction.response.send_message("채널을 지울게요.", ephemeral=True)
        bot.forget_channel(interaction.channel_id)
        await interaction.channel.delete(reason=f"/캐릭터 삭제: {interaction.user}")

    tree.add_command(char)
