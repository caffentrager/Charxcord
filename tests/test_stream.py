import asyncio
import copy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from conftest import make_charx
from make_sample_charx import CARD
from test_app import FakeLLM, make_bot, make_guild, make_message, run
from test_swipe import FakeChannel

from charxbot.charx import parse_charx
from charxbot.chatui import StopButton, stats_text, stop_view, stream_preview
from charxbot.config import Settings
from charxbot.llm import LLMClient, LLMHTTPError, Reply


# ---- LLM 스트리밍 수신 ----
def sse(chunks):
    async def handler(request):
        payload = await request.json()
        sse.seen = payload
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await resp.prepare(request)
        for c in chunks:
            await resp.write(c if isinstance(c, bytes) else ("data: " + json.dumps(c, ensure_ascii=False) + "\n\n").encode())
            await asyncio.sleep(0.01)
        return resp
    return handler


def stream_chat(handler, **kw):
    async def go():
        app = web.Application()
        app.router.add_post("/v1/chat/completions", handler)
        server = TestServer(app)
        await server.start_server()
        client = LLMClient(Settings(llm_url=str(server.make_url("/v1/chat/completions"))))
        seen = []
        try:
            out = await client.chat("s", [{"role": "user", "content": "q"}], on_delta=seen.append, **kw)
            return out, seen
        finally:
            await client.close()
            await server.close()
    return asyncio.run(go())


def delta(text):
    return {"choices": [{"delta": {"content": text}}]}


