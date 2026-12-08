import asyncio
import itertools
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from conftest import make_charx

from charxbot.app import Bot
from charxbot.config import Settings


class FakeLLM:
    base_url = "http://x"

    def __init__(self, *results):
        self.results, self.calls = list(results), []

    async def start(self): ...
    async def close(self): ...

    async def chat(self, system, messages, **kw):
        self.calls.append((system, messages))
        return self.results.pop(0)


def make_bot(tmp_path, llm=None, **kw):
    bot = Bot(Settings(data_dir=tmp_path, upload_cooldown=0, **kw), llm or FakeLLM("응답"))
    bot._connection.user = SimpleNamespace(id=999)
    return bot


def make_guild(existing=("general",), manage=True):
    g = MagicMock()
    g.id = 50
    g.me.guild_permissions.manage_channels = manage
    g.text_channels = [SimpleNamespace(name=n, id=1000 + i) for i, n in enumerate(existing)]
    new = MagicMock()
    new.id = 777
    new.mention = "<#777>"
    new.send = AsyncMock()
    g.create_text_channel = AsyncMock(return_value=new)
    g.new_channel = new
    return g


_MSG_IDS = itertools.count(9000)


def make_message(guild, channel_id=1, content="", attachments=(), author_id=5, mentions=()):
    ch = MagicMock(spec=discord.TextChannel)
    ch.id = channel_id
    ch.category = "CAT"
    ch.typing.return_value.__aenter__ = AsyncMock()
    ch.typing.return_value.__aexit__ = AsyncMock(return_value=False)
    ch.send = AsyncMock()
    ch.permissions_for.return_value = SimpleNamespace(manage_messages=False)  # 기본: 올린 메시지를 못 지우니 답장으로 안내
    m = MagicMock()
    m.author = SimpleNamespace(id=author_id, display_name="민수", bot=False)
    m.guild, m.channel, m.content, m.attachments, m.mentions = guild, ch, content, list(attachments), list(mentions)
    notice = MagicMock()
    notice.id = 4242
    notice.add_reaction = AsyncMock()
    notice.delete = AsyncMock()  # 생성 중 메시지를 지울 때
    notice.edit = AsyncMock()
    m.reply = AsyncMock(return_value=notice)
    m.delete = AsyncMock()
    m.id = next(_MSG_IDS)
    m.notice = notice
    return m


def attachment(data: bytes, name="리제.charx", size=None):
    a = MagicMock()
    a.filename, a.size = name, len(data) if size is None else size
    a.read = AsyncMock(return_value=data)
    return a


def run(coro):
    return asyncio.run(coro)


def test_commands_are_registered(tmp_path):
    names = {c.name for c in make_bot(tmp_path).tree.get_commands()}
    assert names == {"상태", "봇설정", "메인채널", "캐릭터", "대화", "여기서 분기"}


def test_upload_in_main_channel_creates_named_channel_and_greets(tmp_path):
    bot = make_bot(tmp_path, main_channel_ids=frozenset({1}))
    g = make_guild()
    m = make_message(g, attachments=[attachment(make_charx())])
    run(bot.on_message(m))

    kwargs = g.create_text_channel.call_args
    assert kwargs.args[0] == "시험용-마녀-리제" and kwargs.kwargs["category"] == "CAT"
    sent = g.new_channel.send.call_args_list
    assert "민수" in sent[0].args[0] and "{{" not in sent[0].args[0]  # 매크로가 치환된 첫 인사
    assert sent[0].kwargs["file"] is not None  # 대표 이미지 첨부
    assert "<#777>" in m.reply.call_args.args[0]
    rec = bot.bindings.get(777)
    assert rec["owner_name"] == "민수" and bot.library.get(rec["character"]).name == "시험용 마녀 리제"
    assert bot.histories.get(777)[0]["role"] == "assistant"


