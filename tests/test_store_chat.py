import asyncio

import aiohttp
import pytest
from conftest import make_charx

from charxbot.charx import parse_charx
from charxbot.chat import SCENE_START, ChatEngine, fit_history
from charxbot.config import Settings
from charxbot.llm import LLMHTTPError
from charxbot.store import Bindings, HistoryStore, Library


def test_library_add_get_avatar_remove(tmp_path):
    lib = Library(tmp_path)
    raw = make_charx()
    cid = lib.add(raw, parse_charx(raw))
    assert lib.add(raw, parse_charx(raw)) == cid  # 같은 파일은 같은 id
    fresh = Library(tmp_path)  # 디스크에서 다시 읽는다
    assert fresh.get(cid).name == "시험용 마녀 리제"
    assert fresh.avatar(cid).name == "avatar.png"
    assert fresh.get("../../etc") is None and fresh.get("zz") is None
    fresh.remove(cid)
    assert fresh.get(cid) is None and not (tmp_path / "characters" / cid).exists()


def test_bindings_persist_and_count(tmp_path):
    b = Bindings(tmp_path)
    b.add_main(5)
    b.bind(10, "abc", 1, "민수", 99)
    b2 = Bindings(tmp_path)
    assert b2.main_channels() == {5} and b2.get(10)["character"] == "abc"
    assert b2.count_in_guild(99) == 1 and b2.uses("abc") and not b2.uses("zzz")
    assert b2.unbind(10)["owner_name"] == "민수" and b2.get(10) is None
    b2.remove_main(5)
    assert Bindings(tmp_path).main_channels() == set()


def test_history_persists_and_trims(tmp_path):
    h = HistoryStore(tmp_path, max_entries=4)
    for i in range(5):
        h.append(1, {"role": "user", "content": f"u{i}"}, {"role": "assistant", "content": f"a{i}"})
    assert [m["content"] for m in HistoryStore(tmp_path, 4).get(1)] == ["u3", "a3", "u4", "a4"]
    h.reset(1, {"role": "assistant", "content": "hi"})
    assert HistoryStore(tmp_path, 4).get(1) == [{"role": "assistant", "content": "hi"}]
    h.delete(1)
    assert HistoryStore(tmp_path, 4).get(1) == [] and h.count() == 0


def test_history_ignores_corrupt_file(tmp_path):
    (tmp_path / "history").mkdir()
    (tmp_path / "history" / "7.json").write_text("{not json", encoding="utf-8")
    assert HistoryStore(tmp_path, 4).get(7) == []


def test_fit_history_adds_scene_start_when_greeting_first():
    hist = [{"role": "assistant", "content": "인사"}, {"role": "user", "content": "u"}, {"role": "assistant", "content": "a"}]
    out = fit_history(hist, 1000)
    assert out[0] == {"role": "user", "content": SCENE_START} and [m["role"] for m in out] == ["user", "assistant", "user", "assistant"]


def test_fit_history_keeps_recent_within_budget():
    hist = [{"role": "user", "content": "x" * 50}, {"role": "assistant", "content": "y" * 50},
            {"role": "user", "content": "z" * 10}, {"role": "assistant", "content": "w" * 10}]
    out = fit_history(hist, 30)
    assert [m["content"][0] for m in out] == ["z", "w"]


class FakeLLM:
    def __init__(self, *results):
        self.results, self.calls = list(results), []

    async def chat(self, system, messages, **kw):
        self.calls.append((system, messages, kw))
        r = self.results.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def engine(tmp_path, llm, **kw):
    s = Settings(data_dir=tmp_path, **kw)
    return ChatEngine(s, llm, HistoryStore(tmp_path, s.history_turns * 2)), s


def sample_char():
    return parse_charx(make_charx()).character


def run(coro):
    return asyncio.run(coro)


def test_reply_builds_prompt_stores_history_and_triggers_lore(tmp_path):
    llm = FakeLLM("차 마시렴.")
    eng, _ = engine(tmp_path, llm)
    c = sample_char()
    out = run(eng.reply(1, c, "민수", "철수", "오두막 구경해도 돼요?"))
    assert out == ("차 마시렴.", None)
    system, msgs, _ = llm.calls[0]
    assert "시험용 마녀 리제" in system and "이끼가 두껍게" in system and "먹물" not in system
    assert msgs[-1] == {"role": "user", "content": "(말하는 사람: 철수) 오두막 구경해도 돼요?"}
    assert [m["role"] for m in eng.histories.get(1)] == ["user", "assistant"]


def test_post_history_instructions_go_into_last_user_turn_only(tmp_path):
    llm = FakeLLM("ok")
    eng, _ = engine(tmp_path, llm)
    c = sample_char()
    c.post_history_instructions = "항상 존댓말"
    run(eng.reply(1, c, "민수", "철수", "안녕"))
    assert "항상 존댓말" in llm.calls[0][1][-1]["content"]
    assert "항상 존댓말" not in eng.histories.get(1)[0]["content"]


def test_context_overflow_retries_without_history_then_succeeds(tmp_path):
    llm = FakeLLM(LLMHTTPError(400, "exceeds the available context size"), "괜찮아")
    eng, _ = engine(tmp_path, llm)
    eng.histories.append(1, {"role": "user", "content": "u"}, {"role": "assistant", "content": "a"})
    out = run(eng.reply(1, sample_char(), "민수", "철수", "안녕"))
    assert out == ("괜찮아", None)
    assert len(llm.calls[1][1]) == 1  # 기억 없이 현재 메시지만
    assert len(eng.histories.get(1)) == 2  # 이번 주고받음만 남는다


@pytest.mark.parametrize("exc,needle", [
    (aiohttp.ClientConnectionError("x"), "연결할 수 없어요"),
    (asyncio.TimeoutError(), "연결할 수 없어요"),
    (LLMHTTPError(500, "boom"), "오류를 냈어요"),
    (LLMHTTPError(400, "context exceeded"), "너무 길어서"),
])
def test_llm_errors_become_user_messages_and_do_not_store_history(tmp_path, exc, needle):
    eng, _ = engine(tmp_path, FakeLLM(exc))
    reply, err = run(eng.reply(1, sample_char(), "민수", "철수", "안녕"))
    assert reply is None and needle in err and eng.histories.get(1) == []


def test_empty_model_output_is_an_error(tmp_path):
    eng, _ = engine(tmp_path, FakeLLM(""))
    assert run(eng.reply(1, sample_char(), "민수", "철수", "안녕"))[1]


def test_opening_uses_first_mes_without_calling_llm(tmp_path):
    llm = FakeLLM()
    eng, _ = engine(tmp_path, llm)
    assert run(eng.opening(sample_char(), "민수")).startswith("어머, 비를 맞았구나, 민수.")
    assert llm.calls == []


def test_opening_generated_when_missing_and_fallback_on_failure(tmp_path):
    c = sample_char()
    c.first_mes = ""
    eng, _ = engine(tmp_path, FakeLLM("장면 묘사"))
    assert run(eng.opening(c, "민수")) == "장면 묘사"
    eng, _ = engine(tmp_path, FakeLLM(aiohttp.ClientConnectionError("x")))
    assert "시험용 마녀 리제" in run(eng.opening(c, "민수"))