def test_stream_accumulates_text_reports_progress_and_stats():
    chunks = [{"choices": [{"delta": {"role": "assistant"}}]}, b": keep-alive\n\n", delta("안녕"), b"data: not-json\n\n",
              delta("하세요"), {"choices": [{"delta": {}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 12, "completion_tokens": 3},
                              "timings": {"predicted_per_second": 40.5, "prompt_per_second": 900.0}, "model": "m"}, b"data: [DONE]\n\n"]
    out, seen = stream_chat(sse(chunks))
    assert out == "안녕하세요" and isinstance(out, Reply)
    assert seen == ["안녕", "안녕하세요"]  # 글 전체가 누적되어 온다
    assert sse.seen["stream"] is True and sse.seen["stream_options"] == {"include_usage": True}
    s = out.stats
    assert (s["prompt_tokens"], s["completion_tokens"], s["tokens_per_second"], s["model"]) == (12, 3, 40.5, "m")
    assert s["first_token"] is not None and 0 <= s["first_token"] <= s["seconds"]


def test_stream_without_usage_chunk_still_returns_text():
    out, seen = stream_chat(sse([delta("가"), delta("나")]))
    assert out == "가나" and out.stats["prompt_tokens"] is None and out.stats["first_token"] is not None


def test_stream_http_error_is_raised_before_streaming():
    async def handler(request):
        return web.Response(status=400, text="context size exceeded")
    with pytest.raises(LLMHTTPError) as e:
        stream_chat(handler)
    assert e.value.context_overflow


def test_non_streaming_call_is_unchanged():
    async def handler(request):
        body = await request.json()
        assert body["stream"] is False and "stream_options" not in body
        return web.json_response({"choices": [{"message": {"content": "일반"}}]})

    async def go():
        app = web.Application()
        app.router.add_post("/v1/chat/completions", handler)
        server = TestServer(app)
        await server.start_server()
        client = LLMClient(Settings(llm_url=str(server.make_url("/v1/chat/completions"))))
        try:
            return await client.chat("s", [{"role": "user", "content": "q"}])
        finally:
            await client.close()
            await server.close()
    out = asyncio.run(go())
    assert out == "일반" and out.stats["first_token"] is None


def test_stats_text_shows_first_token_and_preview_cursor():
    assert "첫 토큰까지 0.4초" in stats_text({"model": "m", "seconds": 3.0, "first_token": 0.4})
    assert "첫 토큰" not in stats_text({"model": "m", "seconds": 3.0, "first_token": None})
    assert stream_preview("안녕") == "안녕 ▌"
    long = stream_preview("가" * 3000)
    assert len(long) <= 1905 and long.startswith("…") and long.endswith("▌")


# ---- 실시간 메시지와 중지 ----
class SlowLLM(FakeLLM):
    """토큰을 하나씩 흘려 주다가 gate가 열릴 때까지 기다리는 가짜 모델."""

    def __init__(self, *results, tokens=("조", "금", " 더"), gate=None):
        super().__init__(*results)
        self.tokens, self.gate, self.started = tokens, gate, asyncio.Event() if gate else None

    async def chat(self, system, messages, **kw):
        cb = kw.get("on_delta")
        text = ""
        for t in self.tokens:
            text += t
            if cb:
                cb(text)
            await asyncio.sleep(0.03)
        if self.gate is not None:
            self.started.set()
            await self.gate.wait()
        return await super().chat(system, messages, **kw)


def setup(tmp_path, llm, **kw):
    kw.setdefault("stream_interval", 0.05)
    kw.setdefault("split_delay_max", 0.0)
    kw.setdefault("split_delay_per_char", 0.0)
    bot = make_bot(tmp_path, llm, **kw)
    raw = make_charx(copy.deepcopy(CARD))
    cid = bot.library.add(raw, parse_charx(raw))
    bot.bindings.bind(777, cid, 5, "민수", 50)
    ch = FakeChannel()
    bot.get_channel = lambda i: ch if i == 777 else None
    bot.get_partial_messageable = lambda i: ch
    return bot, ch


def test_live_message_streams_then_disappears_and_answer_is_sent(tmp_path):
    bot, ch = setup(tmp_path, SlowLLM("완성된 답변."))
    edits = []
    orig = FakeChannel.send

    async def spy_send(self, *a, **kw):
        msg = await orig(self, *a, **kw)
        if kw.get("view") is not None and a and a[0].startswith("✍️"):
            first = msg.edit

            async def edit(**k):
                edits.append(k.get("content"))
                return await first(**k)
            msg.edit = edit
        return msg
    FakeChannel.send = spy_send
    try:
        m = make_message(make_guild(), channel_id=777, content="안녕")
        m.channel = ch

        async def reply(content=None, **kw):
            kw.pop("mention_author", None)
            return await ch.send(content, **kw)
        m.reply = reply
        run(bot.on_message(m))
    finally:
        FakeChannel.send = orig
    assert any(e and e.endswith(" ▌") and "조금" in e for e in edits)  # 나오는 글이 커서와 함께 실시간으로 보였다
    assert [x.content for x in ch.live()] == ["완성된 답변."]  # 끝나면 '생각하는 중' 메시지는 지워지고 답변만 남는다
    assert bot.generations == {}


def test_stop_button_cancels_generation_keeps_history_and_posts_no_answer(tmp_path):
    gate = asyncio.Event()
    llm = SlowLLM("나오면 안 되는 답변", gate=gate)
    bot, ch = setup(tmp_path, llm)
    m = make_message(make_guild(), channel_id=777, content="안녕")
    m.channel = ch

    async def reply(content=None, **kw):
        kw.pop("mention_author", None)
        return await ch.send(content, **kw)
    m.reply = reply
    sent = []
    ch_send = ch.send

    async def spy(content=None, **kw):
        sent.append((content, kw))
        return await ch_send(content, **kw)
    ch.send = spy

    async def scenario():
        chat = asyncio.create_task(bot.on_message(m))
        await asyncio.wait_for(llm.started.wait(), 5)
        assert 777 in bot.generations and any(x.view is not None for x in ch.live())  # 실시간 메시지(⏹ 버튼 포함)가 떠 있다
        it = SimpleNamespace(user=SimpleNamespace(id=5), permissions=SimpleNamespace(manage_channels=False),
                             response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock()))
        await bot.stop_generation(it, 777)
        it.response.defer.assert_awaited_once()
        await asyncio.wait_for(chat, 5)
    asyncio.run(scenario())
    assert bot.histories.get(777) == [] and bot.swipes.get(777) is None and bot.generations == {}
    assert [x.content for x in ch.live()] == ["⏹ 생성을 멈췄어요."]  # 생각하는 중 메시지는 지워지고 멈춤 안내(8초 뒤 사라짐)만 남는다
    assert any(c and "멈췄어요" in c and k.get("delete_after") == 8 for c, k in sent)


def test_stop_permissions_and_nothing_running(tmp_path):
    bot, ch = setup(tmp_path, FakeLLM("x"))
    stranger = SimpleNamespace(user=SimpleNamespace(id=9), permissions=SimpleNamespace(manage_channels=False),
                               response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock()))
    run(bot.stop_generation(stranger, 777))
    assert "올린 사람" in stranger.response.send_message.call_args.args[0]
    owner = SimpleNamespace(user=SimpleNamespace(id=5), permissions=SimpleNamespace(manage_channels=False),
                            response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock()))
    run(bot.stop_generation(owner, 777))
    assert "이미 끝났어요" in owner.response.send_message.call_args.args[0] and not owner.response.defer.called


