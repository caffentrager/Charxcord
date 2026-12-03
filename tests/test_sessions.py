import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
from conftest import make_charx
from make_sample_charx import CARD
from test_app import FakeLLM, make_bot, make_guild, make_message, run
from test_swipe import FakeChannel, click, say

from charxbot.charx import parse_charx
from charxbot.sessions import ARCHIVE_PREFIX, NEED_ROLES
from charxbot.store import MsgMapStore


def setup(tmp_path, *results, **kw):
    kw.setdefault("split_delay_max", 0.0)
    kw.setdefault("split_delay_per_char", 0.0)
    kw.setdefault("stream_interval", 0.05)
    llm = FakeLLM(*(results or ("응답",)))
    bot = make_bot(tmp_path, llm, **kw)
    raw = make_charx(copy.deepcopy(CARD))
    cid = bot.library.add(raw, parse_charx(raw))
    bot.bindings.bind(777, cid, 5, "민수", 50)
    ch = FakeChannel()
    bot.get_channel = lambda i: ch if i == 777 else None
    bot.get_partial_messageable = lambda i: ch
    return bot, ch, llm


def interaction(user_id=5, manage=False, channel=None, guild=None):
    return SimpleNamespace(
        user=SimpleNamespace(id=user_id), permissions=SimpleNamespace(manage_channels=manage), channel_id=777, channel=channel,
        guild=guild, response=SimpleNamespace(send_message=AsyncMock(), edit_message=AsyncMock(), defer=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock()))


def cmd(bot, name):
    return bot.tree.get_command("캐릭터").get_command(name).callback


def text_channel(cid=777, name="시험용-마녀-리제", topic=None, owner_perm=True):
    ch = MagicMock(spec=discord.TextChannel)
    ch.id, ch.name, ch.topic, ch.category, ch.mention = cid, name, topic, "CAT", f"<#{cid}>"
    ch.edit, ch.set_permissions, ch.send = AsyncMock(), AsyncMock(), AsyncMock()
    guild = make_guild()
    ch.guild = guild
    guild.default_role = SimpleNamespace(id=1, name="@everyone")
    guild.get_member = lambda uid: SimpleNamespace(id=uid)
    guild.fetch_member = AsyncMock(side_effect=lambda uid: SimpleNamespace(id=uid))
    return ch, guild


# ---- 메시지 지도 ----
def test_msgmap_store_find_update_pop_cap_and_persistence(tmp_path):
    store = MsgMapStore(tmp_path)
    store.add(1, [10, 11], "첫 답변")
    store.add(1, [20], "둘째 답변")
    assert store.find(1, 11)["text"] == "첫 답변" and store.find(1, 99) is None
    store.update_last(1, [20, 21], "둘째 답변(고침)")
    assert MsgMapStore(tmp_path).find(1, 21)["text"] == "둘째 답변(고침)"
    store.pop_last(1)
    assert store.find(1, 20) is None and store.find(1, 10) is not None
    for i in range(MsgMapStore.MAX + 5):
        store.add(2, [i], f"답 {i}")
    assert len(store._items(2)) == MsgMapStore.MAX and store.find(2, 0) is None
    store.delete(1)
    assert MsgMapStore(tmp_path).find(1, 10) is None
    MsgMapStore(tmp_path).update_last(5, [1], "x")  # 항목이 없어도 오류 없이 지나간다


def test_msgmap_follows_answers_swipes_undo_and_reset(tmp_path):
    bot, ch, _ = setup(tmp_path, "첫 답변.", "새 첫 답변.", "둘째 답변.")
    say(bot, ch, "하나")
    first_ids = bot.swipes.get(777)["messages"]
    assert bot.msgmap.find(777, first_ids[0])["text"] == "첫 답변."
    click(bot, ch, "regen")  # 마지막 답변의 글이 바뀐다
    assert bot.msgmap.find(777, first_ids[0])["text"] == "새 첫 답변."
    say(bot, ch, "둘")
    assert len(bot.msgmap._items(777)) == 2
    click(bot, ch, "undo")
    assert len(bot.msgmap._items(777)) == 1
    run(bot.post_opening(ch, bot.bindings.get(777)["character"], "새 인사"))  # 초기화
    assert bot.msgmap._items(777) == []


