import asyncio
import copy
import datetime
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

from charxbot.charx import parse_charx
from charxbot.chatui import (LORE_PAGE, LoreView, SettingsModal, conf_summary, lore_active, lore_text, parse_settings,
                             stats_text)
from charxbot.config import Settings
from charxbot.export import FORMATS, export_chat
from charxbot.llm import LLMClient, Reply, request_stats


class RecordingLLM(FakeLLM):
    async def chat(self, system, messages, **kw):
        kw.pop("on_delta", None)  # 스트리밍 콜백은 비교 대상이 아니다
        self.kw = kw
        return await super().chat(system, messages, **kw)


def setup(tmp_path, *results, entries=None, llm=None, **kw):
    llm = llm or RecordingLLM(*(results or ("응답",)))
    bot = make_bot(tmp_path, llm, **kw)
    card = copy.deepcopy(CARD)
    if entries is not None:
        card["data"]["character_book"] = {"entries": entries}
    raw = make_charx(card)
    cid = bot.library.add(raw, parse_charx(raw))
    bot.bindings.bind(777, cid, 5, "민수", 50)
    return bot, cid, llm


def interaction(user_id=5, manage=False):
    return SimpleNamespace(
        user=SimpleNamespace(id=user_id), permissions=SimpleNamespace(manage_channels=manage), channel_id=777,
        response=SimpleNamespace(send_message=AsyncMock(), edit_message=AsyncMock(), send_modal=AsyncMock()))


def command(bot, name):
    return bot.tree.get_command("캐릭터").get_command(name).callback


def talk(bot, text="오두막에 고양이가 있나요?"):
    m = make_message(make_guild(), channel_id=777, content=text)
    run(bot.on_message(m))


# ---- 생성 설정 ----
def test_parse_settings_validates_ranges_and_blank_resets():
    ok, errors = parse_settings({"temperature": "0.7", "top_p": " 0.9 ", "top_k": "40", "max_tokens": "512", "history_chars": ""})
    assert errors == [] and ok == {"temperature": 0.7, "top_p": 0.9, "top_k": 40, "max_tokens": 512, "history_chars": None}
    _, errors = parse_settings({"temperature": "3", "top_p": "abc", "top_k": "-1", "max_tokens": "5", "history_chars": "10"})
    assert len(errors) == 5
    _, errors = parse_settings({"top_k": "1.5"})
    assert len(errors) == 1  # 정수 칸에 소수


def test_settings_modal_saves_and_engine_sends_overrides_to_the_model(tmp_path):
    bot, _, llm = setup(tmp_path, "하나", "둘")
    modal = SettingsModal(bot, 777)
    values = {"temperature": "0.4", "top_p": "0.8", "top_k": "20", "max_tokens": "300", "history_chars": "2000"}
    for key, item in modal.inputs.items():
        item._value = values[key]
    it = interaction()
    run(modal.on_submit(it))
    assert bot.bindings.conf(777) == {"temperature": 0.4, "top_p": 0.8, "top_k": 20, "max_tokens": 300, "history_chars": 2000}
    assert "*" in it.response.send_message.call_args.args[0]
    talk(bot)
    assert llm.kw == {"temperature": 0.4, "top_p": 0.8, "top_k": 20, "max_tokens": 300}
    # 빈 칸으로 저장하면 서버 기본값으로 돌아간다
    modal = SettingsModal(bot, 777)
    for item in modal.inputs.values():
        item._value = ""
    run(modal.on_submit(it))
    assert bot.bindings.conf(777) == {} and "conf" not in bot.bindings.get(777)
    talk(bot, "안녕")
    assert llm.kw == {}


def test_invalid_settings_are_not_saved_and_modal_shows_current_values(tmp_path):
    bot, _, _ = setup(tmp_path)
    bot.bindings.set_conf(777, temperature=0.5)
    modal = SettingsModal(bot, 777)
    assert modal.inputs["temperature"].default == "0.5" and "서버 기본값" in modal.inputs["top_p"].placeholder
    modal.inputs["temperature"]._value = "9"
    it = interaction()
    run(modal.on_submit(it))
    assert "저장하지 않았어요" in it.response.send_message.call_args.args[0] and bot.bindings.conf(777) == {"temperature": 0.5}


