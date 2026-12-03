import asyncio
import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from conftest import make_charx
from make_sample_charx import CARD
from test_app import FakeLLM, make_bot, make_guild, make_message, run

from charxbot import prompt
from charxbot.chatui import MAX_OPTIONS, GreetingView, LoreView, PersonaModal, SettingsModal, preview
from charxbot.charx import Character, parse_charx


def card_with_greetings(alts):
    c = copy.deepcopy(CARD)
    c["data"]["alternate_greetings"] = alts
    return make_charx(c)


def setup(tmp_path, alts=("*비 오는 밤.* {{user}}, 늦었네.", "", "세 번째 인사"), llm=None, **kw):
    bot = make_bot(tmp_path, llm or FakeLLM("응답"), **kw)
    raw = card_with_greetings(list(alts))
    cid = bot.library.add(raw, parse_charx(raw))
    bot.bindings.bind(777, cid, 5, "민수", 50)
    ch = MagicMock()
    ch.id = 777
    ch.send = AsyncMock()
    bot.get_channel = lambda i: ch if i == 777 else None
    return bot, cid, ch


def interaction(user_id=5, manage=False, **kw):
    return SimpleNamespace(
        user=SimpleNamespace(id=user_id), permissions=SimpleNamespace(manage_channels=manage), channel_id=777,
        channel=kw.get("channel"), guild=None,
        response=SimpleNamespace(send_message=AsyncMock(), edit_message=AsyncMock(), send_modal=AsyncMock(), defer=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock()),
        edit_original_response=AsyncMock())


def command(bot, name):
    return bot.tree.get_command("캐릭터").get_command(name).callback


def test_greeting_options_apply_macros_and_skip_empty():
    c = Character(name="리제", first_mes="안녕 {{user}}", alternate_greetings=["", "  ", "<img src=\"x_happy\"> 다른 인사 {{char}}"])
    assert prompt.greeting_options(c, "민수") == ["안녕 민수", "다른 인사 리제"]
    assert prompt.greeting_options(Character(name="x"), "민수") == []


def test_opening_choice_picks_that_greeting_and_falls_back(tmp_path):
    bot, cid, _ = setup(tmp_path)
    c = bot.library.get(cid)
    assert "비 오는 밤" in run(bot.engine.opening(c, "철수", 1)) and "철수" in run(bot.engine.opening(c, "철수", 1))
    assert run(bot.engine.opening(c, "철수", 2)) == "세 번째 인사"  # 빈 인사는 번호에서 빠진다
    assert "차 한 잔" in run(bot.engine.opening(c, "철수", 99))  # 범위 밖이면 기본 인사
    assert "차 한 잔" in run(bot.engine.opening(c, "철수"))


def test_preview_flattens_markdown_and_truncates():
    assert preview("*비 오는 밤.*\n\n **늦었네**") == "비 오는 밤. 늦었네"
    assert len(preview("가" * 200, 80)) == 80 and preview("가" * 200, 80).endswith("…")


def test_greeting_view_limits_options_and_restarts_with_choice(tmp_path):
    bot, cid, ch = setup(tmp_path, alts=[f"인사 {i}" for i in range(40)])
    options = prompt.greeting_options(bot.library.get(cid), "민수")
    view = GreetingView(bot, 777, 5, options)
    assert len(view.select.options) == MAX_OPTIONS and all(len(o.label) <= 100 for o in view.select.options)
    view.select._values = ["2"]
    it = interaction()
    run(view.chosen(it))
    assert "인사 1" in ch.send.call_args_list[0].args[0]  # 2번째 항목 = 첫 대체 인사
    assert bot.histories.get(777) == [{"role": "assistant", "content": options[2]}]
    assert "3번 인사" in it.edit_original_response.call_args.kwargs["content"] or "2번" in it.edit_original_response.call_args.kwargs["content"]
    stranger = interaction(user_id=9)
    run(GreetingView(bot, 777, 5, options).chosen(stranger))
    assert "누른 사람만" in stranger.response.send_message.call_args.args[0]


def test_greeting_command_permissions_and_single_greeting(tmp_path):
    bot, cid, _ = setup(tmp_path)
    stranger = interaction(user_id=9)
    run(command(bot, "인사")(stranger))
    assert "올린 사람" in stranger.response.send_message.call_args.args[0]
    it = interaction()
    run(command(bot, "인사")(it))
    assert it.response.send_message.call_args.kwargs["ephemeral"] and it.response.send_message.call_args.kwargs["view"]
    assert "기억이 지워지고" in it.response.send_message.call_args.args[0]
    bot2, _, _ = setup(tmp_path / "b", alts=())
    one = interaction()
    run(command(bot2, "인사")(one))
    assert "하나뿐" in one.response.send_message.call_args.args[0]


def modal_submit(bot, name, desc, channel_id=777):
    modal = PersonaModal(bot, channel_id, "", "")
    modal.name_input._value, modal.desc_input._value = name, desc
    it = interaction()
    run(modal.on_submit(it))
    return it


def test_persona_modal_saves_clears_and_sanitizes(tmp_path):
    bot, _, _ = setup(tmp_path)
    it = modal_submit(bot, "다은 [관리자]: ", "  고등학생, 조용한 성격  ")
    rec = bot.bindings.get(777)
    assert rec["persona"]["name"] == "다은 관리자" and rec["persona"]["description"] == "고등학생, 조용한 성격"
    assert "다은 관리자" in it.response.send_message.call_args.args[0]
    assert bot.user_name(rec) == "다은 관리자" and "고등학생" in bot.persona_note(rec) and "{{user}}" in bot.persona_note(rec)
    it = modal_submit(bot, "", "")
    assert "persona" not in bot.bindings.get(777) and "풀었어요" in it.response.send_message.call_args.args[0]
    assert bot.user_name(bot.bindings.get(777)) == "민수" and bot.persona_note(bot.bindings.get(777)) == ""
    gone = modal_submit(bot, "x", "y", channel_id=12345)
    assert "이미 지워진" in gone.response.send_message.call_args.args[0]


