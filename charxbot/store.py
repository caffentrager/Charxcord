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
