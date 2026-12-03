import asyncio
import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import discord
from conftest import make_charx
from make_sample_charx import CARD
from test_app import FakeLLM, make_bot, make_guild, make_message, run

from charxbot.chat import CONTINUE_NUDGE
from charxbot.chatui import EditModal, swipe_view
from charxbot.charx import parse_charx

LONG = "첫 번째 문장입니다. 두 번째 문장도 꽤 깁니다. 세 번째 문장이 이어집니다. 네 번째 문장으로 마무리합니다."


class FakeChannel:
    """메시지를 기록하는 가짜 채널. edit/delete가 실제 디스코드처럼 상태를 바꾼다."""

    def __init__(self, cid=777):
        self.id, self.msgs, self.next_id = cid, {}, 6000

    async def send(self, content=None, embeds=None, view=None, allowed_mentions=None, file=None, **kw):
        self.next_id += 1
        mid = self.next_id
        self.msgs[mid] = SimpleNamespace(id=mid, content=content, embeds=embeds or [], view=view, deleted=False,
                                         delete=lambda: self.get_partial_message(mid).delete(),
                                         edit=lambda **kw: self.get_partial_message(mid).edit(**kw))
        return self.msgs[mid]

    def get_partial_message(self, mid):
        ch = self

        class P:
            async def edit(self, **kw):
                msg = ch.msgs.get(mid)
                if msg is None or msg.deleted:
                    raise discord.NotFound(MagicMock(status=404, reason="x"), "gone")
                for key in ("content", "embeds", "view"):
                    if key in kw:
                        setattr(msg, key, kw[key] if kw[key] is not None or key != "embeds" else [])

            async def delete(self):
                if mid not in ch.msgs or ch.msgs[mid].deleted:
                    raise discord.NotFound(MagicMock(status=404, reason="x"), "gone")
                ch.msgs[mid].deleted = True
        return P()

    def typing(self):
        outer = self

        class T:
            async def __aenter__(self):
                return outer

            async def __aexit__(self, *a):
                return False
        return T()

    def live(self):
        return [m for m in self.msgs.values() if not m.deleted]


def setup(tmp_path, *results, llm=None, **kw):
    kw.setdefault("split_delay_max", 0.0)
    kw.setdefault("split_delay_per_char", 0.0)
    llm = llm or FakeLLM(*results)
    bot = make_bot(tmp_path, llm, **kw)
    raw = make_charx(copy.deepcopy(CARD))
    cid = bot.library.add(raw, parse_charx(raw))
    bot.bindings.bind(777, cid, 5, "민수", 50)
    ch = FakeChannel()
    bot.get_channel = lambda i: ch if i == 777 else None
    bot.get_partial_messageable = lambda i: ch
    return bot, ch, llm


def say(bot, ch, text="안녕", author_id=5):
    m = make_message(make_guild(), channel_id=777, content=text, author_id=author_id)
    m.channel = ch

    async def reply(content=None, **kw):
        kw.pop("mention_author", None)
        return await ch.send(content, **kw)
    m.reply = reply
    run(bot.on_message(m))
    return m


def click(bot, ch, act, user_id=5, manage=False, message_id=None):
    state = bot.swipes.get(777)
    it = SimpleNamespace(
        user=SimpleNamespace(id=user_id), permissions=SimpleNamespace(manage_channels=manage), channel=ch,
        message=SimpleNamespace(id=message_id if message_id is not None else (state or {}).get("controls")),
        response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock(), send_modal=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock()))
    run(bot.swipe_click(it, act, 777))
    return it


def labels(msg):
    return [getattr(i, "item", i).label for i in msg.view.children]


def test_answer_gets_controls_and_state(tmp_path):
    bot, ch, _ = setup(tmp_path, "첫 답변입니다.")
    say(bot, ch)
    [msg] = ch.live()
    ids = [getattr(i, "item", i).custom_id for i in msg.view.children]
    assert ids == [f"cx:sw:{a}:777" for a in ("regen", "prev")] + ["cx:sw:idx:777", "cx:sw:next:777", "cx:sw:edit:777", "cx:sw:cont:777", "cx:sw:fav:777", "cx:sw:undo:777"]
    assert "1/1" in labels(msg)
    st = bot.swipes.get(777)
    assert st["candidates"] == ["첫 답변입니다."] and st["index"] == 0 and st["controls"] == msg.id
    assert st["input"] == {"speaker": "민수", "text": "안녕", "owner": True}


def test_regenerate_adds_candidate_replaces_history_pair_and_updates_message(tmp_path):
    bot, ch, llm = setup(tmp_path, "첫 답변.", "두 번째 답변.")
    say(bot, ch)
    before = len(bot.histories.get(777))
    it = click(bot, ch, "regen")
    st = bot.swipes.get(777)
    assert st["candidates"] == ["첫 답변.", "두 번째 답변."] and st["index"] == 1
    assert len(bot.histories.get(777)) == before and bot.histories.get(777)[-1]["content"] == "두 번째 답변."
    [msg] = ch.live()
    assert msg.content == "두 번째 답변." and "2/2" in labels(msg)
    it.response.defer.assert_awaited_once()
    # 재생성 요청은 첫 요청과 같은 입력(같은 마지막 사용자 메시지)을 쓴다
    assert llm.calls[1][1][-1] == llm.calls[0][1][-1]


