"""대화 기록 내보내기: 채널의 저장된 대화를 Markdown, 텍스트, JSON 파일로 만든다."""
from __future__ import annotations

import datetime
import json

FORMATS = {"md": "text/markdown", "txt": "text/plain", "json": "application/json"}


def export_chat(history: list[dict], char_name: str, user_name: str, fmt: str, now: datetime.datetime | None = None) -> bytes:
    """history: [{"role": "user"|"assistant", "content": ...}]. 캐릭터 말은 캐릭터 이름, 사용자 말은 사용자(페르소나) 이름으로 적는다."""
    if fmt not in FORMATS:
        raise ValueError(f"지원하지 않는 형식: {fmt}")
    now = now or datetime.datetime.now(datetime.timezone.utc)
    rows = [{"role": m["role"], "name": char_name if m["role"] == "assistant" else user_name, "content": m["content"]}
            for m in history if m.get("role") in ("user", "assistant") and isinstance(m.get("content"), str)]
    if fmt == "json":
        body = {"character": char_name, "user": user_name, "exported": now.isoformat(timespec="seconds"),
                "count": len(rows), "messages": rows}
        return json.dumps(body, ensure_ascii=False, indent=2).encode("utf-8")
    if fmt == "md":
        parts = [f"# {char_name} × {user_name}", f"*내보낸 시각: {now.strftime('%Y-%m-%d %H:%M')} UTC · 메시지 {len(rows)}개*"]
        parts += [f"**{r['name']}**\n\n{r['content']}" for r in rows]
        return ("\n\n---\n\n".join(parts) + "\n").encode("utf-8")
    parts = [f"{char_name} × {user_name} ({now.strftime('%Y-%m-%d %H:%M')} UTC, 메시지 {len(rows)}개)"]
    parts += [f"[{r['name']}]\n{r['content']}" for r in rows]
    return ("\n\n".join(parts) + "\n").encode("utf-8")
