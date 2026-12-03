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
    "fav": ("⭐", None, discord.ButtonStyle.secondary),
}
EDIT_LIMIT = 4000  # 모달 입력 한도


class SwipeButton(discord.ui.DynamicItem[discord.ui.Button], template=r"cx:sw:(?P<act>regen|prev|next|edit|cont|undo|fav):(?P<cid>[0-9]+)"):
    def __init__(self, act: str, channel_id: int, disabled: bool = False, on: bool = False) -> None:
        emoji, label, style = SWIPE_ACTIONS[act]
        if on:  # 즐겨찾기에 담긴 답변이면 ⭐를 강조한다
            style = discord.ButtonStyle.success
        super().__init__(discord.ui.Button(emoji=emoji, label=label, style=style, disabled=disabled,
                                           row=0 if act in ("regen", "prev", "next", "edit") else 1,
                                           custom_id=f"cx:sw:{act}:{channel_id}"))
        self.act, self.channel_id = act, channel_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match):
        return cls(match["act"], int(match["cid"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.client.swipe_click(interaction, self.act, self.channel_id)


def swipe_view(channel_id: int, index: int, total: int, fav: bool = False) -> discord.ui.View:
    """마지막 답변에 붙는 조작 버튼. 첫 줄: 🔄 ◀ 1/3 ▶ ✏️, 둘째 줄: ➕ 이어쓰기, ⭐ 즐겨찾기, ↩️ 되돌리기."""
    view = discord.ui.View(timeout=None)
    view.add_item(SwipeButton("regen", channel_id))
    view.add_item(SwipeButton("prev", channel_id, disabled=index <= 0))
    view.add_item(discord.ui.Button(label=f"{index + 1}/{total}", style=discord.ButtonStyle.secondary, disabled=True,
                                    row=0, custom_id=f"cx:sw:idx:{channel_id}"))
    view.add_item(SwipeButton("next", channel_id, disabled=index >= total - 1))
    view.add_item(SwipeButton("edit", channel_id))
    view.add_item(SwipeButton("cont", channel_id))
    view.add_item(SwipeButton("fav", channel_id, on=fav))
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


# ---- 채널별 생성 설정 ----
# (키, 입력 창 이름, 변환 함수, 최소, 최대)
SETTING_FIELDS = [
    ("temperature", "온도 (0~2)", float, 0.0, 2.0),
    ("top_p", "top_p (0~1)", float, 0.0, 1.0),
    ("top_k", "top_k (0~200)", int, 0, 200),
    ("max_tokens", "최대 답변 길이 (토큰, 16~8192)", int, 16, 8192),
    ("history_chars", "모델에 보내는 대화 길이 (글자, 500~60000)", int, 500, 60000),
]


def parse_settings(values: dict[str, str]) -> tuple[dict, list[str]]:
    """입력 창의 글을 검사해 (바꿀 값, 오류 목록)을 돌려준다. 빈 칸은 None(서버 기본값으로 되돌림)."""
    changes: dict = {}
    errors: list[str] = []
    for key, label, cast, lo, hi in SETTING_FIELDS:
        raw = (values.get(key) or "").strip()
        if not raw:
            changes[key] = None
            continue
        try:
            value = cast(raw)
        except ValueError:
            errors.append(f"{label}: 숫자를 넣어 주세요.")
            continue
        if not lo <= value <= hi:
            errors.append(f"{label}: {lo}~{hi} 사이로 넣어 주세요.")
        else:
            changes[key] = value
    return changes, errors


def conf_summary(conf: dict, defaults) -> str:
    """지금 적용 중인 생성 설정을 한 줄로(채널 설정이 있으면 표시, 없으면 서버 기본값)."""
    effective = {"temperature": defaults.temperature, "top_p": defaults.top_p, "top_k": defaults.top_k,
                 "max_tokens": defaults.max_tokens, "history_chars": defaults.history_char_budget}
    names = {k: label.split(" (")[0] for k, label, *_ in SETTING_FIELDS}
    return " · ".join(f"{names[k]} {conf.get(k, effective[k])}" + ("*" if k in conf else "") for k in effective)


class SettingsModal(discord.ui.Modal, title="대화 설정"):
    """이 채널의 생성 설정. 빈 칸은 서버 기본값을 씁니다."""

    def __init__(self, bot: "Bot", channel_id: int) -> None:
        super().__init__()
        self.bot, self.channel_id = bot, channel_id
        conf, s = bot.bindings.conf(channel_id), bot.s
        defaults = {"temperature": s.temperature, "top_p": s.top_p, "top_k": s.top_k, "max_tokens": s.max_tokens,
                    "history_chars": s.history_char_budget}
        self.inputs: dict[str, discord.ui.TextInput] = {}
        for key, label, *_ in SETTING_FIELDS:
            item = discord.ui.TextInput(label=label[:45], default=str(conf[key]) if key in conf else None,
                                        placeholder=f"서버 기본값 {defaults[key]}", required=False, max_length=8)
            self.inputs[key] = item
            self.add_item(item)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        changes, errors = parse_settings({k: i.value for k, i in self.inputs.items()})
        if errors:
            await interaction.response.send_message("저장하지 않았어요:\n" + "\n".join(f"- {e}" for e in errors), ephemeral=True)
            return
        if self.bot.bindings.get(self.channel_id) is None:
            await interaction.response.send_message("이미 지워진 채널이에요.", ephemeral=True)
            return
        conf = self.bot.bindings.set_conf(self.channel_id, **changes)
        await interaction.response.send_message(
            "저장했어요. 다음 답변부터 적용돼요. (`*`는 이 채널에서 바꾼 값)\n" + conf_summary(conf, self.bot.s), ephemeral=True)


# ---- 로어북 보기·켜고 끄기 ----
LORE_PAGE = 25


def lore_title(entry) -> str:
    return entry.name or (entry.keys[0] if entry.keys else "") or entry.content[:30]


def lore_active(bot: "Bot", channel_id: int):
    """최근 대화 기준으로 지금 프롬프트에 들어갈 로어북 항목들(채널 설정 반영)."""
    from . import prompt
    got = bot.character_of(channel_id)
    if got is None:
        return None, []
    rec, c = got
    conf = bot.bindings.conf(channel_id)
    if not conf.get("lore", True):
        return c, []
    off = set(conf.get("lore_off", ()))
    depth = c.lore_scan_depth or bot.s.lore_scan_messages
    scan = "\n".join(m["content"] for m in bot.histories.get(channel_id)[-depth:])
    entries = [e for e in c.lorebook if e.index not in off]
    return c, prompt.select_lore(entries, scan, bot.s.lore_char_budget, c.lore_token_budget, c.lore_recursive)


def lore_text(bot: "Bot", channel_id: int) -> str:
    from . import prompt
    c, active = lore_active(bot, channel_id)
    if c is None:
        return "이미 지워진 채널이에요."
    conf = bot.bindings.conf(channel_id)
    off = [i for i in conf.get("lore_off", ()) if any(e.index == i for e in c.lorebook)]
    head = f"**로어북** {len(c.lorebook)}개 · " + ("켜짐" if conf.get("lore", True) else "**꺼짐**") + (f" · 끈 항목 {len(off)}개" if off else "")
    if not c.lorebook:
        return head + "\n이 카드에는 로어북이 없어요."
    lines = [head, "", "지금 프롬프트에 들어갈 항목 (최근 대화 기준):"]
    lines += [f"- {lore_title(e)[:40]} (~{int(prompt.est_tokens(e.content))}토큰)" for e in active[:15]] or ["- 없음"]
    if len(active) > 15:
        lines.append(f"- … 외 {len(active) - 15}개")
    lines.append("\n아래 메뉴에서 **선택된 항목만 켜져요**(선택을 풀면 끔). 키워드가 대화에 나올 때만 실제로 들어가요.")
    return "\n".join(lines)[:1900]


class LoreView(discord.ui.View):
    def __init__(self, bot: "Bot", channel_id: int, user_id: int, page: int = 0) -> None:
        super().__init__(timeout=300)
        self.bot, self.channel_id, self.user_id = bot, channel_id, user_id
        got = bot.character_of(channel_id)
        entries = got[1].lorebook if got else []
        self.pages = max(1, -(-len(entries) // LORE_PAGE))
        self.page = min(max(page, 0), self.pages - 1)
        conf = bot.bindings.conf(channel_id)
        off = set(conf.get("lore_off", ()))
        shown = entries[self.page * LORE_PAGE:(self.page + 1) * LORE_PAGE]
        if shown:
            from . import prompt
            options = [discord.SelectOption(
                label=f"{e.index + 1}. {lore_title(e)}"[:100], value=str(e.index), default=e.index not in off,
                description=(("항상 · " if e.constant else "") + (f"키: {', '.join(e.keys[:3])} · " if e.keys else "")
                             + f"~{int(prompt.est_tokens(e.content))}토큰")[:100]) for e in shown]
            select = discord.ui.Select(placeholder=f"켤 항목 선택 ({self.page + 1}/{self.pages}쪽)", min_values=0,
                                       max_values=len(options), options=options, row=0)
            select.callback = self.picked
            self.select = select
            self.add_item(select)
        toggle = discord.ui.Button(label="로어북 끄기" if conf.get("lore", True) else "로어북 켜기", row=1,
                                   style=discord.ButtonStyle.danger if conf.get("lore", True) else discord.ButtonStyle.success)
        toggle.callback = self.toggled
        self.add_item(toggle)
        all_on = discord.ui.Button(label="모두 켜기", row=1, disabled=not off)
        all_on.callback = self.all_on
        self.add_item(all_on)
        if self.pages > 1:
            prev_b = discord.ui.Button(label="◀", row=1, disabled=self.page == 0)
            next_b = discord.ui.Button(label="▶", row=1, disabled=self.page >= self.pages - 1)
            prev_b.callback, next_b.callback = self.go_prev, self.go_next
            self.add_item(prev_b)
            self.add_item(next_b)

    async def refresh(self, interaction: discord.Interaction, page: int | None = None) -> None:
        view = LoreView(self.bot, self.channel_id, self.user_id, self.page if page is None else page)
        await interaction.response.edit_message(content=lore_text(self.bot, self.channel_id), view=view)

    async def allowed(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("연 사람만 바꿀 수 있어요.", ephemeral=True)
            return False
        if self.bot.bindings.get(self.channel_id) is None:
            await interaction.response.edit_message(content="이미 지워진 채널이에요.", view=None)
            return False
        return True

    async def picked(self, interaction: discord.Interaction) -> None:
        if not await self.allowed(interaction):
            return
        got = self.bot.character_of(self.channel_id)
        page_entries = got[1].lorebook[self.page * LORE_PAGE:(self.page + 1) * LORE_PAGE]
        on = {int(v) for v in self.select.values}
        off = set(self.bot.bindings.conf(self.channel_id).get("lore_off", ()))
        off = (off - {e.index for e in page_entries}) | {e.index for e in page_entries if e.index not in on}
        self.bot.bindings.set_conf(self.channel_id, lore_off=sorted(off) or None)
        await self.refresh(interaction)

    async def toggled(self, interaction: discord.Interaction) -> None:
        if not await self.allowed(interaction):
            return
        enabled = self.bot.bindings.conf(self.channel_id).get("lore", True)
        self.bot.bindings.set_conf(self.channel_id, lore=None if not enabled else False)
        await self.refresh(interaction)

    async def all_on(self, interaction: discord.Interaction) -> None:
        if await self.allowed(interaction):
            self.bot.bindings.set_conf(self.channel_id, lore_off=None)
            await self.refresh(interaction)

    async def go_prev(self, interaction: discord.Interaction) -> None:
        if await self.allowed(interaction):
            await self.refresh(interaction, self.page - 1)

    async def go_next(self, interaction: discord.Interaction) -> None:
        if await self.allowed(interaction):
            await self.refresh(interaction, self.page + 1)


def stats_text(stats: dict | None) -> str:
    """마지막 요청의 토큰 수와 속도를 사람이 읽는 글로."""
    if not stats:
        return "아직 이 채널에서 모델을 부른 기록이 없어요. 한 번 대화한 뒤에 다시 확인해 주세요."

    def n(v, unit=""):
        return "-" if v is None else (f"{v:,.1f}{unit}" if isinstance(v, float) else f"{v:,}{unit}")
    lines = [f"모델: {stats.get('model') or '?'}",
             f"입력(프롬프트) {n(stats.get('prompt_tokens'), ' 토큰')} · 출력 {n(stats.get('completion_tokens'), ' 토큰')}",
             f"생성 속도 {n(stats.get('tokens_per_second'), ' 토큰/초')} · 프롬프트 처리 {n(stats.get('prompt_per_second'), ' 토큰/초')}",
             f"걸린 시간 {n(stats.get('seconds'), '초')}" + (f" · 첫 토큰까지 {n(stats.get('first_token'), '초')}" if stats.get('first_token') is not None else "")]
    return "\n".join(lines)


# ---- 채널별 모델 선택(로컬 / CLI 브리지) ----
class ModelView(discord.ui.View):
    """이 채널의 캐릭터가 쓸 모델을 고른다. 고르면 다음 답변부터 그 경로로 간다(대화 기록은 그대로)."""

    def __init__(self, bot: "Bot", channel_id: int, user_id: int) -> None:
        super().__init__(timeout=120)
        self.bot, self.channel_id, self.user_id = bot, channel_id, user_id
        routes = bot.s.backends()
        current = bot.bindings.conf(channel_id).get("backend") or "local"
        select = discord.ui.Select(
            placeholder="모델 선택",
            options=[discord.SelectOption(label=r["label"][:100], value=name, default=name == current) for name, r in routes.items()])
        select.callback = self.chosen
        self.select = select
        self.add_item(select)

    async def chosen(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("연 사람만 고를 수 있어요.", ephemeral=True)
            return
        name = self.select.values[0]
        routes = self.bot.s.backends()
        if self.bot.bindings.get(self.channel_id) is None or name not in routes:
            await interaction.response.edit_message(content="바꿀 수 없어요. 채널이 지워졌거나 지금은 쓸 수 없는 모델이에요.", view=None)
            return
        self.bot.bindings.set_conf(self.channel_id, backend=None if name == "local" else name)
        self.stop()
        await interaction.response.edit_message(content=f"이 채널은 이제 **{routes[name]['label']}**를 써요. 다음 답변부터 적용돼요.", view=None)


# ---- 채널별 추가 지침 ----
NOTE_LIMIT = 1500


class NoteModal(discord.ui.Modal, title="추가 지침"):
    """이 채널의 캐릭터에게만 덧붙이는 지침(문체, 규칙, 분위기 등). 시스템 프롬프트 끝에 붙어서 매 답변에 적용된다. 비우면 해제."""

    def __init__(self, bot: "Bot", channel_id: int, text: str) -> None:
        super().__init__()
        self.bot, self.channel_id = bot, channel_id
        self.text_input = discord.ui.TextInput(label="추가 지침 (비우면 해제)", default=text or None, required=False,
                                               style=discord.TextStyle.paragraph, max_length=NOTE_LIMIT,
                                               placeholder="예: 답변은 두 문단 이내로, 존댓말을 유지해 줘.")
        self.add_item(self.text_input)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if self.bot.bindings.get(self.channel_id) is None:
            await interaction.response.send_message("이미 지워진 채널이에요.", ephemeral=True)
            return
        text = (self.text_input.value or "").strip()
        self.bot.bindings.set_conf(self.channel_id, extra=text or None)
        await interaction.response.send_message(
            f"추가 지침을 저장했어요({len(text)}자). 다음 답변부터 적용돼요." if text else "추가 지침을 풀었어요.", ephemeral=True)


# ---- 즐겨찾기 ----
FAV_PAGE = 5


def fav_text(bot: "Bot", channel_id: int, page: int = 0) -> str:
    items = bot.favorites.list(channel_id)
    if not items:
        return "즐겨찾기한 답변이 없어요. 답변 아래의 ⭐를 눌러 담아 보세요."
    pages = max(1, -(-len(items) // FAV_PAGE))
    page = min(max(page, 0), pages - 1)
    lines = [f"**⭐ 즐겨찾기 {len(items)}개** ({page + 1}/{pages}쪽)"]
    for i, item in list(enumerate(items))[page * FAV_PAGE:(page + 1) * FAV_PAGE]:
        flat = re.sub(r"\s+", " ", item["text"]).strip()
        lines.append(f"**{i + 1}.** {flat[:200]}{'…' if len(flat) > 200 else ''}")
    return "\n".join(lines)[:1900]


class FavoritesView(discord.ui.View):
    """즐겨찾기 목록. 쪽을 넘기고, 고른 항목을 목록에서 뺀다."""

    def __init__(self, bot: "Bot", channel_id: int, user_id: int, page: int = 0) -> None:
        super().__init__(timeout=300)
        self.bot, self.channel_id, self.user_id = bot, channel_id, user_id
        items = bot.favorites.list(channel_id)
        self.pages = max(1, -(-len(items) // FAV_PAGE))
        self.page = min(max(page, 0), self.pages - 1)
        shown = list(enumerate(items))[self.page * FAV_PAGE:(self.page + 1) * FAV_PAGE]
        if shown:
            select = discord.ui.Select(
                placeholder="목록에서 뺄 항목 선택", min_values=1, max_values=len(shown), row=0,
                options=[discord.SelectOption(label=f"{i + 1}. {preview(item['text'], 90)}"[:100], value=str(i)) for i, item in shown])
            select.callback = self.removed
            self.select = select
            self.add_item(select)
        if self.pages > 1:
            prev_b = discord.ui.Button(label="◀", row=1, disabled=self.page == 0)
            next_b = discord.ui.Button(label="▶", row=1, disabled=self.page >= self.pages - 1)
            prev_b.callback, next_b.callback = self.go_prev, self.go_next
            self.add_item(prev_b)
            self.add_item(next_b)

    async def refresh(self, interaction: discord.Interaction, page: int) -> None:
        await interaction.response.edit_message(content=fav_text(self.bot, self.channel_id, page),
                                                view=FavoritesView(self.bot, self.channel_id, self.user_id, page))

    async def allowed(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("연 사람만 바꿀 수 있어요.", ephemeral=True)
            return False
        return True

    async def removed(self, interaction: discord.Interaction) -> None:
        if await self.allowed(interaction):
            self.bot.favorites.remove(self.channel_id, {int(v) for v in self.select.values})
            await self.refresh(interaction, self.page)

    async def go_prev(self, interaction: discord.Interaction) -> None:
        if await self.allowed(interaction):
            await self.refresh(interaction, self.page - 1)

    async def go_next(self, interaction: discord.Interaction) -> None:
        if await self.allowed(interaction):
            await self.refresh(interaction, self.page + 1)


# ---- 생성 중 실시간 메시지의 ⏹ 중지 버튼 ----
class StopButton(discord.ui.DynamicItem[discord.ui.Button], template=r"cx:stop:(?P<cid>[0-9]+)"):
    def __init__(self, channel_id: int) -> None:
        super().__init__(discord.ui.Button(emoji="⏹️", label="중지", style=discord.ButtonStyle.danger,
                                           custom_id=f"cx:stop:{channel_id}"))
        self.channel_id = channel_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match):
        return cls(int(match["cid"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.client.stop_generation(interaction, self.channel_id)


def stop_view(channel_id: int) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(StopButton(channel_id))
    return view


def stream_preview(text: str, limit: int = 1900) -> str:
    """실시간 메시지에 보일 글: 디스코드 길이 제한 안에서 뒷부분만, 끝에 커서(▌)를 붙인다."""
    shown = text if len(text) <= limit else "…" + text[-(limit - 1):]
    return shown + " ▌"
