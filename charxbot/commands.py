"""슬래시 명령: /상태, /메인채널 …, /캐릭터 …"""
from __future__ import annotations

import datetime
import io
from typing import TYPE_CHECKING

import discord
from discord import app_commands

from . import prompt
from .chatui import (MAX_OPTIONS, GreetingView, LoreView, PersonaModal, SettingsModal, conf_summary, lore_text,
                     stats_text)
from .export import export_chat
from .textutil import channel_name

if TYPE_CHECKING:
    from .app import Bot


def main_guide(s, duo: bool) -> str:
    """메인 채널에 올리는 안내문. 제한 값은 현재 설정에서 읽는다."""
    limits = (f"- 파일 크기 최대 {s.max_charx_bytes // (1024 * 1024)}MB · 서버당 채널 {s.max_channels_per_guild}개까지 · "
              f"같은 사람은 {int(s.upload_cooldown)}초에 한 번")
    if duo:
        return "\n".join([
            "## 💬 다수대화 메인 채널",
            "`.charx` 카드를 **두 장** 올리면 두 캐릭터가 서로 대화하는 채널(`이름-x-이름`)을 만들어요. 파일 대신 **RisuRealm 캐릭터 주소**를 붙여 넣어도 돼요(파일이 너무 클 때).",
            "- 한 번에 두 장을 올려도 되고, 한 장씩 따로 올려도 돼요(1시간 안에 짝을 맞춰요). 한 메시지에 4장까지, 네 장이면 두 쌍이 만들어져요.",
            f"- 한 번에 {s.duo_turns}번 말하고 쉬어요. 이어가려면 `/대화 계속`, 멈추려면 `/대화 중지`.",
            "- 대화 채널에서 그냥 말하면 다음 차례의 캐릭터에게 끼어든 말로 전달돼요. `//`로 시작하면 무시해요.",
            f"- 만들어진 뒤 이 채널의 안내 메시지에 달린 {'❌'}를 누르면 채널이 지워져요(올린 사람 또는 채널 관리 권한).",
            limits,
            f"- 동시에 진행되는 대화는 {s.duo_max_running}개까지예요.",
        ])
    return "\n".join([
        "## 📎 캐릭터 메인 채널",
        "`.charx` 카드를 올리면 캐릭터 이름으로 새 채널을 만들고, 첫 인사를 올려요. 그 채널에서는 멘션 없이 모든 말에 캐릭터가 답해요.",
        "- 파일이 너무 커서 안 올라가면 **RisuRealm 캐릭터 주소**(`realm.risuai.net/character/…`)를 붙여 넣으세요. 봇이 직접 받아와요.",
        "- 만든 뒤 안내 메시지의 **🗑️ 삭제**, **🔄 삭제 후 재생성** 버튼을 쓸 수 있어요(올린 사람 또는 채널 관리 권한, 확인 창이 떠요). 삭제하면 올린 charx 메시지와 안내도 같이 지워져요.",
        "- 채널에서 `//`로 시작하는 말에는 답하지 않아요. 가장 최근 답변 아래 버튼으로 🔄 재생성, ◀▶ 후보 넘기기, ✏️ 수정, ➕ 이어쓰기, ↩️ 되돌리기를 쓸 수 있어요.",
        "- `/캐릭터 인사`로 첫 인사를 고르고, `/캐릭터 페르소나`로 내 이름과 설정을 정해요. `/캐릭터 설정`(생성 설정), `/캐릭터 로어북`, `/캐릭터 통계`, `/캐릭터 내보내기`도 있어요. `/캐릭터 초기화`는 처음부터 다시 시작해요.",
        limits,
    ])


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

    async def post_guide(interaction: discord.Interaction, duo: bool) -> None:
        """메인 채널로 지정하면 그 채널에 사용법·제한을 안내 메시지로 올리고 고정한다(권한이 없으면 올리기만/건너뜀)."""
        if not isinstance(interaction.channel, discord.TextChannel):
            return
        try:
            msg = await interaction.channel.send(main_guide(bot.s, duo), allowed_mentions=discord.AllowedMentions.none())
            await msg.pin()
        except discord.HTTPException:
            pass  # 메시지 관리 권한이 없으면 고정만 빠진다

    @main.command(name="설정", description="이 채널을 charx 업로드용 메인 채널로 지정합니다")
    async def main_set(interaction: discord.Interaction) -> None:
        if not await need_perm(interaction):
            return
        done = False
        if bot.bindings.get(interaction.channel_id) or bot.bindings.get_duo(interaction.channel_id):
            msg = "캐릭터 채널은 메인 채널로 쓸 수 없어요."
        elif interaction.channel_id in bot.duo_main_channels():
            msg = "이 채널은 다수대화 메인 채널이에요. 먼저 /메인채널 다수대화해제를 쓰세요."
        else:
            bot.bindings.add_main(interaction.channel_id)
            msg, done = "이 채널을 메인 채널로 지정했어요. 안내를 올릴게요.", True
        await interaction.response.send_message(msg, ephemeral=True)
        if done:
            await post_guide(interaction, duo=False)

    @main.command(name="해제", description="이 채널의 메인 채널 지정을 풉니다")
    async def main_unset(interaction: discord.Interaction) -> None:
        if not await need_perm(interaction):
            return
        bot.bindings.remove_main(interaction.channel_id)
        note = " (.env의 MAIN_CHANNEL_IDS에도 있는 채널이라 계속 메인 채널이에요.)" \
            if interaction.channel_id in bot.s.main_channel_ids else ""
        await interaction.response.send_message("이 채널의 메인 채널 지정을 풀었어요." + note, ephemeral=True)

    @main.command(name="다수대화설정", description="이 채널을 다수대화 메인 채널로 지정합니다 (charx 두 장 → 두 캐릭터가 대화하는 채널)")
    async def duo_main_set(interaction: discord.Interaction) -> None:
        if not await need_perm(interaction):
            return
        done = False
        if bot.bindings.get(interaction.channel_id) or bot.bindings.get_duo(interaction.channel_id):
            msg = "캐릭터 채널은 메인 채널로 쓸 수 없어요."
        elif interaction.channel_id in bot.main_channels():
            msg = "이 채널은 일반 메인 채널이에요. 먼저 /메인채널 해제를 쓰세요."
        else:
            bot.bindings.add_duo_main(interaction.channel_id)
            msg, done = "이 채널을 다수대화 메인 채널로 지정했어요. 안내를 올릴게요.", True
        await interaction.response.send_message(msg, ephemeral=True)
        if done:
            await post_guide(interaction, duo=True)

    @main.command(name="다수대화해제", description="이 채널의 다수대화 메인 채널 지정을 풉니다")
    async def duo_main_unset(interaction: discord.Interaction) -> None:
        if not await need_perm(interaction):
            return
        bot.bindings.remove_duo_main(interaction.channel_id)
        note = " (.env의 DUO_MAIN_CHANNEL_IDS에도 있는 채널이라 계속 다수대화 메인 채널이에요.)" \
            if interaction.channel_id in bot.s.duo_main_channel_ids else ""
        await interaction.response.send_message("이 채널의 다수대화 메인 채널 지정을 풀었어요." + note, ephemeral=True)

    @main.command(name="목록", description="이 서버의 메인 채널을 보여 줍니다")
    async def main_list(interaction: discord.Interaction) -> None:
        if not await need_perm(interaction):
            return
        rows = [(interaction.guild.get_channel(i), "") for i in sorted(bot.main_channels())]
        rows += [(interaction.guild.get_channel(i), " (다수대화)") for i in sorted(bot.duo_main_channels())]
        lines = [f"- {c.mention}{tag}" for c, tag in rows if c]
        await interaction.response.send_message(
            "\n".join(lines) if lines else "메인 채널이 없어요. 원하는 채널에서 /메인채널 설정을 쓰세요.", ephemeral=True)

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
        me = bot.user_name(rec)
        desc = prompt.apply_macros(c.description, c.name, me)
        persona = rec.get("persona")
        lines = [f"**{c.name}**" + (f" · 제작 {c.creator}" if c.creator else ""),
                 f"올린 사람: {rec['owner_name']}" + (f" · 페르소나: {persona['name']}" if persona else ""),
                 f"로어북 {len(c.lorebook)}개 · 대체 인사 {len(c.alternate_greetings)}개" + (f" · 태그 {', '.join(c.tags[:8])}" if c.tags else ""),
                 desc[:500] + ("…" if len(desc) > 500 else "")]
        conf = bot.bindings.conf(interaction.channel_id)
        if conf:
            lines.append("설정: " + conf_summary(conf, bot.s) + ("" if conf.get("lore", True) else " · 로어북 꺼짐"))
        if c.unsupported:
            lines.append("⚠️ **지원하지 않는 기능** (카드에는 있지만 이 봇이 처리하지 않아, 원래 Risu와 다르게 동작할 수 있어요)")
            lines += [f"- {u}" for u in c.unsupported]
        await interaction.response.send_message("\n".join(x for x in lines if x)[:1950], ephemeral=True)

    @char.command(name="초기화", description="대화 기억을 지우고 처음 인사부터 다시 시작합니다")
    async def reset(interaction: discord.Interaction) -> None:
        got = await current(interaction)
        if got is None:
            return
        rec, c = got
        await interaction.response.defer(ephemeral=True)
        async with bot.locks[interaction.channel_id]:
            opening = await bot.engine.opening(c, bot.user_name(rec))
            await bot.post_opening(interaction.channel, rec["character"], opening)
        await interaction.followup.send("대화를 처음부터 다시 시작했어요.", ephemeral=True)

    @char.command(name="인사", description="첫 인사(기본·대체 인사)를 골라 그 인사로 새로 시작합니다")
    async def greeting(interaction: discord.Interaction) -> None:
        got = await current(interaction)
        if got is None:
            return
        rec, c = got
        if interaction.user.id != rec["owner_id"] and not interaction.permissions.manage_channels:
            await interaction.response.send_message("올린 사람이나 채널 관리 권한이 있는 사람만 쓸 수 있어요.", ephemeral=True)
            return
        options = prompt.greeting_options(c, bot.user_name(rec))
        if len(options) < 2:
            await interaction.response.send_message("이 카드는 첫 인사가 하나뿐이에요.", ephemeral=True)
            return
        note = f" (앞의 {MAX_OPTIONS}개만 보여요)" if len(options) > MAX_OPTIONS else ""
        await interaction.response.send_message(
            f"첫 인사 {len(options)}개{note} 중에 고르면 **대화 기억이 지워지고** 그 인사로 새로 시작해요.",
            view=GreetingView(bot, interaction.channel_id, interaction.user.id, options), ephemeral=True)

    @char.command(name="페르소나", description="이 채널에서 나(사용자)의 이름과 설정을 정합니다")
    async def persona(interaction: discord.Interaction) -> None:
        got = await current(interaction)
        if got is None:
            return
        rec, _ = got
        if interaction.user.id != rec["owner_id"] and not interaction.permissions.manage_channels:
            await interaction.response.send_message("올린 사람이나 채널 관리 권한이 있는 사람만 쓸 수 있어요.", ephemeral=True)
            return
        current_persona = rec.get("persona") or {}
        await interaction.response.send_modal(PersonaModal(
            bot, interaction.channel_id, current_persona.get("name", ""), current_persona.get("description", "")))

    async def owner_only(interaction: discord.Interaction, rec: dict) -> bool:
        """올린 사람이나 채널 관리 권한이 있는 사람만 통과시키고, 아니면 안내한다."""
        if interaction.user.id == rec["owner_id"] or interaction.permissions.manage_channels:
            return True
        await interaction.response.send_message("올린 사람이나 채널 관리 권한이 있는 사람만 쓸 수 있어요.", ephemeral=True)
        return False

    @char.command(name="설정", description="이 채널의 생성 설정(온도, 최대 답변 길이 등)을 바꿉니다")
    async def settings(interaction: discord.Interaction) -> None:
        got = await current(interaction)
        if got is None or not await owner_only(interaction, got[0]):
            return
        await interaction.response.send_modal(SettingsModal(bot, interaction.channel_id))

    @char.command(name="로어북", description="로어북을 보고 켜고 끕니다")
    async def lorebook(interaction: discord.Interaction) -> None:
        got = await current(interaction)
        if got is None or not await owner_only(interaction, got[0]):
            return
        await interaction.response.send_message(lore_text(bot, interaction.channel_id),
                                                view=LoreView(bot, interaction.channel_id, interaction.user.id), ephemeral=True)

    @char.command(name="통계", description="마지막 답변의 토큰 수와 속도를 봅니다")
    async def stats(interaction: discord.Interaction) -> None:
        got = await current(interaction)
        if got is None:
            return
        rec, _ = got
        conf = bot.bindings.conf(interaction.channel_id)
        text = stats_text(bot.engine.last_stats.get(interaction.channel_id)) + "\n설정: " + conf_summary(conf, bot.s)
        await interaction.response.send_message(text, ephemeral=True)

    @char.command(name="내보내기", description="이 채널의 대화 기록을 파일로 받습니다")
    @app_commands.describe(형식="파일 형식")
    @app_commands.choices(형식=[app_commands.Choice(name="Markdown (.md)", value="md"),
                                app_commands.Choice(name="텍스트 (.txt)", value="txt"),
                                app_commands.Choice(name="JSON (.json)", value="json")])
    async def export(interaction: discord.Interaction, 형식: app_commands.Choice[str]) -> None:
        got = await current(interaction)
        if got is None or not await owner_only(interaction, got[0]):
            return
        rec, c = got
        history = bot.histories.get(interaction.channel_id)
        if not history:
            await interaction.response.send_message("내보낼 대화가 아직 없어요.", ephemeral=True)
            return
        data = export_chat(history, c.name, bot.user_name(rec), 형식.value)
        name = f"{channel_name(c.name)}-{datetime.date.today():%Y%m%d}.{형식.value}"
        await interaction.response.send_message(
            f"대화 {len(history)}개 메시지를 담았어요. (최근 {bot.s.history_keep_turns}번 주고받은 기록까지 저장돼요)",
            file=discord.File(io.BytesIO(data), filename=name), ephemeral=True)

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
        await bot.remove_character_channel(interaction.channel_id, f"/캐릭터 삭제: {interaction.user}", interaction.channel)

    tree.add_command(char)

    # ---- 대화 채널(캐릭터 둘이 서로 대화) ----
    talk = app_commands.Group(name="대화", description="캐릭터끼리 대화하는 채널을 관리합니다", guild_only=True)

    async def current_duo(interaction: discord.Interaction, manage: bool = False):
        rec = bot.bindings.get_duo(interaction.channel_id)
        if rec is None:
            await interaction.response.send_message("여기는 캐릭터끼리 대화하는 채널이 아니에요.", ephemeral=True)
            return None
        if manage and interaction.user.id != rec["owner_id"] and not interaction.permissions.manage_channels:
            await interaction.response.send_message("올린 사람이나 채널 관리 권한이 있는 사람만 쓸 수 있어요.", ephemeral=True)
            return None
        return rec

    @talk.command(name="계속", description="쉬고 있는 대화를 이어갑니다")
    @app_commands.describe(턴="이번에 오갈 말의 수 (기본: 설정값)")
    async def talk_go(interaction: discord.Interaction, 턴: app_commands.Range[int, 1, 50] | None = None) -> None:
        if await current_duo(interaction, manage=True) is None:
            return
        err = bot.duo.start(interaction.channel_id, 턴, interaction.channel)
        await interaction.response.send_message(err or "대화를 이어갈게요.", ephemeral=bool(err))

    @talk.command(name="중지", description="진행 중인 대화를 멈춥니다 (지금 하는 말이 끝나면)")
    async def talk_stop(interaction: discord.Interaction) -> None:
        if await current_duo(interaction, manage=True) is None:
            return
        ok = bot.duo.stop(interaction.channel_id)
        await interaction.response.send_message("멈출게요. 이어가려면 /대화 계속" if ok else "지금은 진행 중이 아니에요.", ephemeral=not ok)

    @talk.command(name="정보", description="이 대화 채널의 두 캐릭터와 진행 상황을 봅니다")
    async def talk_info(interaction: discord.Interaction) -> None:
        rec = await current_duo(interaction)
        if rec is None:
            return
        state = "진행 중" if bot.duo.running(interaction.channel_id) else "쉬는 중"
        await interaction.response.send_message(
            f"**{bot.duo.label(rec)}** · {state} · 지금까지 {rec['turns']}번 말함\n올린 사람: {rec['owner_name']}", ephemeral=True)

    @talk.command(name="삭제", description="이 대화 채널을 지웁니다 (올린 사람 또는 채널 관리 권한)")
    async def talk_delete(interaction: discord.Interaction) -> None:
        if await current_duo(interaction, manage=True) is None:
            return
        await interaction.response.send_message("채널을 지울게요.", ephemeral=True)
        await bot.duo.remove(interaction.channel_id, f"/대화 삭제: {interaction.user}", interaction.channel)

    tree.add_command(talk)