# ---- 분기 지점 ----
def test_branch_history_picks_the_history_up_to_the_chosen_answer(tmp_path):
    bot, ch, _ = setup(tmp_path, "첫 답변.", "둘째 답변.")
    bot.histories.reset(777, {"role": "assistant", "content": "인사"})
    say(bot, ch, "하나")
    first = bot.swipes.get(777)["messages"][0]
    say(bot, ch, "둘")
    second = bot.swipes.get(777)["messages"][0]
    h1 = bot.sessions.branch_history(777, first)
    assert [m["content"] for m in h1] == ["인사", "하나", "첫 답변."] and h1[-1]["role"] == "assistant"
    h2 = bot.sessions.branch_history(777, second)
    assert [m["content"] for m in h2][-2:] == ["둘", "둘째 답변."] and len(h2) == 5
    assert bot.sessions.branch_history(777, 424242) is None
    h1[0]["content"] = "바꿈"  # 복사본이라 원본은 그대로
    assert bot.histories.get(777)[0]["content"] == "인사"
    assert [m["content"] for m in bot.sessions.last_answer_history(777)][-1] == "둘째 답변."
    bot.histories.reset(777)
    assert bot.sessions.last_answer_history(777) is None


def test_branch_history_follows_an_edited_answer(tmp_path):
    bot, ch, _ = setup(tmp_path, "원래 답변.")
    say(bot, ch)
    mid = bot.swipes.get(777)["messages"][0]
    state = bot.swipes.get(777)
    state["candidates"][0] = "고친 답변."
    bot.histories.replace_last(777, "고친 답변.")
    run(bot.rerender(777, ch))
    assert bot.sessions.branch_history(777, mid)[-1]["content"] == "고친 답변."


# ---- 새 채널 만들기 ----
def test_branch_creates_a_channel_with_copied_state_and_head_messages(tmp_path):
    bot, ch, _ = setup(tmp_path)
    bot.bindings.set_persona(777, "다은", "고등학생")
    bot.bindings.set_conf(777, temperature=0.4, extra="존댓말")
    rec = bot.bindings.get(777)
    guild = make_guild()
    new_ch = guild.new_channel
    new_ch.id = 888
    new_ch.mention = "<#888>"
    new_ch.send = AsyncMock()
    source, _ = text_channel()
    hist = [{"role": "assistant", "content": "인사"}, {"role": "user", "content": "안녕"}, {"role": "assistant", "content": "[ 나 | HP: 50% | 기분: 좋음 ]\n답입니다."}]
    new, err = run(bot.sessions.branch(guild, source, rec, hist, "분기"))
    assert err is None and new is new_ch
    assert guild.create_text_channel.call_args.args[0] == "시험용-마녀-리제-분기" and guild.create_text_channel.call_args.kwargs["category"] == "CAT"
    nrec = bot.bindings.get(888)
    assert nrec["character"] == rec["character"] and nrec["owner_id"] == 5 and nrec["branch_of"] == 777
    assert nrec["persona"] == {"name": "다은", "description": "고등학생"} and nrec["conf"] == {"temperature": 0.4, "extra": "존댓말"}
    nrec["conf"]["temperature"] = 1.0
    assert bot.bindings.conf(777)["temperature"] == 0.4  # 깊은 복사
    assert bot.histories.get(888) == hist and bot.histories.get(777) != hist
    sent = [c for c in new_ch.send.call_args_list]
    assert "분기" in sent[0].args[0] and "<#777>" in sent[0].args[0]
    assert any("답입니다." in (c.args[0] if c.args else "") for c in sent) and any(c.kwargs.get("embeds") for c in sent)
    assert "notice_message" not in nrec and "sources" not in nrec  # 메인 채널 안내·업로드 메시지는 원본 것
    assert bot.bindings.uses(rec["character"])
    guild2 = make_guild()
    guild2.text_channels = [SimpleNamespace(name="시험용-마녀-리제-분기", id=5), SimpleNamespace(name="시험용-마녀-리제-분기-2", id=6)]
    run(bot.sessions.branch(guild2, source, rec, hist, "분기"))
    assert guild2.create_text_channel.call_args.args[0] == "시험용-마녀-리제-분기-3"


