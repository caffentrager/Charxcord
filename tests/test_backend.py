import asyncio
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import discord
from aiohttp import web
from aiohttp.test_utils import TestServer
from conftest import make_charx
from test_app import FakeLLM, attachment, make_bot, make_guild, make_message, run

from charxbot.charx import parse_charx
from charxbot.chatui import ModelView
from charxbot.config import Settings
from charxbot.llm import LLMClient
from charxbot.panel import ModelSelect, main_guide, model_view

BRIDGE = "http://127.0.0.1:8765/v1/chat/completions"


def bridge_bot(tmp_path, llm=None, **kw):
    kw.setdefault("bridge_url", BRIDGE)
    kw.setdefault("bridge_key", "k-secret")
    kw.setdefault("main_channel_ids", frozenset({1}))
    return make_bot(tmp_path, llm or FakeLLM("응답"), **kw)


def interaction(manage=True, user_id=5, message=None):
    return SimpleNamespace(
        user=SimpleNamespace(id=user_id), permissions=SimpleNamespace(manage_channels=manage), channel_id=777, message=message,
        client=None, channel=None,
        response=SimpleNamespace(send_message=AsyncMock(), edit_message=AsyncMock(), send_modal=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock()))


# ---- 설정 ----
def test_backends_only_local_without_bridge_and_env_parsing():
    assert list(Settings().backends()) == ["local"]
    s = Settings.from_env({"BRIDGE_URL": " http://x/v1/chat/completions ", "BRIDGE_API_KEY": "abc", "BRIDGE_MODELS": "claude-cli, codex-cli ,other"})
    routes = s.backends()
    assert list(routes) == ["local", "claude-cli", "codex-cli", "other"] and routes["codex-cli"]["key"] == "abc"
    assert routes["local"]["key"] == "" and routes["claude-cli"]["url"] == "http://x/v1/chat/completions"
    assert "Codex" in routes["codex-cli"]["label"] and routes["other"]["label"] == "other"
    assert Settings.from_env({"BRIDGE_URL": "http://x", "BRIDGE_MODELS": ""}).bridge_models == ("claude-cli", "codex-cli")


# ---- LLM 경로 ----
def test_llm_routes_to_the_chosen_backend_with_auth_and_model_name():
    seen = {}

    def server(tag):
        async def handler(request):
            seen[tag] = {"auth": request.headers.get("Authorization"), "model": (await request.json())["model"]}
            return web.json_response({"choices": [{"message": {"content": tag}}], "usage": {"prompt_tokens": 1, "completion_tokens": 1}})
        app = web.Application()
        app.router.add_post("/v1/chat/completions", handler)
        return TestServer(app)

    async def go():
        local, bridge = server("local"), server("bridge")
        await local.start_server()
        await bridge.start_server()
        s = Settings(llm_url=str(local.make_url("/v1/chat/completions")), llm_model="gemma",
                     bridge_url=str(bridge.make_url("/v1/chat/completions")), bridge_key="k-secret")
        client = LLMClient(s)
        try:
            msgs = [{"role": "user", "content": "q"}]
            return [await client.chat("s", msgs), await client.chat("s", msgs, backend="codex-cli"),
                    await client.chat("s", msgs, backend="없는-모델"), await client.chat("s", msgs, backend="local")]
        finally:
            await client.close()
            await local.close()
            await bridge.close()
    outs = asyncio.run(go())
    assert outs == ["local", "bridge", "local", "local"]
    assert seen["bridge"] == {"auth": "Bearer k-secret", "model": "codex-cli"}
    assert seen["local"] == {"auth": None, "model": "gemma"}  # 로컬 서버에는 키를 보내지 않는다


# ---- 엔진 ----
class KwLLM(FakeLLM):
    async def chat(self, system, messages, **kw):
        kw.pop("on_delta", None)  # 스트리밍 콜백은 비교 대상이 아니다
        self.kw = kw
        return await super().chat(system, messages, **kw)


def add_char(bot):
    raw = make_charx()
    cid = bot.library.add(raw, parse_charx(raw))
    bot.bindings.bind(777, cid, 5, "민수", 50)
    return cid


def talk(bot, text="안녕"):
    m = make_message(make_guild(), channel_id=777, content=text)
    run(bot.on_message(m))
    return m