def test_duplicate_character_name_gets_suffix(tmp_path):
    bot = make_bot(tmp_path, main_channel_ids=frozenset({1}))
    g = make_guild(existing=("시험용-마녀-리제",))
    run(bot.on_message(make_message(g, attachments=[attachment(make_charx())])))
    assert g.create_text_channel.call_args.args[0] == "시험용-마녀-리제-2"


@pytest.mark.parametrize("kw,needle", [
    (dict(att=attachment(b"x", size=10**9)), "너무 커요"),
    (dict(att=attachment(b"not a zip")), "읽지 못했어요"),
    (dict(att=attachment(make_charx()), manage=False), "채널 관리"),
])
def test_rejected_uploads_create_nothing(tmp_path, kw, needle):
    bot = make_bot(tmp_path, main_channel_ids=frozenset({1}))
    g = make_guild(manage=kw.get("manage", True))
    m = make_message(g, attachments=[kw["att"]])
    run(bot.on_message(m))
    assert needle in m.reply.call_args.args[0]
    g.create_text_channel.assert_not_called()
    assert bot.bindings.data["channels"] == {}


def test_guild_channel_limit_and_cooldown(tmp_path):
    bot = make_bot(tmp_path, main_channel_ids=frozenset({1}), max_channels_per_guild=1)
    g = make_guild()
    bot.bindings.bind(11, "abc", 1, "x", g.id)
    m = make_message(g, attachments=[attachment(make_charx())])
    run(bot.on_message(m))
    assert "1개까지" in m.reply.call_args.args[0] and not g.create_text_channel.called

    bot = make_bot(tmp_path / "b", main_channel_ids=frozenset({1}))
    bot.s = Settings(data_dir=tmp_path / "b", upload_cooldown=60, main_channel_ids=frozenset({1}))
    g = make_guild()
    run(bot.on_message(make_message(g, attachments=[attachment(make_charx())])))
    m2 = make_message(g, attachments=[attachment(make_charx())])
    run(bot.on_message(m2))
    assert "초 뒤에" in m2.reply.call_args.args[0] and g.create_text_channel.call_count == 1


def test_non_charx_attachment_and_other_channels_are_ignored(tmp_path):
    bot = make_bot(tmp_path, main_channel_ids=frozenset({1}))
    g = make_guild()
    run(bot.on_message(make_message(g, attachments=[attachment(b"x", name="a.png")])))
    run(bot.on_message(make_message(g, channel_id=2, attachments=[attachment(make_charx())])))
    g.create_text_channel.assert_not_called()


def test_channel_creation_failure_leaves_no_binding(tmp_path):
    bot = make_bot(tmp_path, main_channel_ids=frozenset({1}))
    g = make_guild()
    g.create_text_channel.side_effect = discord.HTTPException(MagicMock(status=403, reason="x"), "no")
    m = make_message(g, attachments=[attachment(make_charx())])
    run(bot.on_message(m))
    assert "만들지 못했어요" in m.reply.call_args.args[0] and bot.bindings.data["channels"] == {}


def test_chat_in_character_channel_replies_with_card_and_remembers(tmp_path):
    llm = FakeLLM("차를 내오마. 앉으렴.")
    bot = make_bot(tmp_path, llm, main_channel_ids=frozenset({1}))
    g = make_guild()
    run(bot.on_message(make_message(g, attachments=[attachment(make_charx())])))

    m = make_message(g, channel_id=777, content="안녕하세요")
    run(bot.on_message(m))
    system, msgs = llm.calls[0]
    assert "시험용 마녀 리제" in system
    assert msgs[0]["content"] == "(대화 시작)" and msgs[1]["role"] == "assistant"  # 첫 인사가 기억의 시작
    assert msgs[-1]["content"] == "안녕하세요"  # 채널을 만든 사람의 말은 표시 없이 전달
    assert m.reply.called


def test_double_slash_and_bot_messages_are_ignored_in_character_channel(tmp_path):
    llm = FakeLLM()
    bot = make_bot(tmp_path, llm)
    bot.bindings.bind(777, "abc", 5, "민수", 50)
    g = make_guild()
    run(bot.on_message(make_message(g, channel_id=777, content="// 사람끼리 하는 말")))
    other = make_message(g, channel_id=777, content="hi")
    other.author.bot = True
    run(bot.on_message(other))
    assert llm.calls == []


