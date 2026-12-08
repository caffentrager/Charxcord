"""디스코드 봇 본체: 메인 채널의 charx 업로드 → 캐릭터 채널 생성, 캐릭터 채널 대화."""
from __future__ import annotations

import asyncio
import logging
import sys
import time
from collections import defaultdict
from dataclasses import replace

import aiohttp
import discord
from discord import app_commands

from . import charx, prompt
from .api_settings import local_api_urls
from .charx import Character, CharxError
from .chat import ChatEngine
from .commands import register_commands
from . import realm
from .config import ROOT, Settings, load_env
from .duo import DuoManager
from .llm import LLMClient
from .chatui import (EDIT_LIMIT, MAX_OPTIONS, EditModal, GreetingView, LoreView, NoteModal, PersonaModal, SettingsModal,
                     StopButton, SwipeButton, lore_text, stop_view, stream_preview, swipe_view)
from .panel import (OPEN_ACTIONS, ConfirmView, ModelSelect, PanelButton, main_guide, model_view, notice_text, panel_extras,
                    panel_view)
from .status import extract_status
from .sessions import SessionManager
from .store import Bindings, FavoriteStore, HistoryStore, Library, MsgMapStore, SwipeStore, read_json, write_json
from .textutil import channel_name, chunk, sanitize_name, split_reply

log = logging.getLogger("charxbot")
NO_MENTIONS = discord.AllowedMentions.none()  # 모델이 @everyone 등을 만들어도 핑이 가지 않게
DELETE_EMOJI = "❌"  # 메인 채널의 안내 메시지에 달리고, 누르면 만든 채널이 지워진다