def test_branch_errors_are_reported_without_creating_anything(tmp_path):
    bot, ch, _ = setup(tmp_path, max_channels_per_guild=1)
    rec = bot.bindings.get(777)
    source, _ = text_channel()
    hist = [{"role": "assistant", "content": "답"}]
    g = make_guild()
    new, err = run(bot.sessions.branch(g, source, rec, hist, "분기"))  # 서버당 1개 제한에 이미 걸려 있다
    assert new is None and "1개까지" in err and not g.create_text_channel.called
    bot.s = bot.s.__class__(**{**bot.s.__dict__, "max_channels_per_guild": 30})
    g = make_guild(manage=False)
    assert "채널 관리" in run(bot.sessions.branch(g, source, rec, hist, "분기"))[1]
    g = make_guild()
    g.create_text_channel.side_effect = discord.HTTPException(MagicMock(status=403, reason="x"), "no")
    assert "만들지 못했어요" in run(bot.sessions.branch(g, source, rec, hist, "분기"))[1] and bot.bindings.get(888) is None
    assert "카드를 찾을 수 없어요" in run(bot.sessions.branch(make_guild(), source, {**rec, "character": "0" * 16}, hist, "분기"))[1]


def test_clone_and_branch_menu_commands(tmp_path):
    bot, ch, _ = setup(tmp_path, "첫 답변.")
    say(bot, ch)
    guild = make_guild()
    guild.new_channel.id, guild.new_channel.mention = 888, "<#888>"
    source, _ = text_channel()
    it = interaction(channel=source, guild=guild)
    run(cmd(bot, "복제")(it))
    assert "<#888>" in it.followup.send.call_args.args[0] and bot.bindings.get(888)["branch_of"] == 777
    assert bot.histories.get(888)[-1]["content"] == "첫 답변."
    stranger = interaction(user_id=9, channel=source, guild=guild)
    run(cmd(bot, "복제")(stranger))
    assert "올린 사람" in stranger.response.send_message.call_args.args[0]
    bot2, _, _ = setup(tmp_path / "b")
    empty = interaction()
    run(cmd(bot2, "복제")(empty))
    assert "복제할 대화가 아직 없어요" in empty.response.send_message.call_args.args[0]
    menu = next(c for c in bot.tree.walk_commands(type=discord.AppCommandType.message) if c.name == "여기서 분기")
    first_msg = SimpleNamespace(id=bot.swipes.get(777)["messages"][0])
    it2 = interaction(channel=source, guild=make_guild())
    run(menu.callback(it2, first_msg))
    assert "새 채널" in it2.followup.send.call_args.args[0] or "채널" in it2.followup.send.call_args.args[0]
    other = interaction()
    run(menu.callback(other, SimpleNamespace(id=1)))
    assert "분기할 수 없어요" in other.response.send_message.call_args.args[0]
    outside = interaction()
    outside.channel_id = 5
    run(menu.callback(outside, first_msg))
    assert "캐릭터 채널의 답변에서만" in outside.response.send_message.call_args.args[0]
    deny = interaction(user_id=9)
    run(menu.callback(deny, first_msg))
    assert "올린 사람" in deny.response.send_message.call_args.args[0]