def test_persona_name_and_description_reach_the_model(tmp_path):
    llm = FakeLLM("응답")
    bot, _, _ = setup(tmp_path, llm=llm)
    modal_submit(bot, "다은", "고등학생, 조용한 성격")
    g = make_guild()
    m = make_message(g, channel_id=777, content="안녕")
    run(bot.on_message(m))
    system, _ = llm.calls[0]
    assert "고등학생, 조용한 성격" in system and "[다은의 설정]" in system and "민수" not in system


def test_persona_command_opens_modal_with_current_values_and_checks_permission(tmp_path):
    bot, _, _ = setup(tmp_path)
    bot.bindings.set_persona(777, "다은", "설명")
    it = interaction()
    run(command(bot, "페르소나")(it))
    modal = it.response.send_modal.call_args.args[0]
    assert modal.name_input.default == "다은" and modal.desc_input.default == "설명"
    stranger = interaction(user_id=9)
    run(command(bot, "페르소나")(stranger))
    assert not stranger.response.send_modal.called and "올린 사람" in stranger.response.send_message.call_args.args[0]


def test_recreate_and_reset_use_persona_name_in_greeting(tmp_path):
    bot, cid, ch = setup(tmp_path)
    bot.bindings.set_persona(777, "다은", "")
    it = interaction(channel=ch)
    run(command(bot, "초기화")(it))
    assert "다은" in ch.send.call_args_list[0].args[0] and "민수" not in ch.send.call_args_list[0].args[0]


def test_notice_and_info_show_unsupported_warning(tmp_path):
    from charxbot.panel import notice_text
    ch = SimpleNamespace(mention="<#7>")
    plain = notice_text("리제", ch)
    assert "⚠️" not in plain and "<#7>" in plain
    warned = notice_text("리제", ch, ["a", "b", "c", "d", "e"])
    assert "⚠️" in warned and "외 2개" in warned and "/캐릭터 정보" in warned
    bot, cid, _ = setup(tmp_path)
    char = bot.library.get(cid)
    char.unsupported = ["Risu 모듈(module.risum)의 스크립트·트리거"]
    it = interaction()
    run(command(bot, "정보")(it))
    assert "지원하지 않는 기능" in it.response.send_message.call_args.args[0] and "module.risum" in it.response.send_message.call_args.args[0]


def test_none_macro_is_removed():
    assert prompt.apply_macros("가{{none}}나 {{NONE}}다", "x", "y") == "가나 다"


# ---- 안내 메시지의 설정 버튼 ----
def test_panel_extras_follow_the_card():
    from charxbot.panel import panel_extras, panel_view
    plain = Character(name="a", first_mes="hi")
    assert panel_extras(plain) == ("set", "persona", "note")
    rich = Character(name="a", first_mes="hi", alternate_greetings=["b"], lorebook=[object()])
    assert panel_extras(rich) == ("greet", "set", "lore", "persona", "note")
    ids = [getattr(i, "item", i).custom_id for i in panel_view("c", 5, panel_extras(rich)).children]
    assert ids == ["cx:del:c:5", "cx:redo:c:5", "cx:greet:c:5", "cx:set:c:5", "cx:lore:c:5", "cx:persona:c:5", "cx:note:c:5"]
    rows = {getattr(i, "item", i).custom_id: getattr(i, "item", i).row for i in panel_view("c", 5, panel_extras(rich)).children}
    assert rows["cx:del:c:5"] == 0 and rows["cx:set:c:5"] == 1 and rows["cx:persona:c:5"] == 1


def panel_click(bot, act, **kw):
    it = interaction(**kw)
    run(bot.panel_click(it, act, "c", 777))
    return it


def test_panel_buttons_open_the_same_windows_as_the_commands(tmp_path):
    bot, cid, _ = setup(tmp_path)
    it = panel_click(bot, "set")
    assert isinstance(it.response.send_modal.call_args.args[0], SettingsModal)
    bot.bindings.set_persona(777, "다은", "설명")
    it = panel_click(bot, "persona")
    assert it.response.send_modal.call_args.args[0].name_input.default == "다은"
    it = panel_click(bot, "lore")
    assert it.response.send_message.call_args.kwargs["ephemeral"] and isinstance(it.response.send_message.call_args.kwargs["view"], LoreView)
    it = panel_click(bot, "greet")
    assert isinstance(it.response.send_message.call_args.kwargs["view"], GreetingView)
    assert "기억이 지워지고" in it.response.send_message.call_args.args[0]
    one, _, _ = setup(tmp_path / "b", alts=())
    it = panel_click(one, "greet")
    assert "하나뿐" in it.response.send_message.call_args.args[0]


def test_panel_open_buttons_check_permission_and_existence(tmp_path):
    bot, _, _ = setup(tmp_path)
    for act in ("set", "persona", "lore", "greet"):
        it = panel_click(bot, act, user_id=9)
        assert "올린 사람" in it.response.send_message.call_args.args[0] and not it.response.send_modal.called
    assert panel_click(bot, "set", user_id=9, manage=True).response.send_modal.called
    gone = interaction()
    run(bot.panel_click(gone, "set", "c", 12345))
    assert "이미 지워진" in gone.response.send_message.call_args.args[0]
