import asyncio
import copy
import dataclasses
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import discord
from conftest import make_charx
from make_sample_charx import CARD
from test_app import FakeLLM, attachment, fake_messages, make_bot, make_guild, make_message

from charxbot.duo import clean_line, duo_channel_name


def card(name: str, greeting: str | None = None) -> bytes:
    c = copy.deepcopy(CARD)
    c["data"]["name"] = name
    if greeting is not None:
        c["data"]["first_mes"] = greeting
    return make_charx(c)


def duo_bot(tmp_path, llm=None, **kw):
    kw.setdefault("duo_main_channel_ids", frozenset({1}))
    kw.setdefault("duo_delay", 0)
    kw.setdefault("duo_turns", 3)
    kw.setdefault("duo_max_tokens", 123)
    return make_bot(tmp_path, llm or FakeLLM("가 말", "나 말", "다 말"), **kw)


def duo_guild():
    g = make_guild()
    g.new_channel.typing.return_value.__aenter__ = AsyncMock()
    g.new_channel.typing.return_value.__aexit__ = AsyncMock(return_value=False)
    return g


def texts(channel) -> list[str]:
    return [c.args[0] for c in channel.send.call_args_list]


async def settle(bot, channel_id=777):
    """진행 중인 대화 작업이 끝나길 기다린다."""
    task = bot.duo.tasks.get(channel_id)
    if task:
        await asyncio.wait_for(task, 5)


def upload_pair(bot, g, names=("가나", "다라"), channel_id=1):
    bot.get_channel = lambda cid: g.new_channel if cid == 777 else None  # 나중에 /대화 계속 같은 경로에서 채널을 찾는다
    atts = [attachment(card(n, f"{n}의 첫 인사, {{{{user}}}}."), name=f"{n}.charx") for n in names]
    m = make_message(g, channel_id=channel_id, attachments=atts)

    async def go():
        await bot.on_message(m)
        await settle(bot)
    asyncio.run(go())
    return m


def test_channel_name_joins_both_names():
    assert duo_channel_name("가나 Bot", "다라") == "가나-bot-x-다라"


def test_clean_line_strips_own_name_prefix_only():
    assert clean_line("**가나**: 안녕", "가나") == "안녕"
    assert clean_line("가나: 안녕", "가나") == "안녕"
    assert clean_line("가나는 웃었다", "가나") == "가나는 웃었다"


def test_two_cards_in_one_message_make_a_duo_channel_and_talk(tmp_path):
    llm = FakeLLM("나의 답", "가의 답", "나의 두번째 답")
    bot = duo_bot(tmp_path, llm)
    g = duo_guild()
    m = upload_pair(bot, g)

    assert g.create_text_channel.call_args.args[0] == "가나-x-다라"
    rec = bot.bindings.get_duo(777)
    assert bot.library.get(rec["a"]).name == "가나" and bot.library.get(rec["b"]).name == "다라"
    sent = texts(g.new_channel)
    assert "가나 × 다라" in sent[0] and "가나의 첫 인사" in sent[1]
    # 첫 인사의 {{user}}는 상대 캐릭터 이름
    assert "다라" in sent[1] and "민수" not in sent[1]
    # 이어서 다라 → 가나 → 다라 순서로 3번 말함, 마지막에 쉬어요 안내
    assert sent[2].startswith("**다라**\n나의 답") and sent[3].startswith("**가나**\n가의 답") and sent[4].startswith("**다라**")
    assert "쉬어요" in sent[-1]
    assert bot.bindings.get_duo(777)["turns"] == 4 and bot.bindings.get_duo(777)["next"] == "a"
    # 모델 호출: 다라는 가나의 첫 인사를 user 메시지로 받고, 말 길이 제한이 걸림
    system, msgs = llm.calls[0]
    assert "다라" in system and msgs[-1]["content"].startswith("가나의 첫 인사")
    assert "가나" in llm.calls[1][0] and llm.calls[1][1][-1]["content"] == "나의 답"
    # 안내 메시지에 ❌
    m.notice.add_reaction.assert_awaited_once_with("❌")
    assert bot.bindings.get_duo(777)["notice_message"] == 4242