# ---- 보관·복원 ----
def test_archive_renames_blocks_chat_with_one_hint_and_restore_reverts(tmp_path):
    bot, ch, llm = setup(tmp_path, "첫 답변.", "보관 뒤 답변.")
    say(bot, ch)
    guild_ch, _ = text_channel(topic="원래 주제")
    rec = bot.bindings.get(777)
    assert run(bot.sessions.archive(guild_ch, rec)) is None
    assert rec["archived"] and rec["archived_name"] == "시험용-마녀-리제"
    assert guild_ch.edit.call_args.kwargs["name"] == ARCHIVE_PREFIX + "시험용-마녀-리제" and guild_ch.edit.call_args.kwargs["topic"].startswith("📦 보관됨 · 원래 주제")
    assert bot.swipes.get(777) is None  # 조작 버튼도 치워진다
    assert "이미 보관" in run(bot.sessions.archive(guild_ch, rec))
    calls = len(llm.calls)
    m1 = make_message(make_guild(), channel_id=777, content="아직 있어?")
    run(bot.on_message(m1))
    assert len(llm.calls) == calls and "보관된 채널" in m1.reply.call_args.args[0]
    m2 = make_message(make_guild(), channel_id=777, content="또 말해 봐")
    run(bot.on_message(m2))
    assert not m2.reply.called  # 안내는 10분에 한 번
    m3 = make_message(make_guild(), channel_id=777, content="// 사람끼리")
    run(bot.on_message(m3))
    assert not m3.reply.called
    guild_ch.name, guild_ch.topic = ARCHIVE_PREFIX + "시험용-마녀-리제", "📦 보관됨 · 원래 주제"
    assert run(bot.sessions.restore(guild_ch, rec)) is None
    assert "archived" not in rec and guild_ch.edit.call_args.kwargs == {"name": "시험용-마녀-리제", "topic": "원래 주제", "reason": "/캐릭터 복원"}
    assert "보관된 채널이 아니에요" in run(bot.sessions.restore(guild_ch, rec))
    say(bot, ch, "다시 말해요")
    assert len(llm.calls) == calls + 1  # 복원하면 다시 답한다


def test_archive_survives_a_failed_rename_and_commands_check_permission(tmp_path):
    bot, ch, _ = setup(tmp_path)
    guild_ch, _ = text_channel()
    guild_ch.edit.side_effect = discord.HTTPException(MagicMock(status=429, reason="x"), "rate")
    rec = bot.bindings.get(777)
    assert run(bot.sessions.archive(guild_ch, rec)) is None and rec["archived"]
    it = interaction(channel=guild_ch)
    run(cmd(bot, "복원")(it))
    assert "복원했어요" in it.followup.send.call_args.args[0] and "archived" not in bot.bindings.get(777)
    run(cmd(bot, "보관")(it))
    assert "보관했어요" in it.followup.send.call_args.args[0] and bot.bindings.get(777)["archived"]
    run(cmd(bot, "보관")(it))
    assert "이미 보관" in it.followup.send.call_args.args[0]
    stranger = interaction(user_id=9, channel=guild_ch)
    run(cmd(bot, "복원")(stranger))
    assert "올린 사람" in stranger.response.send_message.call_args.args[0]


# ---- 비공개·공유 ----
def test_private_sets_overwrites_for_everyone_bot_owner_and_shared(tmp_path):
    bot, ch, _ = setup(tmp_path)
    rec = bot.bindings.get(777)
    rec["shared"] = [7]
    chan, guild = text_channel()
    assert run(bot.sessions.set_private(chan, rec, True)) is None and rec["private"]
    targets = [(c.args[0], c.kwargs) for c in chan.set_permissions.call_args_list]
    assert targets[0][0] is guild.default_role and targets[0][1]["view_channel"] is False
    assert targets[1][0] is guild.me and targets[1][1]["send_messages"] is True
    assert {getattr(t, "id", None) for t, _ in targets[2:]} == {5, 7}
    assert run(bot.sessions.set_private(chan, rec, False)) is None and "private" not in rec
    assert chan.set_permissions.call_args.args[0] is guild.default_role and chan.set_permissions.call_args.kwargs["overwrite"] is None