def test_settings_command_permissions_and_history_budget_override(tmp_path):
    bot, _, _ = setup(tmp_path)
    stranger = interaction(user_id=9)
    run(command(bot, "설정")(stranger))
    assert not stranger.response.send_modal.called and "올린 사람" in stranger.response.send_message.call_args.args[0]
    owner = interaction()
    run(command(bot, "설정")(owner))
    assert isinstance(owner.response.send_modal.call_args.args[0], SettingsModal)
    hist = [{"role": "user" if i % 2 == 0 else "assistant", "content": "가" * 100} for i in range(10)]
    assert len(bot.engine.recent_history(777, hist)) == 10  # 기본 예산(6000자)이면 10개(1000자) 모두
    bot.bindings.set_conf(777, history_chars=250)
    short = bot.engine.recent_history(777, hist)
    assert len(short) <= 3 and short[0]["role"] == "user"  # 채널 설정의 글자 수 예산이 우선, 항상 user 턴으로 시작


def test_conf_summary_marks_overridden_values():
    s = Settings()
    text = conf_summary({"temperature": 0.3}, s)
    assert "온도 0.3*" in text and f"top_p {s.top_p}" in text and "*" not in text.replace("0.3*", "")


# ---- 저장해 두는 기록과 모델에 보내는 기록 ----
def test_history_keeps_many_turns_but_model_gets_only_recent(tmp_path):
    bot, _, llm = setup(tmp_path, *[f"답변 {i}" for i in range(30)], history_turns=3, history_char_budget=100000)
    for i in range(25):
        talk(bot, f"질문 {i}")
    assert len(bot.histories.get(777)) == 50  # 저장은 그대로 쌓인다
    sent = [m for m in llm_messages(llm)]
    assert len(sent) <= 3 * 2 + 1 + 1  # 최근 3번 + 이번 질문(+끝에 붙는 로어북 system)


def llm_messages(llm):
    return llm.calls[-1][1]


# ---- 로어북 ----
ENTRIES = [
    {"keys": ["오두막"], "content": "오두막 지붕에는 이끼가 두껍게 자라 있다.", "enabled": True, "insertion_order": 1, "name": "오두막"},
    {"keys": ["고양이"], "content": "{{char}}는 먹물이라는 검은 고양이를 키운다.", "enabled": True, "insertion_order": 2},
    {"keys": [], "content": "항상 들어가는 설정.", "enabled": True, "insertion_order": 3, "constant": True},
]


def lore_in_request(llm):
    return " ".join(m["content"] for m in llm.calls[-1][1] if m["role"] == "system")


def test_lore_entries_have_stable_index_and_old_cards_get_one(tmp_path):
    bot, cid, _ = setup(tmp_path, entries=ENTRIES)
    assert [e.index for e in bot.library.get(cid).lorebook] == [0, 1, 2]
    d = bot.library.get(cid).to_dict()
    for e in d["lorebook"]:
        e.pop("index")  # 이 기능 이전에 저장된 카드
    from charxbot.store import Library
    lib = Library(tmp_path / "lib2")
    (lib.root / cid).mkdir(parents=True)
    (lib.root / cid / "card.json").write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    assert [e.index for e in lib.get(cid).lorebook] == [0, 1, 2]


def test_lore_toggle_and_per_entry_off_change_the_prompt(tmp_path):
    bot, _, llm = setup(tmp_path, "a", "b", "c", "d", entries=ENTRIES)
    talk(bot, "오두막에 고양이가 있나요?")
    text = lore_in_request(llm)
    assert "이끼" in text and "먹물" in text and "항상 들어가는" in text
    bot.bindings.set_conf(777, lore_off=[0])
    talk(bot, "오두막 이야기 해 줘")
    text = lore_in_request(llm)
    assert "이끼" not in text and "항상 들어가는" in text
    bot.bindings.set_conf(777, lore=False)
    talk(bot, "오두막 고양이")
    assert lore_in_request(llm) == "" or "항상" not in lore_in_request(llm)
    bot.bindings.set_conf(777, lore=None, lore_off=None)
    talk(bot, "오두막")
    assert "이끼" in lore_in_request(llm)