def test_forget_channel_removes_unused_character_but_keeps_shared(tmp_path):
    bot = make_bot(tmp_path)
    raw = make_charx()
    from charxbot.charx import parse_charx
    cid = bot.library.add(raw, parse_charx(raw))
    bot.bindings.bind(1, cid, 5, "a", 50)
    bot.bindings.bind(2, cid, 5, "a", 50)
    bot.forget_channel(1)
    assert bot.library.get(cid) is not None
    bot.forget_channel(2)
    assert bot.library.get(cid) is None and bot.bindings.data["channels"] == {}


def test_mention_in_main_channel_gives_usage_hint(tmp_path):
    bot = make_bot(tmp_path, main_channel_ids=frozenset({1}))
    m = make_message(make_guild(), content="도와줘", mentions=[bot.user])
    run(bot.on_message(m))
    assert ".charx" in m.reply.call_args.args[0]


# ---- 메인 채널의 ❌ 로 채널 지우기 ----
def upload_one(tmp_path, can_delete=False, **kw):
    bot = make_bot(tmp_path, main_channel_ids=frozenset({1}), **kw)
    g = make_guild()
    m = make_message(g, attachments=[attachment(make_charx())], author_id=5)
    if can_delete:
        m.channel.permissions_for.return_value = SimpleNamespace(manage_messages=True)
        m.channel.send.return_value = SimpleNamespace(id=5151)
    run(bot.on_message(m))
    return bot, g, m


def reaction(user_id=5, message_id=4242, emoji="❌", manage=False):
    return SimpleNamespace(user_id=user_id, message_id=message_id, emoji=emoji, channel_id=1, guild_id=50,
                           member=SimpleNamespace(guild_permissions=SimpleNamespace(manage_channels=manage)))


def fake_messages(bot, fail=None):
    """get_partial_messageable로 지우는 메시지를 (채널ID, 메시지ID) 목록에 기록한다. fail이 있으면 delete가 그 예외를 낸다."""
    deleted: list[tuple[int, int]] = []

    def messageable(chan):
        def partial(mid):
            async def delete():
                if fail:
                    raise fail
                deleted.append((chan, mid))
            return SimpleNamespace(delete=delete)
        return SimpleNamespace(get_partial_message=partial)
    bot.get_partial_messageable = messageable
    return deleted


def wire_delete(bot, g):
    """get_channel이 만들어진 채널을 돌려주고, 안내 메시지 수정은 기록만 하게 한다."""
    g.new_channel.delete = AsyncMock()
    bot.get_channel = lambda cid: g.new_channel if cid == 777 else None
    bot.mark_notice = AsyncMock()
    bot.deleted_messages = fake_messages(bot)


def buttons_of(view):
    return sorted(item.item.custom_id if hasattr(item, "item") else item.custom_id for item in view.children)


def test_upload_notice_has_buttons_and_is_remembered(tmp_path):
    bot, g, m = upload_one(tmp_path)
    assert buttons_of(m.reply.call_args.kwargs["view"]) == [f"cx:{a}:c:777" for a in ("del", "lore", "note", "persona", "redo", "set")]
    assert "버튼" in m.reply.call_args.args[0] and "<#777>" in m.reply.call_args.args[0]
    m.notice.add_reaction.assert_not_called()
    rec = bot.bindings.get(777)
    assert rec["notice_message"] == 4242 and rec["notice_channel"] == 1


def test_upload_message_is_deleted_and_only_the_notice_stays_when_bot_can_manage_messages(tmp_path):
    bot, g, m = upload_one(tmp_path, can_delete=True)
    m.delete.assert_awaited_once()
    m.reply.assert_not_called()  # 답장으로 달면 '삭제된 메시지' 표시가 남는다
    kw = m.channel.send.call_args
    assert "<#777>" in kw.args[0] and buttons_of(kw.kwargs["view"])
    rec = bot.bindings.get(777)
    assert rec["notice_channel"] == 1 and rec["notice_message"] == m.channel.send.return_value.id