def test_swipe_between_candidates_changes_message_and_model_history(tmp_path):
    bot, ch, _ = setup(tmp_path, "하나.", "둘.", "셋.")
    say(bot, ch)
    click(bot, ch, "regen")
    click(bot, ch, "regen")
    assert bot.swipes.get(777)["index"] == 2
    click(bot, ch, "prev")
    assert ch.live()[0].content == "둘." and bot.histories.get(777)[-1]["content"] == "둘." and "2/3" in labels(ch.live()[0])
    click(bot, ch, "prev")
    assert ch.live()[0].content == "하나." and bot.histories.get(777)[-1]["content"] == "하나."
    click(bot, ch, "prev")  # 맨 앞에서 더 가도 그대로
    assert bot.swipes.get(777)["index"] == 0
    click(bot, ch, "next")
    assert ch.live()[0].content == "둘."


def test_failed_regeneration_keeps_history_candidates_and_reports(tmp_path):
    class Flaky(FakeLLM):
        async def chat(self, system, messages, **kw):
            if len(self.calls) >= 1:
                raise aiohttp.ClientError("down")
            return await super().chat(system, messages, **kw)
    bot, ch, _ = setup(tmp_path, "첫 답변.", llm=Flaky("첫 답변."))
    say(bot, ch)
    before = copy.deepcopy(bot.histories.get(777))
    it = click(bot, ch, "regen")
    assert "연결할 수 없어요" in it.followup.send.call_args.args[0]
    assert bot.histories.get(777) == before and bot.swipes.get(777)["candidates"] == ["첫 답변."]
    assert ch.live()[0].content == "첫 답변."


def test_edit_modal_replaces_answer_everywhere(tmp_path):
    bot, ch, _ = setup(tmp_path, "원래 답변.")
    say(bot, ch)
    it = click(bot, ch, "edit")
    modal = it.response.send_modal.call_args.args[0]
    assert isinstance(modal, EditModal) and modal.text_input.default == "원래 답변."
    modal.text_input._value = "  고친 답변.  "
    sub = SimpleNamespace(user=SimpleNamespace(id=5), permissions=SimpleNamespace(manage_channels=False), channel=ch,
                          response=SimpleNamespace(send_message=AsyncMock()))
    run(modal.on_submit(sub))
    assert bot.swipes.get(777)["candidates"] == ["고친 답변."] and bot.histories.get(777)[-1]["content"] == "고친 답변."
    assert ch.live()[0].content == "고친 답변."
    modal.text_input._value = "   "
    sub.response.send_message = AsyncMock()
    run(modal.on_submit(sub))
    assert "빈 답변" in sub.response.send_message.call_args.args[0] and ch.live()[0].content == "고친 답변."


def test_continue_appends_text_without_storing_the_nudge(tmp_path):
    bot, ch, llm = setup(tmp_path, "앞부분 문장.", "이어지는 문장.")
    say(bot, ch)
    click(bot, ch, "cont")
    st = bot.swipes.get(777)
    assert st["candidates"] == ["앞부분 문장.\n이어지는 문장."] and st["index"] == 0
    assert bot.histories.get(777)[-1]["content"] == "앞부분 문장.\n이어지는 문장."
    assert llm.calls[1][1][-1]["content"] == CONTINUE_NUDGE
    assert all(CONTINUE_NUDGE not in m["content"] for m in bot.histories.get(777))
    assert llm.calls[1][1][-2] == {"role": "assistant", "content": "앞부분 문장."}


def test_undo_removes_last_exchange_and_messages(tmp_path):
    bot, ch, _ = setup(tmp_path, "첫 답변.", "둘째 답변.")
    say(bot, ch, "하나")
    say(bot, ch, "둘")
    n = len(bot.histories.get(777))
    click(bot, ch, "undo")
    assert len(bot.histories.get(777)) == n - 2 and bot.histories.get(777)[-1]["content"] == "첫 답변."
    assert [m.content for m in ch.live()] == ["첫 답변."] and bot.swipes.get(777) is None
    late = SimpleNamespace(user=SimpleNamespace(id=5), permissions=SimpleNamespace(manage_channels=False), channel=ch,
                           message=SimpleNamespace(id=9999), response=SimpleNamespace(send_message=AsyncMock()))
    run(bot.swipe_click(late, "regen", 777))
    assert "지난 답변" in late.response.send_message.call_args.args[0]