def test_engine_passes_channel_backend_and_adds_a_hint_on_errors(tmp_path):
    llm = KwLLM("응답")
    bot = bridge_bot(tmp_path, llm)
    add_char(bot)
    talk(bot)
    assert "backend" not in llm.kw  # 설정이 없으면 기본(로컬)
    bot.bindings.set_conf(777, backend="codex-cli")
    llm.results = ["둘"]
    talk(bot, "또")
    assert llm.kw["backend"] == "codex-cli"

    class Down(FakeLLM):
        async def chat(self, system, messages, **kw):
            raise aiohttp.ClientError("down")
    bot.engine.llm = Down()
    m = talk(bot, "서버 꺼짐")
    text = m.reply.call_args.args[0]
    assert "연결할 수 없어요" in text and "Codex" in text and "/캐릭터 모델" in text
    bot.bindings.set_conf(777, backend=None)
    m = talk(bot, "로컬")
    assert "연결할 수 없어요" in m.reply.call_args.args[0] and "/캐릭터 모델" not in m.reply.call_args.args[0]


# ---- 메인 채널 안내의 모델 메뉴 ----
def test_guide_shows_model_line_only_when_a_bridge_is_configured():
    plain = main_guide(Settings(), False)
    assert "모델" not in plain.split("파일 크기")[0] or "새로 만드는 캐릭터의 모델" not in plain
    s = Settings(bridge_url=BRIDGE)
    text = main_guide(s, False, "codex-cli")
    assert "새로 만드는 캐릭터의 모델: Codex" in text and "구독 사용량" in text and "/캐릭터 모델" in text
    assert "로컬" in main_guide(s, False) and "새로 만드는 캐릭터의 모델" not in main_guide(s, True)


def test_model_select_options_defaults_and_custom_id_roundtrip():
    routes = Settings(bridge_url=BRIDGE).backends()
    item = ModelSelect(5, routes, "claude-cli")
    opts = {o.value: o for o in item.item.options}
    assert list(opts) == ["local", "claude-cli", "codex-cli"] and opts["claude-cli"].default and not opts["local"].default
    assert item.item.custom_id == "cx:mdl:5" and len(model_view(5, routes, None).children) == 1
    assert ModelSelect(5, routes, None).item.options[0].default  # 기본은 로컬
    m = re.fullmatch(r"cx:mdl:(?P<cid>[0-9]+)", "cx:mdl:77")
    got = run(ModelSelect.from_custom_id(SimpleNamespace(client=SimpleNamespace(s=Settings(bridge_url=BRIDGE))), None, m))
    assert got.channel_id == 77 and len(got.item.options) == 3


def test_picking_a_model_requires_manage_permission_and_updates_the_guide(tmp_path):
    bot = bridge_bot(tmp_path)
    deny = interaction(manage=False)
    run(bot.model_picked(deny, 1, "codex-cli"))
    assert "채널 관리 권한" in deny.response.send_message.call_args.args[0] and bot.bindings.main_conf(1) == {}
    it = interaction()
    run(bot.model_picked(it, 1, "codex-cli"))
    assert bot.bindings.main_conf(1) == {"backend": "codex-cli"}
    kw = it.response.edit_message.call_args.kwargs
    assert "Codex" in kw["content"] and kw["view"].children[0].item.options[2].default
    assert "Codex" in it.followup.send.call_args.args[0] and it.followup.send.call_args.kwargs["ephemeral"]
    run(bot.model_picked(it, 1, "local"))
    assert bot.bindings.main_conf(1) == {}  # 로컬은 기본이라 설정을 지운다
    bad = interaction()
    run(bot.model_picked(bad, 1, "없는-모델"))
    assert "쓸 수 없는" in bad.response.send_message.call_args.args[0]


def test_new_channels_inherit_the_main_channels_model(tmp_path):
    bot = bridge_bot(tmp_path)
    bot.bindings.set_main_conf(1, backend="codex-cli")
    g = make_guild()
    run(bot.on_message(make_message(g, attachments=[attachment(make_charx())])))
    assert bot.bindings.conf(777) == {"backend": "codex-cli"}
    # 지금은 설정에 없는 모델이면 물려받지 않는다
    bot2 = make_bot(tmp_path / "b", FakeLLM("x"), main_channel_ids=frozenset({1}))
    bot2.bindings.set_main_conf(1, backend="codex-cli")
    run(bot2.on_message(make_message(make_guild(), attachments=[attachment(make_charx())])))
    assert bot2.bindings.conf(777) == {}


def fake_main_channel(cid=1):
    ch = MagicMock(spec=discord.TextChannel)
    ch.id = cid
    sent = SimpleNamespace(id=9001, pin=AsyncMock())
    ch.send = AsyncMock(return_value=sent)
    deleted = []

    def partial(mid):
        async def delete():
            deleted.append(mid)
        return SimpleNamespace(delete=delete)
    ch.get_partial_message = partial
    return ch, sent, deleted


