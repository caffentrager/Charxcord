"""CharX(.charx) 파서.

CharX는 zip 파일이고, 루트의 `card.json`이 Character Card V3(`chara_card_v3`) 본문이다.
이미지 같은 에셋은 `assets/...` 아래에 들어 있다. 이 모듈은 zip을 디스크에 풀지 않고 메모리에서
필요한 파일(card.json, 대표 이미지)만 한도를 두고 읽는다. 외부에서 받은 파일이므로 크기·개수를 제한한다.

Risu 전용 기능(module.risum의 정규식 스크립트·트리거 등)은 읽지 않는다.
"""
from __future__ import annotations

import base64
import io
import json
import re
import zipfile
import zlib
from dataclasses import asdict, dataclass, field, fields
from pathlib import PurePosixPath

MAX_ENTRIES = 5000
MAX_CARD_BYTES = 8 * 1024 * 1024
MAX_AVATAR_BYTES = 8 * 1024 * 1024
IMAGE_EXTS = {"png", "jpg", "jpeg", "webp", "gif"}
_DATA_URI = re.compile(r"data:image/(png|jpeg|webp|gif);base64,([A-Za-z0-9+/=]+)$")


class CharxError(ValueError):
    """사용자에게 그대로 보여 줘도 되는 오류 메시지를 담는다."""


@dataclass
class LoreEntry:
    keys: list[str]
    content: str
    secondary_keys: list[str] = field(default_factory=list)
    constant: bool = False        # True면 키워드와 상관없이 항상 넣는다
    selective: bool = False       # True면 secondary_keys도 하나는 맞아야 한다
    case_sensitive: bool = False
    use_regex: bool = False       # True면 keys를 정규식으로 본다
    insertion_order: int = 0
    name: str = ""
    index: int = -1               # 카드 로어북에서의 원래 위치(채널 설정에서 항목을 끌 때 쓰는 번호)


@dataclass
class Character:
    name: str
    description: str = ""
    personality: str = ""
    scenario: str = ""
    first_mes: str = ""
    mes_example: str = ""
    system_prompt: str = ""
    post_history_instructions: str = ""
    alternate_greetings: list[str] = field(default_factory=list)
    creator: str = ""
    creator_notes: str = ""
    tags: list[str] = field(default_factory=list)
    lorebook: list[LoreEntry] = field(default_factory=list)
    # 카드가 지정한 로어북 설정(0이면 지정 없음 → 봇 기본값을 쓴다)
    lore_scan_depth: int = 0        # 키워드를 찾을 최근 메시지 수
    lore_token_budget: int = 0      # 로어북이 쓸 수 있는 토큰 수
    lore_recursive: bool = False    # 고른 항목의 본문에 다른 항목의 키워드가 있으면 그 항목도 켠다
    unsupported: list[str] = field(default_factory=list)  # 카드에 있지만 이 봇이 지원하지 않는 기능(업로드 때 알려 준다)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Character":
        known = {f.name for f in fields(cls)}
        kw = {k: v for k, v in d.items() if k in known and k != "lorebook"}
        lore_known = {f.name for f in fields(LoreEntry)}
        kw["lorebook"] = [LoreEntry(**{k: v for k, v in e.items() if k in lore_known})
                          for e in d.get("lorebook", []) if isinstance(e, dict)]
        return cls(**kw)


@dataclass
class ParsedCharx:
    character: Character
    avatar: bytes | None = None
    avatar_ext: str = ""


def _s(v) -> str:
    return v.strip() if isinstance(v, str) else ""


def _str_list(v) -> list[str]:
    if isinstance(v, str):
        v = v.split(",")
    if not isinstance(v, list):
        return []
    return [x.strip() for x in v if isinstance(x, str) and x.strip()]


def _norm_path(name: str) -> str:
    name = name.replace("\\", "/").lstrip("/")
    return name.removeprefix("./").lower()


def _read(zf: zipfile.ZipFile, info: zipfile.ZipInfo, limit: int) -> bytes:
    if info.file_size > limit:
        raise CharxError(f"`{info.filename}`이 너무 커요. (최대 {limit // (1024 * 1024)}MB)")
    with zf.open(info) as f:
        data = f.read(limit + 1)
    if len(data) > limit:
        raise CharxError(f"`{info.filename}`이 너무 커요. (최대 {limit // (1024 * 1024)}MB)")
    return data


