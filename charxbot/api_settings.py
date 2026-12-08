"""디스코드 앱 소유자가 로컬 모델 연결을 바꾸는 설정 화면."""
from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import aiohttp
import discord
from yarl import URL

if TYPE_CHECKING:
    from .app import Bot
    from .config import Settings


def local_api_urls(value: str) -> tuple[str, str]:
    """서버 기본 주소, /v1 주소, 전체 생성 주소를 받아 두 API 경로를 돌려준다."""
    value = value.strip()
    if any(char.isspace() or ord(char) < 32 for char in value):
        raise ValueError("공백이 없는 HTTP 또는 HTTPS 주소를 입력해 주세요.")
    url = URL(value)
    if (url.scheme not in {"http", "https"} or not url.host or not url.port
            or url.user is not None or "?" in value or "#" in value):
        raise ValueError("계정 정보나 쿼리 없이 HTTP 또는 HTTPS 주소를 입력해 주세요.")
    path = url.raw_path.rstrip("/")
    if path.endswith("/v1/chat/completions"):
        path = path.removesuffix("/chat/completions")
    elif not path.endswith("/v1"):
        path += "/v1"
    api = url.with_path(path, encoded=True)
    return str(api / "chat" / "completions"), str(api / "models")


async def discover_models(url: str) -> list[str]:
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5)) as session:
        async with session.get(url, allow_redirects=False) as response:
            if response.status != 200:
                return []
            data = await response.json()
    rows = data.get("data") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return []
    models = (row.get("id") for row in rows if isinstance(row, dict))
    return list(dict.fromkeys(model for model in models if isinstance(model, str) and model.strip()))


async def can_edit_api(bot: Bot, interaction: discord.Interaction) -> bool:
    app = bot.application
    if app is not None:
        owner_id = app.team.owner_id if app.team else app.owner.id
        if interaction.user.id == owner_id:
            return True
    await interaction.response.send_message("디스코드 앱 소유자만 API 설정을 바꿀 수 있어요.", ephemeral=True)
    return False


class LocalAPIModal(discord.ui.Modal, title="로컬 API 설정"):
    def __init__(self, bot: Bot) -> None:
        super().__init__(timeout=300)
        self.bot, self.previous = bot, bot.s
        self.address = discord.ui.TextInput(label="로컬 API 주소 (포트 포함)", default=bot.s.llm_url,
                                            placeholder="http://127.0.0.1:8081", max_length=1000)
        self.add_item(self.address)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not await can_edit_api(self.bot, interaction):
            return
        try:
            chat_url, models_url = local_api_urls(self.address.value)
        except ValueError:
            await interaction.response.send_message("주소를 확인해 주세요. 예: `http://127.0.0.1:8081`", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            models = await discover_models(models_url)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
            models = []
        if len(models) == 1:
            message = self.bot.save_local_api(self.previous, chat_url, models[0])
            await interaction.edit_original_response(content=message, allowed_mentions=discord.AllowedMentions.none())
        elif models:
            await interaction.edit_original_response(content="이 서버에서 사용할 모델을 골라 주세요.",
                                                     view=ModelPicker(self.bot, self.previous, chat_url, models))
        else:
            await interaction.edit_original_response(content="모델 목록을 가져오지 못했어요. 주소를 확인하거나 모델 ID를 직접 입력해 주세요.",
                                                     view=ManualModelView(self.bot, self.previous, chat_url))


class ModelPicker(discord.ui.View):
    def __init__(self, bot: Bot, previous: Settings, url: str, models: list[str]) -> None:
        super().__init__(timeout=300)
        self.bot, self.previous, self.url, self.models = bot, previous, url, models
        self.offset = 0
        self.picker = discord.ui.Select(placeholder="로컬 모델 선택")
        self.picker.callback = self.choose
        self.add_item(self.picker)
        if len(models) <= 25:
            self.remove_item(self.back)
            self.remove_item(self.forward)
        self.refresh_options()

    def refresh_options(self) -> None:
        stop = min(self.offset + 25, len(self.models))
        self.picker.options = [discord.SelectOption(label=self.models[i][:100], value=str(i))
                               for i in range(self.offset, stop)]
        self.back.disabled = self.offset == 0
        self.forward.disabled = stop == len(self.models)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await can_edit_api(self.bot, interaction)

    async def choose(self, interaction: discord.Interaction) -> None:
        model = self.models[int(self.picker.values[0])]
        message = self.bot.save_local_api(self.previous, self.url, model)
        await interaction.response.edit_message(content=message, view=None, allowed_mentions=discord.AllowedMentions.none())
        self.stop()

    @discord.ui.button(label="이전", style=discord.ButtonStyle.secondary, row=1)
    async def back(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.offset = max(0, self.offset - 25)
        self.refresh_options()
        await interaction.response.edit_message(view=self)

    @discord.ui.button(label="다음", style=discord.ButtonStyle.secondary, row=1)
    async def forward(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.offset = min(self.offset + 25, (len(self.models) - 1) // 25 * 25)
        self.refresh_options()
        await interaction.response.edit_message(view=self)


class ManualModelView(discord.ui.View):
    def __init__(self, bot: Bot, previous: Settings, url: str) -> None:
        super().__init__(timeout=300)
        self.bot, self.previous, self.url = bot, previous, url

    @discord.ui.button(label="모델 ID 직접 입력", style=discord.ButtonStyle.secondary)
    async def manual(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if await can_edit_api(self.bot, interaction):
            await interaction.response.send_modal(ManualModelModal(self.bot, self.previous, self.url))


class ManualModelModal(discord.ui.Modal, title="로컬 모델 ID"):
    model = discord.ui.TextInput(label="모델 ID", max_length=1000)

    def __init__(self, bot: Bot, previous: Settings, url: str) -> None:
        super().__init__(timeout=300)
        self.bot, self.previous, self.url = bot, previous, url

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not await can_edit_api(self.bot, interaction):
            return
        model = self.model.value.strip()
        message = (self.bot.save_local_api(self.previous, self.url, model) if model
                   else "모델 ID를 입력해 주세요.")
        await interaction.response.send_message(message, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
