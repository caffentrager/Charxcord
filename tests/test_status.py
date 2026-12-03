import asyncio

from test_app import FakeLLM, make_bot, make_guild, make_message

from charxbot.status import bar, extract_status, parse_panel

SAMPLE = (
    "*그녀가 쿠키 접시를 내민다.*\n\n\"먹어 봐.\"\n\n"
    "[( 정다은 | Location: 정다은의 거실 | Outfit: 파스텔 톤 헐렁한 니트 가디건 & 교복 | Relations: 소꿉친구 (약간의 묘한 긴장) | "
    "Status: 쿠키를 내밀며 기다리는 중 | Inventory: 직접 만든 쿠키 접시, 홍차 | "
    "🌸:'말해줘... 제발 오늘은 그냥 나한테 기대주면 안 될까.' | #FFD1DC | Energy: 75% | Stress: 25% | Libido: 5% | "
    "Social: 80% | Affection: 92% ] [ Time | 2024-05-20 Mon | 20:10 PM | 🌙 Clear_Night )]"
)


def test_sample_status_block_becomes_one_embed_and_text_is_clean():
    text, embeds = extract_status(SAMPLE)
    assert text == '*그녀가 쿠키 접시를 내민다.*\n\n"먹어 봐."'
    assert len(embeds) == 1
    e = embeds[0]
    assert e.title == "정다은" and e.color.value == 0xFFD1DC
    assert "말해줘... 제발 오늘은 그냥 나한테 기대주면 안 될까." in e.description
    fields = {f.name: f for f in e.fields}
    assert fields["Location"].value == "정다은의 거실" and "Outfit" in fields and "Inventory" in fields
    stats = fields["수치"].value
    assert "Energy" in stats and "75%" in stats and "Affection" in stats and "92%" in stats and "█" in stats
    assert e.footer.text == "2024-05-20 Mon · 20:10 PM · 🌙 Clear_Night"  # 시각 블록은 아래 줄로


def test_time_is_not_parsed_as_key_value():
    panel = parse_panel(" Time | 2024-05-20 Mon | 20:10 PM | 🌙 Clear_Night ")
    assert panel.plain == ["2024-05-20 Mon", "20:10 PM", "🌙 Clear_Night"] and not panel.fields and not panel.is_main


def test_ordinary_brackets_are_left_alone():
    for text in ("일반 문장 [a | b] 그리고 [링크](http://x) | y | z", "[속삭임] 안녕", "배열 [1, 2, 3] 입니다", "[a | b | ]"):
        assert extract_status(text) == (text, [])


def test_bar_and_percent_limits():
    assert bar(0) == "░" * 10 and bar(100) == "█" * 10 and bar(25) == "███░░░░░░░" and bar(5).startswith("█")
    panel = parse_panel("A | HP: 250% | MP: 0%")
    assert panel.stats == [("HP", 100), ("MP", 0)]


def test_multiline_block_and_multiple_status_panels():
    text, embeds = extract_status("본문\n[ 나 | HP: 50% | 기분: 좋음 ]\n[ 상대 | HP: 70% | 기분: 나쁨 ]\n끝")
    assert text == "본문\n\n끝" and [e.title for e in embeds] == ["나", "상대"]
    text, embeds = extract_status("[ 나 |\n HP: 50% |\n 기분: 좋음 ]")
    assert text == "" and len(embeds) == 1 and embeds[0].title == "나"


def test_huge_values_are_cut_to_discord_limits():
    big = "x" * 5000
    _, embeds = extract_status(f"[ 이름 | 키: {big} | HP: 10% ]")
    assert embeds == []  # 본문 한도(1500자)를 넘는 덩어리는 상태창으로 보지 않는다
    _, embeds = extract_status(f"[ 이름 | 키: {'y' * 1400} | HP: 10% ]")
    assert len(embeds[0].fields[0].value) <= 1024


def chat_with(tmp_path, reply, **kw):
    bot = make_bot(tmp_path, FakeLLM(reply), **kw)
    bot.bindings.bind(777, "x", 5, "민수", 50)
    from conftest import make_charx

    from charxbot.charx import parse_charx
    raw = make_charx()
    cid = bot.library.add(raw, parse_charx(raw))
    bot.bindings.bind(777, cid, 5, "민수", 50)
    g = make_guild()
    m = make_message(g, channel_id=777, content="안녕")
    asyncio.run(bot.on_message(m))
    return bot, m


def test_reply_sends_status_as_embed_but_memory_keeps_original(tmp_path):
    bot, m = chat_with(tmp_path, SAMPLE)
    sent = [c for c in m.reply.call_args_list] + [c for c in m.channel.send.call_args_list]
    embed_calls = [c for c in sent if c.kwargs.get("embeds")]
    assert len(embed_calls) == 1 and embed_calls[0].kwargs["embeds"][0].title == "정다은"
    assert all("[(" not in (c.args[0] if c.args else "") for c in sent)  # 본문에는 원문 상태창이 없다
    assert "[( 정다은" in bot.histories.get(777)[-1]["content"]  # 기억에는 원문


def test_status_only_reply_is_sent_as_embed_alone(tmp_path):
    bot, m = chat_with(tmp_path, "[ 나 | HP: 50% | 기분: 좋음 ]")
    assert m.reply.call_args.kwargs["embeds"][0].title == "나" and not m.reply.call_args.args


def test_status_embed_can_be_turned_off(tmp_path):
    bot, m = chat_with(tmp_path, SAMPLE, status_embed=False)
    assert "[( 정다은" in m.reply.call_args.args[0] or any("[( 정다은" in c.args[0] for c in m.channel.send.call_args_list)
    assert not m.reply.call_args.kwargs.get("embeds")