def test_lore_view_select_toggles_entries_and_buttons_work(tmp_path):
    bot, _, _ = setup(tmp_path, entries=ENTRIES)
    view = LoreView(bot, 777, 5)
    assert [o.default for o in view.select.options] == [True, True, True]
    assert "오두막" in view.select.options[0].label and "항상" in view.select.options[2].description
    view.select._values = ["1"]  # 2번 항목만 켜 둔다 → 0, 2는 끈다
    it = interaction()
    run(view.picked(it))
    assert bot.bindings.conf(777)["lore_off"] == [0, 2]
    text = it.response.edit_message.call_args.kwargs["content"]
    assert "끈 항목 2개" in text
    view = it.response.edit_message.call_args.kwargs["view"]
    assert [o.default for o in view.select.options] == [False, True, False]
    run(view.all_on(it))
    assert bot.bindings.conf(777) == {}
    run(view.toggled(it))
    assert bot.bindings.conf(777) == {"lore": False} and "꺼짐" in it.response.edit_message.call_args.kwargs["content"]
    run(view.toggled(it))
    assert bot.bindings.conf(777) == {}
    stranger = interaction(user_id=9)
    run(view.picked(stranger))
    assert "연 사람만" in stranger.response.send_message.call_args.args[0]


def test_lore_view_pages_large_lorebooks(tmp_path):
    many = [{"keys": [f"키{i}"], "content": f"항목 {i} 내용", "enabled": True, "insertion_order": i} for i in range(60)]
    bot, _, _ = setup(tmp_path, entries=many)
    v0 = LoreView(bot, 777, 5)
    assert v0.pages == 3 and len(v0.select.options) == LORE_PAGE
    it = interaction()
    run(v0.go_next(it))
    v1 = it.response.edit_message.call_args.kwargs["view"]
    assert v1.page == 1 and v1.select.options[0].value == str(LORE_PAGE)
    v1.select._values = []  # 이 쪽은 전부 끈다
    run(v1.picked(it))
    assert bot.bindings.conf(777)["lore_off"] == list(range(LORE_PAGE, 2 * LORE_PAGE))
    v2 = it.response.edit_message.call_args.kwargs["view"]
    assert v2.page == 1  # 같은 쪽에 머문다


def test_lore_active_reflects_recent_conversation_and_settings(tmp_path):
    bot, _, _ = setup(tmp_path, entries=ENTRIES)
    bot.histories.append(777, {"role": "user", "content": "오두막에 가자"}, {"role": "assistant", "content": "그래"})
    _, active = lore_active(bot, 777)
    assert sorted(e.index for e in active) == [0, 2]
    bot.bindings.set_conf(777, lore_off=[2])
    assert [e.index for e in lore_active(bot, 777)[1]] == [0]
    assert "오두막" in lore_text(bot, 777) and "끈 항목 1개" in lore_text(bot, 777)


def test_lorebook_command_permissions_and_empty_book(tmp_path):
    bot, _, _ = setup(tmp_path, entries=ENTRIES)
    stranger = interaction(user_id=9)
    run(command(bot, "로어북")(stranger))
    assert "올린 사람" in stranger.response.send_message.call_args.args[0]
    it = interaction()
    run(command(bot, "로어북")(it))
    assert it.response.send_message.call_args.kwargs["ephemeral"] and "로어북" in it.response.send_message.call_args.args[0]
    bot2, _, _ = setup(tmp_path / "b", entries=[])
    it = interaction()
    run(command(bot2, "로어북")(it))
    assert "로어북이 없어요" in it.response.send_message.call_args.args[0]


# ---- 통계 ----
def test_request_stats_and_reply_behaves_like_a_string():
    stats = request_stats({"model": "m", "usage": {"prompt_tokens": 100, "completion_tokens": 20},
                           "timings": {"predicted_per_second": 33.3, "prompt_per_second": 800.0}}, "x", 1.234)
    assert stats == {"model": "m", "prompt_tokens": 100, "completion_tokens": 20, "tokens_per_second": 33.3,
                     "prompt_per_second": 800.0, "seconds": 1.23, "first_token": None}
    assert request_stats({}, "fallback", 0.5)["model"] == "fallback" and request_stats({"usage": "bad"}, "x", 0)["prompt_tokens"] is None
    r = Reply("안녕", stats)
    assert r == "안녕" and r.strip() == "안녕" and r.stats["prompt_tokens"] == 100 and isinstance(r, str)