def test_new_answer_strips_old_controls_and_only_latest_works(tmp_path):
    bot, ch, _ = setup(tmp_path, "첫 답변.", "둘째 답변.")
    say(bot, ch, "하나")
    first = ch.live()[0]
    old_id = first.id
    say(bot, ch, "둘")
    assert first.view is None and ch.live()[-1].view is not None
    stale = click(bot, ch, "regen", message_id=old_id)
    assert "지난 답변" in stale.response.send_message.call_args.args[0] and len(bot.swipes.get(777)["candidates"]) == 1


def test_permissions_and_busy_guard(tmp_path):
    bot, ch, _ = setup(tmp_path, "답변.", "다른 답변.")
    say(bot, ch)
    deny = click(bot, ch, "regen", user_id=9)
    assert "올린 사람" in deny.response.send_message.call_args.args[0] and len(bot.swipes.get(777)["candidates"]) == 1
    click(bot, ch, "regen", user_id=9, manage=True)
    assert len(bot.swipes.get(777)["candidates"]) == 2
    bot._busy.add(777)
    busy = click(bot, ch, "regen")
    assert "처리 중" in busy.response.send_message.call_args.args[0] and len(bot.swipes.get(777)["candidates"]) == 2


def test_bubble_count_changes_are_synced_and_controls_move_to_the_last(tmp_path):
    bot, ch, _ = setup(tmp_path, LONG, "짧은 답.", LONG)
    say(bot, ch)
    first = [m.id for m in ch.live()]
    assert len(first) >= 2 and ch.live()[-1].view is not None and all(m.view is None for m in ch.live()[:-1])
    click(bot, ch, "regen")  # 한 말풍선짜리로 줄어든다
    assert [m.content for m in ch.live()] == ["짧은 답."] and ch.live()[0].id == first[0] and ch.live()[0].view is not None
    assert bot.swipes.get(777)["messages"] == [first[0]] and bot.swipes.get(777)["controls"] == first[0]
    click(bot, ch, "regen")  # 다시 여러 말풍선
    assert len(ch.live()) >= 2 and ch.live()[-1].view is not None and all(m.view is None for m in ch.live()[:-1])
    assert bot.swipes.get(777)["controls"] == ch.live()[-1].id


def test_deleted_bubble_is_resent_instead_of_crashing(tmp_path):
    bot, ch, _ = setup(tmp_path, "첫 답변.", "새 답변.")
    say(bot, ch)
    ch.msgs[bot.swipes.get(777)["messages"][0]].deleted = True  # 누가 지웠다
    click(bot, ch, "regen")
    assert [m.content for m in ch.live()] == ["새 답변."] and bot.swipes.get(777)["controls"] == ch.live()[0].id


def test_status_block_in_a_candidate_is_rendered_as_embed_on_edit(tmp_path):
    status = "본문입니다.\n[ 나 | HP: 50% | 기분: 좋음 ]"
    bot, ch, _ = setup(tmp_path, "일반 답변.", status)
    say(bot, ch)
    click(bot, ch, "regen")
    [msg] = ch.live()
    assert msg.content == "본문입니다." and msg.embeds and msg.embeds[0].title == "나"
    click(bot, ch, "prev")
    assert ch.live()[0].content == "일반 답변." and not ch.live()[0].embeds


def test_controls_survive_restart_and_greeting_restart_clears_them(tmp_path):
    bot, ch, _ = setup(tmp_path, "첫 답변.", "둘째 답변.")
    say(bot, ch)
    bot2 = make_bot(tmp_path, FakeLLM("둘째 답변."), split_delay_max=0.0)  # 같은 data 폴더로 새로 켠 봇
    bot2.get_channel = lambda i: ch if i == 777 else None
    bot2.get_partial_messageable = lambda i: ch
    assert bot2.swipes.get(777)["candidates"] == ["첫 답변."]
    it = click(bot2, ch, "regen")
    assert bot2.swipes.get(777)["candidates"] == ["첫 답변.", "둘째 답변."]
    old = ch.live()[0]
    run(bot2.restart_with_greeting(777, "새 첫 인사"))
    assert bot2.swipes.get(777) is None and old.view is None  # 새로 시작하면 이전 답변의 버튼은 사라진다


def test_swipe_view_disables_edges():
    v = swipe_view(777, 0, 1)
    by = {getattr(i, "item", i).custom_id: getattr(i, "item", i).disabled for i in v.children}
    assert by["cx:sw:prev:777"] and by["cx:sw:next:777"] and not by["cx:sw:regen:777"]
    v = swipe_view(777, 1, 3)
    by = {getattr(i, "item", i).custom_id: getattr(i, "item", i).disabled for i in v.children}
    assert not by["cx:sw:prev:777"] and not by["cx:sw:next:777"]


def test_candidates_are_capped(tmp_path):
    bot, ch, _ = setup(tmp_path, *[f"답변 {i}." for i in range(14)])
    say(bot, ch)
    for _ in range(12):
        click(bot, ch, "regen")
    st = bot.swipes.get(777)
    assert len(st["candidates"]) == 10 and st["index"] == 9 and st["candidates"][-1] == "답변 12." and "10/10" in labels(ch.live()[0])
