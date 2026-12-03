import base64
import copy
import io
import zipfile

import pytest
from conftest import CARD, make_charx, tiny_png

from charxbot import charx
from charxbot.charx import Character, CharxError, parse_charx


def test_parses_sample_card():
    p = parse_charx(make_charx())
    c = p.character
    assert c.name == "시험용 마녀 리제"
    assert "{{user}}" in c.first_mes
    assert [e.keys for e in c.lorebook] == [["오두막"], ["고양이"]]
    assert p.avatar == tiny_png() and p.avatar_ext == "png"


def test_character_roundtrip_through_dict():
    c = parse_charx(make_charx()).character
    assert Character.from_dict(c.to_dict()) == c


def test_main_icon_is_chosen_over_other_icons():
    card = copy.deepcopy(CARD)
    card["data"]["assets"] = [
        {"type": "icon", "uri": "embeded://assets/icon/images/other.png", "name": "alt", "ext": "png"},
        {"type": "icon", "uri": "embeded://assets/icon/images/main.png", "name": "main", "ext": "png"},
    ]
    other = tiny_png((1, 2, 3))
    p = parse_charx(make_charx(card, {"assets/icon/images/other.png": other, "assets/icon/images/main.png": tiny_png()}))
    assert p.avatar == tiny_png()


def test_data_uri_icon():
    card = copy.deepcopy(CARD)
    uri = "data:image/png;base64," + base64.b64encode(tiny_png()).decode()
    card["data"]["assets"] = [{"type": "icon", "uri": uri, "name": "main", "ext": "png"}]
    assert parse_charx(make_charx(card, {})).avatar == tiny_png()


def test_card_without_assets_or_icon_still_parses():
    card = copy.deepcopy(CARD)
    del card["data"]["assets"]
    p = parse_charx(make_charx(card, {}))
    assert p.avatar is None


def test_ccdefault_icon_falls_back_to_icon_folder():
    card = copy.deepcopy(CARD)
    card["data"]["assets"] = [{"type": "icon", "uri": "ccdefault:", "name": "main", "ext": "png"}]
    assert parse_charx(make_charx(card)).avatar == tiny_png()


def test_v2_style_flat_card_and_nickname():
    p = parse_charx(make_charx({"nickname": "  Foo   Bar ", "description": "d"}, {}))
    assert p.character.name == "Foo Bar" and p.character.description == "d"


def test_secondary_keys_may_be_comma_string():
    card = copy.deepcopy(CARD)
    card["data"]["character_book"]["entries"] = [
        {"keys": "a, b", "secondary_keys": "x, y", "content": "c", "enabled": True, "selective": True}]
    e = parse_charx(make_charx(card, {})).character.lorebook[0]
    assert e.keys == ["a", "b"] and e.secondary_keys == ["x", "y"]


def test_disabled_and_empty_lore_entries_are_dropped():
    card = copy.deepcopy(CARD)
    card["data"]["character_book"]["entries"] = [
        {"keys": ["a"], "content": "x", "enabled": False}, {"keys": ["b"], "content": "  ", "enabled": True},
        {"keys": ["c"], "content": "ok", "enabled": True}]
    assert [e.content for e in parse_charx(make_charx(card, {})).character.lorebook] == ["ok"]


@pytest.mark.parametrize("data,msg", [
    (b"not a zip at all", "zip"),
    (make_charx(card_name="other.json"), "card.json"),
    (make_charx({"data": {"description": "no name"}}), "이름"),
])
def test_bad_files_raise_charx_error(data, msg):
    with pytest.raises(CharxError, match=msg):
        parse_charx(data)


def test_invalid_json_raises():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("card.json", "{broken")
    with pytest.raises(CharxError):
        parse_charx(buf.getvalue())


def test_oversized_card_json_is_rejected(monkeypatch):
    monkeypatch.setattr(charx, "MAX_CARD_BYTES", 100)
    with pytest.raises(CharxError, match="너무 커요"):
        parse_charx(make_charx())


def test_oversized_avatar_is_skipped_not_fatal(monkeypatch):
    monkeypatch.setattr(charx, "MAX_AVATAR_BYTES", 10)
    p = parse_charx(make_charx())
    assert p.avatar is None and p.character.name


def test_too_many_entries_rejected(monkeypatch):
    monkeypatch.setattr(charx, "MAX_ENTRIES", 1)
    with pytest.raises(CharxError, match="항목"):
        parse_charx(make_charx())


def test_path_traversal_names_are_never_extracted():
    # 디스크에 풀지 않으므로 ../ 이름이 있어도 무해하고, 이미지 후보로도 쓰이지 않는다.
    p = parse_charx(make_charx(files={"../evil.png": b"x", "assets/icon/images/main.png": tiny_png()}))
    assert p.avatar == tiny_png()


def test_card_lore_settings_are_read_from_character_book_then_risu_extension():
    card = copy.deepcopy(CARD)
    card["data"]["character_book"].update({"scan_depth": 8, "token_budget": 2000, "recursive_scanning": True})
    c = parse_charx(make_charx(card, {})).character
    assert (c.lore_scan_depth, c.lore_token_budget, c.lore_recursive) == (8, 2000, True)
    card = copy.deepcopy(CARD)
    card["data"]["extensions"] = {"risuai": {"loreSettings": {"scanDepth": 5, "tokenBudget": 800, "recursiveScanning": False}}}
    c = parse_charx(make_charx(card, {})).character
    assert (c.lore_scan_depth, c.lore_token_budget, c.lore_recursive) == (5, 800, False)
    c = parse_charx(make_charx(copy.deepcopy(CARD), {})).character  # 지정이 없으면 0(봇 기본값을 쓴다)
    assert (c.lore_scan_depth, c.lore_token_budget, c.lore_recursive) == (0, 0, False)


def test_garbage_lore_settings_are_ignored():
    card = copy.deepcopy(CARD)
    card["data"]["character_book"].update({"scan_depth": "8", "token_budget": -5, "recursive_scanning": "yes"})
    c = parse_charx(make_charx(card, {})).character
    assert (c.lore_scan_depth, c.lore_token_budget, c.lore_recursive) == (0, 0, False)


def test_unsupported_risu_features_are_listed_not_silently_ignored():
    import copy

    from conftest import make_charx
    from make_sample_charx import CARD

    from charxbot.charx import parse_charx
    c = copy.deepcopy(CARD)
    d = c["data"]
    d["description"] += " {{getvar::기분}} {{none}} {{random::a,b}}"
    d["assets"] = [*d["assets"], {"type": "x-risu-asset", "uri": "embeded://assets/other/a.png", "name": "happy", "ext": "png"}]
    d["character_book"]["entries"][0]["use_regex"] = True
    d["extensions"] = {"risuai": {"customScripts": [{"in": "a", "out": "b"}], "triggerscript": [{"x": 1}],
                                  "defaultVariables": "mood=1", "backgroundHTML": "<style></style>"}}
    raw = make_charx(c, {"assets/icon/images/main.png": b"x", "module.risum": b"binary"})
    got = parse_charx(raw).character.unsupported
    text = " | ".join(got)
    for needle in ("module.risum", "customScripts) 1개", "트리거 스크립트 1개", "defaultVariables", "{{getvar}}", "{{random}}",
                   "정규식 키 1개", "추가 에셋", "배경 HTML"):
        assert needle in text, needle
    assert "{{none}}" not in text and "{{char}}" not in text


def test_plain_card_has_no_unsupported_features():
    from conftest import make_charx

    from charxbot.charx import parse_charx
    assert parse_charx(make_charx()).character.unsupported == []
