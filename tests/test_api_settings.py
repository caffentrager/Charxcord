import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from charxbot.api_settings import ManualModelView, ModelPicker, local_api_urls
from charxbot.app import Bot
from charxbot.config import Settings


def interaction(user_id=7):
    return SimpleNamespace(user=SimpleNamespace(id=user_id), edit_original_response=AsyncMock(),
                           response=SimpleNamespace(send_message=AsyncMock(), send_modal=AsyncMock(),
                                                    defer=AsyncMock(), edit_message=AsyncMock()))


async def open_modal(bot, url):
    request = interaction()
    await bot.tree.get_command("봇설정").get_command("api").callback(request)
    modal = request.response.send_modal.call_args.args[0]
    modal.address._value = url
    return modal


@pytest.mark.parametrize("path", ("", "/v1", "/v1/chat/completions/"))
def test_local_api_address_preserves_port(path):
    host = "http://[::1]:8082"
    assert local_api_urls(host + path) == (host + "/v1/chat/completions", host + "/v1/models")


@pytest.mark.parametrize("address", ("file:///data", "http://user:pass@localhost", "http://localhost:99999",
                                     "http://localhost/?token=abc"))
def test_invalid_api_addresses(address):
    with pytest.raises(ValueError):
        local_api_urls(address)


def test_single_discovered_model_routes_chat_and_survives_restart(tmp_path):
    async def model_list(request):
        return web.json_response({"data": [{"id": "server-model"}]})

    async def chat(request):
        assert (await request.json())["model"] == "server-model"
        return web.json_response({"choices": [{"message": {"content": "ok"}}]})

    async def go():
        settings = Settings(data_dir=tmp_path, bridge_url="http://localhost:8765/v1/chat/completions")
        bot = Bot(settings)
        bot._application = SimpleNamespace(owner=SimpleNamespace(id=7), team=None)
        app = web.Application()
        app.router.add_get("/v1/models", model_list)
        app.router.add_post("/v1/chat/completions", chat)
        async with TestServer(app) as server:
            try:
                modal = await open_modal(bot, str(server.make_url("/")))
                submit = interaction()
                await modal.on_submit(submit)
                assert "server-model" in submit.edit_original_response.call_args.kwargs["content"]
                assert bot.s is bot.llm.s is bot.engine.s
                assert await bot.llm.chat("test", []) == "ok"
                assert bot.s.bridge_url == settings.bridge_url
                restarted = Bot(settings)
                try:
                    assert restarted.s.llm_url == bot.s.llm_url
                    assert restarted.llm.s.llm_model == "server-model"
                finally:
                    await restarted.close()
            finally:
                await bot.close()

    asyncio.run(go())


def test_selection_and_manual_entry_only_save_after_owner_chooses(tmp_path, monkeypatch):
    async def go():
        bot = Bot(Settings(data_dir=tmp_path))
        bot._application = SimpleNamespace(team=SimpleNamespace(owner_id=7))
        try:
            command = bot.tree.get_command("봇설정").get_command("api")
            denied = interaction(user_id=8)
            await command.callback(denied)
            denied.response.send_modal.assert_not_called()

            address = "http://127.0.0.1:8082"
            models = [f"model-{i}" for i in range(26)]
            lookup = AsyncMock(side_effect=[models, []])
            monkeypatch.setattr("charxbot.api_settings.discover_models", lookup)
            modal = await open_modal(bot, address)
            submit = interaction()
            await modal.on_submit(submit)
            picker = submit.edit_original_response.call_args.kwargs["view"]
            assert isinstance(picker, ModelPicker)
            assert len(picker.picker.options) == 25
            assert not bot.local_api_path.exists()
            await picker.forward.callback(interaction())
            assert picker.picker.options[0].label == "model-25"
            picker.picker._values = ["25"]
            await picker.picker.callback(interaction())
            assert bot.s.llm_model == "model-25"

            modal = await open_modal(bot, address)
            submit = interaction()
            await modal.on_submit(submit)
            fallback = submit.edit_original_response.call_args.kwargs["view"]
            assert isinstance(fallback, ManualModelView)
            click = interaction()
            await fallback.manual.callback(click)
            manual = click.response.send_modal.call_args.args[0]
            manual.model._value = "manual-id"
            await manual.on_submit(interaction(user_id=8))
            assert bot.s.llm_model == "model-25"
            await manual.on_submit(interaction())
            assert bot.s.llm_model == "manual-id"
            assert "다시 열어" in bot.save_local_api(modal.previous, bot.s.llm_url, "stale")
            assert bot.s.llm_model == "manual-id"
        finally:
            await bot.close()

    asyncio.run(go())
