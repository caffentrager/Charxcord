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
    "greet": ("첫 인사", "💬", discord.ButtonStyle.primary),
    "set": ("설정", "⚙️", discord.ButtonStyle.secondary),
    "lore": ("로어북", "📖", discord.ButtonStyle.secondary),
    "persona": ("페르소나", "👤", discord.ButtonStyle.secondary),
    "note": ("지침", "📝", discord.ButtonStyle.secondary),
}
OPEN_ACTIONS = ("greet", "set", "lore", "persona", "note")  # 누르면 설정 창을 여는 버튼들(둘째 줄)


class PanelButton(discord.ui.DynamicItem[discord.ui.Button], template=r"cx:(?P<act>del|redo|greet|set|lore|persona|note):(?P<kind>c):(?P<cid>[0-9]+)"):
    def __init__(self, act: str, kind: str, channel_id: int) -> None:
        label, emoji, style = ACTIONS[act]
        super().__init__(discord.ui.Button(label=label, emoji=emoji, style=style, row=1 if act in OPEN_ACTIONS else 0,
                                           custom_id=f"cx:{act}:{kind}:{channel_id}"))
        self.act, self.kind, self.channel_id = act, kind, channel_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match):
        return cls(match["act"], match["kind"], int(match["cid"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.client.panel_click(interaction, self.act, self.kind, self.channel_id)


def panel_extras(char) -> tuple[str, ...]:
    """카드에 맞게 보일 설정 버튼: 설정·페르소나는 항상, 첫 인사는 인사가 둘 이상일 때, 로어북은 항목이 있을 때만."""
    from .prompt import greeting_options
    out = []
    if len(greeting_options(char, "x")) > 1:
        out.append("greet")
    out.append("set")
    if char.lorebook:
        out.append("lore")
    out.append("persona")
    out.append("note")
    return tuple(out)


def panel_view(kind: str, channel_id: int, extras: tuple[str, ...] = ()) -> discord.ui.View:
    """안내 메시지에 붙일 버튼. 첫 줄은 🗑️ 삭제·🔄 재생성, 둘째 줄은 extras(첫 인사·설정·로어북·페르소나).
    timeout=None이라 메시지가 있는 동안 계속 눌린다."""
    view = discord.ui.View(timeout=None)
    for act in ("del", "redo", *(a for a in OPEN_ACTIONS if a in extras)):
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


def main_guide(s, duo: bool, backend: str | None = None) -> str:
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
    model_lines: list[str] = []
    if s.bridge_url:  # 로컬 말고 고를 모델이 있을 때만 모델 안내를 넣는다
        routes = s.backends()
        label = routes.get(backend or "local", routes["local"])["label"]
        model_lines = [
            f"- **새로 만드는 캐릭터의 모델: {label}** — 아래 메뉴에서 바꿔요(채널 관리 권한). 이미 만든 채널은 `/캐릭터 모델`로 바꿔요.",
            "- Claude·Codex(CLI 브리지)는 로컬보다 느리고 구독 사용량을 쓰며, 온도·최대 토큰 같은 생성 설정은 적용되지 않아요.",
        ]
    return "\n".join([
        "## 📎 캐릭터 메인 채널",
        "`.charx` 카드를 올리면 캐릭터 이름으로 새 채널을 만들고, 첫 인사를 올려요. 그 채널에서는 멘션 없이 모든 말에 캐릭터가 답해요.",
        "- 파일이 너무 커서 안 올라가면 **RisuRealm 캐릭터 주소**(`realm.risuai.net/character/…`)를 붙여 넣으세요. 봇이 직접 받아와요.",
        "- 만든 뒤 안내 메시지의 **🗑️ 삭제**, **🔄 삭제 후 재생성** 버튼을 쓸 수 있어요(올린 사람 또는 채널 관리 권한, 확인 창이 떠요). 삭제하면 올린 charx 메시지와 안내도 같이 지워져요.",
        "- 채널에서 `//`로 시작하는 말에는 답하지 않아요. 가장 최근 답변 아래 버튼으로 🔄 재생성, ◀▶ 후보 넘기기, ✏️ 수정, ➕ 이어쓰기, ↩️ 되돌리기를 쓸 수 있어요.",
        "- `/캐릭터 인사`로 첫 인사를 고르고, `/캐릭터 페르소나`로 내 이름과 설정을 정해요. `/캐릭터 설정`(생성 설정), `/캐릭터 로어북`, `/캐릭터 통계`, `/캐릭터 내보내기`도 있어요. `/캐릭터 초기화`는 처음부터 다시 시작해요.",
        "- 답변을 우클릭 → 앱 → **여기서 분기**로 다른 전개를 새 채널에서 이어가요. `/캐릭터 복제`·`보관`·`비공개`·`공유`, 답변 아래 ⭐ 즐겨찾기(`/캐릭터 즐겨찾기`), `/캐릭터 지침`(이 채널 전용 추가 지침), ⏹ 생성 중지도 있어요.",
        *model_lines,
        limits,
    ])




class ModelSelect(discord.ui.DynamicItem[discord.ui.Select], template=r"cx:mdl:(?P<cid>[0-9]+)"):
    """메인 채널 맨 위 안내 메시지의 모델 선택 메뉴. 고르면 그 메인 채널에서 새로 만드는 캐릭터가 쓸 모델이 바뀐다."""

    def __init__(self, channel_id: int, routes: dict[str, dict], current: str | None = None) -> None:
        options = [discord.SelectOption(label=r["label"][:100], value=name, default=name == (current or "local"),
                                        description=("이 PC에서 도는 모델" if name == "local" else "CLI 브리지 · 느림, 구독 사용량 소모")[:100])
                   for name, r in routes.items()]
        super().__init__(discord.ui.Select(placeholder="새로 만드는 캐릭터가 쓸 모델", options=options,
                                           custom_id=f"cx:mdl:{channel_id}"))
        self.channel_id = channel_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Select, match: re.Match):
        return cls(int(match["cid"]), interaction.client.s.backends())

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.client.model_picked(interaction, self.channel_id, self.item.values[0])


def model_view(channel_id: int, routes: dict[str, dict], current: str | None) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(ModelSelect(channel_id, routes, current))
    return view