def test_cards_are_paired_across_messages_and_extra_waits(tmp_path):
    bot = duo_bot(tmp_path)
    g = duo_guild()
    m1 = make_message(g, channel_id=1, attachments=[attachment(card("가나"), name="a.charx")])
    asyncio.run(bot.on_message(m1))
    assert "한 장 더" in m1.reply.call_args.args[0] and not g.create_text_channel.called
    assert len(bot.duo.pending[(1, 5)]) == 1

    async def second():
        await bot.on_message(make_message(g, channel_id=1, attachments=[attachment(card("다라"), name="b.charx")]))
        await settle(bot)
    asyncio.run(second())
    assert g.create_text_channel.call_count == 1 and bot.bindings.get_duo(777) is not None
    assert (1, 5) not in bot.duo.pending


def test_three_cards_leave_one_waiting(tmp_path):
    bot = duo_bot(tmp_path, duo_turns=1)
    g = duo_guild()
    m = make_message(g, channel_id=1, attachments=[attachment(card(n), name=f"{n}.charx") for n in ("가", "나", "다")])

    async def go():
        await bot.on_message(m)
        await settle(bot)
    asyncio.run(go())
    assert g.create_text_channel.call_count == 1
    assert [x[1].character.name for x in bot.duo.pending[(1, 5)]] == ["다"]
    assert "한 장 더" in m.reply.call_args.args[0]


def test_bad_file_is_reported_and_not_counted(tmp_path):
    bot = duo_bot(tmp_path)
    g = duo_guild()
    m = make_message(g, channel_id=1, attachments=[attachment(b"not a zip", name="x.charx")])
    asyncio.run(bot.on_message(m))
    assert "읽지 못했어요" in m.reply.call_args.args[0] and bot.duo.pending.get((1, 5)) in (None, [])
    assert not g.create_text_channel.called


def test_cooldown_keeps_pair_waiting(tmp_path):
    bot = duo_bot(tmp_path)
    bot.s = dataclasses.replace(bot.s, upload_cooldown=60)
    g = duo_guild()
    bot._last_upload[5] = __import__("time").monotonic()
    m = make_message(g, channel_id=1, attachments=[attachment(card("가"), name="a.charx"), attachment(card("나"), name="b.charx")])
    asyncio.run(bot.on_message(m))
    assert "초 뒤에" in m.reply.call_args.args[0] and not g.create_text_channel.called
    assert len(bot.duo.pending[(1, 5)]) == 2


def test_channel_creation_failure_keeps_cards_pending(tmp_path):
    bot = duo_bot(tmp_path)
    g = duo_guild()
    g.create_text_channel.side_effect = discord.HTTPException(MagicMock(status=403, reason="x"), "no")
    m = make_message(g, channel_id=1, attachments=[attachment(card("가"), name="a.charx"), attachment(card("나"), name="b.charx")])
    asyncio.run(bot.on_message(m))
    assert "만들지 못했어요" in m.reply.call_args.args[0] and bot.bindings.data["duos"] == {}
    assert len(bot.duo.pending[(1, 5)]) == 2


def test_human_message_is_forwarded_as_interjection_on_next_turn(tmp_path):
    llm = FakeLLM("하나", "둘")
    bot = duo_bot(tmp_path, llm, duo_turns=1)
    g = duo_guild()
    upload_pair(bot, g)  # 1번 말하고 쉼
    assert len(llm.calls) == 1
    m = make_message(g, channel_id=777, content="둘 다 차 한 잔 하자", author_id=9)
    asyncio.run(bot.on_message(m))
    assert "쉬는 중" in m.reply.call_args.args[0]  # 쉬는 중이면 안내

    async def go():
        assert bot.duo.start(777, 1) is None
        await settle(bot)
    asyncio.run(go())
    last_user = llm.calls[1][1][-1]["content"]
    assert "(말하는 사람: 민수) 둘 다 차 한 잔 하자" in last_user and "하나" in last_user