def _lorebook(book) -> list[LoreEntry]:
    if not isinstance(book, dict) or not isinstance(book.get("entries"), list):
        return []
    out: list[LoreEntry] = []
    for i, e in enumerate(book["entries"]):
        if not isinstance(e, dict) or e.get("enabled") is False:
            continue
        content = _s(e.get("content"))
        if not content:
            continue
        order = e.get("insertion_order", i)
        out.append(LoreEntry(
            keys=_str_list(e.get("keys")),
            content=content,
            secondary_keys=_str_list(e.get("secondary_keys")),
            constant=bool(e.get("constant")),
            selective=bool(e.get("selective")),
            case_sensitive=bool(e.get("case_sensitive")),
            use_regex=bool(e.get("use_regex")),
            insertion_order=order if isinstance(order, int) else i,
            name=_s(e.get("name")) or _s(e.get("comment")),
            index=i,
        ))
    return out


def _character(card) -> tuple[Character, dict]:
    if not isinstance(card, dict):
        raise CharxError("card.json의 형식이 올바르지 않아요.")
    data = card["data"] if isinstance(card.get("data"), dict) else card
    name = re.sub(r"\s+", " ", _s(data.get("name")) or _s(data.get("nickname")))
    if not name:
        raise CharxError("카드에 캐릭터 이름(name)이 없어요.")
    char = Character(
        name=name,
        description=_s(data.get("description")),
        personality=_s(data.get("personality")),
        scenario=_s(data.get("scenario")),
        first_mes=_s(data.get("first_mes")),
        mes_example=_s(data.get("mes_example")),
        system_prompt=_s(data.get("system_prompt")),
        post_history_instructions=_s(data.get("post_history_instructions")),
        alternate_greetings=_str_list(data.get("alternate_greetings")) if isinstance(data.get("alternate_greetings"), list) else [],
        creator=_s(data.get("creator")),
        creator_notes=_s(data.get("creator_notes")),
        tags=_str_list(data.get("tags")),
        lorebook=_lorebook(data.get("character_book")),
    )
    char.lore_scan_depth, char.lore_token_budget, char.lore_recursive = _lore_settings(data)
    return char, data


def _int_in(v, lo: int, hi: int) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi else 0


def _lore_settings(data: dict) -> tuple[int, int, bool]:
    """(스캔 깊이, 토큰 예산, 재귀 스캔). character_book에 있으면 그것을, 없으면 Risu 확장(extensions.risuai.loreSettings)을 쓴다."""
    book = data.get("character_book") if isinstance(data.get("character_book"), dict) else {}
    ext = data.get("extensions") if isinstance(data.get("extensions"), dict) else {}
    risu = ext.get("risuai") if isinstance(ext.get("risuai"), dict) else {}
    rl = risu.get("loreSettings") if isinstance(risu.get("loreSettings"), dict) else {}
    depth = _int_in(book.get("scan_depth"), 1, 50) or _int_in(rl.get("scanDepth"), 1, 50)
    budget = _int_in(book.get("token_budget"), 1, 100_000) or _int_in(rl.get("tokenBudget"), 1, 100_000)
    rec = book.get("recursive_scanning", rl.get("recursiveScanning"))
    return depth, budget, rec is True


_MACRO = re.compile(r"\{\{\s*([^{}:\s/][^{}:\s]*)")
_HANDLED_MACROS = {"char", "user", "original", "bot", "none"}


def _nonempty(v) -> bool:
    return bool(v) and v not in ("[]", "{}", "null")