def test_upload_message_stays_and_notice_is_a_reply_without_manage_messages(tmp_path):
    bot, g, m = upload_one(tmp_path)
    m.delete.assert_not_called()
    m.reply.assert_awaited()


def make_interaction(g, user_id=5, manage=False):
    return SimpleNamespace(
        user=SimpleNamespace(id=user_id), permissions=SimpleNamespace(manage_channels=manage), guild=g,
        response=SimpleNamespace(send_message=AsyncMock(), edit_message=AsyncMock()), edit_original_response=AsyncMock())


def click(bot, g, act, **kw):
    """버튼을 눌러 확인 창까지 띄우고 (확인 창의 view, 누른 interaction)을 돌려준다."""
    it = make_interaction(g, **kw)
    run(bot.panel_click(it, act, "c", 777))
    return it


def test_button_click_is_limited_to_owner_or_manager_and_existing_channel(tmp_path):
    bot, g, _ = upload_one(tmp_path)
    stranger = click(bot, g, "del", user_id=8)
    assert "올린 사람" in stranger.response.send_message.call_args.args[0]
    assert "view" not in stranger.response.send_message.call_args.kwargs and bot.bindings.get(777) is not None
    gone = make_interaction(g)
    run(bot.panel_click(gone, "del", "c", 12345))
    assert "이미 지워진" in gone.response.send_message.call_args.args[0]
    owner = click(bot, g, "del")  # 올린 사람은 확인 창이 뜬다(본인에게만 보이게)
    assert owner.response.send_message.call_args.kwargs["ephemeral"] and owner.response.send_message.call_args.kwargs["view"]
    assert click(bot, g, "redo", user_id=9, manage=True).response.send_message.call_args.kwargs["view"]


def test_delete_button_confirm_removes_channel_notice_and_upload_message(tmp_path):
    bot, g, m = upload_one(tmp_path)
    wire_delete(bot, g)
    it = click(bot, g, "del")
    assert "함께 지워져요" in it.response.send_message.call_args.args[0] and bot.bindings.get(777) is not None  # 확인 전에는 그대로
    confirm = make_interaction(g)
    run(it.response.send_message.call_args.kwargs["view"].on_confirm(confirm))
    g.new_channel.delete.assert_awaited_once()
    assert bot.bindings.get(777) is None and bot.deleted_messages == [(1, m.id)]
    bot.mark_notice.assert_awaited_once()
    assert confirm.edit_original_response.call_args.kwargs["content"] == "삭제했어요."


def test_confirm_view_cancel_changes_nothing_and_only_presser_can_confirm(tmp_path):
    from charxbot.panel import ConfirmView
    called = []

    async def go(i):
        called.append(i)
    view = ConfirmView(5, go)
    other = make_interaction(make_guild(), user_id=6)
    run(view.confirm.callback(other))
    assert called == [] and "누른 사람만" in other.response.send_message.call_args.args[0]
    cancel = make_interaction(make_guild())
    run(view.cancel.callback(cancel))
    assert called == [] and cancel.response.edit_message.call_args.kwargs["content"] == "취소했어요."


def new_channel_mock(cid):
    ch = MagicMock()
    ch.id, ch.mention = cid, f"<#{cid}>"
    ch.send, ch.delete = AsyncMock(), AsyncMock()
    return ch