def test_post_main_guide_pins_replaces_the_old_one_and_attaches_the_menu(tmp_path):
    bot = bridge_bot(tmp_path)
    bot.bindings.set_main_conf(1, guide=555, backend="claude-cli")
    ch, sent, deleted = fake_main_channel()
    run(bot.post_main_guide(ch))
    assert deleted == [555] and bot.bindings.main_conf(1)["guide"] == 9001 and bot.bindings.main_conf(1)["backend"] == "claude-cli"
    sent.pin.assert_awaited_once()
    kw = ch.send.call_args.kwargs
    assert "Claude" in ch.send.call_args.args[0] and kw["view"].children[0].item.options[1].default
    # 다수대화 안내와 브리지가 없을 때는 메뉴가 없다
    ch2, _, _ = fake_main_channel(2)
    run(bot.post_main_guide(ch2, duo=True))
    assert "view" not in ch2.send.call_args.kwargs
    bot2 = make_bot(tmp_path / "b", FakeLLM("x"))
    ch3, _, _ = fake_main_channel(3)
    run(bot2.post_main_guide(ch3))
    assert "view" not in ch3.send.call_args.kwargs
    # 고정 권한이 없어도 안내는 올라간다
    ch4, sent4, _ = fake_main_channel(4)
    sent4.pin.side_effect = discord.Forbidden(MagicMock(status=403, reason="x"), "no")
    run(bot.post_main_guide(ch4))
    assert bot.bindings.main_conf(4)["guide"] == 9001


# ---- 명령 ----
def command(bot, group, name):
    return bot.tree.get_command(group).get_command(name).callback


def test_channel_model_command_and_view(tmp_path):
    bot = bridge_bot(tmp_path)
    add_char(bot)
    it = interaction(user_id=5, manage=False)
    run(command(bot, "캐릭터", "모델")(it))
    view = it.response.send_message.call_args.kwargs["view"]
    assert it.response.send_message.call_args.kwargs["ephemeral"] and isinstance(view, ModelView)
    assert "생성 설정이 적용되지 않아요" in it.response.send_message.call_args.args[0]
    view.select._values = ["claude-cli"]
    pick = interaction()
    run(view.chosen(pick))
    assert bot.bindings.conf(777) == {"backend": "claude-cli"} and "Claude" in pick.response.edit_message.call_args.kwargs["content"]
    view2 = ModelView(bot, 777, 5)
    assert [o.default for o in view2.select.options] == [False, True, False]
    view2.select._values = ["local"]
    run(view2.chosen(interaction()))
    assert bot.bindings.conf(777) == {}
    stranger = interaction(user_id=9, manage=False)
    run(command(bot, "캐릭터", "모델")(stranger))
    assert "올린 사람" in stranger.response.send_message.call_args.args[0]
    other = interaction(user_id=9)
    run(view.chosen(other))
    assert "연 사람만" in other.response.send_message.call_args.args[0]
    # 브리지가 없으면 안내만
    bot2 = make_bot(tmp_path / "b", FakeLLM("x"))
    add_char(bot2)
    none = interaction(user_id=5)
    run(command(bot2, "캐릭터", "모델")(none))
    assert "BRIDGE_URL" in none.response.send_message.call_args.args[0] and "view" not in none.response.send_message.call_args.kwargs


def test_info_shows_model_and_guide_command_only_in_main_channels(tmp_path):
    bot = bridge_bot(tmp_path)
    add_char(bot)
    bot.bindings.set_conf(777, backend="codex-cli")
    it = interaction()
    run(command(bot, "캐릭터", "정보")(it))
    assert "모델: Codex" in it.response.send_message.call_args.args[0]
    bot.bindings.set_conf(777, backend="사라진-모델")
    run(command(bot, "캐릭터", "정보")(it))
    assert "지금은 설정에 없어 로컬로" in it.response.send_message.call_args.args[0]
    outside = interaction()
    outside.channel_id = 2
    run(command(bot, "메인채널", "안내")(outside))
    assert "메인 채널에서" in outside.response.send_message.call_args.args[0]
    ch, sent, _ = fake_main_channel(1)
    inside = interaction()
    inside.channel_id, inside.channel = 1, ch
    run(command(bot, "메인채널", "안내")(inside))
    assert ch.send.called and bot.bindings.main_conf(1)["guide"] == 9001
