import asyncio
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
    g.text_channels = [SimpleNamespace(name=n) for n in existing]
    new = MagicMock()
    new.id = 777
    new.mention = "<#777>"
    new.send = AsyncMock()
    g.create_text_channel = AsyncMock(return_value=new)
    g.new_channel = new
    return g


def make_message(guild, channel_id=1, content="", attachments=(), author_id=5, mentions=()):
    ch = MagicMock(spec=discord.TextChannel)
    ch.id = channel_id
    ch.category = "CAT"
    ch.typing.return_value.__aenter__ = AsyncMock()
    ch.typing.return_value.__aexit__ = AsyncMock(return_value=False)
    ch.send = AsyncMock()
    m = MagicMock()
    m.author = SimpleNamespace(id=author_id, display_name="민수", bot=False)
    m.guild, m.channel, m.content, m.attachments, m.mentions = guild, ch, content, list(attachments), list(mentions)
    m.reply = AsyncMock()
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
    assert names == {"상태", "메인채널", "캐릭터"}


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