def test_llm_client_sends_overrides_and_returns_stats():
    seen = {}

    async def handler(request):
        seen.update(await request.json())
        return web.json_response({"model": "srv", "choices": [{"message": {"content": " 답 "}}],
                                  "usage": {"prompt_tokens": 7, "completion_tokens": 3},
                                  "timings": {"predicted_per_second": 12.5, "prompt_per_second": 99.0}})

    async def go():
        app = web.Application()
        app.router.add_post("/v1/chat/completions", handler)
        server = TestServer(app)
        await server.start_server()
        client = LLMClient(Settings(llm_url=str(server.make_url("/v1/chat/completions"))))
        try:
            return await client.chat("s", [{"role": "user", "content": "q"}], temperature=0.3, top_p=0.5, top_k=10, max_tokens=99)
        finally:
            await client.close()
            await server.close()
    out = asyncio.run(go())
    assert out == "답" and out.stats["tokens_per_second"] == 12.5 and out.stats["model"] == "srv"
    assert (seen["temperature"], seen["top_p"], seen["top_k"], seen["max_tokens"]) == (0.3, 0.5, 10, 99)


def test_stats_command_shows_last_request_or_a_hint(tmp_path):
    class StatLLM(RecordingLLM):
        async def chat(self, system, messages, **kw):
            return Reply(await super().chat(system, messages, **kw), {"model": "m", "prompt_tokens": 1200, "completion_tokens": 80,
                                                                       "tokens_per_second": 25.0, "prompt_per_second": 500.0, "seconds": 3.5})
    bot, _, _ = setup(tmp_path, llm=StatLLM("응답"))
    it = interaction()
    run(command(bot, "통계")(it))
    assert "기록이 없어요" in it.response.send_message.call_args.args[0]
    talk(bot)
    run(command(bot, "통계")(it))
    text = it.response.send_message.call_args.args[0]
    assert "1,200 토큰" in text and "25.0 토큰/초" in text and "3.5초" in text and "설정:" in text
    assert "아직" in stats_text(None)


# ---- 내보내기 ----
HIST = [{"role": "assistant", "content": "어서 와."}, {"role": "user", "content": "안녕하세요 *웃음*"},
        {"role": "assistant", "content": "차 한 잔 하렴.\n\n난로 옆이 따뜻해."}]
NOW = datetime.datetime(2026, 12, 3, 9, 30, tzinfo=datetime.timezone.utc)


def test_export_formats():
    md = export_chat(HIST, "리제", "민수", "md", NOW).decode()
    assert md.startswith("# 리제 × 민수") and "**리제**\n\n어서 와." in md and "**민수**\n\n안녕하세요 *웃음*" in md and "메시지 3개" in md
    txt = export_chat(HIST, "리제", "민수", "txt", NOW).decode()
    assert "[민수]\n안녕하세요 *웃음*" in txt and "[리제]\n차 한 잔 하렴." in txt
    data = json.loads(export_chat(HIST, "리제", "민수", "json", NOW))
    assert data["count"] == 3 and data["messages"][1] == {"role": "user", "name": "민수", "content": "안녕하세요 *웃음*"}
    assert data["exported"].startswith("2026-12-03T09:30")
    with pytest.raises(ValueError):
        export_chat(HIST, "a", "b", "pdf")
    assert set(FORMATS) == {"md", "txt", "json"}
    assert export_chat([{"role": "system", "content": "x"}, {"role": "user"}], "a", "b", "json").decode().count('"role"') == 0


def test_export_command_sends_file_uses_persona_name_and_checks_permission(tmp_path):
    bot, _, _ = setup(tmp_path)
    bot.bindings.set_persona(777, "다은", "")
    choice = SimpleNamespace(value="md")
    empty = interaction()
    run(command(bot, "내보내기")(empty, choice))
    assert "대화가 아직 없어요" in empty.response.send_message.call_args.args[0]
    bot.histories.append(777, *HIST)
    stranger = interaction(user_id=9)
    run(command(bot, "내보내기")(stranger, choice))
    assert "올린 사람" in stranger.response.send_message.call_args.args[0] and "file" not in stranger.response.send_message.call_args.kwargs
    it = interaction()
    run(command(bot, "내보내기")(it, choice))
    kw = it.response.send_message.call_args.kwargs
    assert kw["ephemeral"] and kw["file"].filename.endswith(".md") and "시험용" in kw["file"].filename
    body = kw["file"].fp.read().decode()
    assert "**다은**" in body and "**시험용 마녀 리제**" in body