def test_double_slash_and_bot_messages_are_ignored_in_duo_channel(tmp_path):
    bot = duo_bot(tmp_path)
    bot.bindings.bind_duo(777, "a" * 16, "b" * 16, 5, "민수", 50)
    g = duo_guild()
    asyncio.run(bot.on_message(make_message(g, channel_id=777, content="// 사람끼리")))
    other = make_message(g, channel_id=777, content="hi")
    other.author.bot = True
    asyncio.run(bot.on_message(other))
    assert bot.duo.interject == {}


def test_stop_ends_before_next_turn(tmp_path):
    llm = FakeLLM("a", "b", "c", "d", "e", "f")
    bot = duo_bot(tmp_path, llm, duo_turns=1, duo_delay=30)
    g = duo_guild()
    upload_pair(bot, g)

    async def go():
        assert bot.duo.start(777, 5) is None
        await asyncio.sleep(0.05)  # 첫 말 뒤 긴 대기에 들어감
        assert bot.duo.stop(777)
        await settle(bot)
    asyncio.run(go())
    assert len(llm.calls) == 2 and not bot.duo.running(777)  # 업로드 때 1번 + 이어가기 1번에서 멈춤


def test_limits_on_running_duos_and_non_duo_channel(tmp_path):
    bot = duo_bot(tmp_path, duo_max_running=1)
    assert "대화 채널이 아니에요" in bot.duo.start(5)
    bot.bindings.bind_duo(5, "a" * 16, "b" * 16, 1, "x", 50)
    bot.bindings.bind_duo(6, "a" * 16, "b" * 16, 1, "x", 50)

    async def go():
        bot.get_channel = lambda cid: SimpleNamespace(send=AsyncMock(), typing=MagicMock())
        t = asyncio.create_task(asyncio.sleep(10))
        bot.duo.tasks[5] = t
        assert "1개예요" in bot.duo.start(6)
        t.cancel()
    asyncio.run(go())


def test_llm_connection_error_is_reported_and_loop_stops(tmp_path):
    class Down(FakeLLM):
        async def chat(self, system, messages, **kw):
            raise aiohttp.ClientError("down")

    bot = duo_bot(tmp_path, Down())
    g = duo_guild()
    upload_pair(bot, g)
    assert any("연결할 수 없어요" in t and "/대화 계속" in t for t in texts(g.new_channel))
    assert bot.bindings.get_duo(777)["turns"] == 1 and not bot.duo.running(777)  # 첫 인사만 오간 상태로 남는다


def test_reaction_on_notice_deletes_duo_channel_and_cleans_up(tmp_path):
    bot = duo_bot(tmp_path, duo_turns=1)
    g = duo_guild()
    upload_pair(bot, g)
    rec = bot.bindings.get_duo(777)
    g.new_channel.delete = AsyncMock()
    bot.get_channel = lambda cid: g.new_channel
    bot.mark_notice = AsyncMock()
    deleted = fake_messages(bot)
    payload = SimpleNamespace(user_id=5, message_id=4242, emoji="❌", channel_id=1, guild_id=50,
                              member=SimpleNamespace(guild_permissions=SimpleNamespace(manage_channels=False)))
    asyncio.run(bot.on_raw_reaction_add(payload))
    g.new_channel.delete.assert_awaited_once()
    assert bot.bindings.get_duo(777) is None and bot.histories.get("777-a") == [] and bot.histories.get("777-b") == []
    assert bot.library.get(rec["a"]) is None and bot.library.get(rec["b"]) is None
    assert "가나 × 다라" in bot.mark_notice.call_args.args[1]
    assert len(deleted) == 1 and deleted[0][0] == 1  # 두 카드를 한 메시지로 올렸으니 그 메시지 하나