def test_stopping_a_regeneration_restores_the_previous_exchange(tmp_path):
    gate = asyncio.Event()
    llm = SlowLLM("첫 답변.", "새 답변", gate=None)
    bot, ch = setup(tmp_path, llm)
    m = make_message(make_guild(), channel_id=777, content="안녕")
    m.channel = ch

    async def reply(content=None, **kw):
        kw.pop("mention_author", None)
        return await ch.send(content, **kw)
    m.reply = reply
    run(bot.on_message(m))
    before = copy.deepcopy(bot.histories.get(777))
    llm.gate, llm.started = gate, asyncio.Event()

    async def scenario():
        state = bot.swipes.get(777)
        rec, char = bot.character_of(777)
        task = asyncio.create_task(bot.swipe_action("regen", 777, rec, char, state, ch))
        await asyncio.wait_for(llm.started.wait(), 5)
        bot.generations[777].cancel()
        return await asyncio.wait_for(task, 5)
    assert asyncio.run(scenario()) is None
    assert bot.histories.get(777) == before and bot.swipes.get(777)["candidates"] == ["첫 답변."]
    assert [x.content for x in ch.live()] == ["첫 답변."]


def test_outer_cancellation_is_not_swallowed(tmp_path):
    gate = asyncio.Event()
    llm = SlowLLM("x", gate=gate)
    bot, ch = setup(tmp_path, llm)

    async def scenario():
        task = asyncio.create_task(bot.generate_live(
            ch, None, 777, lambda cb: bot.engine.reply(777, bot.character_of(777)[1], "민수", "민수", "안녕", on_delta=cb)))
        await asyncio.wait_for(llm.started.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(scenario())
    assert bot.generations == {} and ch.live() == []


def test_streaming_setting_per_channel_and_default(tmp_path):
    bot, ch = setup(tmp_path, FakeLLM("x"))
    assert bot.streaming_on(777) is True
    bot.bindings.set_conf(777, stream=False)
    assert bot.streaming_on(777) is False
    off_bot, _ = setup(tmp_path / "b", FakeLLM("x"), streaming=False)
    assert off_bot.streaming_on(777) is False
    off_bot.bindings.set_conf(777, stream=True)
    assert off_bot.streaming_on(777) is True


def test_streaming_off_passes_no_callback_but_still_shows_the_stop_message(tmp_path):
    class Spy(FakeLLM):
        async def chat(self, system, messages, **kw):
            self.cb = kw.get("on_delta")
            return await super().chat(system, messages, **kw)
    llm = Spy("답")
    bot, ch = setup(tmp_path, llm, streaming=False)
    seen_live = []
    orig = ch.send

    async def spy(content=None, **kw):
        if content and content.startswith("✍️"):
            seen_live.append(kw["view"])
        return await orig(content, **kw)
    ch.send = spy
    done, stopped = run(bot.generate_live(ch, None, 777, lambda cb: bot.engine.reply(777, bot.character_of(777)[1], "민수", "민수", "안녕", on_delta=cb)))
    assert llm.cb is None and seen_live and not stopped and done[0] == "답"


def test_streaming_command_sets_and_clears_the_channel_choice(tmp_path):
    bot, _ = setup(tmp_path, FakeLLM("x"))
    cmd = bot.tree.get_command("캐릭터").get_command("스트리밍").callback

    def call(value, user=5):
        it = SimpleNamespace(user=SimpleNamespace(id=user), permissions=SimpleNamespace(manage_channels=False), channel_id=777,
                             response=SimpleNamespace(send_message=AsyncMock()))
        run(cmd(it, SimpleNamespace(value=value)))
        return it
    assert "꺼짐" in call("off").response.send_message.call_args.args[0] and bot.bindings.conf(777) == {"stream": False}
    assert "켜짐" in call("on").response.send_message.call_args.args[0]
    d = call("default")
    assert bot.bindings.conf(777) == {} and "서버 기본값" in d.response.send_message.call_args.args[0]
    deny = call("off", user=9)
    assert "올린 사람" in deny.response.send_message.call_args.args[0] and bot.bindings.conf(777) == {}


def test_stop_button_custom_id_roundtrip():
    import re
    item = StopButton(5)
    assert item.item.custom_id == "cx:stop:5" and len(stop_view(5).children) == 1
    got = run(StopButton.from_custom_id(None, None, re.fullmatch(r"cx:stop:(?P<cid>[0-9]+)", "cx:stop:77")))
    assert got.channel_id == 77
