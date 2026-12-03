import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock

from conftest import make_charx
from make_sample_charx import CARD
from test_app import FakeLLM, make_bot, make_guild, make_message, run
from test_swipe import FakeChannel, click, say

from charxbot.charx import parse_charx
from charxbot.chatui import FAV_PAGE, FavoritesView, NoteModal, fav_text, preview, swipe_view
from charxbot.store import FavoriteStore


def setup_bot(tmp_path, *results, **kw):
    kw.setdefault("split_delay_max", 0.0)
    kw.setdefault("split_delay_per_char", 0.0)
    llm = FakeLLM(*(results or ("응답",)))
    bot = make_bot(tmp_path, llm, **kw)
    raw = make_charx(copy.deepcopy(CARD))
    cid = bot.library.add(raw, parse_charx(raw))
    bot.bindings.bind(777, cid, 5, "민수", 50)
    ch = FakeChannel()
    bot.get_channel = lambda i: ch if i == 777 else None
    bot.get_partial_messageable = lambda i: ch
    return bot, ch, llm


def interaction(user_id=5, manage=False):
    return SimpleNamespace(
        user=SimpleNamespace(id=user_id), permissions=SimpleNamespace(manage_channels=manage), channel_id=777,
        response=SimpleNamespace(send_message=AsyncMock(), edit_message=AsyncMock(), send_modal=AsyncMock(), defer=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock()))


def command(bot, name):
    return bot.tree.get_command("캐릭터").get_command(name).callback


# ---- 추가 지침 ----
def test_note_modal_saves_clears_and_reaches_the_prompt(tmp_path):
    bot, ch, llm = setup_bot(tmp_path, "하나", "둘")
    modal = NoteModal(bot, 777, "")
    modal.text_input._value = "  답변은 두 문단 이내로.  "
    it = interaction()
    run(modal.on_submit(it))
    assert bot.bindings.conf(777) == {"extra": "답변은 두 문단 이내로."} and "저장했어요" in it.response.send_message.call_args.args[0]
    say(bot, ch, "안녕")
    assert "[추가 지침]\n답변은 두 문단 이내로." in llm.calls[0][0]
    modal.text_input._value = " "
    run(modal.on_submit(it))
    assert bot.bindings.conf(777) == {} and "풀었어요" in it.response.send_message.call_args.args[0]
    say(bot, ch, "또")
    assert "[추가 지침]" not in llm.calls[1][0]


def test_chat_note_combines_persona_and_extra_and_regen_uses_it(tmp_path):
    bot, ch, llm = setup_bot(tmp_path, "하나", "둘")
    bot.bindings.set_persona(777, "다은", "고등학생")
    bot.bindings.set_conf(777, extra="존댓말 유지")
    rec = bot.bindings.get(777)
    assert bot.chat_note(rec) == "[{{user}}의 설정]\n고등학생\n\n[추가 지침]\n존댓말 유지"
    say(bot, ch, "안녕")
    click(bot, ch, "regen")
    for system, _ in llm.calls:
        assert "고등학생" in system and "존댓말 유지" in system
    assert bot.extra_note({}) == "" and bot.chat_note({"owner_name": "a"}) == ""


def test_note_command_button_and_permissions(tmp_path):
    bot, _, _ = setup_bot(tmp_path)
    bot.bindings.set_conf(777, extra="기존 지침")
    it = interaction()
    run(command(bot, "지침")(it))
    assert it.response.send_modal.call_args.args[0].text_input.default == "기존 지침"
    stranger = interaction(user_id=9)
    run(command(bot, "지침")(stranger))
    assert not stranger.response.send_modal.called and "올린 사람" in stranger.response.send_message.call_args.args[0]
    btn = interaction()
    run(bot.panel_click(btn, "note", "c", 777))
    assert isinstance(btn.response.send_modal.call_args.args[0], NoteModal)
    info = interaction()
    run(command(bot, "정보")(info))
    assert "추가 지침: 5자" in info.response.send_message.call_args.args[0]