def test_private_without_manage_roles_reports_and_changes_nothing(tmp_path):
    bot, ch, _ = setup(tmp_path)
    rec = bot.bindings.get(777)
    chan, _ = text_channel()
    chan.set_permissions.side_effect = discord.Forbidden(MagicMock(status=403, reason="x"), "no")
    assert run(bot.sessions.set_private(chan, rec, True)) == NEED_ROLES and "private" not in rec
    other, _ = text_channel()
    other.set_permissions.side_effect = discord.HTTPException(MagicMock(status=500, reason="x"), "boom")
    assert "바꾸지 못했어요" in run(bot.sessions.set_private(other, rec, True))
    member = SimpleNamespace(id=7, display_name="철수")
    assert run(bot.sessions.share(chan, rec, member, True)) == NEED_ROLES and "shared" not in rec


def test_share_and_unshare_update_overwrites_and_record(tmp_path):
    bot, ch, _ = setup(tmp_path)
    rec = bot.bindings.get(777)
    chan, _ = text_channel()
    member = SimpleNamespace(id=7, display_name="철수")
    assert run(bot.sessions.share(chan, rec, member, True)) is None and rec["shared"] == [7]
    assert chan.set_permissions.call_args.args[0] is member and chan.set_permissions.call_args.kwargs["view_channel"] is True
    assert run(bot.sessions.share(chan, rec, member, True)) is None and rec["shared"] == [7]  # 중복 없음
    assert run(bot.sessions.share(chan, rec, member, False)) is None and "shared" not in rec
    assert chan.set_permissions.call_args.kwargs["overwrite"] is None
    assert "항상 볼 수 있어요" in run(bot.sessions.share(chan, rec, SimpleNamespace(id=5, display_name="민수"), True))


def test_may_talk_and_chat_ignores_people_outside_a_private_channel(tmp_path):
    from charxbot.sessions import SessionManager
    rec = {"owner_id": 5, "private": True, "shared": [7]}
    mk = lambda uid, manage=False: SimpleNamespace(id=uid, guild_permissions=SimpleNamespace(manage_channels=manage))
    assert SessionManager.may_talk(rec, mk(5)) and SessionManager.may_talk(rec, mk(7)) and SessionManager.may_talk(rec, mk(9, True))
    assert not SessionManager.may_talk(rec, mk(9)) and SessionManager.may_talk({"owner_id": 5}, mk(9))
    bot, ch, llm = setup(tmp_path, "응답")
    bot.bindings.get(777).update({"private": True, "shared": [7]})
    stranger = make_message(make_guild(), channel_id=777, content="나도 말할래", author_id=9)
    stranger.author.guild_permissions = SimpleNamespace(manage_channels=False)
    run(bot.on_message(stranger))
    assert llm.calls == []
    friend = make_message(make_guild(), channel_id=777, content="안녕", author_id=7)
    friend.author.guild_permissions = SimpleNamespace(manage_channels=False)
    run(bot.on_message(friend))
    assert len(llm.calls) == 1


def test_private_and_share_commands(tmp_path):
    bot, ch, _ = setup(tmp_path)
    chan, _ = text_channel()
    it = interaction(channel=chan)
    run(cmd(bot, "비공개")(it, SimpleNamespace(value="on")))
    assert "🔒" in it.followup.send.call_args.args[0] and bot.bindings.get(777)["private"]
    member = SimpleNamespace(id=7, display_name="철수")
    run(cmd(bot, "공유")(it, member))
    assert "철수님을 추가했어요" in it.followup.send.call_args.args[0] and "효과가 있어요" not in it.followup.send.call_args.args[0]
    run(cmd(bot, "공유해제")(it, member))
    assert "철수님을 뺐어요" in it.followup.send.call_args.args[0]
    run(cmd(bot, "비공개")(it, SimpleNamespace(value="off")))
    assert "🔓" in it.followup.send.call_args.args[0]
    run(cmd(bot, "공유")(it, member))
    assert "공개 채널이라" in it.followup.send.call_args.args[0]
    stranger = interaction(user_id=9, channel=chan)
    run(cmd(bot, "비공개")(stranger, SimpleNamespace(value="on")))
    assert "올린 사람" in stranger.response.send_message.call_args.args[0]