def test_channel_deleted_by_hand_cleans_duo(tmp_path):
    bot = duo_bot(tmp_path, duo_turns=1)
    g = duo_guild()
    upload_pair(bot, g)
    bot.mark_notice = AsyncMock()
    fake_messages(bot)
    asyncio.run(bot.on_guild_channel_delete(SimpleNamespace(id=777)))
    assert bot.bindings.get_duo(777) is None and bot.mark_notice.await_count == 1


def test_duo_counts_toward_guild_limit_and_shared_card_survives(tmp_path):
    bot = duo_bot(tmp_path)
    bot.bindings.bind_duo(10, "a" * 16, "b" * 16, 1, "x", 50)
    assert bot.bindings.count_in_guild(50) == 1
    assert bot.bindings.uses("a" * 16) and not bot.bindings.uses("c" * 16)


def test_main_guide_and_duo_main_channel_exclusivity(tmp_path):
    from charxbot.commands import main_guide
    bot = duo_bot(tmp_path)
    assert "두 장" in main_guide(bot.s, True) and "❌" in main_guide(bot.s, True)
    assert ".charx" in main_guide(bot.s, False) and "🗑️" in main_guide(bot.s, False) and "Realm" in main_guide(bot.s, False)
    assert bot.duo_main_channels() == {1}


def test_charx_in_normal_main_channel_is_not_treated_as_duo(tmp_path):
    bot = duo_bot(tmp_path, main_channel_ids=frozenset({2}))
    g = duo_guild()
    asyncio.run(bot.on_message(make_message(g, channel_id=2, attachments=[attachment(card("가"), name="a.charx")])))
    assert bot.bindings.data["duos"] == {} and len(bot.bindings.data["channels"]) == 1


def test_cards_uploaded_in_separate_messages_delete_both_messages(tmp_path):
    bot = duo_bot(tmp_path, duo_turns=1)
    g = duo_guild()
    bot.get_channel = lambda cid: g.new_channel if cid == 777 else None
    m1 = make_message(g, channel_id=1, attachments=[attachment(card("가나"), name="a.charx")])
    m2 = make_message(g, channel_id=1, attachments=[attachment(card("다라"), name="b.charx")])

    async def go():
        await bot.on_message(m1)
        await bot.on_message(m2)
        await settle(bot)
    asyncio.run(go())
    assert bot.bindings.get_duo(777)["sources"] == [[1, m1.id], [1, m2.id]]
    g.new_channel.delete = AsyncMock()
    bot.mark_notice = AsyncMock()
    deleted = fake_messages(bot)
    asyncio.run(bot.duo.remove(777, "test", g.new_channel))
    assert sorted(deleted) == sorted([(1, m1.id), (1, m2.id)])


def test_four_cards_in_one_message_delete_it_only_after_both_pairs_are_gone(tmp_path):
    bot = duo_bot(tmp_path, duo_turns=1)
    g = duo_guild()
    chans = []
    for i in (777, 778):  # 채널이 두 개 만들어지게
        c = MagicMock()
        c.id = i
        c.send = AsyncMock()
        c.delete = AsyncMock()
        c.typing.return_value.__aenter__ = AsyncMock()
        c.typing.return_value.__aexit__ = AsyncMock(return_value=False)
        chans.append(c)
    g.create_text_channel = AsyncMock(side_effect=chans)
    bot.get_channel = lambda cid: {777: chans[0], 778: chans[1]}.get(cid)
    m = make_message(g, channel_id=1, attachments=[attachment(card(n), name=f"{n}.charx") for n in ("가", "나", "다", "라")])

    async def go():
        await bot.on_message(m)
        for cid in (777, 778):
            await settle(bot, cid)
    asyncio.run(go())
    assert bot.bindings.get_duo(777) and bot.bindings.get_duo(778)
    bot.mark_notice = AsyncMock()
    deleted = fake_messages(bot)
    asyncio.run(bot.duo.remove(777, "t", chans[0]))
    assert deleted == []
    asyncio.run(bot.duo.remove(778, "t", chans[1]))
    assert deleted == [(1, m.id)]
