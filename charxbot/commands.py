"""슬래시 명령: /상태, /봇설정 …, /메인채널 …, /캐릭터 …"""
from __future__ import annotations

import datetime
import io
from typing import TYPE_CHECKING

import discord
from discord import app_commands

from . import prompt
from .api_settings import LocalAPIModal, can_edit_api
from .chatui import FavoritesView, ModelView, conf_summary, fav_text, stats_text
from .export import export_chat
from .panel import main_guide  # noqa: F401  (다른 곳에서 commands.main_guide로 가져다 쓴다)
from .textutil import channel_name

if TYPE_CHECKING:
    from .app import Bot


def register_commands(bot: "Bot") -> None:
    tree = bot.tree

    @tree.command(name="상태", description="모델 서버와 봇의 현재 상태를 보여 줍니다")
    async def status(interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        await interaction.followup.send("\n".join(await bot.status_lines()), ephemeral=True)

    settings = app_commands.Group(name="봇설정", description="봇 전체 설정 (디스코드 앱 소유자 전용)", guild_only=True)

    @settings.command(name="api", description="로컬 API 주소를 바꾸고 서버에서 사용할 모델을 고릅니다")
    async def local_api(interaction: discord.Interaction) -> None:
        if await can_edit_api(bot, interaction):
            await interaction.response.send_modal(LocalAPIModal(bot))

    tree.add_command(settings)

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
        if isinstance(interaction.channel, discord.TextChannel):
            await bot.post_main_guide(interaction.channel, duo)

    @main.command(name="안내", description="이 메인 채널 맨 위에 사용법 안내(모델 선택 메뉴 포함)를 다시 올리고 고정합니다")
    async def main_guide_cmd(interaction: discord.Interaction) -> None:
        if not await need_perm(interaction):
            return
        cid = interaction.channel_id
        if cid not in bot.main_channels() and cid not in bot.duo_main_channels():
            await interaction.response.send_message("메인 채널에서 써 주세요. (`/메인채널 설정`으로 지정할 수 있어요)", ephemeral=True)
            return
        await interaction.response.send_message("안내를 새로 올릴게요.", ephemeral=True)
        await post_guide(interaction, duo=cid in bot.duo_main_channels())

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
        route = bot.s.backends().get(conf.get("backend") or "local")
        if conf.get("backend"):
            lines.append("모델: " + (route["label"] if route else f"{conf['backend']} (지금은 설정에 없어 로컬로 대신 써요)"))
        if conf.get("extra"):
            lines.append(f"추가 지침: {len(conf['extra'])}자")
        lines.append("실시간 표시: " + ("켜짐" if bot.streaming_on(interaction.channel_id) else "꺼짐"))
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
        await bot.open_ui(interaction, "greet", interaction.channel_id)

    @char.command(name="페르소나", description="이 채널에서 나(사용자)의 이름과 설정을 정합니다")
    async def persona(interaction: discord.Interaction) -> None:
        got = await current(interaction)
        if got is None:
            return
        rec, _ = got
        if interaction.user.id != rec["owner_id"] and not interaction.permissions.manage_channels:
            await interaction.response.send_message("올린 사람이나 채널 관리 권한이 있는 사람만 쓸 수 있어요.", ephemeral=True)
            return
        await bot.open_ui(interaction, "persona", interaction.channel_id)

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
        await bot.open_ui(interaction, "set", interaction.channel_id)

    @char.command(name="로어북", description="로어북을 보고 켜고 끕니다")
    async def lorebook(interaction: discord.Interaction) -> None:
        got = await current(interaction)
        if got is None or not await owner_only(interaction, got[0]):
            return
        await bot.open_ui(interaction, "lore", interaction.channel_id)

    @char.command(name="스트리밍", description="답변이 만들어지는 동안 글이 실시간으로 보이게 할지 정합니다")
    @app_commands.describe(설정="켜기·끄기·기본(서버 설정 따름)")
    @app_commands.choices(설정=[app_commands.Choice(name="켜기", value="on"), app_commands.Choice(name="끄기", value="off"),
                                app_commands.Choice(name="기본(서버 설정 따름)", value="default")])
    async def streaming(interaction: discord.Interaction, 설정: app_commands.Choice[str]) -> None:
        got = await current(interaction)
        if got is None or not await owner_only(interaction, got[0]):
            return
        bot.bindings.set_conf(interaction.channel_id, stream={"on": True, "off": False}.get(설정.value))
        now = "켜짐" if bot.streaming_on(interaction.channel_id) else "꺼짐"
        await interaction.response.send_message(
            f"실시간 표시: **{now}**" + (" (서버 기본값)" if 설정.value == "default" else "")
            + ". 꺼도 '생각하는 중' 메시지와 ⏹ 중지 버튼은 나와요.", ephemeral=True)

    @char.command(name="지침", description="이 채널의 캐릭터에게만 덧붙이는 추가 지침을 정합니다")
    async def note(interaction: discord.Interaction) -> None:
        got = await current(interaction)
        if got is None or not await owner_only(interaction, got[0]):
            return
        await bot.open_ui(interaction, "note", interaction.channel_id)

    @char.command(name="즐겨찾기", description="⭐로 담아 둔 답변을 보고 정리합니다")
    async def favorites(interaction: discord.Interaction) -> None:
        got = await current(interaction)
        if got is None or not await owner_only(interaction, got[0]):
            return
        await interaction.response.send_message(fav_text(bot, interaction.channel_id),
                                                view=FavoritesView(bot, interaction.channel_id, interaction.user.id), ephemeral=True)

    async def source_channel(interaction: discord.Interaction):
        return interaction.channel if isinstance(interaction.channel, discord.TextChannel) else None

    async def finish_branch(interaction: discord.Interaction, rec: dict, history, label: str) -> None:
        new, error = await bot.sessions.branch(interaction.guild, interaction.channel, rec, history, label)
        await interaction.followup.send(error or f"🌿 새 채널을 만들었어요: {new.mention}\n"
                                        "같은 카드·페르소나·설정을 쓰고, 대화는 여기서부터 서로 따로 이어져요.", ephemeral=True)

    @char.command(name="복제", description="지금까지의 대화를 이어받는 새 채널을 만듭니다(가장 최근 답변에서 분기)")
    async def clone(interaction: discord.Interaction) -> None:
        got = await current(interaction)
        if got is None or not await owner_only(interaction, got[0]):
            return
        history = bot.sessions.last_answer_history(interaction.channel_id)
        if not history:
            await interaction.response.send_message("복제할 대화가 아직 없어요.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        await finish_branch(interaction, got[0], history, "복제")

    async def branch_here(interaction: discord.Interaction, message: discord.Message) -> None:
        got = bot.character_of(interaction.channel_id)
        if got is None:
            await interaction.response.send_message("캐릭터 채널의 답변에서만 쓸 수 있어요.", ephemeral=True)
            return
        if not await owner_only(interaction, got[0]):
            return
        history = bot.sessions.branch_history(interaction.channel_id, message.id)
        if history is None:
            await interaction.response.send_message(
                "이 메시지에서는 분기할 수 없어요. 봇의 답변 메시지에서, 새로 시작하기(초기화·첫 인사 선택) 이후의 답변만 가능해요.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        await finish_branch(interaction, got[0], history, "분기")

    tree.add_command(app_commands.ContextMenu(name="여기서 분기", callback=branch_here))

    @char.command(name="보관", description="대화는 그대로 두고 이 채널을 보관합니다(봇이 답하지 않음)")
    async def archive(interaction: discord.Interaction) -> None:
        got = await current(interaction)
        if got is None or not await owner_only(interaction, got[0]):
            return
        await interaction.response.defer(ephemeral=True)
        error = await bot.sessions.archive(interaction.channel, got[0])
        await interaction.followup.send(error or "📦 보관했어요. 대화 기록은 그대로 남아 있고, `/캐릭터 복원`으로 다시 쓸 수 있어요.", ephemeral=True)

    @char.command(name="복원", description="보관한 채널을 다시 씁니다")
    async def restore(interaction: discord.Interaction) -> None:
        got = await current(interaction)
        if got is None or not await owner_only(interaction, got[0]):
            return
        await interaction.response.defer(ephemeral=True)
        error = await bot.sessions.restore(interaction.channel, got[0])
        await interaction.followup.send(error or "복원했어요. 다시 대화할 수 있어요.", ephemeral=True)

    @char.command(name="비공개", description="이 채널을 올린 사람과 공유한 사람에게만 보이게 합니다(봇에 '역할 관리' 권한 필요)")
    @app_commands.describe(설정="켜기: 비공개, 끄기: 다시 공개")
    @app_commands.choices(설정=[app_commands.Choice(name="켜기", value="on"), app_commands.Choice(name="끄기", value="off")])
    async def private(interaction: discord.Interaction, 설정: app_commands.Choice[str]) -> None:
        got = await current(interaction)
        if got is None or not await owner_only(interaction, got[0]):
            return
        await interaction.response.defer(ephemeral=True)
        error = await bot.sessions.set_private(interaction.channel, got[0], 설정.value == "on")
        await interaction.followup.send(
            error or ("🔒 비공개로 바꿨어요. 올린 사람과 `/캐릭터 공유`로 추가한 사람만 볼 수 있어요." if 설정.value == "on" else "🔓 다시 공개했어요."),
            ephemeral=True)

    @char.command(name="공유", description="비공개 채널을 볼 수 있는 사람을 추가합니다")
    @app_commands.describe(사용자="이 채널을 보고 대화할 수 있게 할 사람")
    async def share(interaction: discord.Interaction, 사용자: discord.Member) -> None:
        got = await current(interaction)
        if got is None or not await owner_only(interaction, got[0]):
            return
        await interaction.response.defer(ephemeral=True)
        error = await bot.sessions.share(interaction.channel, got[0], 사용자, True)
        note = "" if got[0].get("private") else " (지금은 공개 채널이라 `/캐릭터 비공개`를 켜야 효과가 있어요)"
        await interaction.followup.send(error or f"{사용자.display_name}님을 추가했어요.{note}", ephemeral=True)

    @char.command(name="공유해제", description="공유했던 사람을 뺍니다")
    @app_commands.describe(사용자="뺄 사람")
    async def unshare(interaction: discord.Interaction, 사용자: discord.Member) -> None:
        got = await current(interaction)
        if got is None or not await owner_only(interaction, got[0]):
            return
        await interaction.response.defer(ephemeral=True)
        error = await bot.sessions.share(interaction.channel, got[0], 사용자, False)
        await interaction.followup.send(error or f"{사용자.display_name}님을 뺐어요.", ephemeral=True)

    @char.command(name="모델", description="이 채널의 캐릭터가 쓸 모델(로컬 / Claude / Codex)을 고릅니다")
    async def model(interaction: discord.Interaction) -> None:
        got = await current(interaction)
        if got is None or not await owner_only(interaction, got[0]):
            return
        routes = bot.s.backends()
        if len(routes) < 2:
            await interaction.response.send_message(
                f"지금은 로컬 모델({bot.s.llm_model})만 쓸 수 있어요. Claude·Codex를 쓰려면 `.env`에 `BRIDGE_URL`을 설정하세요.", ephemeral=True)
            return
        await interaction.response.send_message(
            "이 채널의 캐릭터가 쓸 모델을 고르세요. Claude·Codex(CLI 브리지)는 느리고 구독 사용량을 쓰며, "
            "온도·최대 토큰 같은 생성 설정이 적용되지 않아요.",
            view=ModelView(bot, interaction.channel_id, interaction.user.id), ephemeral=True)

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
