import asyncio

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from conftest import make_charx
from test_app import make_bot, make_guild, make_message
from test_duo import card, duo_bot, duo_guild, settle

from charxbot import realm
from charxbot.charx import CharxError

ID = "c517bba3-a9d2-4e04-a05f-a5906b7ab9a9"
ID2 = "11111111-2222-3333-4444-555555555555"


def test_find_ids_accepts_only_realm_character_urls():
    text = (f"이거 받아 https://realm.risuai.net/character/{ID} 그리고 "
            f"https://realm.risuai.net/character/{ID.upper()}?x=1 (중복) "
            f"https://realm.risuai.net/character/{ID2}/ ")
    assert realm.find_ids(text) == [ID, ID2]
    assert realm.find_ids("") == [] and realm.find_ids(None) == []
    for bad in (f"https://evil.example/character/{ID}", f"https://realm.risuai.net.evil.com/character/{ID}",
                f"http://realm.risuai.net/character/{ID}", "https://realm.risuai.net/character/not-a-uuid",
                f"https://realm.risuai.net/character/{ID}0"):
        assert realm.find_ids(bad) == [], bad


def test_find_ids_caps_per_message():
    ids = [f"{i:08x}-0000-0000-0000-000000000000" for i in range(9)]
    assert len(realm.find_ids(" ".join(f"https://realm.risuai.net/character/{i}" for i in ids))) == realm.MAX_PER_MESSAGE


def test_download_url_is_fixed_host_and_validates_id():
    assert realm.download_url(ID) == f"https://realm.risuai.net/api/v1/download/charx-v3/{ID}"
    with pytest.raises(AssertionError):
        realm.download_url("../../etc/passwd")


def serve(monkeypatch, handler):
    """가짜 Realm 서버를 띄우고 download_url이 그쪽을 가리키게 한다."""
    app = web.Application()
    app.router.add_get("/dl/{id}", handler)
    server = TestServer(app)

    async def start():
        await server.start_server()
        monkeypatch.setattr(realm, "download_url", lambda cid: str(server.make_url(f"/dl/{cid}")))
        return server
    return server, start


def run_download(monkeypatch, handler, max_bytes=1 << 20):
    server, start = serve(monkeypatch, handler)

    async def go():
        await start()
        try:
            async with aiohttp.ClientSession() as s:
                return await realm.download(s, ID, max_bytes)
        finally:
            await server.close()
    return asyncio.run(go())


def test_download_returns_bytes(monkeypatch):
    raw = make_charx()
    assert run_download(monkeypatch, lambda r: web.Response(body=raw)) == raw


@pytest.mark.parametrize("status,needle", [(404, "받을 수 없어요"), (403, "받을 수 없어요"), (500, "HTTP 500")])
def test_download_http_errors_are_friendly(monkeypatch, status, needle):
    with pytest.raises(CharxError, match=needle):
        run_download(monkeypatch, lambda r: web.Response(status=status))


def test_download_does_not_follow_redirects(monkeypatch):
    def handler(r):
        raise web.HTTPFound("http://127.0.0.1:1/elsewhere")
    with pytest.raises(CharxError, match="다른 곳"):
        run_download(monkeypatch, handler)


def test_download_stops_when_too_big_even_without_content_length(monkeypatch):
    async def handler(r):
        resp = web.StreamResponse()  # Content-Length 없이 스트리밍
        await resp.prepare(r)
        for _ in range(8):
            await resp.write(b"x" * (1 << 19))
        return resp
    with pytest.raises(CharxError, match="너무 커요"):
        run_download(monkeypatch, handler, max_bytes=1 << 20)


def test_download_rejects_declared_size_over_limit(monkeypatch):
    with pytest.raises(CharxError, match="너무 커요"):
        run_download(monkeypatch, lambda r: web.Response(body=b"x" * (3 << 20)), max_bytes=1 << 20)


def test_connection_failure_is_friendly(monkeypatch):
    monkeypatch.setattr(realm, "download_url", lambda cid: "http://127.0.0.1:1/dl/x")

    async def go():
        async with aiohttp.ClientSession() as s:
            await realm.download(s, ID, 1 << 20)
    with pytest.raises(CharxError, match="연결하지 못했어요"):
        asyncio.run(go())


def fake_download(monkeypatch, mapping):
    async def dl(session, card_id, max_bytes):
        item = mapping[card_id]
        if isinstance(item, Exception):
            raise item
        return item
    monkeypatch.setattr(realm, "download", dl)


def test_realm_url_in_main_channel_creates_character_channel(tmp_path, monkeypatch):
    fake_download(monkeypatch, {ID: make_charx()})
    bot = make_bot(tmp_path, main_channel_ids=frozenset({1}))
    g = make_guild()
    m = make_message(g, content=f"받아줘 https://realm.risuai.net/character/{ID}")
    asyncio.run(bot.on_message(m))
    assert g.create_text_channel.call_args.args[0] == "시험용-마녀-리제"
    assert bot.bindings.get(777) is not None


def test_realm_error_is_reported_and_creates_nothing(tmp_path, monkeypatch):
    fake_download(monkeypatch, {ID: CharxError("Realm에서 그 캐릭터를 받을 수 없어요. 주소가 틀렸거나 지워진·비공개 카드일 수 있어요.")})
    bot = make_bot(tmp_path, main_channel_ids=frozenset({1}))
    g = make_guild()
    m = make_message(g, content=f"https://realm.risuai.net/character/{ID}")
    asyncio.run(bot.on_message(m))
    assert "받을 수 없어요" in m.reply.call_args.args[0] and not g.create_text_channel.called


def test_realm_urls_pair_up_in_duo_main_channel(tmp_path, monkeypatch):
    fake_download(monkeypatch, {ID: card("가나"), ID2: card("다라")})
    bot = duo_bot(tmp_path, duo_turns=1)
    bot.get_channel = lambda cid: None
    g = duo_guild()
    bot.get_channel = lambda cid: g.new_channel if cid == 777 else None
    m = make_message(g, channel_id=1, content=f"https://realm.risuai.net/character/{ID} https://realm.risuai.net/character/{ID2}")

    async def go():
        await bot.on_message(m)
        await settle(bot)
    asyncio.run(go())
    assert g.create_text_channel.call_args.args[0] == "가나-x-다라" and bot.bindings.get_duo(777) is not None


def test_attachment_and_url_together_take_attachment_first_in_single_channel(tmp_path, monkeypatch):
    fake_download(monkeypatch, {ID: card("가나")})
    from test_app import attachment
    bot = make_bot(tmp_path, main_channel_ids=frozenset({1}))
    g = make_guild()
    m = make_message(g, content=f"https://realm.risuai.net/character/{ID}", attachments=[attachment(make_charx())])
    asyncio.run(bot.on_message(m))
    assert g.create_text_channel.call_count == 1 and g.create_text_channel.call_args.args[0] == "시험용-마녀-리제"