class Bot(discord.Client):
    def __init__(self, settings: Settings, llm: LLMClient | None = None) -> None:
        intents = discord.Intents.default()
        intents.message_content = True  # 개발자 포털에서도 켜야 함
        super().__init__(intents=intents)
        self.local_api_path = settings.data_dir / "local_api.json"
        saved_api = read_json(self.local_api_path, {})
        if isinstance(saved_api, dict):
            url, model = saved_api.get("url"), saved_api.get("model")
            if isinstance(url, str) and isinstance(model, str) and model.strip():
                try:
                    chat_url, _ = local_api_urls(url)
                except ValueError:
                    log.warning("저장된 로컬 API 주소가 잘못되어 시작 설정을 사용합니다.")
                else:
                    settings = replace(settings, llm_url=chat_url, llm_model=model)
                    if isinstance(llm, LLMClient):
                        llm.s = settings
        self.s = settings
        self.llm = llm or LLMClient(settings)
        self.library = Library(settings.data_dir)
        self.bindings = Bindings(settings.data_dir)
        self.histories = HistoryStore(settings.data_dir, max(settings.history_keep_turns, settings.history_turns) * 2)
        self.swipes = SwipeStore(settings.data_dir)  # 마지막 답변의 후보들과 조작 버튼 상태
        self.favorites = FavoriteStore(settings.data_dir)  # ⭐ 즐겨찾기한 답변
        self.msgmap = MsgMapStore(settings.data_dir)  # 답변이 올라간 메시지들(분기 지점을 찾는 데 쓴다)
        self.engine = ChatEngine(settings, self.llm, self.histories)
        self.duo = DuoManager(self)
        self.sessions = SessionManager(self)  # 분기·복제, 보관·복원, 비공개·공유
        self.engine.conf_for = self.bindings.conf  # 채널별 설정(/캐릭터 설정, /캐릭터 로어북)을 엔진이 읽는다
        self._http: aiohttp.ClientSession | None = None
        self._busy: set[int] = set()  # 삭제·재생성 버튼을 처리 중인 채널
        self.generations: dict[int, asyncio.Task] = {}  # 지금 답변을 만드는 중인 채널의 작업(⏹ 중지로 취소)
        self.locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._last_upload: dict[int, float] = {}
        self.started = time.monotonic()
        self.tree = app_commands.CommandTree(self)
        register_commands(self)

    def save_local_api(self, previous: Settings, url: str, model: str) -> str:
        if previous is not self.s:
            return "다른 창에서 API 설정이 바뀌었어요. `/봇설정 api`를 다시 열어 주세요."
        updated = replace(self.s, llm_url=url, llm_model=model)
        try:
            write_json(self.local_api_path, {"url": url, "model": model})
        except OSError:
            log.exception("로컬 API 설정 저장 실패")
            return "API 설정을 저장하지 못했어요. 파일 권한을 확인해 주세요."
        self.s = self.llm.s = self.engine.s = updated
        display_model = discord.utils.escape_markdown(model[:200])
        return f"로컬 API 설정을 저장했어요. 다음 요청부터 적용돼요.\n모델: {display_model}"

    # ---- 조회 ----
    def main_channels(self) -> set[int]:
        """charx를 올리는 메인 채널: .env의 MAIN_CHANNEL_IDS + /메인채널 설정으로 추가한 채널."""
        return set(self.s.main_channel_ids) | self.bindings.main_channels()

    def duo_main_channels(self) -> set[int]:
        """다수대화 메인 채널: 여기에 charx를 두 장 올리면 두 캐릭터가 대화하는 채널이 만들어진다."""
        return set(self.s.duo_main_channel_ids) | self.bindings.duo_main_channels()

    @staticmethod
    def user_name(rec: dict) -> str:
        """대화에서 {{user}}로 쓸 이름: 채널의 페르소나 이름, 없으면 채널을 만든 사람의 이름."""
        return (rec.get("persona") or {}).get("name") or rec["owner_name"]

    @staticmethod
    def persona_note(rec: dict) -> str:
        """페르소나 설명을 시스템 프롬프트 끝에 붙일 안내로. 설명이 없으면 빈 문자열."""
        desc = ((rec.get("persona") or {}).get("description") or "").strip()
        return ("[{{user}}의 설정]\n" + desc) if desc else ""

    async def restart_with_greeting(self, channel_id: int, opening: str, guild=None) -> None:
        """대화 기억을 지우고 고른 첫 인사로 새로 시작한다."""
        got = self.character_of(channel_id)
        channel = self.get_channel(channel_id) or (guild.get_channel(channel_id) if guild else None)
        if got is None or channel is None:
            return
        async with self.locks[channel_id]:
            await self.post_opening(channel, got[0]["character"], opening)

    @staticmethod
    def extra_note(rec: dict) -> str:
        """채널의 추가 지침(📝)을 시스템 프롬프트 끝에 붙일 글로. 없으면 빈 문자열."""
        extra = ((rec.get("conf") or {}).get("extra") or "").strip()
        return ("[추가 지침]\n" + extra) if extra else ""

    def chat_note(self, rec: dict) -> str:
        """모델에 보내는 시스템 프롬프트 끝에 붙일 채널별 안내: 페르소나 설명과 추가 지침."""
        return "\n\n".join(x for x in (self.persona_note(rec), self.extra_note(rec)) if x)

    def character_of(self, channel_id: int) -> tuple[dict, Character] | None:
        rec = self.bindings.get(channel_id)
        char = self.library.get(rec["character"]) if rec else None
        return (rec, char) if rec and char else None

    def forget_channel(self, channel_id: int) -> dict | None:
        """채널이 지워졌을 때 연결과 대화 기억을 정리하고, 아무도 안 쓰는 캐릭터 파일도 지운다. 지운 연결 기록을 돌려준다."""
        rec = self.bindings.unbind(channel_id)
        self.histories.delete(channel_id)
        self.swipes.delete(channel_id)
        self.favorites.delete(channel_id)
        self.msgmap.delete(channel_id)
        if rec and not self.bindings.uses(rec["character"]):
            self.library.remove(rec["character"])
        return rec

    async def remove_character_channel(self, channel_id: int, reason: str, channel=None) -> bool:
        """캐릭터 채널을 지운다: 연결·기억 정리, 디스코드 채널 삭제, 메인 채널의 안내 메시지에 '삭제됨' 표시."""
        got = self.character_of(channel_id)
        name = got[1].name if got else "캐릭터"
        rec = self.forget_channel(channel_id)
        if rec is None:
            return False
        channel = channel or self.get_channel(channel_id)
        if channel is not None:
            try:
                await channel.delete(reason=reason)
            except discord.HTTPException as e:
                log.warning("채널 삭제 실패: %s", e)
        await self.mark_notice(rec, f"~~**{name}** 채널을 만들었어요~~ · 채널이 삭제됐어요.")
        await self.delete_sources(rec)
        return True

    async def delete_sources(self, rec: dict) -> None:
        """채널을 만든 업로드 메시지(받은 charx)를 메인 채널에서 지운다. 같은 메시지로 만든 다른 채널이 남아 있으면 남겨 둔다.
        메시지 관리 권한이 없으면 지우지 못하고 로그만 남긴다."""
        for chan, mid in rec.get("sources", []):
            if self.bindings.source_in_use(mid):
                continue
            try:
                await self.get_partial_messageable(chan).get_partial_message(mid).delete()
            except discord.NotFound:
                pass
            except discord.HTTPException as e:
                log.info("업로드 메시지를 지우지 못했어요(메시지 관리 권한 확인): %s", e)

    async def post_main_guide(self, channel: discord.TextChannel, duo: bool = False) -> None:
        """메인 채널 맨 위에 사용법 안내를 올리고 고정한다. 이전 안내가 있으면 지우고 새로 올린다.
        일반 메인 채널에 CLI 브리지가 설정돼 있으면 안내에 모델 선택 메뉴가 붙는다."""
        conf = self.bindings.main_conf(channel.id)
        if conf.get("guide"):
            try:
                await channel.get_partial_message(conf["guide"]).delete()
            except discord.HTTPException:
                pass
        current = conf.get("backend")
        kw = {"view": model_view(channel.id, self.s.backends(), current)} if (self.s.bridge_url and not duo) else {}
        try:
            msg = await channel.send(main_guide(self.s, duo, current), allowed_mentions=NO_MENTIONS, **kw)
        except discord.HTTPException as e:
            log.warning("안내 메시지를 올리지 못했어요: %s", e)
            return
        self.bindings.set_main_conf(channel.id, guide=msg.id)
        try:
            await msg.pin()
        except discord.HTTPException:
            pass  # 메시지 관리 권한이 없으면 고정만 빠진다

    async def model_picked(self, interaction: discord.Interaction, main_id: int, name: str) -> None:
        """메인 채널 안내의 모델 메뉴에서 고른 값을 저장한다(채널 관리 권한). 이후 이 메인 채널에서 만드는 캐릭터가 그 모델을 쓴다."""
        routes = self.s.backends()
        if not interaction.permissions.manage_channels:
            await interaction.response.send_message("채널 관리 권한이 있는 사람만 바꿀 수 있어요.", ephemeral=True)
            return
        if name not in routes:
            await interaction.response.send_message("지금은 쓸 수 없는 모델이에요.", ephemeral=True)
            return
        backend = None if name == "local" else name
        self.bindings.set_main_conf(main_id, backend=backend)
        await interaction.response.edit_message(content=main_guide(self.s, False, backend),
                                                view=model_view(main_id, routes, backend))
        await interaction.followup.send(
            f"이제 이 메인 채널에서 새로 만드는 캐릭터는 **{routes[name]['label']}**를 써요. 이미 만든 채널은 그대로예요(`/캐릭터 모델`로 바꿀 수 있어요).",
            ephemeral=True)

    async def mark_notice(self, rec: dict, text: str) -> None:
        """메인 채널의 '채널을 만들었어요' 안내 메시지를 지운다. 지우지 못하면(메시지 관리 권한 없음) 글을 text로 고치고 버튼·반응을 뗀다."""
        mid, cid = rec.get("notice_message"), rec.get("notice_channel")
        if not mid or not cid:
            return
        msg = self.get_partial_messageable(cid).get_partial_message(mid)
        try:
            await msg.delete()
            return
        except discord.NotFound:
            return
        except discord.HTTPException as e:
            log.info("안내 메시지를 지우지 못해 글만 고쳐요(메시지 관리 권한 확인): %s", e)
        try:
            await msg.edit(content=text, view=None)
            await msg.clear_reactions()
        except discord.HTTPException as e:
            log.info("안내 메시지 정리 실패(무시): %s", e)

    async def refresh_notice(self, rec: dict, text: str, view) -> None:
        """메인 채널의 안내 메시지를 새 내용과 버튼으로 바꾼다(삭제 후 재생성에서 새 채널을 가리키게)."""
        mid, cid = rec.get("notice_message"), rec.get("notice_channel")
        if not mid or not cid:
            return
        try:
            await self.get_partial_messageable(cid).get_partial_message(mid).edit(content=text, view=view)
        except discord.HTTPException as e:
            log.info("안내 메시지를 고치지 못했어요(무시): %s", e)

    # ---- 안내 메시지 버튼: 삭제 / 삭제 후 재생성 ----
    async def open_ui(self, interaction: discord.Interaction, act: str, channel_id: int) -> None:
        """설정 창을 연다: 첫 인사 고르기, 생성 설정, 로어북, 페르소나. 슬래시 명령과 안내 메시지의 버튼이 함께 쓴다(권한은 부르는 쪽이 확인)."""
        got = self.character_of(channel_id)
        if got is None:
            await interaction.response.send_message("이미 지워진 채널이에요.", ephemeral=True)
            return
        rec, c = got
        if act == "set":
            await interaction.response.send_modal(SettingsModal(self, channel_id))
        elif act == "note":
            await interaction.response.send_modal(NoteModal(self, channel_id, (rec.get("conf") or {}).get("extra", "")))
        elif act == "persona":
            p = rec.get("persona") or {}
            await interaction.response.send_modal(PersonaModal(self, channel_id, p.get("name", ""), p.get("description", "")))
        elif act == "lore":
            await interaction.response.send_message(lore_text(self, channel_id),
                                                    view=LoreView(self, channel_id, interaction.user.id), ephemeral=True)
        elif act == "greet":
            options = prompt.greeting_options(c, self.user_name(rec))
            if len(options) < 2:
                await interaction.response.send_message("이 카드는 첫 인사가 하나뿐이에요.", ephemeral=True)
                return
            note = f" (앞의 {MAX_OPTIONS}개만 보여요)" if len(options) > MAX_OPTIONS else ""
            await interaction.response.send_message(
                f"첫 인사 {len(options)}개{note} 중에 고르면 **대화 기억이 지워지고** 그 인사로 새로 시작해요.",
                view=GreetingView(self, channel_id, interaction.user.id, options), ephemeral=True)

    async def panel_click(self, interaction: discord.Interaction, act: str, kind: str, channel_id: int) -> None:
        rec = self.bindings.get(channel_id)
        if rec is None:
            await interaction.response.send_message("이미 지워진 채널이에요.", ephemeral=True)
            return
        if interaction.user.id != rec["owner_id"] and not interaction.permissions.manage_channels:
            await interaction.response.send_message("올린 사람이나 채널 관리 권한이 있는 사람만 쓸 수 있어요.", ephemeral=True)
            return
        if act in OPEN_ACTIONS:  # 설정 창을 여는 버튼: 확인 없이 바로 연다
            await self.open_ui(interaction, act, channel_id)
            return
        got = self.character_of(channel_id)
        name = got[1].name if got else "캐릭터"
        if act == "del":
            ask = f"**{name}** 채널과 대화 기록을 지울까요? 올린 charx 메시지와 이 안내 메시지도 함께 지워져요."
        else:
            ask = (f"**{name}** 채널을 지우고 같은 캐릭터로 새 채널을 만들까요? 지금까지의 대화는 사라지고 첫 인사부터 다시 시작해요. "
                   "올린 charx 메시지는 그대로 남아요.")

        async def go(i: discord.Interaction) -> None:
            if channel_id in self._busy:  # 같은 채널에 대한 요청이 겹치지 않게
                await i.response.send_message("이미 처리 중이에요.", ephemeral=True)
                return
            self._busy.add(channel_id)
            try:
                await i.response.edit_message(content="처리 중…", view=None)
                if act == "del":
                    await self.remove_character_channel(channel_id, f"버튼으로 삭제: {i.user}")
                    result = "삭제했어요."
                else:
                    new = await self.recreate_character_channel(channel_id, i.guild, f"버튼으로 재생성: {i.user}")
                    result = (f"새 채널을 만들었어요: {new.mention}" if new
                              else "다시 만들지 못했어요. 봇의 권한과 서버의 채널 수 제한을 확인해 주세요.")
                await i.edit_original_response(content=result)
            except discord.HTTPException:
                log.exception("버튼 처리 실패")
            finally:
                self._busy.discard(channel_id)

        await interaction.response.send_message(ask, view=ConfirmView(interaction.user.id, go), ephemeral=True)

    async def recreate_character_channel(self, channel_id: int, guild: discord.Guild | None, reason: str):
        """같은 캐릭터로 새 채널을 만들고 옛 채널을 지운다. 대화 기록은 비우고 첫 인사부터 시작한다.
        올린 사람과 메인 채널의 업로드·안내 메시지 기록은 새 채널로 이어서, 안내 메시지는 새 채널을 가리키게 고친다."""
        got = self.character_of(channel_id)
        if got is None or guild is None or not guild.me.guild_permissions.manage_channels:
            return None
        rec, char = got
        old = self.get_channel(channel_id)
        existing = {ch.name for ch in guild.text_channels if ch.id != channel_id}  # 옛 채널은 곧 지워지니 이름을 다시 쓸 수 있다
        base, name, n = channel_name(char.name), channel_name(char.name), 2
        while name in existing:
            name, n = f"{base}-{n}", n + 1
        opening = await self.engine.opening(char, self.user_name(rec))
        try:
            new = await guild.create_text_channel(
                name, category=getattr(old, "category", None), topic=f"{char.name} · 올린 사람: {rec['owner_name']}"[:1000],
                reason=reason)
        except discord.HTTPException as e:
            log.warning("재생성 채널 만들기 실패: %s", e)
            return None
        moved = self.bindings.move(channel_id, new.id)
        self.histories.delete(channel_id)
        self.swipes.delete(channel_id)
        self.msgmap.delete(channel_id)
        if old is not None:
            try:
                await old.delete(reason=reason)
            except discord.HTTPException as e:
                log.warning("옛 채널 삭제 실패: %s", e)
        try:
            await self.post_opening(new, rec["character"], opening)
        except discord.HTTPException:
            log.exception("첫 인사 전송 실패")
        await self.refresh_notice(moved or rec, notice_text(char.name, new, char.unsupported),
                                  panel_view("c", new.id, panel_extras(char)))
        return new

    # ---- 생명주기 ----
    async def setup_hook(self) -> None:
        await self.llm.start()
        self.add_dynamic_items(PanelButton, SwipeButton, ModelSelect, StopButton)  # 안내 메시지·답변 아래 버튼은 봇을 다시 켜도 동작한다
        try:
            await self.tree.sync()
        except discord.HTTPException as e:  # 명령 등록이 거부돼도 대화 기능은 켜 둔다
            log.error("슬래시 명령 동기화 실패(대화는 계속 동작): %s", e)

    async def close(self) -> None:
        self.duo.close()
        if self._http is not None and not self._http.closed:
            await self._http.close()
        await self.llm.close()
        await super().close()

    async def on_ready(self) -> None:
        log.info("로그인: %s (id=%s) · 메인 채널 %d개 · 다수대화 메인 %d개 · 캐릭터 채널 %d개 · 대화 채널 %d개",
                 self.user, self.user.id, len(self.main_channels()), len(self.duo_main_channels()),
                 len(self.bindings.data["channels"]), len(self.bindings.data["duos"]))

    async def on_guild_channel_delete(self, channel) -> None:
        if self.bindings.get(channel.id):  # 누가 직접 지운 경우. 봇이 지운 경우는 이미 정리돼서 여기 오지 않는다
            got = self.character_of(channel.id)
            rec = self.forget_channel(channel.id)
            if rec:
                await self.mark_notice(rec, f"~~**{got[1].name if got else '캐릭터'}** 채널을 만들었어요~~ · 채널이 삭제됐어요.")
                await self.delete_sources(rec)
        if self.bindings.get_duo(channel.id):
            label = self.duo.label(self.bindings.get_duo(channel.id))
            rec = self.duo.forget(channel.id)
            if rec:
                await self.mark_notice(rec, f"~~**{label}** 대화 채널을 만들었어요~~ · 채널이 삭제됐어요.")
                await self.delete_sources(rec)
        if channel.id in self.bindings.main_channels():
            self.bindings.remove_main(channel.id)
        if channel.id in self.bindings.duo_main_channels():
            self.bindings.remove_duo_main(channel.id)

    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent) -> None:
        """메인 채널의 '채널을 만들었어요' 메시지에 ❌를 누르면 그 채널을 지운다(올린 사람 또는 채널 관리 권한)."""
        if payload.user_id == getattr(self.user, "id", None) or str(payload.emoji) != DELETE_EMOJI:
            return
        found = self.bindings.find_by_notice(payload.message_id)
        if found is None:
            return
        channel_id, rec = found
        member = payload.member
        if payload.user_id != rec.get("owner_id") and not (member and member.guild_permissions.manage_channels):
            try:  # 권한 없는 사람의 ❌는 되돌린다(메시지 관리 권한이 없으면 그대로 둔다)
                msg = self.get_partial_messageable(payload.channel_id).get_partial_message(payload.message_id)
                await msg.remove_reaction(payload.emoji, discord.Object(id=payload.user_id))
            except (discord.HTTPException, AttributeError):
                pass
            return
        who = member or payload.user_id
        reason = f"메인 채널 ❌ 삭제: {who}"
        if self.bindings.get_duo(channel_id):
            await self.duo.remove(channel_id, reason)
        else:
            await self.remove_character_channel(channel_id, reason)

    # ---- 메시지 ----
    async def on_message(self, m: discord.Message) -> None:
        if m.author.bot or m.guild is None:
            return
        try:
            if self.bindings.get(m.channel.id):
                await self.handle_chat(m)
            elif self.bindings.get_duo(m.channel.id):
                await self.duo.handle_message(m)
            elif m.channel.id in self.duo_main_channels():
                sources = self.card_sources(m)
                if sources:
                    await self.duo.handle_upload(m, sources)
                elif self.user in m.mentions:
                    await m.reply("`.charx` 파일 두 장(또는 RisuRealm 캐릭터 주소)을 이 채널에 올리면 두 캐릭터가 서로 대화하는 새 채널을 만들어 드려요.",
                                  mention_author=False, allowed_mentions=NO_MENTIONS)
            elif m.channel.id in self.main_channels():
                sources = self.card_sources(m)
                if sources:
                    await self.handle_upload(m, sources[0])
                elif self.user in m.mentions:
                    await m.reply("`.charx` 파일(또는 RisuRealm 캐릭터 주소)을 이 채널에 올리면 캐릭터 이름으로 새 채널을 만들어 드려요.",
                                  mention_author=False, allowed_mentions=NO_MENTIONS)
        except Exception:  # noqa: BLE001  한 메시지의 오류가 봇 전체를 멈추지 않게
            log.exception("메시지 처리 중 오류")
            try:
                await m.reply("처리 중에 오류가 났어요. 잠시 후 다시 시도해 주세요.", mention_author=False,
                              allowed_mentions=NO_MENTIONS)
            except discord.HTTPException:
                pass

    def card_sources(self, m: discord.Message) -> list:
        """메시지에서 카드를 가져올 곳: 첨부된 .charx 파일, 그리고 본문에 붙여 넣은 RisuRealm 캐릭터 주소(디스코드 용량 제한을 피하는 길)."""
        files = [a for a in m.attachments if a.filename.lower().endswith(".charx")]
        ids = realm.find_ids(m.content)
        return [*files, *(realm.RealmSource(i, self.http_session, self.s.realm_max_bytes) for i in ids)]

    async def http_session(self) -> aiohttp.ClientSession:
        """Realm 같은 외부 내려받기용 세션(모델 서버용 세션과 분리). 처음 쓸 때 만든다."""
        if self._http is None or self._http.closed:
            self._http = aiohttp.ClientSession()
        return self._http

    async def handle_upload(self, m: discord.Message, att) -> None:
        s = self.s

        async def say(text: str, **kw):
            return await m.reply(text, mention_author=False, allowed_mentions=NO_MENTIONS, **kw)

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
            self.bindings.add_source(channel.id, m.channel.id, m.id)
            backend = self.bindings.main_conf(m.channel.id).get("backend")  # 이 메인 채널에서 고른 모델을 새 채널이 물려받는다
            if backend and backend in self.s.backends():
                self.bindings.set_conf(channel.id, backend=backend)
            try:
                await self.post_opening(channel, cid, opening)
            except discord.HTTPException:
                log.exception("첫 인사 전송 실패")
        text, view = notice_text(c.name, channel, c.unsupported), panel_view("c", channel.id, panel_extras(c))
        if m.channel.permissions_for(m.guild.me).manage_messages:
            # 올린 메시지(주소·파일)는 지우고 안내만 남긴다. 답장으로 달면 '삭제된 메시지' 표시가 남으니 그냥 보낸다.
            notice = await m.channel.send(text, view=view, allowed_mentions=NO_MENTIONS)
            try:
                await m.delete()
            except discord.HTTPException as e:
                log.info("업로드 메시지를 지우지 못했어요: %s", e)
        else:
            notice = await say(text, view=view)  # 메시지 관리 권한이 없으면 지우지 못하니 답장으로 남긴다
        self.bindings.set_notice(channel.id, m.channel.id, notice.id)  # 삭제·재생성 때 이 메시지를 지우거나 고친다

    async def post_opening(self, channel: discord.abc.Messageable, character_id: str, opening: str) -> None:
        """첫 인사를 올리고 대화 기억의 시작으로 저장한다. 대표 이미지가 있으면 첫 메시지에 붙인다."""
        await self.clear_controls(channel.id)  # 이전 답변의 조작 버튼을 치운다(새로 시작하니 더는 쓸 수 없다)
        self.msgmap.delete(channel.id)  # 새로 시작하니 이전 답변들로는 분기할 수 없다
        self.histories.reset(channel.id, {"role": "assistant", "content": opening})
        avatar = self.library.avatar(character_id)
        text, embeds = self.split_status(opening)
        pieces = chunk(text)
        if not pieces and embeds:  # 첫 인사가 상태창뿐이면 임베드만 보낸다
            await channel.send(embeds=embeds, file=discord.File(avatar) if avatar else discord.utils.MISSING,
                               allowed_mentions=NO_MENTIONS)
            return
        for i, piece in enumerate(pieces):
            extra = {"embeds": embeds} if i == len(pieces) - 1 and embeds else {}
            if i == 0 and avatar:
                await channel.send(piece, file=discord.File(avatar), allowed_mentions=NO_MENTIONS, **extra)
            else:
                await channel.send(piece, allowed_mentions=NO_MENTIONS, **extra)

    def split_status(self, text: str) -> tuple[str, list[discord.Embed]]:
        """답변에서 상태창을 떼어 임베드로 만든다(STATUS_EMBED=0이면 그대로). 대화 기억에는 원문이 남는다."""
        return extract_status(text) if self.s.status_embed else (text, [])

    async def handle_chat(self, m: discord.Message) -> None:
        got = self.character_of(m.channel.id)
        if got is None:
            return
        rec, char = got
        if rec.get("archived"):  # 보관된 채널은 답하지 않는다(안내는 10분에 한 번만)
            if self.sessions.archived_hint_due(m.channel.id) and not m.content.startswith("//"):
                await m.reply("📦 보관된 채널이에요. `/캐릭터 복원`으로 다시 쓸 수 있어요.", mention_author=False, allowed_mentions=NO_MENTIONS)
            return
        if not self.sessions.may_talk(rec, m.author):  # 비공개 채널에서 허용되지 않은 사람의 말
            return
        text = m.content.replace(f"<@{self.user.id}>", "").replace(f"<@!{self.user.id}>", "").strip()
        if not text or text.startswith("//"):  # `//`로 시작하면 사람끼리 하는 말이라 캐릭터가 끼지 않는다
            return
        cid = m.channel.id
        async with self.locks[cid]:
            done, stopped = await self.generate_live(
                m.channel, m, cid, lambda cb: self.engine.reply(
                    cid, char, self.user_name(rec), m.author.display_name, text,
                    speaker_is_owner=m.author.id == rec["owner_id"], note=self.chat_note(rec), on_delta=cb))
        if stopped:
            await m.channel.send("⏹ 생성을 멈췄어요.", delete_after=8, allowed_mentions=NO_MENTIONS)
            return
        reply, error = done
        if error:
            await m.reply(error, mention_author=False, allowed_mentions=NO_MENTIONS)
            return
        await self.clear_controls(cid)  # 이전 답변의 조작 버튼은 새 답변이 나오면 치운다
        sent = await self.send_reply(m, reply, view=swipe_view(cid, 0, 1))
        if sent:
            self.swipes.set(cid, {
                "input": {"speaker": m.author.display_name, "text": text, "owner": m.author.id == rec["owner_id"]},
                "candidates": [reply], "index": 0, "messages": [x.id for x in sent], "controls": sent[-1].id})
            self.msgmap.add(cid, [x.id for x in sent], reply)

    def streaming_on(self, channel_id: int) -> bool:
        """이 채널에서 글이 실시간으로 보이게 할지: 채널 설정(/캐릭터 스트리밍)이 있으면 그것, 없으면 서버 기본값."""
        conf = self.bindings.conf(channel_id)
        return conf["stream"] if isinstance(conf.get("stream"), bool) else self.s.streaming

    async def generate_live(self, channel, reply_to, channel_id: int, work):
        """답변을 만드는 동안 '생성 중' 메시지(⏹ 중지 버튼)를 보여 주고, 스트리밍이 켜져 있으면 나오는 글을 실시간으로 고쳐 쓴다.
        work(on_delta)는 모델을 부르는 코루틴을 돌려주는 함수. (work의 결과, 중지됐는지)를 돌려주고, 끝나면 실시간 메시지는 지운다."""
        text = {"now": ""}
        stream = self.streaming_on(channel_id)
        kw = {"view": stop_view(channel_id)}
        live = await (reply_to.reply("✍️ 생각하는 중…", mention_author=False, allowed_mentions=NO_MENTIONS, **kw)
                      if reply_to is not None else channel.send("✍️ 생각하는 중…", allowed_mentions=NO_MENTIONS, **kw))

        def on_delta(t: str) -> None:
            text["now"] = t

        async def ticker() -> None:
            shown = ""
            while True:
                await asyncio.sleep(self.s.stream_interval)
                if text["now"] and text["now"] != shown:
                    shown = text["now"]
                    try:
                        await live.edit(content=stream_preview(shown))
                    except discord.HTTPException:
                        pass

        task = asyncio.create_task(work(on_delta if stream else None))
        self.generations[channel_id] = task
        tick = asyncio.create_task(ticker()) if stream else None
        stopped, result = False, None
        try:
            result = await task
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if task.cancelled() and not (current and current.cancelling()):
                stopped = True  # ⏹로 멈췄다(봇이 꺼지는 취소는 그대로 올린다)
            else:
                raise
        finally:
            if tick is not None:
                tick.cancel()
            if self.generations.get(channel_id) is task:
                del self.generations[channel_id]
            try:
                await live.delete()
            except discord.HTTPException:
                pass
        return result, stopped

    async def stop_generation(self, interaction: discord.Interaction, channel_id: int) -> None:
        """실시간 메시지의 ⏹ 중지 버튼: 진행 중인 생성을 취소한다(올린 사람이나 채널 관리 권한)."""
        rec = self.bindings.get(channel_id)
        if rec is not None and interaction.user.id != rec["owner_id"] and not interaction.permissions.manage_channels:
            await interaction.response.send_message("올린 사람이나 채널 관리 권한이 있는 사람만 멈출 수 있어요.", ephemeral=True)
            return
        task = self.generations.get(channel_id)
        if task is None or task.done():
            await interaction.response.send_message("이미 끝났어요.", ephemeral=True)
            return
        task.cancel()
        await interaction.response.defer()

    def answer_parts(self, reply: str) -> tuple[list[str], list[discord.Embed]]:
        """답변을 말풍선 조각들과(상태창은 떼어서) 임베드로 나눈다."""
        text, embeds = self.split_status(reply)
        pieces = [piece for part in split_reply(text, self.s) if part for piece in chunk(part)] if text else []
        return pieces, embeds

    async def send_reply(self, m: discord.Message, reply: str, view=None) -> list[discord.Message]:
        """답변을 말풍선으로 보내고 보낸 메시지들을 돌려준다. 조작 버튼(view)은 마지막 말풍선에 붙는다."""
        pieces, embeds = self.answer_parts(reply)
        if not pieces:
            return [await m.reply(embeds=embeds, mention_author=False, allowed_mentions=NO_MENTIONS,
                                  **({"view": view} if view else {}))]
        sent = []
        for i, piece in enumerate(pieces):
            extra = {"embeds": embeds} if i == len(pieces) - 1 and embeds else {}
            if i == len(pieces) - 1 and view is not None:
                extra["view"] = view
            if i == 0:
                sent.append(await m.reply(piece, mention_author=False, allowed_mentions=NO_MENTIONS, **extra))
                continue
            async with m.channel.typing():  # 채팅처럼 다음 말풍선 전에 잠깐 '입력 중'을 보여 준다.
                await asyncio.sleep(min(self.s.split_delay_max, 0.4 + self.s.split_delay_per_char * len(piece)))
            sent.append(await m.channel.send(piece, allowed_mentions=NO_MENTIONS, **extra))
        return sent

    # ---- 마지막 답변 조작: 재생성 · 스와이프 · 수정 · 이어쓰기 · 되돌리기 ----
    async def clear_controls(self, channel_id: int) -> None:
        """마지막 답변의 조작 버튼을 떼고 상태를 지운다."""
        state = self.swipes.get(channel_id)
        if state is None:
            return
        self.swipes.delete(channel_id)
        try:
            await self.get_partial_messageable(channel_id).get_partial_message(state["controls"]).edit(view=None)
        except discord.HTTPException as e:
            log.info("옛 답변의 버튼을 떼지 못했어요(무시): %s", e)

    async def rerender(self, channel_id: int, channel=None) -> None:
        """고른 후보(state의 index)로 답변 메시지들을 고쳐 그린다. 말풍선 수가 달라지면 더하거나 지우고, 버튼은 마지막에 둔다."""
        state = self.swipes.get(channel_id)
        channel = channel or self.get_channel(channel_id)
        pieces, embeds = self.answer_parts(state["candidates"][state["index"]])
        if not pieces and not embeds:
            pieces = ["…"]
        view = swipe_view(channel_id, state["index"], len(state["candidates"]),
                          self.favorites.contains(channel_id, state["candidates"][state["index"]]))
        ids, new_ids, n = list(state["messages"]), [], max(len(pieces), 1)
        for i in range(n):
            last = i == n - 1
            kw = {"content": pieces[i] if i < len(pieces) else None, "embeds": embeds if last else [],
                  "view": view if last else None}
            if i < len(ids):
                try:
                    await channel.get_partial_message(ids[i]).edit(**kw)
                    new_ids.append(ids[i])
                    continue
                except discord.NotFound:  # 누가 지웠다: 이 말풍선부터는 새로 보낸다
                    ids = ids[:i]
            sent = await channel.send(allowed_mentions=NO_MENTIONS, **{k: v for k, v in kw.items() if v is not None})
            new_ids.append(sent.id)
        for mid in ids[n:]:
            try:
                await channel.get_partial_message(mid).delete()
            except discord.HTTPException:
                pass
        state["messages"], state["controls"] = new_ids, new_ids[-1]
        self.msgmap.update_last(channel_id, new_ids, state["candidates"][state["index"]])
        self.swipes.save(channel_id)

    async def swipe_click(self, interaction: discord.Interaction, act: str, channel_id: int) -> None:
        got, state = self.character_of(channel_id), self.swipes.get(channel_id)
        if got is None or state is None or interaction.message is None or interaction.message.id != state.get("controls"):
            await interaction.response.send_message("지난 답변이라 더 조작할 수 없어요.", ephemeral=True)
            return
        rec, char = got
        if interaction.user.id != rec["owner_id"] and not interaction.permissions.manage_channels:
            await interaction.response.send_message("올린 사람이나 채널 관리 권한이 있는 사람만 쓸 수 있어요.", ephemeral=True)
            return
        if act == "edit":
            current = state["candidates"][state["index"]]
            if len(current) > EDIT_LIMIT:
                await interaction.response.send_message(f"답변이 {EDIT_LIMIT}자를 넘어서 수정 창에 담을 수 없어요.", ephemeral=True)
            else:
                await interaction.response.send_modal(EditModal(self, channel_id, current))
            return
        if channel_id in self._busy:
            await interaction.response.send_message("이미 처리 중이에요.", ephemeral=True)
            return
        self._busy.add(channel_id)
        try:
            await interaction.response.defer()
            async with self.locks[channel_id]:
                error = await self.swipe_action(act, channel_id, rec, char, state, interaction.channel)
            if error:
                await interaction.followup.send(error, ephemeral=True)
        except discord.HTTPException:
            log.exception("답변 조작 실패")
        finally:
            self._busy.discard(channel_id)

    async def swipe_action(self, act: str, channel_id: int, rec: dict, char: Character, state: dict, channel) -> str | None:
        """버튼 하나를 처리한다. 사용자에게 보여 줄 오류가 있으면 돌려준다."""
        channel = channel or self.get_channel(channel_id)
        if act in ("prev", "next"):
            index = state["index"] + (-1 if act == "prev" else 1)
            if not 0 <= index < len(state["candidates"]):
                return None
            state["index"] = index
            self.histories.replace_last(channel_id, state["candidates"][index])  # 모델에게 가는 기록도 고른 후보로 바뀐다
        elif act == "regen":
            inp = state["input"]
            done, stopped = await self.generate_live(
                channel, None, channel_id, lambda cb: self.engine.regenerate(
                    channel_id, char, self.user_name(rec), inp["speaker"], inp["text"], inp["owner"], self.chat_note(rec), on_delta=cb))
            if stopped:
                return None
            out, error = done
            if error:
                return error
            self.swipes.add_candidate(channel_id, out)
        elif act == "cont":
            done, stopped = await self.generate_live(
                channel, None, channel_id, lambda cb: self.engine.continue_reply(
                    channel_id, char, self.user_name(rec), self.chat_note(rec), on_delta=cb))
            if stopped:
                return None
            out, error = done
            if error:
                return error
            current = state["candidates"][state["index"]]
            state["candidates"][state["index"]] = current + ("" if current[-1:].isspace() or out[:1].isspace() else "\n") + out
            self.histories.replace_last(channel_id, state["candidates"][state["index"]])
        elif act == "fav":  # ⭐ 지금 보이는 답변을 즐겨찾기에 담거나 뺀다(버튼 색으로 표시)
            self.favorites.toggle(channel_id, state["candidates"][state["index"]], char.name)
        elif act == "undo":
            hist = self.histories.get(channel_id)
            if len(hist) >= 2 and hist[-1]["role"] == "assistant" and hist[-2]["role"] == "user":
                self.histories.drop_last(channel_id, 2)  # 마지막 주고받음(내 말과 답변)을 기억에서 뺀다
            for mid in state["messages"]:
                try:
                    await channel.get_partial_message(mid).delete()
                except discord.HTTPException:
                    pass
            self.swipes.delete(channel_id)
            self.msgmap.pop_last(channel_id)
            return None
        self.swipes.save(channel_id)
        await self.rerender(channel_id, channel)
        return None

    async def apply_edit(self, interaction: discord.Interaction, channel_id: int, text: str) -> None:
        """✏️ 수정 창에서 보낸 내용으로 마지막 답변(과 이후 대화 기록)을 바꾼다."""
        got, state = self.character_of(channel_id), self.swipes.get(channel_id)
        if got is None or state is None:
            await interaction.response.send_message("지난 답변이라 더 조작할 수 없어요.", ephemeral=True)
            return
        if interaction.user.id != got[0]["owner_id"] and not interaction.permissions.manage_channels:
            await interaction.response.send_message("올린 사람이나 채널 관리 권한이 있는 사람만 쓸 수 있어요.", ephemeral=True)
            return
        if not text:
            await interaction.response.send_message("빈 답변으로는 바꿀 수 없어요.", ephemeral=True)
            return
        state["candidates"][state["index"]] = text
        self.histories.replace_last(channel_id, text)
        self.swipes.save(channel_id)
        await interaction.response.send_message("답변을 고쳤어요.", ephemeral=True)
        await self.rerender(channel_id, interaction.channel)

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
        lines.append(f"캐릭터 채널: {len(self.bindings.data['channels'])}개 · 대화 채널: {len(self.bindings.data['duos'])}개"
                     f" (진행 중 {sum(1 for c in self.bindings.data['duos'] if self.duo.running(int(c)))}개)")
        return lines


def main() -> None:
    load_env(ROOT / ".env")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = Settings.from_env()
    if not settings.token:
        sys.exit("DISCORD_TOKEN이 없습니다. .env 파일을 만들어 토큰을 넣어 주세요 (.env.example 참고).")
    Bot(settings).run(settings.token, log_handler=None)