def test_redo_button_recreates_channel_with_same_card_and_moves_the_notice(tmp_path):
    bot, g, m = upload_one(tmp_path)
    wire_delete(bot, g)
    bot.refresh_notice = AsyncMock()
    old = g.new_channel
    old.category = "CAT"
    cid = bot.bindings.get(777)["character"]
    bot.histories.append(777, {"role": "user", "content": "옛 대화"})
    fresh = new_channel_mock(888)
    g.create_text_channel = AsyncMock(return_value=fresh)
    it = click(bot, g, "redo")
    assert "첫 인사부터" in it.response.send_message.call_args.args[0]
    confirm = make_interaction(g)
    run(it.response.send_message.call_args.kwargs["view"].on_confirm(confirm))

    assert g.create_text_channel.call_args.args[0] == "시험용-마녀-리제"  # 옛 채널은 곧 지워지니 같은 이름을 다시 쓴다
    assert g.create_text_channel.call_args.kwargs["category"] == "CAT"
    old.delete.assert_awaited_once()
    assert bot.bindings.get(777) is None
    rec = bot.bindings.get(888)
    assert rec["character"] == cid and rec["owner_id"] == 5 and rec["sources"] == [[1, m.id]] and rec["notice_message"] == 4242
    assert bot.library.get(cid) is not None  # 카드는 지워지지 않는다
    assert bot.histories.get(777) == [] and [x["role"] for x in bot.histories.get(888)] == ["assistant"]  # 첫 인사만
    assert "민수" in fresh.send.call_args_list[0].args[0]
    text, view = bot.refresh_notice.call_args.args[1:]
    assert "<#888>" in text and buttons_of(view) == [f"cx:{a}:c:888" for a in ("del", "lore", "note", "persona", "redo", "set")]
    assert "<#888>" in confirm.edit_original_response.call_args.kwargs["content"]
    bot.mark_notice.assert_not_called()  # 업로드 메시지와 안내는 지우지 않는다
    assert bot.deleted_messages == []


def test_redo_failure_keeps_the_old_channel(tmp_path):
    bot, g, _ = upload_one(tmp_path)
    wire_delete(bot, g)
    g.create_text_channel = AsyncMock(side_effect=discord.HTTPException(MagicMock(status=403, reason="x"), "no"))
    it = click(bot, g, "redo")
    confirm = make_interaction(g)
    run(it.response.send_message.call_args.kwargs["view"].on_confirm(confirm))
    assert "만들지 못했어요" in confirm.edit_original_response.call_args.kwargs["content"]
    assert bot.bindings.get(777) is not None and not g.new_channel.delete.called


def test_mark_notice_deletes_message_and_falls_back_to_editing(tmp_path):
    bot = make_bot(tmp_path)
    log = {"deleted": [], "edited": []}

    def fake(fail):
        def partial(mid):
            async def delete():
                if fail:
                    raise discord.Forbidden(MagicMock(status=403, reason="x"), "no")
                log["deleted"].append(mid)

            async def edit(**kw):
                log["edited"].append(kw)

            return SimpleNamespace(delete=delete, edit=edit, clear_reactions=AsyncMock())
        return SimpleNamespace(get_partial_message=partial)
    rec = {"notice_message": 4242, "notice_channel": 1}
    bot.get_partial_messageable = lambda cid: fake(False)
    run(bot.mark_notice(rec, "삭제됨"))
    assert log == {"deleted": [4242], "edited": []}
    bot.get_partial_messageable = lambda cid: fake(True)  # 메시지 관리 권한이 없으면 글을 고친다
    run(bot.mark_notice(rec, "삭제됨"))
    assert log["edited"] == [{"content": "삭제됨", "view": None}]
    run(bot.mark_notice({}, "x"))  # 안내 기록이 없으면 아무 일도 없다


def test_panel_button_custom_id_roundtrip():
    import re

    from charxbot.panel import PanelButton
    m = re.fullmatch(r"cx:(?P<act>del|redo):(?P<kind>c):(?P<cid>[0-9]+)", "cx:redo:c:777")
    item = run(PanelButton.from_custom_id(None, None, m))
    assert (item.act, item.channel_id, item.item.custom_id) == ("redo", 777, "cx:redo:c:777")