def _unsupported(data: dict, char: Character, files: dict) -> list[str]:
    """카드에 들어 있지만 이 봇이 처리하지 않는 Risu 기능들. 조용히 무시하지 않고 사용자에게 알리기 위한 목록이다."""
    out: list[str] = []
    ext = data.get("extensions") if isinstance(data.get("extensions"), dict) else {}
    risu = ext.get("risuai") if isinstance(ext.get("risuai"), dict) else {}
    if "module.risum" in files:
        out.append("Risu 모듈(module.risum)의 스크립트·트리거")
    scripts = risu.get("customScripts")
    if isinstance(scripts, list) and scripts:
        out.append(f"정규식 스크립트(customScripts) {len(scripts)}개")
    triggers = risu.get("triggerscript")
    if isinstance(triggers, list) and triggers:
        out.append(f"트리거 스크립트 {len(triggers)}개")
    if _nonempty(risu.get("defaultVariables")):
        out.append("변수 초기값(defaultVariables)")
    texts = [char.description, char.personality, char.scenario, char.first_mes, char.mes_example, char.system_prompt,
             char.post_history_instructions, *char.alternate_greetings, *(e.content for e in char.lorebook)]
    names = sorted({m.group(1).lower() for t in texts for m in _MACRO.finditer(t)} - _HANDLED_MACROS)
    if names:
        out.append("Risu 매크로 " + ", ".join("{{" + n + "}}" for n in names[:4]) + (f" 외 {len(names) - 4}개" if len(names) > 4 else ""))
    regex_keys = sum(1 for e in char.lorebook if e.use_regex)
    if regex_keys:
        out.append(f"로어북 정규식 키 {regex_keys}개(`|`로 나눈 단순한 키만 지원)")
    assets = data.get("assets")
    extra = [a for a in assets if isinstance(a, dict) and a.get("type") != "icon"] if isinstance(assets, list) else []
    if extra:
        out.append(f"추가 에셋(감정·배경 이미지 등) {len(extra)}개는 표시하지 않음")
    if isinstance(risu.get("backgroundHTML"), str) and risu["backgroundHTML"].strip():
        out.append("배경 HTML")
    return out


def _find_avatar(zf: zipfile.ZipFile, files: dict[str, zipfile.ZipInfo], data: dict) -> tuple[bytes | None, str]:
    candidates: list[str] = []
    assets = data.get("assets")
    if isinstance(assets, list):
        icons = [a for a in assets if isinstance(a, dict) and a.get("type") == "icon" and isinstance(a.get("uri"), str)]
        icons.sort(key=lambda a: a.get("name") != "main")  # main 아이콘을 먼저
        for a in icons:
            uri = a["uri"]
            m = _DATA_URI.match(uri)
            if m and len(uri) <= MAX_AVATAR_BYTES * 4 // 3 + 100:  # 규격이 허용하는 base64 data URL
                try:
                    return base64.b64decode(m.group(2), validate=True), "jpg" if m.group(1) == "jpeg" else m.group(1)
                except ValueError:
                    continue
            for prefix in ("embeded://", "embedded://"):  # 규격의 철자는 embeded(d 하나). embedded도 너그럽게 받는다
                if uri.startswith(prefix):
                    candidates.append(uri[len(prefix):])
    candidates += sorted(p for p in files if p.startswith("assets/icon/"))
    for path in candidates:
        info = files.get(_norm_path(path))
        ext = PurePosixPath(path).suffix.lstrip(".").lower()
        if info is None or ext not in IMAGE_EXTS:
            continue
        try:
            return _read(zf, info, MAX_AVATAR_BYTES), ext
        except CharxError:
            continue
    return None, ""


def parse_charx(data: bytes) -> ParsedCharx:
    if not zipfile.is_zipfile(io.BytesIO(data)):
        raise CharxError("charx(zip) 형식의 파일이 아니에요.")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            infos = zf.infolist()
            if len(infos) > MAX_ENTRIES:
                raise CharxError("파일 안의 항목이 너무 많아요.")
            files = {_norm_path(i.filename): i for i in infos if not i.is_dir()}
            card_info = files.get("card.json")
            if card_info is None:
                raise CharxError("card.json이 없어요. charx 파일이 맞나요?")
            try:
                card = json.loads(_read(zf, card_info, MAX_CARD_BYTES).decode("utf-8-sig"))
            except CharxError:  # ValueError의 하위 클래스라, 크기 초과 같은 구체적인 안내가 가려지지 않게 먼저 통과시킨다
                raise
            except (UnicodeDecodeError, ValueError) as e:
                raise CharxError("card.json을 읽을 수 없어요.") from e
            character, card_data = _character(card)
            character.unsupported = _unsupported(card_data, character, files)
            avatar, ext = _find_avatar(zf, files, card_data)
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError, zlib.error, EOFError) as e:
        raise CharxError("zip 내용을 읽을 수 없어요. (손상됐거나 암호가 걸린 파일일 수 있어요)") from e
    return ParsedCharx(character, avatar, ext)
