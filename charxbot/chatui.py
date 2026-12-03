"""캐릭터 채널의 대화 설정 UI: 첫 인사 고르기(선택 메뉴), 페르소나 입력(모달)."""
from __future__ import annotations

import re
from typing import TYPE_CHECKING

import discord

from .textutil import sanitize_name

if TYPE_CHECKING:
    from .app import Bot

MAX_OPTIONS = 25  # 디스코드 선택 메뉴의 항목 수 제한


def preview(text: str, limit: int = 80) -> str:
    """선택 메뉴에 보일 한 줄 미리보기: 마크다운 기호와 줄바꿈을 정리해 앞부분만."""
    flat = re.sub(r"[*_`~>#]+", "", text)
    flat = re.sub(r"\s+", " ", flat).strip()
    return flat if len(flat) <= limit else flat[:limit - 1] + "…"


class GreetingView(discord.ui.View):
    """첫 인사 목록에서 하나를 고르면 대화 기억을 지우고 그 인사로 새로 시작한다."""

    def __init__(self, bot: "Bot", channel_id: int, user_id: int, options: list[str]) -> None:
        super().__init__(timeout=120)
        self.bot, self.channel_id, self.user_id, self.options = bot, channel_id, user_id, options
        shown = options[:MAX_OPTIONS]
        select = discord.ui.Select(
            placeholder="시작할 첫 인사를 고르세요",
            options=[discord.SelectOption(label=f"{i + 1}. {preview(text, 90)}"[:100], value=str(i),
                                          description=("카드의 기본 첫 인사" if i == 0 else "대체 인사"))
                     for i, text in enumerate(shown)])
        select.callback = self.chosen
        self.select = select
        self.add_item(select)

    async def chosen(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("누른 사람만 고를 수 있어요.", ephemeral=True)
            return
        index = int(self.select.values[0])
        got = self.bot.character_of(self.channel_id)
        if got is None:
            await interaction.response.edit_message(content="이미 지워진 채널이에요.", view=None)
            return
        self.stop()
        await interaction.response.edit_message(content="바꾸는 중…", view=None)
        await self.bot.restart_with_greeting(self.channel_id, self.options[index], interaction.guild)
        await interaction.edit_original_response(content=f"{index + 1}번 인사로 새로 시작했어요.")


class PersonaModal(discord.ui.Modal, title="페르소나"):
    """이 채널에서 {{user}}가 누구인지(이름과 설명). 이름을 비우면 채널을 만든 사람의 이름으로 돌아간다."""

    def __init__(self, bot: "Bot", channel_id: int, name: str, description: str) -> None:
        super().__init__()
        self.bot, self.channel_id = bot, channel_id
        self.name_input = discord.ui.TextInput(label="이름 (비우면 해제)", default=name, max_length=24, required=False)
        self.desc_input = discord.ui.TextInput(label="설명 (성격, 외모, 캐릭터와의 관계 등)", default=description or None,
                                               style=discord.TextStyle.paragraph, max_length=1500, required=False)
        self.add_item(self.name_input)
        self.add_item(self.desc_input)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        name = sanitize_name(self.name_input.value) if (self.name_input.value or "").strip() else ""
        desc = (self.desc_input.value or "").strip()
        if self.bot.bindings.get(self.channel_id) is None:
            await interaction.response.send_message("이미 지워진 채널이에요.", ephemeral=True)
            return
        self.bot.bindings.set_persona(self.channel_id, name, desc)
        msg = (f"이제 이 채널에서 당신은 **{name}**예요." + (" 설명도 저장했어요." if desc else "")
               + " 다음 답변부터 적용되고, 이미 올라간 첫 인사는 그대로예요.") if name else "페르소나를 풀었어요."
        await interaction.response.send_message(msg, ephemeral=True)


# ---- 마지막 답변 아래 버튼: 🔄 재생성 · ◀ 1/3 ▶ 스와이프 · ✏️ 수정 · ➕ 이어쓰기 · ↩️ 되돌리기 ----
SWIPE_ACTIONS = {
    "regen": ("🔄", None, discord.ButtonStyle.primary),
    "prev": ("◀", None, discord.ButtonStyle.secondary),
    "next": ("▶", None, discord.ButtonStyle.secondary),
    "edit": ("✏️", None, discord.ButtonStyle.secondary),
    "cont": ("➕", "이어쓰기", discord.ButtonStyle.secondary),
    "undo": ("↩️", "되돌리기", discord.ButtonStyle.danger),
}
EDIT_LIMIT = 4000  # 모달 입력 한도


class SwipeButton(discord.ui.DynamicItem[discord.ui.Button], template=r"cx:sw:(?P<act>regen|prev|next|edit|cont|undo):(?P<cid>[0-9]+)"):
    def __init__(self, act: str, channel_id: int, disabled: bool = False) -> None:
        emoji, label, style = SWIPE_ACTIONS[act]
        super().__init__(discord.ui.Button(emoji=emoji, label=label, style=style, disabled=disabled,
                                           custom_id=f"cx:sw:{act}:{channel_id}"))
        self.act, self.channel_id = act, channel_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match):
        return cls(match["act"], int(match["cid"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.client.swipe_click(interaction, self.act, self.channel_id)


def swipe_view(channel_id: int, index: int, total: int) -> discord.ui.View:
    """마지막 답변에 붙는 조작 버튼. 첫 줄: 🔄 ◀ 1/3 ▶ ✏️, 둘째 줄: ➕ 이어쓰기, ↩️ 되돌리기."""
    view = discord.ui.View(timeout=None)
    view.add_item(SwipeButton("regen", channel_id))
    view.add_item(SwipeButton("prev", channel_id, disabled=index <= 0))
    view.add_item(discord.ui.Button(label=f"{index + 1}/{total}", style=discord.ButtonStyle.secondary, disabled=True,
                                    custom_id=f"cx:sw:idx:{channel_id}"))
    view.add_item(SwipeButton("next", channel_id, disabled=index >= total - 1))
    view.add_item(SwipeButton("edit", channel_id))
    view.add_item(SwipeButton("cont", channel_id))
    view.add_item(SwipeButton("undo", channel_id))
    return view


class EditModal(discord.ui.Modal, title="답변 수정"):
    """캐릭터의 마지막 답변을 직접 고친다. 고친 내용이 이후 대화 기록에도 그대로 들어간다."""

    def __init__(self, bot: "Bot", channel_id: int, text: str) -> None:
        super().__init__()
        self.bot, self.channel_id = bot, channel_id
        self.text_input = discord.ui.TextInput(label="답변", default=text, style=discord.TextStyle.paragraph,
                                               max_length=EDIT_LIMIT, required=True)
        self.add_item(self.text_input)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self.bot.apply_edit(interaction, self.channel_id, (self.text_input.value or "").strip())