def test_owner_reaction_deletes_channel_and_cleans_up(tmp_path):
    bot, g, _ = upload_one(tmp_path)
    wire_delete(bot, g)
    cid = bot.bindings.get(777)["character"]
    run(bot.on_raw_reaction_add(reaction(user_id=5)))
    g.new_channel.delete.assert_awaited_once()
    assert bot.bindings.get(777) is None and bot.histories.get(777) == [] and bot.library.get(cid) is None
    assert "삭제" in bot.mark_notice.call_args.args[1] and "시험용 마녀 리제" in bot.mark_notice.call_args.args[1]


def test_manager_reaction_deletes_but_stranger_does_not(tmp_path):
    bot, g, _ = upload_one(tmp_path)
    wire_delete(bot, g)
    run(bot.on_raw_reaction_add(reaction(user_id=8, manage=False)))
    assert bot.bindings.get(777) is not None and not g.new_channel.delete.called
    run(bot.on_raw_reaction_add(reaction(user_id=9, manage=True)))
    assert bot.bindings.get(777) is None and g.new_channel.delete.await_count == 1


def test_other_emoji_other_message_and_bots_own_reaction_are_ignored(tmp_path):
    bot, g, _ = upload_one(tmp_path)
    wire_delete(bot, g)
    run(bot.on_raw_reaction_add(reaction(emoji="👍")))
    run(bot.on_raw_reaction_add(reaction(message_id=1)))
    run(bot.on_raw_reaction_add(reaction(user_id=999)))  # 봇 자신이 단 ❌
    assert bot.bindings.get(777) is not None and not g.new_channel.delete.called


def test_delete_failure_still_unbinds(tmp_path):
    bot, g, _ = upload_one(tmp_path)
    wire_delete(bot, g)
    g.new_channel.delete.side_effect = discord.Forbidden(MagicMock(status=403, reason="x"), "no")
    run(bot.on_raw_reaction_add(reaction(user_id=5)))
    assert bot.bindings.get(777) is None  # 연결은 풀려서 더는 답하지 않는다


def test_channel_deleted_by_hand_marks_notice(tmp_path):
    bot, g, m = upload_one(tmp_path)
    bot.mark_notice = AsyncMock()
    deleted = fake_messages(bot)
    run(bot.on_guild_channel_delete(SimpleNamespace(id=777)))
    assert bot.bindings.get(777) is None and bot.mark_notice.await_count == 1
    assert deleted == [(1, m.id)]  # 직접 지워도 올렸던 charx 메시지는 같이 지운다


def test_upload_message_is_recorded_and_deleted_with_the_channel(tmp_path):
    bot, g, m = upload_one(tmp_path)
    assert bot.bindings.get(777)["sources"] == [[1, m.id]]
    wire_delete(bot, g)
    run(bot.on_raw_reaction_add(reaction(user_id=5)))
    assert bot.deleted_messages == [(1, m.id)]


def test_upload_message_delete_failure_is_harmless(tmp_path):
    bot, g, _ = upload_one(tmp_path)
    wire_delete(bot, g)
    fake_messages(bot, fail=discord.Forbidden(MagicMock(status=403, reason="x"), "no"))
    run(bot.on_raw_reaction_add(reaction(user_id=5)))
    assert bot.bindings.get(777) is None  # 메시지를 못 지워도 채널 정리는 끝까지 간다
    fake_messages(bot, fail=discord.NotFound(MagicMock(status=404, reason="x"), "gone"))
    run(bot.delete_sources({"sources": [[1, 5]]}))


def test_source_message_kept_while_another_channel_uses_it(tmp_path):
    bot = make_bot(tmp_path)
    bot.bindings.bind(10, "a" * 16, 1, "x", 50)
    bot.bindings.bind(11, "b" * 16, 1, "x", 50)
    bot.bindings.add_source(10, 1, 555)
    bot.bindings.add_source(11, 1, 555)
    deleted = fake_messages(bot)
    rec = bot.forget_channel(10)
    run(bot.delete_sources(rec))
    assert deleted == []  # 11이 같은 메시지에서 만들어져 남아 있다
    rec = bot.forget_channel(11)
    run(bot.delete_sources(rec))
    assert deleted == [(1, 555)]
