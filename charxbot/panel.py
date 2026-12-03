"""메인 채널의 '채널을 만들었어요' 안내 메시지에 붙는 버튼(🗑️ 삭제, 🔄 삭제 후 재생성)과 확인 창.

버튼은 봇을 다시 켜도 계속 동작해야 해서 DynamicItem으로 만든다: custom_id에 종류와 채널 ID가 들어 있어
(`cx:del:c:123`) 봇이 켜질 때 한 번 등록해 두면 어떤 안내 메시지의 버튼이든 처리한다.
  종류 c = 캐릭터 채널(1:1). 다수대화 채널은 아직 이 버튼을 쓰지 않는다(기존 ❌ 반응 유지).
"""
from __future__ import annotations

import re
from typing import Awaitable, Callable

import discord

ACTIONS = {
    "del": ("삭제", "🗑️", discord.ButtonStyle.danger),
    "redo": ("삭제 후 재생성", "🔄", discord.ButtonStyle.secondary),
}


class PanelButton(discord.ui.DynamicItem[discord.ui.Button], template=r"cx:(?P<act>del|redo):(?P<kind>c):(?P<cid>[0-9]+)"):
    def __init__(self, act: str, kind: str, channel_id: int) -> None:
        label, emoji, style = ACTIONS[act]
        super().__init__(discord.ui.Button(label=label, emoji=emoji, style=style,
                                           custom_id=f"cx:{act}:{kind}:{channel_id}"))
        self.act, self.kind, self.channel_id = act, kind, channel_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match):
        return cls(match["act"], match["kind"], int(match["cid"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.client.panel_click(interaction, self.act, self.kind, self.channel_id)


def panel_view(kind: str, channel_id: int) -> discord.ui.View:
    """안내 메시지에 붙일 버튼 줄. timeout=None이라 메시지가 있는 동안 계속 눌린다."""
    view = discord.ui.View(timeout=None)
    for act in ("del", "redo"):
        view.add_item(PanelButton(act, kind, channel_id))
    return view


class ConfirmView(discord.ui.View):
    """누른 사람에게만 보이는 확인 창. 확인을 누르면 on_confirm(interaction)을 부른다."""

    def __init__(self, user_id: int, on_confirm: Callable[[discord.Interaction], Awaitable[None]]) -> None:
        super().__init__(timeout=60)
        self.user_id, self.on_confirm = user_id, on_confirm

    @discord.ui.button(label="확인", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("누른 사람만 확인할 수 있어요.", ephemeral=True)
            return
        self.stop()
        await self.on_confirm(interaction)

    @discord.ui.button(label="취소", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.stop()
        await interaction.response.edit_message(content="취소했어요.", view=None)


def warning_line(unsupported: list[str]) -> str:
    """지원하지 않는 기능이 있으면 한 줄 경고(앞 3개만, 나머지는 /캐릭터 정보에서)."""
    if not unsupported:
        return ""
    shown = ", ".join(unsupported[:3]) + (f" 외 {len(unsupported) - 3}개" if len(unsupported) > 3 else "")
    return f"⚠️ 이 카드에는 지원하지 않는 기능이 있어요: {shown} (자세한 내용은 `/캐릭터 정보`)"


def notice_text(name: str, channel: discord.abc.GuildChannel, unsupported: list[str] | None = None) -> str:
    """메인 채널에 올리는 안내 메시지 본문(채널을 만들었다는 알림, 지원하지 않는 기능 경고, 버튼 설명)."""
    lines = [f"**{name}** 채널을 만들었어요: {channel.mention}"]
    if unsupported:
        lines.append(warning_line(unsupported))
    lines.append("삭제하거나 처음부터 다시 만들려면 아래 버튼을 누르세요.")
    return "\n".join(lines)
