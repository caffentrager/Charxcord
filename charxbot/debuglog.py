"""모델 서버에 실제로 보낸 요청과 받은 응답의 기록(LLM_LOG=1일 때만).

다른 프런트엔드(예: Risu)가 보낸 요청과 나란히 놓고 비교하려는 용도다.
- data/llm_log/last.txt   가장 최근 요청·응답을 사람이 읽기 좋게 풀어 쓴 것(매번 덮어씀)
- data/llm_log/YYYYMMDD.jsonl   모든 요청·응답 원본(payload는 서버로 보낸 JSON 그대로)
대화 내용이 그대로 들어 있으므로 data/와 함께 저장소에서 제외된다.
"""
from __future__ import annotations

import datetime
import json
from pathlib import Path


def render(payload: dict, output: str, *, elapsed: float, usage: dict | None, error: str | None, ts: str) -> str:
    params = {k: v for k, v in payload.items() if k != "messages"}
    head = f"=== {ts} · {elapsed:.1f}초 · {'오류: ' + error if error else 'ok'} ==="
    lines = [head, f"params: {json.dumps(params, ensure_ascii=False)}"]
    if usage:
        lines.append(f"usage: {json.dumps(usage, ensure_ascii=False)}")
    for m in payload["messages"]:
        lines += ["", f"--- [{m['role']}] ({len(m['content'])}자)", m["content"]]
    lines += ["", f"=== OUTPUT ({len(output)}자) ===", output]
    return "\n".join(lines)


class LLMLog:
    def __init__(self, directory: Path) -> None:
        self.dir = Path(directory)

    def record(self, payload: dict, *, output: str = "", elapsed: float = 0.0,
               usage: dict | None = None, error: str | None = None) -> None:
        now = datetime.datetime.now()
        ts = now.isoformat(timespec="seconds")
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            entry = {"ts": ts, "elapsed": round(elapsed, 2), "payload": payload, "output": output,
                     "usage": usage, "error": error}
            with (self.dir / f"{now:%Y%m%d}.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
            (self.dir / "last.txt").write_text(
                render(payload, output, elapsed=elapsed, usage=usage, error=error, ts=ts), encoding="utf-8")
        except OSError:  # 기록 실패가 대화를 막으면 안 된다
            pass