# ---- 즐겨찾기 ----
def test_favorite_store_toggle_dedupe_cap_and_persistence(tmp_path):
    store = FavoriteStore(tmp_path)
    assert store.toggle(1, "답변 A", "리제") is True and store.contains(1, "답변 A")
    assert store.toggle(1, "답변 A") is False and not store.contains(1, "답변 A")
    for i in range(FavoriteStore.MAX + 5):
        store.toggle(1, f"답변 {i}")
    items = store.list(1)
    assert len(items) == FavoriteStore.MAX and items[0]["text"] == "답변 5"  # 가득 차면 오래된 것부터 뺀다
    assert FavoriteStore(tmp_path).list(1)[-1]["text"] == f"답변 {FavoriteStore.MAX + 4}"
    store.remove(1, {0, 1})
    assert store.list(1)[0]["text"] == "답변 7"
    store.delete(1)
    assert store.list(1) == [] and FavoriteStore(tmp_path).list(1) == []


def test_star_button_toggles_favorite_and_highlights_the_answer(tmp_path):
    bot, ch, _ = setup_bot(tmp_path, "첫 답변.", "둘째 답변.")
    say(bot, ch)
    star = lambda: [getattr(i, "item", i) for i in ch.live()[0].view.children if getattr(i, "item", i).custom_id == "cx:sw:fav:777"][0]
    assert str(star().style) == "ButtonStyle.secondary" or star().style.name == "secondary"
    click(bot, ch, "fav")
    assert bot.favorites.contains(777, "첫 답변.") and star().style.name == "success"
    click(bot, ch, "regen")  # 다른 답변으로 넘어가면 별이 꺼진 모양
    assert star().style.name == "secondary" and bot.favorites.contains(777, "첫 답변.")
    click(bot, ch, "prev")
    assert star().style.name == "success"
    click(bot, ch, "fav")
    assert not bot.favorites.contains(777, "첫 답변.") and star().style.name == "secondary"


def test_swipe_view_has_three_buttons_in_the_second_row():
    ids = [getattr(i, "item", i) for i in swipe_view(777, 0, 2, fav=True).children]
    row1 = [i.custom_id for i in ids if i.row == 1]
    assert row1 == ["cx:sw:cont:777", "cx:sw:fav:777", "cx:sw:undo:777"]


def test_favorites_command_list_remove_and_paging(tmp_path):
    bot, _, _ = setup_bot(tmp_path)
    empty = interaction()
    run(command(bot, "즐겨찾기")(empty))
    assert "없어요" in empty.response.send_message.call_args.args[0]
    for i in range(12):
        bot.favorites.toggle(777, f"즐겨찾기한 답변 번호 {i} " + "가" * 30, "리제")
    it = interaction()
    run(command(bot, "즐겨찾기")(it))
    text, view = it.response.send_message.call_args.args[0], it.response.send_message.call_args.kwargs["view"]
    assert it.response.send_message.call_args.kwargs["ephemeral"] and "12개" in text and "1/3쪽" in text and "번호 0" in text and "번호 5" not in text
    assert isinstance(view, FavoritesView) and len(view.select.options) == FAV_PAGE and view.pages == 3
    nxt = interaction()
    run(view.go_next(nxt))
    assert "2/3쪽" in nxt.response.edit_message.call_args.kwargs["content"] and "번호 5" in nxt.response.edit_message.call_args.kwargs["content"]
    view2 = nxt.response.edit_message.call_args.kwargs["view"]
    view2.select._values = ["5", "6"]
    rm = interaction()
    run(view2.removed(rm))
    assert len(bot.favorites.list(777)) == 10 and "10개" in rm.response.edit_message.call_args.kwargs["content"]
    stranger = interaction(user_id=9)
    run(view2.go_prev(stranger))
    assert "연 사람만" in stranger.response.send_message.call_args.args[0]
    deny = interaction(user_id=9)
    run(command(bot, "즐겨찾기")(deny))
    assert "올린 사람" in deny.response.send_message.call_args.args[0]
    assert fav_text(bot, 777, 99).count("**") >= 2 and preview("a" * 200, 10).endswith("…")


def test_favorites_are_removed_with_the_channel(tmp_path):
    bot, _, _ = setup_bot(tmp_path)
    bot.favorites.toggle(777, "남길 답변")
    bot.forget_channel(777)
    assert bot.favorites.list(777) == []
