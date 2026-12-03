"""디스크 저장소: 캐릭터 라이브러리, 채널-캐릭터 연결, 채널별 대화 기억.

모두 data/ 아래에 JSON으로 저장하고(저장소에서는 제외), 쓸 때는 임시 파일에 쓴 뒤 교체해서 중간에 끊겨도 깨지지 않게 한다.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import re
import shutil
from pathlib import Path

from .charx import Character, ParsedCharx


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


class Library:
    """data/characters/<id>/card.json (+ avatar.<확장자>). id는 charx 파일 내용의 해시라 같은 파일은 한 번만 저장된다."""

    ID_RE = re.compile(r"[0-9a-f]{16}")

    def __init__(self, data_dir: Path) -> None:
        self.root = Path(data_dir) / "characters"
        self._cache: dict[str, Character] = {}

    def _dir(self, cid: str) -> Path | None:
        return self.root / cid if self.ID_RE.fullmatch(cid) else None

    def add(self, raw: bytes, parsed: ParsedCharx) -> str:
        cid = hashlib.sha256(raw).hexdigest()[:16]
        d = self.root / cid
        write_json(d / "card.json", parsed.character.to_dict())
        for old in d.glob("avatar.*"):
            old.unlink()
        if parsed.avatar:
            (d / f"avatar.{parsed.avatar_ext}").write_bytes(parsed.avatar)
        self._cache[cid] = parsed.character
        return cid

    def get(self, cid: str) -> Character | None:
        if cid in self._cache:
            return self._cache[cid]
        d = self._dir(cid)
        data = read_json(d / "card.json", None) if d else None
        if not isinstance(data, dict):
            return None
        try:
            self._cache[cid] = Character.from_dict(data)
        except (TypeError, ValueError):
            return None
        for i, entry in enumerate(self._cache[cid].lorebook):  # 이 기능 이전에 저장된 카드는 번호가 없어서 저장 순서로 매긴다
            if entry.index < 0:
                entry.index = i
        return self._cache[cid]

    def avatar(self, cid: str) -> Path | None:
        d = self._dir(cid)
        return next(iter(sorted(d.glob("avatar.*"))), None) if d and d.exists() else None

    def remove(self, cid: str) -> None:
        d = self._dir(cid)
        self._cache.pop(cid, None)
        if d and d.exists():
            shutil.rmtree(d, ignore_errors=True)


class Bindings:
    """data/channels.json: 메인 채널 목록과, 캐릭터 채널 → 캐릭터 연결.

    {"main": [채널ID], "channels": {"채널ID": {"character", "owner_id", "owner_name", "guild_id", "created"}}}
    """

    def __init__(self, data_dir: Path) -> None:
        self.path = Path(data_dir) / "channels.json"
        data = read_json(self.path, {})
        self.data = data if isinstance(data, dict) else {}
        self.data.setdefault("main", [])
        self.data.setdefault("channels", {})
        self.data.setdefault("duo_main", [])
        self.data.setdefault("main_conf", {})
        self.data.setdefault("duos", {})

    def save(self) -> None:
        write_json(self.path, self.data)

    # --- 메인 채널 ---
    def main_channels(self) -> set[int]:
        return set(self.data["main"])

    def add_main(self, channel_id: int) -> None:
        self.data["main"] = sorted(set(self.data["main"]) | {channel_id})
        self.save()

    def remove_main(self, channel_id: int) -> None:
        self.data["main"] = sorted(set(self.data["main"]) - {channel_id})
        self.save()

    def main_conf(self, channel_id: int) -> dict:
        """메인 채널별 설정: backend(새 캐릭터가 쓸 모델), guide(맨 위 안내 메시지 ID)."""
        return self.data["main_conf"].get(str(channel_id)) or {}

    def set_main_conf(self, channel_id: int, **changes) -> dict:
        conf = self.data["main_conf"].setdefault(str(channel_id), {})
        for key, value in changes.items():
            if value is None:
                conf.pop(key, None)
            else:
                conf[key] = value
        if not conf:
            self.data["main_conf"].pop(str(channel_id), None)
        self.save()
        return conf

    # --- 다수대화 메인 채널 / 대화 채널(캐릭터 두 명이 서로 대화) ---
    def duo_main_channels(self) -> set[int]:
        return set(self.data["duo_main"])

    def add_duo_main(self, channel_id: int) -> None:
        self.data["duo_main"] = sorted(set(self.data["duo_main"]) | {channel_id})
        self.save()

    def remove_duo_main(self, channel_id: int) -> None:
        self.data["duo_main"] = sorted(set(self.data["duo_main"]) - {channel_id})
        self.save()

    def get_duo(self, channel_id: int) -> dict | None:
        return self.data["duos"].get(str(channel_id))

    def bind_duo(self, channel_id: int, a: str, b: str, owner_id: int, owner_name: str, guild_id: int) -> dict:
        """a, b는 캐릭터 ID. next는 다음에 말할 쪽("a"/"b"), last_line은 방금 나온 말, turns는 지금까지 오간 말 수."""
        rec = {"a": a, "b": b, "owner_id": owner_id, "owner_name": owner_name, "guild_id": guild_id,
               "next": "b", "last_line": "", "turns": 0,
               "created": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")}
        self.data["duos"][str(channel_id)] = rec
        self.save()
        return rec

    def update_duo(self, channel_id: int, **fields) -> None:
        rec = self.get_duo(channel_id)
        if rec is not None:
            rec.update(fields)
            self.save()

    def unbind_duo(self, channel_id: int) -> dict | None:
        rec = self.data["duos"].pop(str(channel_id), None)
        if rec is not None:
            self.save()
        return rec

    # --- 캐릭터 채널 ---
    def get(self, channel_id: int) -> dict | None:
        return self.data["channels"].get(str(channel_id))

    def bind(self, channel_id: int, character_id: str, owner_id: int, owner_name: str, guild_id: int) -> dict:
        rec = {"character": character_id, "owner_id": owner_id, "owner_name": owner_name, "guild_id": guild_id,
               "created": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")}
        self.data["channels"][str(channel_id)] = rec
        self.save()
        return rec

    def set_notice(self, channel_id: int, notice_channel_id: int, message_id: int) -> None:
        """메인 채널에 올린 '채널을 만들었어요' 메시지를 이 캐릭터 채널과 연결한다(그 메시지의 ❌로 채널을 지운다)."""
        rec = self.data["channels"].get(str(channel_id)) or self.data["duos"].get(str(channel_id))
        if rec is not None:
            rec["notice_channel"], rec["notice_message"] = notice_channel_id, message_id
            self.save()

    def add_source(self, channel_id: int, source_channel_id: int, message_id: int) -> None:
        """이 채널을 만든 업로드 메시지(charx 파일이나 Realm 주소를 올린 메시지)를 기록한다. 채널이 지워질 때 같이 지운다."""
        rec = self.data["channels"].get(str(channel_id)) or self.data["duos"].get(str(channel_id))
        if rec is not None:
            src = [source_channel_id, message_id]
            if src not in rec.setdefault("sources", []):
                rec["sources"].append(src)
                self.save()

    def source_in_use(self, message_id: int) -> bool:
        """다른 채널도 같은 업로드 메시지에서 만들어졌으면 True(한 메시지에 카드 여러 장을 올린 경우)."""
        return any(s[1] == message_id for t in ("channels", "duos") for r in self.data[t].values() for s in r.get("sources", []))

    def find_by_notice(self, message_id: int) -> tuple[int, dict] | None:
        for table in ("channels", "duos"):
            for cid, rec in self.data[table].items():
                if rec.get("notice_message") == message_id:
                    return int(cid), rec
        return None

    def unbind(self, channel_id: int) -> dict | None:
        rec = self.data["channels"].pop(str(channel_id), None)
        if rec is not None:
            self.save()
        return rec

    def set_persona(self, channel_id: int, name: str, description: str) -> None:
        """이 채널에서 {{user}}가 누구인지(이름·설명). 이름이 비면 해제한다."""
        rec = self.data["channels"].get(str(channel_id))
        if rec is None:
            return
        if name:
            rec["persona"] = {"name": name, "description": description}
        else:
            rec.pop("persona", None)
        self.save()

    def conf(self, channel_id: int | str) -> dict:
        """채널별 설정(온도, 최대 토큰, 로어북 끄기 등). 없으면 빈 dict(서버 기본값)."""
        rec = self.data["channels"].get(str(channel_id))
        return (rec or {}).get("conf") or {}

    def set_conf(self, channel_id: int, **changes) -> dict:
        """설정 값을 바꾼다. 값이 None이면 그 설정을 지워 서버 기본값으로 돌린다."""
        rec = self.data["channels"].get(str(channel_id))
        if rec is None:
            return {}
        conf = rec.setdefault("conf", {})
        for key, value in changes.items():
            if value is None:
                conf.pop(key, None)
            else:
                conf[key] = value
        if not conf:
            rec.pop("conf", None)
        self.save()
        return rec.get("conf", {})

    def move(self, old_id: int, new_id: int) -> dict | None:
        """캐릭터 채널의 연결을 새 채널 ID로 옮긴다(삭제 후 재생성). 올린 사람, 업로드·안내 메시지 기록은 그대로 이어진다."""
        rec = self.data["channels"].pop(str(old_id), None)
        if rec is None:
            return None
        rec["created"] = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
        self.data["channels"][str(new_id)] = rec
        self.save()
        return rec

    def count_in_guild(self, guild_id: int) -> int:
        return sum(1 for t in ("channels", "duos") for r in self.data[t].values() if r.get("guild_id") == guild_id)

    def uses(self, character_id: str) -> bool:
        return (any(r.get("character") == character_id for r in self.data["channels"].values())
                or any(character_id in (r.get("a"), r.get("b")) for r in self.data["duos"].values()))


class HistoryStore:
    """채널별 최근 대화. data/history/<채널ID>.json에 저장해서 봇을 재시작해도 이어진다. 최근 max_entries개만 남긴다."""

    def __init__(self, data_dir: Path, max_entries: int) -> None:
        self.dir = Path(data_dir) / "history"
        self.max_entries = max_entries
        self._mem: dict[int | str, list[dict]] = {}

    def _path(self, channel_id: int | str) -> Path:
        return self.dir / f"{channel_id}.json"

    def get(self, channel_id: int | str) -> list[dict]:
        if channel_id not in self._mem:
            data = read_json(self._path(channel_id), [])
            self._mem[channel_id] = [m for m in data if isinstance(m, dict) and "role" in m and "content" in m] \
                if isinstance(data, list) else []
        return self._mem[channel_id]

    def _put(self, channel_id: int | str, msgs: list[dict]) -> None:
        self._mem[channel_id] = msgs[-self.max_entries:]
        write_json(self._path(channel_id), self._mem[channel_id])

    def append(self, channel_id: int | str, *new: dict) -> None:
        self._put(channel_id, [*self.get(channel_id), *new])

    def reset(self, channel_id: int | str, *new: dict) -> None:
        self._put(channel_id, list(new))

    def delete(self, channel_id: int | str) -> None:
        self._mem.pop(channel_id, None)
        try:
            self._path(channel_id).unlink()
        except OSError:
            pass

    def count(self) -> int:
        return len(list(self.dir.glob("*.json"))) if self.dir.exists() else 0

    def drop_last(self, channel_id: int | str, n: int) -> list[dict]:
        """기억의 마지막 n개를 떼어 돌려준다(재생성·되돌리기용)."""
        hist = self.get(channel_id)
        dropped = hist[-n:] if n else []
        self._put(channel_id, hist[:-n] if n else list(hist))
        return dropped

    def replace_last(self, channel_id: int | str, content: str) -> None:
        """마지막 메시지(캐릭터의 답변)의 내용을 바꾼다(스와이프·수정·이어쓰기)."""
        hist = self.get(channel_id)
        if hist:
            self._put(channel_id, [*hist[:-1], {**hist[-1], "content": content}])


class SwipeStore:
    """채널의 '마지막 답변' 상태: 답변 후보들과 고른 번호, 그 답변을 이루는 디스코드 메시지 ID, 재생성에 쓸 입력.
    data/swipes/<채널ID>.json에 저장해서 봇을 재시작해도 버튼이 계속 동작한다. 마지막 답변 하나만 다룬다."""

    MAX_CANDIDATES = 10

    def __init__(self, data_dir: Path) -> None:
        self.dir = Path(data_dir) / "swipes"
        self._mem: dict[int, dict | None] = {}

    def _path(self, channel_id: int) -> Path:
        return self.dir / f"{channel_id}.json"

    def get(self, channel_id: int) -> dict | None:
        if channel_id not in self._mem:
            data = read_json(self._path(channel_id), None)
            ok = (isinstance(data, dict) and isinstance(data.get("candidates"), list) and bool(data["candidates"])
                  and isinstance(data.get("index"), int) and 0 <= data["index"] < len(data["candidates"]))
            self._mem[channel_id] = data if ok else None
        return self._mem[channel_id]

    def set(self, channel_id: int, state: dict) -> None:
        self._mem[channel_id] = state
        write_json(self._path(channel_id), state)

    def save(self, channel_id: int) -> None:
        state = self.get(channel_id)
        if state is not None:
            write_json(self._path(channel_id), state)

    def delete(self, channel_id: int) -> None:
        self._mem.pop(channel_id, None)
        try:
            self._path(channel_id).unlink()
        except OSError:
            pass

    def add_candidate(self, channel_id: int, text: str) -> None:
        """새 답변 후보를 추가하고 그것을 고른다. 후보가 너무 많으면 고르지 않은 가장 오래된 것부터 뺀다."""
        state = self.get(channel_id)
        state["candidates"].append(text)
        state["index"] = len(state["candidates"]) - 1
        while len(state["candidates"]) > self.MAX_CANDIDATES:
            state["candidates"].pop(0)
            state["index"] -= 1
        self.save(channel_id)


class FavoriteStore:
    """채널의 즐겨찾기 답변(⭐). data/favorites/<채널ID>.json에 저장한다. 같은 글은 한 번만 담는다."""

    MAX = 200

    def __init__(self, data_dir: Path) -> None:
        self.dir = Path(data_dir) / "favorites"
        self._mem: dict[int, list[dict]] = {}

    def _path(self, channel_id: int) -> Path:
        return self.dir / f"{channel_id}.json"

    def list(self, channel_id: int) -> list[dict]:
        if channel_id not in self._mem:
            data = read_json(self._path(channel_id), [])
            items = data if isinstance(data, list) else []
            self._mem[channel_id] = [x for x in items if isinstance(x, dict) and isinstance(x.get("text"), str)]
        return self._mem[channel_id]

    def _save(self, channel_id: int) -> None:
        write_json(self._path(channel_id), self._mem[channel_id])

    def contains(self, channel_id: int, text: str) -> bool:
        return any(x["text"] == text for x in self.list(channel_id))

    def toggle(self, channel_id: int, text: str, character: str = "") -> bool:
        """담겨 있으면 빼고 False, 없으면 담고 True를 돌려준다. 가득 차면 가장 오래된 것부터 뺀다."""
        items = self.list(channel_id)
        if self.contains(channel_id, text):
            self._mem[channel_id] = [x for x in items if x["text"] != text]
            added = False
        else:
            items.append({"text": text, "character": character,
                          "saved": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")})
            del items[:-self.MAX]
            added = True
        self._save(channel_id)
        return added

    def remove(self, channel_id: int, indexes: set[int]) -> None:
        self._mem[channel_id] = [x for i, x in enumerate(self.list(channel_id)) if i not in indexes]
        self._save(channel_id)

    def delete(self, channel_id: int) -> None:
        self._mem.pop(channel_id, None)
        try:
            self._path(channel_id).unlink()
        except OSError:
            pass


class MsgMapStore:
    """채널의 캐릭터 답변이 어느 디스코드 메시지들로 올라갔는지(분기할 지점을 찾는 데 쓴다).
    항목: {"ids": [메시지 ID...], "text": 그 답변 글}. 마지막 항목은 스와이프·수정 때 글이 바뀐다. data/msgmap/<채널ID>.json."""

    MAX = 300

    def __init__(self, data_dir: Path) -> None:
        self.dir = Path(data_dir) / "msgmap"
        self._mem: dict[int, list[dict]] = {}

    def _path(self, channel_id: int) -> Path:
        return self.dir / f"{channel_id}.json"

    def _items(self, channel_id: int) -> list[dict]:
        if channel_id not in self._mem:
            data = read_json(self._path(channel_id), [])
            items = data if isinstance(data, list) else []
            self._mem[channel_id] = [x for x in items if isinstance(x, dict) and isinstance(x.get("ids"), list)
                                     and isinstance(x.get("text"), str)]
        return self._mem[channel_id]

    def _save(self, channel_id: int) -> None:
        write_json(self._path(channel_id), self._mem[channel_id])

    def add(self, channel_id: int, ids: list[int], text: str) -> None:
        items = self._items(channel_id)
        items.append({"ids": list(ids), "text": text})
        del items[:-self.MAX]
        self._save(channel_id)

    def update_last(self, channel_id: int, ids: list[int], text: str) -> None:
        items = self._items(channel_id)
        if items:
            items[-1] = {"ids": list(ids), "text": text}
            self._save(channel_id)

    def pop_last(self, channel_id: int) -> None:
        items = self._items(channel_id)
        if items:
            items.pop()
            self._save(channel_id)

    def find(self, channel_id: int, message_id: int) -> dict | None:
        return next((x for x in self._items(channel_id) if message_id in x["ids"]), None)

    def delete(self, channel_id: int) -> None:
        self._mem.pop(channel_id, None)
        try:
            self._path(channel_id).unlink()
        except OSError:
            pass
